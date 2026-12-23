"""The PDF's hero, price, macro, valuation, factors and sources match the in-app report
(2026-12-21 parity pass, "hero" group).

The app is the reference: every expected string below is the one the iOS view draws, quoted
from the Swift source it comes from. Each test also feeds the degraded inputs a frozen report
can hold (None, wrong types, NaN, 0, negatives, empty lists, one malformed row) and asserts
the degraded OUTPUT — never just "it did not crash".

Pure render path (build_context → render_html) except the one WeasyPrint render, which runs
only when the native libraries load (`DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib` locally).
"""

from __future__ import annotations

import copy
import re
from typing import Any, Dict

import pytest

from app.services import pdf_report_service as pdf
from app.services.pdf_report_service import (
    _persona_display,
    _price_gap,
    _quality_profile_label,
    _track_record_cell,
    build_context,
    render_html,
)


@pytest.fixture
def dcf_on(monkeypatch):
    monkeypatch.setattr(pdf.settings, "DCF_ENABLED", True)


def _estimate(**block) -> Dict[str, Any]:
    return {"symbol": "EXMP", "status": "ok", "fair_value": 150.0, "range_low": 120.0,
            "range_high": 180.0, "as_of": "2026-12-18", **block}


def _report(price: Any = 130.0, **extra) -> Dict[str, Any]:
    d: Dict[str, Any] = {
        "symbol": "EXMP", "company_name": "Example Corp", "quality_score": 60, "agent": "buffett",
        "price_action": {"current_price": price},
        "wall_street_consensus": {"caydex_fair_value": _estimate(), "dcf_source": "caydex"},
    }
    d.update(extra)
    return d


def _hero(html: str) -> str:
    start = html.index('<table class="hero">')
    return html[start:html.index("</table>", html.index("</table>", start) + 1)]


def _section(html: str, title: str, end: str) -> str:
    start = html.index(title)
    stop = html.find(end, start)
    return html[start:stop if stop != -1 else len(html)]


# ── #0 Persona: the retired "dalio" tag is the Activist method ───────────────────────────────

def test_the_legacy_dalio_tag_is_the_activist_agent_never_a_surname():
    assert _persona_display({"name": "dalio"}) == "Activist Agent"
    assert _persona_display({"name": "DALIO"}) == "Activist Agent"
    ctx = build_context({"agent": "dalio", "quality_score": 66})
    assert ctx["persona_name"] == "Activist Agent"
    assert ctx["quality_label"] == "Strong Value Profile"       # the app's .ackman lens
    html = render_html(ctx).lower()
    assert "dalio" not in html


@pytest.mark.parametrize("agent", [None, 7, ["dalio"], {"name": None}, ""])
def test_a_malformed_agent_never_crashes_the_persona(agent):
    ctx = build_context({"agent": agent})
    assert isinstance(ctx["persona_name"], str) and ctx["persona_name"]


# ── #1 The hero shows only the published estimate (no FMP "DCF model value") ──────────────────

@pytest.mark.parametrize("fve", [120.0, 130.0, 130.004, 0.0, -5.0, float("nan"), None])
def test_a_bare_fair_value_estimate_never_reaches_the_hero(fve):
    report = _report()
    report["wall_street_consensus"] = {}                       # an older report: no block
    ctx = build_context(report, fair_value_estimate=fve)
    assert ctx["fair_value"] is None
    assert ctx["fair_value_state"] == "none"
    assert ctx["fair_value_basis"] == "" and ctx["valuation_word"] == "—"
    assert ctx["price_gap_pct"] is None and ctx["margin_of_safety_pct"] is None
    hero = _hero(render_html(ctx))
    assert "model value" not in hero and "$120" not in hero


def test_the_bare_column_cannot_bring_back_a_stripped_estimate(monkeypatch):
    monkeypatch.setattr(pdf.settings, "DCF_ENABLED", False)
    ctx = build_context(_report(), fair_value_estimate=150.0)
    assert ctx["fair_value"] is None and "$150" not in render_html(ctx)


def test_the_hero_states_the_published_estimate_with_the_apps_labels(dcf_on):
    ctx = build_context(_report())
    assert ctx["fair_value"] == 150.0 and ctx["fair_value_state"] == "ok"
    # 2026-12-22 (wave 2d): the cover cell is the app's row — its title as the key (the short
    # `CaydexFairValue.title`: the row title wraps there), the range as the headline,
    # "Estimate $X" under it; the basis line names the model and keeps the disclosure.
    assert ctx["fair_value_title"] == "Caydex Fair Value Estimate"
    assert ctx["fair_value_row_title"] == "Caydex Fair Value Estimate – DCF Model"
    assert ctx["fair_value_range_text"] == "$120.00 – $180.00"
    assert ctx["fair_value_estimate_text"] == "Estimate $150.00"
    # The app's `CaydexFairValue.subtitle`, verbatim (section 11's caption says the same).
    assert ctx["fair_value_basis"] == (
        "DCF model estimate · not a price target · not a recommendation")
    assert ctx["valuation_word"] == "Price 13% below the estimate"
    hero = _hero(render_html(ctx))
    # The words "13% below" in the app's gain ink (`gapEmphasis`), the rest neutral.
    assert ('Price <span style="color:#0F7A3D">13% below</span> the estimate (at report time)'
            in hero)


