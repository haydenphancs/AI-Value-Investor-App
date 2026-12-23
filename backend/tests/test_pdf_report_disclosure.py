"""PDF report disclosure guards.

Two legal-facing invariants of the exported (shareable) PDF, plus the NaN guard
that both of them depend on:

1. The full disclaimer must render in the document body. The ``@page`` footer
   carries a one-line notice, but the PDF leaves the app via the share sheet with
   every verdict on it, so the complete text has to travel with it.
2. The "Fair Value" hero card shows only the published Caydex estimate (with its range),
   its refusal, or nothing (2026-12-21: the bare `fair_value_estimate` "DCF model value"
   fallback is gone, as the app shows none). It never shows an analyst price target
   (unlicensed; removed 2026-09-26), and it never attributes our own number to third parties.
3. ``_num`` must treat NaN/Inf as ABSENT. A non-finite value renders as "$nan" and
   silently defeats the margin-of-safety comparisons (NaN is truthy, and both
   ``nan >= 1`` and ``nan <= -1`` are False, so it would land on "Fairly Valued").

Pure render path — no network, no Supabase, no WeasyPrint (that import is lazy and
lives in ``render_pdf_bytes``, which these tests never call).
"""

import math
import re

from app.services.pdf_report_service import build_context, render_html

_WALL_STREET_LABEL = "Per Wall Street consensus"

# Substrings that only appear if a non-finite number reached a formatter. A bare
# "nan"/"inf" search is useless here — "fiNANcial", "INFormation" etc. match.
_NONFINITE_RENDERS = ("$nan", "nan%", "$inf", "inf%", ">nan<", ">inf<",
                      "$-inf", "-inf%", "$nan.", "nan.0")


def _assert_no_nonfinite(html: str) -> None:
    low = html.lower()
    for bad in _NONFINITE_RENDERS:
        assert bad not in low, f"non-finite value reached the PDF as {bad!r}"


def _data(*, ws_target=None, current_price=100.0, **extra):
    """Minimal frozen-report dict. build_context is documented as tolerant of
    missing fields, so we supply only what these assertions exercise."""
    d = {
        "company_name": "Example Corp",
        "symbol": "EXMP",
        "quality_score": 70,
        "price_action": {"current_price": current_price},
        "wall_street_consensus": {"target_price": ws_target},
    }
    d.update(extra)
    return d


# ── 1. Disclaimer ─────────────────────────────────────────────────────────────

def test_disclaimer_default_text_renders_in_body():
    ctx = build_context(_data())
    assert ctx["disclaimer"], "context must always carry a disclaimer"
    html = render_html(ctx)
    assert '<div class="dh">Disclaimer</div>' in html      # the app's heading (2026-12-21)
    assert "not investment advice" in html.lower()


def test_disclaimer_uses_report_supplied_text_when_present():
    sentinel = "Educational use only. Consult a qualified financial advisor."
    ctx = build_context(_data(disclaimer_text=sentinel))
    assert ctx["disclaimer"] == sentinel
    assert sentinel in render_html(ctx)


# ── 2. Fair-value attribution ─────────────────────────────────────────────────

def test_an_analyst_target_never_reaches_the_hero():
    ctx = build_context(_data(ws_target=150.0), fair_value_estimate=120.0)
    assert ctx["fair_value"] is None, "the analyst target is ignored (and the bare estimate)"
    assert ctx["fair_value_basis"] == ""
    html = render_html(ctx)
    assert _WALL_STREET_LABEL not in html and "Analyst target" not in html
    assert "$150" not in html and "$120" not in html


def test_a_bare_estimate_never_reaches_the_hero():
    """A bare `fair_value_estimate` (no Caydex block) is FMP's model on an older report; it was
    labelled "Caydex estimate" (misattributed), then "DCF model value". The app shows it nowhere,
    so since 2026-12-21 the PDF does not either: no value, no basis, no gap."""
    ctx = build_context(_data(ws_target=None), fair_value_estimate=120.0)
    assert ctx["fair_value"] is None
    assert ctx["fair_value_basis"] == ""
    assert ctx["valuation_word"] == "—"
    html = render_html(ctx)
    assert "model value" not in html and "$120" not in html
    assert _WALL_STREET_LABEL not in html, (
        "our own estimate must never be attributed to Wall Street consensus"
    )


def test_basis_is_empty_when_no_value_available_at_all():
    ctx = build_context(_data(ws_target=None), fair_value_estimate=None)
    assert ctx["fair_value"] is None
    assert ctx["fair_value_basis"] == ""
    assert _WALL_STREET_LABEL not in render_html(ctx)


def test_zero_analyst_target_is_not_treated_as_a_target():
    """A $0 price target is nonsense data, not a valuation — fall through."""
    ctx = build_context(_data(ws_target=0.0), fair_value_estimate=120.0)
    assert ctx["fair_value"] is None
    assert ctx["fair_value_basis"] == ""


# ── 3. Non-finite guards ──────────────────────────────────────────────────────

def test_nan_analyst_target_falls_back_instead_of_rendering_nan():
    ctx = build_context(_data(ws_target=float("nan")), fair_value_estimate=120.0)
    assert ctx["fair_value"] is None
    assert ctx["fair_value_basis"] == ""
    _assert_no_nonfinite(render_html(ctx))


def test_nan_everywhere_degrades_honestly_not_to_fairly_valued():
    """The dangerous shape: NaN is truthy, so an unguarded NaN would produce a
    fair value of NaN AND a confident 'Fairly Valued' verdict."""
    ctx = build_context(
        _data(ws_target=float("nan"), current_price=float("nan")),
        fair_value_estimate=float("nan"),
    )
    assert ctx["fair_value"] is None
    assert ctx["current_price"] is None
    assert ctx["margin_of_safety_pct"] is None
    assert ctx["valuation_word"] == "—", "must not claim a valuation verdict"
    _assert_no_nonfinite(render_html(ctx))


def test_infinite_values_are_treated_as_absent():
    ctx = build_context(
        _data(ws_target=float("inf")), fair_value_estimate=float("-inf")
    )
    assert ctx["fair_value"] is None
    assert ctx["valuation_word"] == "—"
    _assert_no_nonfinite(render_html(ctx))


def test_num_coercion_edge_cases():
    from app.services.pdf_report_service import _num

    assert _num("123.45") == 123.45          # numeric strings still coerce
    assert _num(0) == 0.0                    # zero is a real value, not absent
    assert _num(-5) == -5.0
    assert _num(None) is None
    assert _num("") is None
    assert _num("n/a") is None
    assert _num(float("nan")) is None
    assert _num(float("inf")) is None
    assert _num(float("-inf")) is None
    assert _num(True) is None, "bool must not silently become 1.0"
    assert _num(False) is None
    assert _num([1]) is None
    assert _num({}) is None


def test_valuation_word_boundaries(monkeypatch):
    """The gap is PRICE vs the published estimate, in neutral words; "in line" when the whole
    percent is 0, the app's `Int(abs(gap).rounded())` (half away from zero). It was Undervalued
    / Overvalued / Fairly Valued at ±1 % until 2026-09-25 (hard rule 4)."""
    from app.services import pdf_report_service as pdf
    monkeypatch.setattr(pdf.settings, "DCF_ENABLED", True)

    def word(fv, price):
        d = _with_caydex(fair_value=fv, range_low=fv * 0.8, range_high=fv * 1.2)
        d["price_action"]["current_price"] = price
        return build_context(d)["valuation_word"]

    assert word(150.0, 100.0) == "Price 33% below the estimate"
    assert word(50.0, 100.0) == "Price 100% above the estimate"
    assert word(100.4, 100.0) == "Price in line with the estimate"   # rounds to 0
    assert word(99.7, 100.0) == "Price in line with the estimate"
    assert word(101.5, 100.0) == "Price 1% below the estimate"       # rounds to 1
    assert word(98.5, 100.0) == "Price 2% above the estimate"
    assert word(100.0, 112.5) == "Price 13% above the estimate"      # 12.5 → 13, never 12
    # A PUBLISHED estimate equal to the price is a real gap of zero (only the bare column's
    # copy of the price was fabricated, and that never reaches the hero now).
    assert word(100.0, 100.0) == "Price in line with the estimate"


def test_zero_current_price_does_not_divide_by_zero():
    ctx = build_context(_data(ws_target=150.0, current_price=0.0))
    assert ctx["margin_of_safety_pct"] is None
    assert ctx["valuation_word"] == "—"


def test_render_survives_a_completely_empty_report():
    """Worst case: nothing but an empty dict. Must render, not raise."""
    html = render_html(build_context({}))
    assert '<div class="dh">Disclaimer</div>' in html
    assert math.isfinite(1.0)  # sanity


# ── 4. The Caydex Fair Value Estimate (model dcf-v1) ──────────────────────────

def _with_caydex(**est):
    d = _data(ws_target=None)
    d.setdefault("wall_street_consensus", {})
    d["wall_street_consensus"]["caydex_fair_value"] = {
        "symbol": "TEST", "status": "ok", "fair_value": 150.0,
        "range_low": 120.0, "range_high": 180.0, **est,
    }
    return d