def test_a_low_priced_estimate_prints_its_range_in_cents(dcf_on):
    report = _report(price=4.0)
    report["wall_street_consensus"]["caydex_fair_value"] = _estimate(
        fair_value=4.5, range_low=3.2, range_high=5.8)
    ctx = build_context(report)
    assert ctx["fair_value_range_text"] == "$3.20 – $5.80"
    assert "$3–$6" not in render_html(ctx)


def test_a_refused_estimate_says_not_modelled_on_the_hero(dcf_on):
    reason = "Banks are not modelled by a cash-flow DCF."
    report = _report()
    report["wall_street_consensus"]["caydex_fair_value"] = {
        "status": "refused", "refusal_reason": reason, "fair_value": 150.0}
    ctx = build_context(report)
    assert ctx["fair_value"] is None and ctx["fair_value_state"] == "refused"
    assert ctx["fair_value_basis"] == reason and ctx["valuation_word"] == "—"
    hero = _hero(render_html(ctx))
    assert "Not modelled" in hero and reason in hero and "$150" not in hero


@pytest.mark.parametrize("reason", [None, "", "   ", 7, ["x"]])
def test_a_refusal_without_a_reason_reads_the_apps_generic_sentence(dcf_on, reason):
    report = _report()
    report["wall_street_consensus"]["caydex_fair_value"] = {"status": "refused",
                                                            "refusal_reason": reason}
    ctx = build_context(report)
    generic = "Our model doesn't produce an estimate for this company."
    assert ctx["wall_street"]["estimate"]["refusal_reason"] == generic
    assert ctx["fair_value_basis"] == generic
    html = render_html(ctx)
    sec = _section(html, "Valuation &amp; Institutions", "Critical Factors to Watch")
    assert "Not modelled" in sec and "doesn&#39;t produce an estimate" in sec


# ── #5 / #44 Whole-percent gaps round half AWAY from zero (the app's `.rounded()`) ────────────

@pytest.mark.parametrize("value,price,word", [
    (200.0, 225.0, "Price 13% above the estimate"),     # +12.5 → 13 (":.0f" printed 12)
    (100.0, 112.5, "Price 13% above the estimate"),
    (100.0, 87.5, "Price 13% below the estimate"),      # −12.5 → 13
    (50.0, 43.75, "Price 13% below the estimate"),
    (200.0, 201.2, "Price 1% above the estimate"),      # 0.6 → 1
    (100.0, 99.4, "Price 1% below the estimate"),
    # 201/200 − 1 is 0.4999… in binary floating point: "in line" in the app too, which runs the
    # same `(price / value - 1) * 100` (`CaydexFairValue.priceGapPercent`).
    (200.0, 201.0, "Price in line with the estimate"),
    (100.0, 100.4, "Price in line with the estimate"),
    (100.0, 100.0, "Price in line with the estimate"),
])
def test_the_gap_rounds_half_away_from_zero(value, price, word):
    gap, got = _price_gap(value, price, "the estimate")
    assert got == word and gap is not None


@pytest.mark.parametrize("value,price", [
    (None, 100.0), (100.0, None), (0.0, 100.0), (100.0, 0.0), (-5.0, 100.0), (100.0, -1.0),
    (5e-324, 1e300),                                    # an overflowing ratio: no gap stated
])
def test_no_gap_without_two_positive_finite_sides(value, price):
    assert _price_gap(value, price, "the estimate") == (None, "—")


# ── #6 Critical factors: the app's colours, no severity word ─────────────────────────────────

def test_factor_cards_take_the_apps_severity_colours_and_no_badge(dcf_on):
    factors = [
        {"title": "A", "description": "d", "severity": "HIGH", "watch": "w"},
        {"title": "B", "description": "d", "severity": "medium"},
        {"title": "C", "description": "d", "severity": "critical"},   # iOS: anything else = low
        {"title": "D", "description": "d", "severity": None},
        "not a factor",                                                # a malformed row: dropped
        None,
    ]
    ctx = build_context(_report(critical_factors=factors))
    assert [f["title"] for f in ctx["factors"]] == ["A", "B", "C", "D"]
    sec = _section(render_html(ctx), "Critical Factors to Watch", '<div class="dh">Disclaimer')
    colours = re.findall(r'class="factor-card" style="border-left-color:(#[0-9A-F]{6})"', sec)
    assert colours == ["#C2410C", "#9A6100", "#2563EB", "#2563EB"]
    assert 'class="badge"' not in sec
    for word in (">high<", ">HIGH<", ">medium<", ">critical<", ">low<"):
        assert word not in sec
    assert "not a factor" not in sec


@pytest.mark.parametrize("factors", [None, {}, "x", 5, []])
def test_no_usable_factor_list_prints_no_sentence(factors):
    """The app's Critical Factors section prints no empty-state sentence (2026-12-21 parity):
    the bar stands over nothing, never over an invented "No critical factors flagged."."""
    ctx = build_context({"critical_factors": factors})
    assert ctx["factors"] == []
    html = render_html(ctx)
    sec = _section(html, "Critical Factors to Watch", '<div class="dh">Disclaimer')
    assert "No critical factors" not in html and 'class="factor-card"' not in sec


# ── #7 / #8 The price is the report's, shown only above zero ─────────────────────────────────

@pytest.mark.parametrize("price", [0.0, 0, -3.0, float("nan"), "abc", True, None])
def test_a_missing_or_zero_price_prints_a_dash_never_zero_dollars(dcf_on, price):
    ctx = build_context(_report(price=price))
    assert ctx["current_price"] is None
    hero = _hero(render_html(ctx))
    assert "$0.00" not in hero and "Current Price" not in hero
    assert "Price at Report Time" in hero
    assert ctx["valuation_word"] == "—" and "(at report time)" not in hero


def test_the_price_names_its_close_date(dcf_on):
    ctx = build_context(_report(price_close_date="2026-12-18", live_date="Dec 19, 2026"))
    assert ctx["price_close_note"] == "Close · Dec 18, 2026"
    assert "Close · Dec 18, 2026" in _hero(render_html(ctx))


@pytest.mark.parametrize("close,live,note", [
    ("2026-02-30", "Feb 28, 2026", "Feb 28, 2026"),     # not a calendar day → the live date
    ("18/12/2026", "Dec 19, 2026", "Dec 19, 2026"),
    (20261218, None, ""),
    (None, None, ""),
    (None, 7, ""),
])
def test_a_malformed_close_date_falls_back_to_the_live_date(close, live, note):
    ctx = build_context({"price_action": {"current_price": 10.0}, "price_close_date": close,
                         "live_date": live})
    assert ctx["price_close_note"] == note


# ── #10 / #65 No "Quantitative Scorecard" ─────────────────────────────────────────────────────

@pytest.mark.parametrize("scoring", [
    {"valuation": 47, "moat": 84},                              # the old flat shape
    {"valuation": {"score": 4.7}, "moat": {"score": 8.4}},      # the production shape
    None, "x",
])
def test_the_pdf_draws_no_scorecard(scoring):
    ctx = build_context({"_scoring_inputs": scoring, "quality_score": 70})
    assert "vitals" not in ctx
    html = render_html(ctx)
    assert "Quantitative Scorecard" not in html and "vitals" not in html.lower()


# ── #11 / #12 / #13 Price section: the app's window, badge and volatility line ─────────────────

def test_the_catalyst_is_the_badges_tag_never_the_events():
    pa = {"current_price": 110.0, "prices": [100.0, 105.0, 110.0], "change_pct": 10.0,
          "direction": "up", "window_label": "Since Oct 29", "tier": "Unusual",
          "tag": "Earnings Beat", "event": {"index": 0, "date": "Oct 29", "tag": "Earnings Reaction"},
          "expected_band_pct": 6.2, "sigma_daily_pct": 1.4}
    ctx = build_context({"symbol": "INTC", "price_action": pa})
    assert ctx["price"]["catalyst"] == "Earnings Beat"
    html = render_html(ctx)
    assert "Earnings Reaction" not in html and ">Earnings Beat<" in html


@pytest.mark.parametrize("tag", ["Unusual", "Typical", "Extreme", "Notable", "", "  ", None, 5])
def test_a_tier_word_or_blank_tag_is_no_catalyst(tag):
    pa = {"current_price": 110.0, "prices": [100.0, 110.0], "change_pct": 10.0,
          "direction": "up", "window_label": "Last 30 Days", "tier": "Unusual", "tag": tag,
          "event": {"tag": "Earnings Reaction"}}
    ctx = build_context({"price_action": pa})
    assert ctx["price"]["catalyst"] == ""
    assert "Catalyst" not in render_html(ctx)


def test_a_block_with_no_tag_key_falls_back_to_the_events_tag(monkeypatch):
    # The legacy patch failed (a malformed price row), so the block is rendered as stored.
    pa = {"current_price": 110.0, "prices": [{"x": 1}, "bad"],
          "event": {"index": 0, "date": "Oct 29", "tag": "Product Launch"}}
    ctx = build_context({"price_action": pa})
    assert ctx["price"]["catalyst"] == "Product Launch"