def test_the_caydex_estimate_is_labelled_with_its_range(monkeypatch):
    from app.services import pdf_report_service as pdf
    monkeypatch.setattr(pdf.settings, "DCF_ENABLED", True)
    ctx = build_context(_with_caydex(), fair_value_estimate=150.0)
    assert ctx["fair_value"] == 150.0
    # 2026-12-22 (wave 2d): the cover cell is keyed by the app's row title, the range is its
    # headline, and the basis line keeps the disclosure.
    assert "not a price target" in ctx["fair_value_basis"]
    assert "not a recommendation" in ctx["fair_value_basis"]
    # The app's row copy (2026-12-21): "– DCF Model", "Range:", cents and a spaced en dash.
    assert ctx["fair_value_title"] == "Caydex Fair Value Estimate"
    assert ctx["fair_value_row_title"] == "Caydex Fair Value Estimate – DCF Model"
    assert ctx["fair_value_basis"].startswith("DCF model")
    assert ctx["fair_value_range_label"] == "Range:"
    assert ctx["fair_value_range_text"] == "$120.00 – $180.00"
    assert ctx["valuation_word"].endswith("the estimate")


def test_the_kill_switch_drops_a_stored_estimate_from_the_pdf(monkeypatch):
    """DCF_ENABLED off after reports were generated with it on: the PDF must stop showing it."""
    from app.services import pdf_report_service as pdf
    monkeypatch.setattr(pdf.settings, "DCF_ENABLED", False)
    ctx = build_context(_with_caydex(), fair_value_estimate=None)
    assert ctx["fair_value"] is None and "Caydex" not in ctx["fair_value_basis"]


def test_a_refused_caydex_estimate_is_not_a_value(monkeypatch):
    from app.services import pdf_report_service as pdf
    monkeypatch.setattr(pdf.settings, "DCF_ENABLED", True)
    # a non-null fair_value on a REFUSED block: the status check must be what excludes it
    ctx = build_context(_with_caydex(status="refused", fair_value=150.0), fair_value_estimate=None)
    assert ctx["fair_value"] is None and ctx["valuation_word"] == "—"


def test_no_verdict_words_on_any_basis(monkeypatch):
    """Hard rule 4: the hero states a gap, never Undervalued / Overvalued / Fairly Valued."""
    from app.services import pdf_report_service as pdf
    monkeypatch.setattr(pdf.settings, "DCF_ENABLED", True)
    cases = [
        build_context(_with_caydex(), fair_value_estimate=150.0),
        build_context(_data(ws_target=None), fair_value_estimate=120.0),
        build_context(_data(ws_target=150.0), fair_value_estimate=110.0),   # target ignored
    ]
    for ctx in cases:
        html = render_html(ctx).lower()
        for word in ("undervalued", "overvalued", "fairly valued", "margin of safety"):
            assert word not in html, word
    assert cases[0]["valuation_word"].startswith("Price ")
    # A bare estimate is no longer shown (2026-12-21): no gap words at all.
    assert cases[1]["valuation_word"] == "—" and cases[2]["valuation_word"] == "—"


# ── 5. Section 09 "Valuation & Institutions": which insight may travel ────────
#
# An analyst-era report's `wall_street_insight` was written FOR the analyst card ("Buy-rated
# with a $190 target (~14% upside)…"); that card is gone, so the text would be an unlicensed
# price target with a verdict attached. And on a report BUILT with the Caydex estimate, the
# insight quotes the estimate — when the kill switch withdraws the estimate, the insight goes
# too (dcf_report_gate.strip_caydex_if_disabled).

_ANALYST_ERA_INSIGHT = "Buy-rated with a $190 target (~14% upside) as institutions keep adding."
_CAYDEX_INSIGHT = "The price sits 13% under the estimate while institutions trimmed."
_VERDICT_WORDS = re.compile(
    r"\b(undervalued|overvalued|cheap|buy|sell|strong buy|strong sell|upside|downside)\b", re.I)


def _section_09(html: str) -> str:
    start = html.index("Valuation &amp; Institutions")
    return html[start:html.index("Factors to Watch", start)]


def _analyst_era(insight=_ANALYST_ERA_INSIGHT, **ws):
    d = _data(ws_target=190.0)
    d["wall_street_consensus"].update({
        "rating": "buy", "low_target": 160.0, "high_target": 220.0,
        "analyst_buy": 12, "analyst_hold": 3, "momentum_upgrades": 2,
        "wall_street_insight": insight, **ws,
    })
    return d


def _caydex_built(insight=_CAYDEX_INSIGHT, dcf_source="caydex"):
    d = _with_caydex()
    d["wall_street_consensus"].update({"dcf_source": dcf_source, "wall_street_insight": insight,
                                       "rating": "hold", "momentum_upgrades": 0})
    return d


def test_an_analyst_era_insight_is_never_rendered(monkeypatch):
    from app.services import pdf_report_service as pdf
    for enabled in (True, False):
        monkeypatch.setattr(pdf.settings, "DCF_ENABLED", enabled)
        ctx = build_context(_analyst_era())
        assert ctx["wall_street"]["insight"] == ""
        assert "Buy-rated" not in render_html(ctx)
    # Coverage by momentum alone (no target) is still analyst-era text.
    d = _analyst_era(target_price=None, analyst_buy=0, analyst_hold=0)
    assert build_context(d)["wall_street"]["insight"] == ""


def test_the_kill_switch_hides_the_insight_of_a_caydex_built_report(monkeypatch):
    from app.services import pdf_report_service as pdf
    monkeypatch.setattr(pdf.settings, "DCF_ENABLED", False)
    stored = _caydex_built()
    html = render_html(build_context(stored))
    assert "13% under the estimate" not in html
    assert stored["wall_street_consensus"]["wall_street_insight"] == _CAYDEX_INSIGHT, (
        "the frozen report dict must not be mutated by the PDF build"
    )
    # Every insight goes with the switch off: one is shown only beside the estimate it was
    # written with (dcf_report_gate.wall_street_insight_is_for_this_card), and no estimate is.
    for src in ("fmp", None):
        ctx = build_context(_caydex_built(insight="Institutions trimmed for a second quarter.",
                                          dcf_source=src))
        assert ctx["wall_street"]["insight"] == ""


def test_an_fmp_era_insight_is_not_rendered_under_the_nil_state(monkeypatch):
    """The simulator case (2026-09-26): an AAPL report from 09-19 printed "…diverges from our
    model which suggests the stock is overpriced" right under "No Caydex Fair Value Estimate is
    available for this report." The FMP-era prompt fed it the FMP DCF verdict."""
    from app.services import pdf_report_service as pdf
    monkeypatch.setattr(pdf.settings, "DCF_ENABLED", True)
    d = _data(ws_target=None)
    d["wall_street_consensus"].update({
        "dcf_source": "fmp", "valuation_status": "overvalued",
        "wall_street_insight": "Institutions bought, which diverges from our model which "
                               "suggests the stock is overpriced."})
    ctx = build_context(d, fair_value_estimate=135.8)
    assert ctx["wall_street"]["insight"] == ""
    assert "overpriced" not in render_html(ctx)


def test_a_caydex_insight_renders_while_the_switch_is_on(monkeypatch):
    """Anti-vacuity: hiding the insight unconditionally would pass both tests above."""
    from app.services import pdf_report_service as pdf
    monkeypatch.setattr(pdf.settings, "DCF_ENABLED", True)
    sec = _section_09(render_html(build_context(_caydex_built())))
    assert _CAYDEX_INSIGHT in sec


def test_section_09_is_verdict_word_free_in_every_state(monkeypatch):
    """Hard rule 4 (dcf-methodology-v2.md §5): never Undervalued / Overvalued / Cheap / Buy / Sell
    / upside / downside — and always the "not a price target" notice beside a value."""
    from app.services import pdf_report_service as pdf
    monkeypatch.setattr(pdf.settings, "DCF_ENABLED", True)
    refused = _with_caydex(status="refused", fair_value=None,
                           refusal_reason="Banks are not modelled by a cash-flow DCF.")
    cases = {
        "ok": _caydex_built(),
        "ok-above": _with_caydex(fair_value=80.0, range_low=70.0, range_high=90.0),
        "refused": refused,
        "analyst-era": _analyst_era(),
        "empty": {},
    }
    for name, report in cases.items():
        sec = _section_09(render_html(build_context(report)))
        hit = _VERDICT_WORDS.search(sec)
        assert hit is None, (name, hit and hit.group(0))
        if "Range:" in sec:
            assert "DCF model estimate · not a price target · not a recommendation" in sec, name
    above = _section_09(render_html(build_context(cases["ok-above"])))
    # "25% above" in the loss ink inside the neutral line, as the app's `gapLine` colours it.
    assert 'Price <span style="color:#CC1F1F">25% above</span> the estimate' in above