@pytest.mark.parametrize("band,sigma", [
    (None, 1.4), (6.2, None), (0.0, 1.4), (6.2, 0.0), (-1.0, 1.4), (float("nan"), 1.4),
    ("6.2%", 1.4), (True, 1.4),
])
def test_the_volatility_line_needs_a_band_and_a_sigma_above_zero(band, sigma):
    pa = {"current_price": 110.0, "prices": [100.0, 110.0], "change_pct": 10.0,
          "direction": "up", "window_label": "Last 30 Days", "tier": "Notable", "tag": "Notable",
          "expected_band_pct": band, "sigma_daily_pct": sigma, "z_score": 2.4}
    ctx = build_context({"price_action": pa})
    assert ctx["price"]["expected_band_pct"] is None and ctx["price"]["sigma_daily_pct"] is None
    html = render_html(ctx)
    for gone in ("Normal Range", "Daily", "Z-Score", "2.4"):
        assert gone not in _section(html, "Recent Price Movement", "The Revenue Engine"), gone
    assert ">Notable<" in html                     # the tier still shows


def test_the_volatility_line_shows_band_and_sigma_and_never_a_z_score():
    pa = {"current_price": 110.0, "prices": [100.0, 110.0], "change_pct": 10.0,
          "direction": "up", "window_label": "Last 30 Days", "tier": "Unusual", "tag": "Unusual",
          "expected_band_pct": 6.25, "sigma_daily_pct": 1.4, "z_score": 2.4}
    sec = _section(render_html(build_context({"price_action": pa})),
                   "Recent Price Movement", "The Revenue Engine")
    assert "±6.2%" in sec or "±6.3%" in sec
    assert '<span style="text-transform:none">σ</span>' in sec and ">1.4%<" in sec
    assert "Z-Score" not in sec


def test_a_legacy_price_block_is_patched_like_the_app_and_never_mutated():
    raw = {"current_price": 114.5, "prices": [100.0, 104.0, 114.5]}
    report = {"symbol": "OLD", "price_action": raw, "_scoring_inputs": {"valuation": 1}}
    before = copy.deepcopy(report)
    ctx = build_context(report)
    assert report == before                                         # stored row untouched
    assert ctx["window_label"] == "Last 30 Days"
    assert ctx["price_change_pct"] == 14.5
    assert ctx["price"]["tier"] == "Unusual"
    sec = _section(render_html(ctx), "Recent Price Movement", "The Revenue Engine")
    assert "OLD — Close, Last 30 Days" in sec and "+14.5%" in sec and "12M" not in sec


@pytest.mark.parametrize("pa", [None, {}, "x", 5, [], {"current_price": 10.0},
                                {"current_price": 10.0, "prices": []},
                                {"current_price": 10.0, "prices": None, "change_pct": 3.0,
                                 "window_label": "Last 30 Days"}])
def test_no_price_history_prints_no_window_and_no_move(pa):
    ctx = build_context({"symbol": "NONE", "price_action": pa})
    assert ctx["window_label"] == "" and ctx["price_change_pct"] is None
    sec = _section(render_html(ctx), "Recent Price Movement", "The Revenue Engine")
    assert "12M" not in sec and "+0.0%" not in sec and "Last 30 Days" not in sec
    assert "NONE — Close</span>" in sec
    assert "Price history unavailable." in sec


def test_a_malformed_price_row_renders_the_block_as_stored(caplog):
    pa = {"current_price": 10.0, "prices": [{"price": 9.0}, {"price": 10.0}]}
    with caplog.at_level("WARNING"):
        ctx = build_context({"symbol": "BAD", "price_action": pa})
    assert ctx["window_label"] == ""          # never invented by the failed patch
    assert any("legacy price_action patch failed for BAD" in r.getMessage()
               for r in caplog.records)


# ── #14 Earnings surprises: the app's words, never "+0.0%" on a miss ──────────────────────────

@pytest.mark.parametrize("row,text,cls", [
    ({"period": "Q1", "surprise_percent": 4.26, "result": "beat"}, "+4.3%", "beat"),
    ({"period": "Q1", "surprise_percent": -2.04, "result": "miss"}, "-2.0%", "miss"),
    ({"period": "Q1", "surprise_percent": 0.0, "result": "met"}, "0%", "met"),
    ({"period": "Q1", "surprise_percent": 0.02, "result": "miss"}, "<0.1%", "miss"),
    ({"period": "Q1", "surprise_percent": 0.0, "beat": False}, "0.0%", "met"),      # in line
    ({"period": "Q1", "surprise_percent": 0.04, "beat": False}, "0.0%", "met"),
    ({"period": "Q1", "surprise_percent": 3.0, "beat": True}, "+3.0%", "beat"),
    ({"period": "Q1", "surprise_percent": 3.0, "beat": False}, "-3.0%", "miss"),    # sign = outcome
    ({"period": "Q1", "surprise_percent": 150.0, "result": "beat"}, "+150%", "beat"),
    ({"period": "Q1", "surprise_percent": 99.96, "result": "beat"}, "+100%", "beat"),
    ({"period": "Q1", "surprise_percent": None, "result": "beat"}, "—", "beat"),
    ({"period": "Q1", "surprise_percent": float("nan")}, "—", "miss"),
    ({"period": "Q1", "surprise_percent": "x", "result": "unknown"}, "—", "miss"),
    ({"period": None, "surprise_percent": 1.0, "result": "beat"}, "+1.0%", "beat"),
])
def test_track_record_cells_match_the_app(row, text, cls):
    cell = _track_record_cell(row)
    assert cell["surprise_text"] == text and cell["outcome_class"] == cls
    assert isinstance(cell["period"], str)


def test_track_record_skips_malformed_rows_and_renders_the_texts():
    rows = [{"period": "Q3 '26", "surprise_percent": -0.0, "beat": False},
            "junk", None, {"period": "Q4 '26", "surprise_percent": 5.0, "result": "beat"}]
    ctx = build_context({"revenue_forecast": {"earnings_track_record": rows}})
    assert [c["period"] for c in ctx["forecast"]["track_record"]] == ["Q3 '26", "Q4 '26"]
    html = render_html(ctx)
    assert '<span class="met">0.0%</span>' in html and '<span class="beat">+5.0%</span>' in html
    assert "-0.0%" not in html and "+0.0%" not in html


@pytest.mark.parametrize("rows", [None, "x", {}, 5])
def test_no_track_record_list_prints_no_surprises_line(rows):
    ctx = build_context({"revenue_forecast": {"earnings_track_record": rows}})
    assert ctx["forecast"]["track_record"] == []
    assert "Earnings Surprises" not in render_html(ctx)


# ── #40 / #74 Sources: only when cited, and never a grounding redirect ───────────────────────

def test_no_sources_section_when_nothing_is_cited():
    html = render_html(build_context({}))
    assert "Sources &amp; References" not in html
    assert "No external web sources were cited" not in html


def test_a_grounding_redirect_is_never_listed_or_numbered():
    redirect = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AbC123"
    twin = "https://vertexaisearch.cloud.google.com.evil.example/grounding-api-redirect/x"
    report = {
        "price_action": {"current_price": 10.0, "prices": [9.0, 10.0], "change_pct": 11.1,
                         "direction": "up", "window_label": "Last 30 Days", "tag": "Unusual",
                         "sources": [{"title": "g", "uri": redirect, "publisher": "Google"}]},
        "macro_data": {"risk_factors": [{"title": "Rates", "severity": "high", "sources": [
            {"title": "Reuters", "uri": "https://www.reuters.com/x", "publisher": "Reuters"},
            {"title": "g2", "uri": redirect + "2"},
            {"title": "odd", "uri": twin},
            "junk", {"uri": None}, {"uri": "   "},
        ]}]},
    }
    ctx = build_context(report)
    assert [s["uri"] for s in ctx["sources"]] == ["https://www.reuters.com/x", twin]
    assert [s["n"] for s in ctx["sources"]] == [1, 2]
    assert ctx["price"]["source_refs"] == []
    assert ctx["macro"]["risk_factors"][0]["source_refs"] == [1, 2]
    html = render_html(ctx)
    assert "grounding-api-redirect/AbC123" not in html
    assert "Sources &amp; References" in html


# ── #41 Hidden Market Signals: no block → no section ─────────────────────────────────────────

# A truthy non-dict block ("x", 5, [1]) used to fail the whole PDF at `hidden.get(...)`; it
# reads as no block now, exactly as `present` does — never a lock, a row or a crash.
@pytest.mark.parametrize("hms", [None, [], "", "x", 5, 1.5, True, [1], [{"congress": {}}]])
def test_no_hidden_signals_block_means_no_section(hms):
    ctx = build_context({"hidden_market_signals": hms})
    assert ctx["hidden"]["present"] is False
    assert ctx["hidden"]["congress"] is None and ctx["hidden"]["congress_locked"] is False
    assert ctx["hidden"]["congress_rows"] == [] and ctx["hidden"]["insight"] == ""
    html = render_html(ctx)
    assert "Hidden Market Signals</div>" not in html and "No hidden-signal data" not in html


def test_an_empty_hidden_signals_block_keeps_its_section():
    ctx = build_context({"hidden_market_signals": {}})
    assert ctx["hidden"]["present"] is True
    html = render_html(ctx)
    assert "Hidden Market Signals</div>" in html
    # The app always draws its Congress card, empty here (`congressEmptyCard`, 2026-12-21).
    sec = _section(html, "Hidden Market Signals</div>", "Industry &amp; Competitive Moat")
    assert "Congressional Trades" in sec and "Last 12 Months" in sec
    assert "No congressional trades in the last 12 months." in sec
    assert "No hidden-signal data" not in html and "Short Selling" not in sec


# ── Section numbers are counted: a dropped section leaves no gap ──────────────────────────────

_BAR_NUMBER = re.compile(r'<div class="section-bar"><span class="n">([^<]*)</span>([^<{]*)')


def _bar_numbers(html: str) -> Dict[str, str]:
    """Section title → the number its bar prints, in document order."""
    return {title.replace("&amp;", "&").strip(): n for n, title in _BAR_NUMBER.findall(html)}


def _contiguous(numbers: Dict[str, str]) -> bool:
    return list(numbers.values()) == [f"{i:02d}" for i in range(1, len(numbers) + 1)]


@pytest.mark.parametrize("hms", [None, "x", 5, []])
def test_no_hidden_signals_section_leaves_no_gap_in_the_numbers(hms):
    numbers = _bar_numbers(render_html(build_context({"hidden_market_signals": hms})))
    assert "Hidden Market Signals" not in numbers
    assert _contiguous(numbers), numbers
    assert numbers["Recent Price Movement"] == "01"
    assert numbers["Industry & Competitive Moat"] == "06"      # was a hard-coded "07" after "05"
    assert numbers["Critical Factors to Watch"] == f"{len(numbers):02d}"


def test_a_hidden_signals_section_takes_its_place_in_the_numbers():
    numbers = _bar_numbers(render_html(build_context({"hidden_market_signals": {}})))
    assert _contiguous(numbers), numbers
    assert numbers["Hidden Market Signals"] == "06"
    assert numbers["Industry & Competitive Moat"] == "07"


def _template_source() -> str:
    return (pdf._TEMPLATE_DIR / "report.html").read_text(encoding="utf-8")


def test_no_section_bar_writes_its_number_by_hand():
    """Source scan (Jinja comments stripped): every numbered bar counts; a literal "07" in one
    bar would print a gap or a repeat the moment a section above it is left out."""
    source = re.sub(r"\{#.*?#\}", "", _template_source(), flags=re.S)
    spans = re.findall(r'<span class="n">(.*?)</span>', source)
    assert len(spans) >= 9
    assert all(s == "{{ secno(sec) }}" for s in spans), spans


def test_the_numbering_guard_is_not_vacuous():
    """Mutation check in memory: put one hand-written number back and the order breaks."""
    source = _template_source()
    target = '<span class="n">{{ secno(sec) }}</span>Industry &amp; Competitive Moat'
    assert source.count(target) == 1
    mutant = source.replace(target, '<span class="n">07</span>Industry &amp; Competitive Moat')
    ctx = build_context({"hidden_market_signals": None})
    numbers = _bar_numbers(pdf._env().from_string(mutant).render(**ctx))
    assert not _contiguous(numbers)


# ── Citations: a `sources` value that is not a list never fails the PDF ───────────────────────

@pytest.mark.parametrize("sources", [
    5, True, 1.5, "x", "https://www.reuters.com/x", {"uri": "https://www.reuters.com/x"}, None,
])
def test_a_sources_value_that_is_not_a_list_cites_nothing(sources):
    report = {
        "price_action": {"current_price": 10.0, "prices": [9.0, 10.0], "change_pct": 11.1,
                         "direction": "up", "window_label": "Last 30 Days", "tag": "Unusual",
                         "sources": sources},
        "macro_data": {"risk_factors": [{"title": "Rates", "severity": "high", "sources": sources}]},
    }
    ctx = build_context(report)
    assert ctx["sources"] == []
    assert ctx["price"]["source_refs"] == []
    assert [rf["source_refs"] for rf in ctx["macro"]["risk_factors"]] == [[]]
    html = render_html(ctx)
    assert "Sources &amp; References" not in html and "Sources: " not in html


def test_one_bad_sources_value_never_drops_another_sections_citation():
    report = {
        "price_action": {"current_price": 10.0, "prices": [9.0, 10.0], "sources": 5},
        "macro_data": {"risk_factors": [
            {"title": "Rates", "severity": "high", "sources": True},
            {"title": "Trade", "severity": "low",
             "sources": [{"title": "Reuters", "uri": "https://www.reuters.com/x"}]},
        ]},
    }
    ctx = build_context(report)
    assert [s["uri"] for s in ctx["sources"]] == ["https://www.reuters.com/x"]
    assert [rf["source_refs"] for rf in ctx["macro"]["risk_factors"]] == [[], [1]]


# ── Stored-report display: only what the app's read path also does ───────────────────────────

def test_the_pdf_cleans_stored_segment_names_as_the_apps_report_routes_do():
    """Since 2026-12-21 the app's two stored-report routes AND the PDF apply the same display
    patches (`apply_display_patches`), so a stored "Wafer [member]" is "Wafer" on both — never a
    cleaner name on one surface than the other (tests/test_report_pdf_lifecycle_2026_12_21.py
    pins all three call sites and their agreement)."""
    engine = {"total_revenue": 3_570_000.0, "segments": [
        {"name": "Wafer [member]", "revenue": 3_000_000.0, "percentage": 84.0, "growth": 50.0},
        {"name": "Other [member]", "revenue": 570_000.0, "percentage": 16.0, "growth": 1.0},
    ]}
    stored = {"revenue_engine": engine}
    before = copy.deepcopy(stored)
    ctx = build_context(stored)
    assert [s["name"] for s in ctx["revenue_engine"]["segments"]] == ["Wafer", "Other"]
    assert stored == before, "the stored report is never patched in place"


@pytest.mark.parametrize("stored,shown", [
    ("High", "high"), ("HIGH", "high"), ("high", "high"), ("Medium", "medium"),
    ("critical", "low"), ("severe", "low"), (" high", "low"), ("", "low"), ("low", "low"),
    (None, "low"), (5, "low"), (["high"], "low"),
])
def test_factor_severity_is_the_apps_and_the_stored_rows_are_never_touched(stored, shown):
    factors = [{"title": "A", "severity": stored}, "junk", {"title": "B"}]
    before = copy.deepcopy(factors)
    ctx = build_context({"critical_factors": factors})
    assert [(f["title"], f["severity"]) for f in ctx["factors"]] == [("A", shown), ("B", "low")]
    assert factors == before


def test_the_news_cards_drop_every_redirect_the_pdf_drops():
    """The news cards use the ONE shared test now: a scheme-less redirect and a trailing-dot
    host (both missed by the old copy) are dropped; a publisher and a look-alike are kept."""
    from app.services.news_insight_service import _sanitize_sources

    rows = [
        {"title": "a", "url": "vertexaisearch.cloud.google.com/grounding-api-redirect/x"},
        {"title": "b", "url": "https://vertexaisearch.cloud.google.com./grounding-api-redirect/y"},
        {"title": "c", "url": "https://www.reuters.com/x", "publisher": "Reuters"},
        {"title": "d", "url": "https://vertexaisearch.cloud.google.com.evil.example/x"},
    ]
    kept = _sanitize_sources(rows) or []
    assert [r["title"] for r in kept] == ["c", "d"]


# ── #42 Macro: no AI headline; the factors, then the brief as the Insight ─────────────────────

def test_a_measured_macro_section_prints_no_headline_and_the_brief_last():
    report = {"macro_data": {
        "overall_threat_level": "moderate", "headline": "Rates dominate the outlook.",
        "intelligence_brief": "Higher for longer.",
        "risk_factors": [{"title": "Financing costs", "severity": "high", "description": "d"},
                         {"title": "GPU supply", "severity": "low", "description": "d"}],
    }}
    ctx = build_context(report)
    assert "headline" not in ctx["macro"]       # no headline key at all (2026-12-21)
    sec = _section(render_html(ctx), "Macro-Economic &amp; Geopolitical", "Valuation &amp; Institutions")
    assert "Rates dominate the outlook." not in sec
    assert sec.index("GPU supply") < sec.index("<b>Insight</b> Higher for longer.")


def test_an_unmeasured_macro_level_prints_no_headline_but_keeps_its_brief():
    # 2026-12-21: the app draws no headline at all, not even this disclosure; it says "THREAT
    # LEVEL · Not measured" and shows the brief. The PDF prints the bar's "Threat: not measured"
    # and the same brief as its Insight — never the headline.
    headline = "Macro data unavailable: no assessment was made."
    brief = "The macro threat level is unknown rather than benign."
    ctx = build_context({"macro_data": {"overall_threat_level": "low", "headline": headline,
                                        "intelligence_brief": brief, "risk_factors": []}})
    assert "headline" not in ctx["macro"] and ctx["macro"]["overall_threat_level"] == ""
    html = render_html(ctx)
    assert headline not in html and "Macro data unavailable" not in html
    sec = _section(html, "Macro-Economic", "Valuation &amp;")
    assert "Threat: not measured" in sec and f"<b>Insight</b> {brief}" in sec


@pytest.mark.parametrize("macro", [None, "x", 5, [], {"risk_factors": "x", "intelligence_brief": 7,
                                                      "headline": None}])
def test_a_malformed_macro_block_renders_empty(macro):
    ctx = build_context({"macro_data": macro})
    assert ctx["macro"]["risk_factors"] == [] and ctx["macro"]["intelligence_brief"] == ""
    assert "<b>Insight</b>" not in _section(render_html(ctx), "Macro-Economic", "Valuation &amp;")


# ── #45 Section labels, verbatim from the app ────────────────────────────────────────────────

def test_section_labels_match_the_app(dcf_on):
    html = render_html(build_context(_report()))
    sec = _section(html, "Valuation &amp; Institutions", "Critical Factors to Watch")
    assert "Caydex Fair Value Estimate – DCF Model" in sec
    assert ">Range:<" in sec and "Estimate range" not in sec
    # The app's gap line: "13% below" in gain ink inside the neutral line (`gapLine`).
    assert ('Price <span style="color:#0F7A3D">13% below</span> the estimate (at report time)'
            in sec)
    assert "Critical Factors to Watch" in html


def test_the_insight_needs_an_estimate_the_app_can_show(dcf_on):
    report = _report()
    report["wall_street_consensus"]["wall_street_insight"] = "Institutions trimmed on strength."
    assert build_context(report)["wall_street"]["insight"]
    report["wall_street_consensus"]["caydex_fair_value"] = _estimate(status="pending")
    assert build_context(report)["wall_street"]["insight"] == ""


# ── #9 / #63 The headline label is the app's (score + lens), never a stored label ─────────────

@pytest.mark.parametrize("score,label", [
    (80, "Excellent Value Profile"), (79.5, "Excellent Value Profile"),
    (64.5, "Strong Value Profile"), (64.4, "Fair Value Profile"),
    (33, "Weak Value Profile"), (32.4, "Poor Value Profile"),
    (0, "Poor Value Profile"), (-5, "Poor Value Profile"),
])
def test_the_quality_label_follows_the_displayed_score(score, label):
    assert _quality_profile_label(score, "Value") == label


@pytest.mark.parametrize("score", [float("nan"), None, "x", True])
def test_a_non_numeric_score_reads_the_lowest_band(score):
    assert _quality_profile_label(score) == "Poor Quality Business"


def test_a_stored_label_never_overrides_the_apps_label():
    ctx = build_context({"quality_score": 70, "agent": "lynch",
                         "quality_label": "Excellent Quality Business",
                         "quality_rating": {"score": 70, "label": "Stellar"}})
    assert ctx["quality_label"] == "Strong GARP Profile"


# ── #64 The number macros print a dash for anything that is not a finite number ──────────────

@pytest.mark.parametrize("value,out", [
    (1.23, "+1.2%"), (None, "—"), ("12", "—"), (True, "—"), (float("nan"), "—"),
    (float("inf"), "—"), (0, "+0.0%"), (-0.04, "+0.0%"),
])
def test_the_pct_macro_never_prints_nan_or_a_string(value, out):
    tpl = pdf._env().from_string(
        _macro_source("pct") + "{{ pct(v) }}")
    assert tpl.render(v=value).strip() == out


@pytest.mark.parametrize("value,out", [
    (1234.5, "$1,234.50"), (None, "—"), ("12", "—"), (False, "—"), (float("nan"), "—"),
])
def test_the_money_macro_never_prints_nan_or_a_string(value, out):
    tpl = pdf._env().from_string(_macro_source("money") + "{{ money(v) }}")
    assert tpl.render(v=value).strip() == out


@pytest.mark.parametrize("value,filled", [(3, 3), (None, 0), ("4", 0), (float("nan"), 0), (True, 0)])
def test_the_stars_macro_never_crashes(value, filled):
    tpl = pdf._env().from_string(_macro_source("stars") + "{{ stars(v) }}")
    out = tpl.render(v=value).strip()
    assert out.count("★") == filled and len(out) == 5


def test_an_undefined_value_prints_a_dash():
    tpl = pdf._env().from_string(_macro_source("pct") + "{{ pct(missing) }}")
    assert tpl.render().strip() == "—"


def _macro_source(name: str) -> str:
    """The template's own macro definition (one line), so the test exercises the shipped text."""
    src = (pdf._TEMPLATE_DIR / "report.html").read_text(encoding="utf-8")
    line = next(l for l in src.splitlines() if l.startswith("{% macro " + name + "("))
    return line + "\n"


# ── σ renders as σ, never an upper-cased Σ (WeasyPrint) ───────────────────────────────────────

def _weasyprint_loads() -> bool:
    try:
        from app.utils.weasyprint_loader import load_weasyprint
        load_weasyprint()  # never a bare import: it flips Pillow's truncated-image flag
        import fitz  # noqa: F401
        return True
    except Exception:  # noqa: BLE001 — native libraries absent on this machine
        return False


@pytest.mark.skipif(not _weasyprint_loads(), reason="WeasyPrint native libraries not loadable")
def test_the_rendered_pdf_prints_a_lower_case_sigma():
    import fitz

    pa = {"current_price": 110.0, "prices": [100.0, 104.0, 110.0], "change_pct": 10.0,
          "direction": "up", "window_label": "Last 30 Days", "tier": "Unusual", "tag": "Unusual",
          "expected_band_pct": 6.2, "sigma_daily_pct": 1.4}
    data = pdf.render_pdf_bytes(render_html(build_context({"symbol": "SIG", "price_action": pa})))
    text = "".join(page.get_text() for page in fitz.open(stream=data, filetype="pdf"))
    assert "σ" in text and "Σ" not in text
    assert "Quantitative Scorecard".upper() not in text and "Z-SCORE" not in text
