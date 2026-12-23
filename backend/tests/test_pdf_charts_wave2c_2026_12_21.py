"""The PDF's moat radar, Future Forecast chart and short-interest chart draw what the app draws
(2026-12-21, charts group, wave 2c).

Owner: "make sure the data on the pdf must match with the report". The iOS views are the
reference:

1. Moat radar peer points (`ReportMoatRadarChart.peerDots` / `hasPlaceholderPeer`): a HOLLOW
   point on a pillar whose peer is the 5.0 placeholder (`peer_source` "baseline"), a filled
   point on any other tagged peer, none on an untagged one, and no peer-area fill once any
   placeholder is present. The legend's "Not measured" ring is back, keyed on the drawing.
2. Future Forecast: the revenue bars carry the app's EPS line — `EarningsTimelineChart` for an
   annual timeline (robust 8x-median scale, clamp, a "N/A" year BREAKS the line, whole-year
   columns only), `ReportForecastChart` for older curated projections (plain max scale, every
   point joined and labelled, YoY derived from the previous projection). No price line.
3. Short interest: the app's dual-axis `ShortInterestTrendChart` — shares bars on a zoomed
   left axis read in % of float ("Short float") when computable, a days-to-cover line on its
   own right axis, "MM/yy" ticks by index. No price.

Outliers are the point: empty, one point, all-None EPS, negative EPS, NaN, huge values, a
placeholder on every pillar or on none. Swift parity is pinned by source scans (comments
stripped, each declaration brace-bounded) that are mutation-checked IN MEMORY below, so an
app-side change fails here instead of drifting.
"""

from __future__ import annotations

import copy
import inspect
import logging
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from app.services import pdf_charts as pc
from app.services import pdf_signals_format
from app.services.pdf_report_service import build_context, render_html

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_SVG = "{http://www.w3.org/2000/svg}"
_GEOM = ("x", "y", "width", "height", "cx", "cy", "r", "x1", "y1", "x2", "y2")


# ── SVG helpers ─────────────────────────────────────────────────────────────────────────────

def _root(svg: str) -> ET.Element:
    return ET.fromstring(svg)


def _by_class(svg: str, tag: str, cls: str) -> list[ET.Element]:
    return [e for e in _root(svg).iter(f"{_SVG}{tag}") if e.get("class") == cls]


def _assert_finite_geometry(svg: str) -> None:
    """Every coordinate in the drawing is a finite number (a NaN/inf would blank the page)."""
    for el in _root(svg).iter():
        for attr in _GEOM:
            v = el.get(attr)
            if v is not None:
                assert math.isfinite(float(v)), (el.tag, attr, v)
        for attr in ("points", "d"):
            v = el.get(attr)
            if v is not None:
                assert not re.search(r"nan|inf", v, re.I), (el.tag, attr, v)
                for num in re.findall(r"-?\d+(?:\.\d+)?(?:e[-+]?\d+)?", v):
                    assert math.isfinite(float(num)), (el.tag, attr, v)


# ═══ 1. Moat radar peer points ═════════════════════════════════════════════════════════════

_NAMES = ["Brand Power", "Switching Costs", "Network Effect", "Cost Advantage", "Intangibles"]
_UNTAGGED = object()


def _dims(sources, peers=None, scores=None):
    """Five pillars; ``sources[i]`` is the peer tag (``_UNTAGGED`` leaves the key out)."""
    out = []
    for i, src in enumerate(sources):
        d = {"name": _NAMES[i % len(_NAMES)] + ("" if i < len(_NAMES) else f" {i}"),
             "score": (scores or [8.0, 7.0, 6.0, 5.0, 4.0] * 3)[i],
             "peer_score": (peers[i] if peers else (5.0 if src == "baseline" else 6.0 + 0.3 * i)),
             "source": "deterministic"}
        if src is not _UNTAGGED:
            d["peer_source"] = src
        out.append(d)
    return out


def _peer_polygon(svg: str) -> ET.Element:
    polys = [p for p in _root(svg).iter(f"{_SVG}polygon") if p.get("stroke-dasharray")]
    assert len(polys) == 1, svg
    return polys[0]


def _vertices(poly: ET.Element) -> list[tuple[str, str]]:
    return [tuple(pt.split(",")) for pt in poly.get("points").split()]


def test_a_hollow_point_on_each_placeholder_and_a_filled_point_on_each_tagged_peer():
    dims = _dims(["baseline", "industry", _UNTAGGED, "ai_estimate", "baseline"])
    svg = pc.moat_radar(dims, size=210, max_score=10)
    hollow = _by_class(svg, "circle", "peer-placeholder")
    filled = _by_class(svg, "circle", "peer-point")
    assert len(hollow) == 2 and len(filled) == 2
    for c in hollow:      # a ring: white inside, the peer colour as its stroke
        assert (c.get("fill"), c.get("stroke"), c.get("r")) == ("#FFFFFF", "#94A3B8", "2.5")
    for c in filled:      # a solid point, no ring
        assert (c.get("fill"), c.get("stroke"), c.get("r")) == ("#94A3B8", None, "2")
    # Each point sits ON its pillar's peer vertex; the untagged pillar (index 2) has none.
    verts = _vertices(_peer_polygon(svg))
    assert [(c.get("cx"), c.get("cy")) for c in hollow] == [verts[0], verts[4]]
    assert [(c.get("cx"), c.get("cy")) for c in filled] == [verts[1], verts[3]]


def test_any_placeholder_drops_the_peer_area_fill():
    with_ph = pc.moat_radar(_dims(["industry", "baseline", "industry", "industry", "industry"]),
                            size=210, max_score=10)
    assert _peer_polygon(with_ph).get("fill") == "none"
    without = pc.moat_radar(_dims(["industry"] * 5), size=210, max_score=10)
    poly = _peer_polygon(without)
    assert (poly.get("fill"), poly.get("fill-opacity")) == (pc.MUTED, "0.08")
    # The outline is the app's 1pt dash either way.
    assert poly.get("stroke-width") == "1" and poly.get("stroke-dasharray") == "4 3"


def test_a_placeholder_on_every_pillar_draws_only_rings():
    dims = _dims(["baseline"] * 5)
    svg = pc.moat_radar(dims, size=210, max_score=10)
    assert len(_by_class(svg, "circle", "peer-placeholder")) == 5
    assert _by_class(svg, "circle", "peer-point") == []
    assert _peer_polygon(svg).get("fill") == "none"
    assert pc.radar_draws_placeholder_peer(dims) is True


def test_a_placeholder_on_no_pillar_draws_no_ring_and_names_none():
    dims = _dims(["industry", "ai_estimate", "industry", "industry", "industry"])
    svg = pc.moat_radar(dims, size=210, max_score=10)
    assert _by_class(svg, "circle", "peer-placeholder") == []
    assert len(_by_class(svg, "circle", "peer-point")) == 5
    assert pc.radar_draws_placeholder_peer(dims) is False


def test_peer_points_sit_between_the_peer_outline_and_the_company_polygon():
    """The app's ZStack: peer outline, peer points, then the company polygon on top."""
    svg = pc.moat_radar(_dims(["baseline", "industry", "industry", "industry", "industry"]),
                        size=210, max_score=10)
    outline = svg.index('stroke-dasharray="4 3"')
    first_point = min(svg.index('class="peer-placeholder"'), svg.index('class="peer-point"'))
    company = svg.index(f'fill="{pc.ACCENT}" fill-opacity="0.18"')
    assert outline < first_point < company


def test_a_peer_tag_that_is_not_a_string_is_untagged_and_baseline_is_case_sensitive():
    """iOS decodes `peer_source` with `try?` as a String: anything else is nil (no point, never
    a placeholder); "Baseline" is a tag, but not the placeholder."""
    dims = _dims([5, ["baseline"], {"x": 1}, True, "Baseline"])
    svg = pc.moat_radar(dims, size=210, max_score=10)
    assert _by_class(svg, "circle", "peer-placeholder") == []
    assert len(_by_class(svg, "circle", "peer-point")) == 1
    assert pc.radar_draws_placeholder_peer(dims) is False


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf"), "abc", -3.0, 99.0, None])
def test_a_bad_peer_score_never_breaks_the_radar(bad):
    dims = _dims(["baseline", "industry", "industry", "baseline", "industry"],
                 peers=[bad, 6.0, bad, 5.0, 7.0])
    svg = pc.moat_radar(dims, size=210, max_score=10)
    _assert_finite_geometry(svg)
    assert len(_by_class(svg, "circle", "peer-placeholder")) == 2


@pytest.mark.parametrize("dimensions", [[], None, "junk", {"name": "x"}, 7,
                                        _dims(["baseline", "baseline"])])
def test_no_radar_means_no_rings_and_no_legend_item(dimensions):
    assert pc.moat_radar(dimensions, size=210, max_score=10) == ""
    assert pc.radar_draws_placeholder_peer(dimensions) is False


def test_no_peer_figure_means_no_peer_layer():
    dims = _dims(["baseline"] * 5, peers=[None] * 5)
    svg = pc.moat_radar(dims, size=210, max_score=10)
    assert "stroke-dasharray" not in svg and "peer-placeholder" not in svg
    assert pc.radar_draws_placeholder_peer(dims) is False


# — through build_context and the template —

def _moat_report(sources, *, measured=True, symbol="ZZQ"):
    dims = _dims(sources)
    if not measured:
        for d in dims:
            d["source"] = "ai_legacy"
    return {"symbol": symbol, "company_name": "Test Co", "moat_competition": {"dimensions": dims}}


def _legend_with(html: str, needle: str) -> str:
    hits = [m for m in re.findall(r'<div class="chart-legend">(.*?)</div>', html, flags=re.S)
            if needle in m]
    assert len(hits) == 1, (needle, hits)
    return hits[0]


def test_the_legend_names_the_ring_the_radar_draws():
    ctx = build_context(_moat_report(["baseline", "industry", "industry", "industry", "industry"]))
    assert ctx["chart_legends"]["radar_not_measured"] is True
    assert "peer-placeholder" in ctx["charts"]["radar"]
    legend = _legend_with(render_html(ctx), "Company")
    assert "Not measured" in legend and "Peer Avg" in legend
    # The app's ring: 8pt, white inside, a 1.5pt textMuted (#5F6875) border.
    ring = re.search(r'<span class="sw" style="([^"]*)"></span>Not measured', legend).group(1)
    assert "border-radius:50%" in ring and "border:1.5px solid #5F6875" in ring
    assert "background:#FFFFFF" in ring


def test_no_placeholder_no_legend_ring():
    ctx = build_context(_moat_report(["industry"] * 5))
    assert ctx["chart_legends"]["radar_not_measured"] is False
    assert "Not measured" not in _legend_with(render_html(ctx), "Company")


def test_a_moat_with_no_measured_pillar_draws_no_peer_layer_at_all():
    """Commit 1943256e: "the PDF prints no peer figure" — no outline, no ring, no point, and so
    no legend ring either, even on placeholder pillars."""
    ctx = build_context(_moat_report(["baseline"] * 5, measured=False))
    radar = ctx["charts"]["radar"]
    assert radar and "stroke-dasharray" not in radar
    assert "peer-placeholder" not in radar and "peer-point" not in radar
    assert ctx["chart_legends"]["radar_not_measured"] is False
    legend = _legend_with(render_html(ctx), "Company")
    assert "Not measured" not in legend and "Peer Avg" not in legend


def test_build_context_never_writes_into_the_moat_rows():
    report = _moat_report(["baseline", "industry", _UNTAGGED, "baseline", "industry"],
                          measured=False)
    before = copy.deepcopy(report)
    build_context(report)
    assert report == before


# ═══ 2. Future Forecast: revenue bars + the EPS line ═══════════════════════════════════════

_H = 174                         # build_context's height (wave 2d: the 20px year strip)
_PLOT_BOTTOM = _H - pc._TL_STRIP
_PLOT_H = _PLOT_BOTTOM - pc._TL_TOP


def _tl(revs, eps, *, fc=None, shown=None):
    n = len(revs)
    fc = fc or [False] * n
    shown = shown or [True] * n
    return [{"label": str(2020 + i), "value": r, "is_forecast": f, "value_label": f"${r}B",
             "eps": e, "eps_shown": s}
            for i, (r, e, f, s) in enumerate(zip(revs, eps, fc, shown))]


def _chart(items, mode="timeline"):
    return pc.bars_actuals_forecast(items, width=700, height=_H, eps_mode=mode)


def _dots(svg):
    return [(float(c.get("cx")), float(c.get("cy"))) for c in _by_class(svg, "circle", "eps-dot")]


def _path(svg):
    lines = _by_class(svg, "path", "eps-line")
    assert len(lines) <= 1
    return lines[0].get("d") if lines else None


def _moves(d):
    return re.findall(r"([ML])(-?[\d.]+),(-?[\d.]+)", d)


def _bars(svg):
    return _by_class(svg, "rect", "rev-bar")


def _y_for(v, d_min, d_max):
    return _PLOT_BOTTOM - (v - d_min) / (d_max - d_min) * _PLOT_H


@pytest.mark.parametrize("mode", ["timeline", "legacy"])
@pytest.mark.parametrize("items", [[], None, "junk", [None, "x", {"value": "abc"},
                                                       {"value": float("nan")}, {"value": True}]])
def test_nothing_plottable_draws_nothing(mode, items):
    assert pc.bars_actuals_forecast(items, eps_mode=mode) == ""


@pytest.mark.parametrize("mode", ["timeline", "legacy"])
def test_one_year_draws_its_bar_and_its_point(mode):
    svg = _chart(_tl([10.0], [1.5]), mode)
    assert len(_bars(svg)) == 1 and len(_dots(svg)) == 1
    assert _moves(_path(svg)) and all(m[0] == "M" for m in _moves(_path(svg)))
    _assert_finite_geometry(svg)


@pytest.mark.parametrize("mode", ["timeline", "legacy"])
@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), "1.2", True])
def test_no_eps_number_draws_the_bars_and_no_line(mode, bad):
    svg = _chart(_tl([10.0, 12.0, 14.0, 15.0], [bad] * 4), mode)
    assert len(_bars(svg)) == 4
    assert _dots(svg) == [] and _path(svg) is None
    _assert_finite_geometry(svg)


@pytest.mark.parametrize("mode", ["timeline", "legacy"])
def test_a_missing_year_breaks_the_line_and_is_never_bridged(mode):
    """The timeline's "N/A" year (`hasEPS` false) lifts the pen: two runs, never a straight
    segment from the year before it to the year after."""
    items = _tl([10.0, 11.0, 12.0, 13.0, 14.0], [1.0, 2.0, 0.0, 3.0, 4.0],
                shown=[True, True, False, True, True])
    svg = _chart(items, mode)
    moves = _moves(_path(svg))
    assert [m[0] for m in moves] == ["M", "L", "M", "L"]
    gap_x = f"{pc._TL_SIDE + 2.5 * (700 - 2 * pc._TL_SIDE) / 5:.1f}"   # the N/A column's centre
    assert gap_x not in [m[1] for m in moves]
    assert len(_dots(svg)) == 4


def test_negative_eps_dips_below_the_shared_zero():
    svg = _chart(_tl([10.0, 12.0, 14.0], [1.0, -0.5, 1.5]))
    base = _by_class(svg, "line", "zero-baseline")
    assert len(base) == 1
    zero_y = float(base[0].get("y1"))
    ys = [cy for _, cy in _dots(svg)]
    assert ys[1] > zero_y > max(ys[0], ys[2])
    # Every revenue bar stands ON the baseline.
    for rect in _bars(svg):
        assert float(rect.get("y")) + float(rect.get("height")) == pytest.approx(zero_y, abs=0.11)


def test_all_positive_data_has_no_zero_baseline():
    assert _by_class(_chart(_tl([10.0, 12.0], [1.0, 2.0])), "line", "zero-baseline") == []


def test_a_loss_year_bar_is_blue_with_its_labels_below_it():
    """The app colours by forecast only (a loss year is blue, under the baseline) and puts a
    negative bar's chip + value UNDER the bar."""
    items = _tl([10.0, -4.0, 12.0], [1.0, -0.4, 1.2])
    for it, chip in zip(items, ["+5%", "-140%", "+400%"]):
        it.update(yoy_text=chip, yoy_tone="down" if chip.startswith("-") else "up")
    svg = _chart(items)
    rects = _bars(svg)
    assert all(r.get("fill") == pc.ACCENT for r in rects) and pc._RED not in svg
    values = _by_class(svg, "text", "rev-value")
    chips = _by_class(svg, "text", "rev-chip")
    loss_bottom = float(rects[1].get("y")) + float(rects[1].get("height"))
    assert float(chips[1].get("y")) > loss_bottom and float(values[1].get("y")) > float(chips[1].get("y"))
    assert float(values[0].get("y")) < float(rects[0].get("y"))
    assert float(chips[0].get("y")) < float(values[0].get("y"))
    assert chips[1].get("fill") == "#CC1F1F" and chips[0].get("fill") == "#0F7A3D"


@pytest.mark.parametrize("mode,opacity", [("timeline", "0.5"), ("legacy", "0.6")])
def test_forecast_bars_fade_as_in_the_app(mode, opacity):
    svg = _chart(_tl([10.0, 11.0, 12.0], [1.0, 1.1, 1.2], fc=[False, True, True]), mode)
    assert [r.get("fill-opacity") for r in _bars(svg)] == [None, opacity, opacity]


def test_a_lone_extreme_eps_is_capped_at_eight_medians_and_pinned_to_the_top():
    """`robustMaxEPS`: median(|EPS| > 0) = 1.1, so the reference is 8.8, not 100; the outlier is
    left out of the domain and clamped to the band's top edge (topPad + 2)."""
    eps = [1.0, 1.1, 1.2, 1.0, 100.0]
    svg = _chart(_tl([10.0] * 5, eps))
    dots = _dots(svg)
    assert dots[4][1] == pytest.approx(pc._TL_TOP + 2, abs=0.06)
    factor = 10.0 * 0.70 / 8.8
    d_max = 10.0 * 1.15            # the revenue sets the top; the outlier never stretches it
    assert dots[2][1] == pytest.approx(_y_for(1.2 * factor, 0.0, d_max), abs=0.06)


def test_a_lone_extreme_loss_pins_to_the_bottom_and_draws_no_baseline():
    svg = _chart(_tl([10.0] * 4, [1.0, 1.0, 1.0, -100.0]))
    assert _dots(svg)[3][1] == pytest.approx(_PLOT_BOTTOM - 2, abs=0.06)
    assert _by_class(svg, "line", "zero-baseline") == []


def test_legacy_scales_on_the_plain_max_and_joins_every_point():
    eps = [1.0, 1.1, 1.2, 1.0, 100.0]
    svg = _chart(_tl([10.0] * 5, eps), "legacy")
    factor = 10.0 * 0.70 / 100.0
    d_max = 10.0 * 1.15
    dots = _dots(svg)
    assert dots[4][1] == pytest.approx(_y_for(100.0 * factor, 0.0, d_max), abs=0.06)
    assert dots[0][1] == pytest.approx(_y_for(1.0 * factor, 0.0, d_max), abs=0.06)
    assert [m[0] for m in _moves(_path(svg))] == ["M", "L", "L", "L", "L"]


@pytest.mark.parametrize("mode", ["timeline", "legacy"])
def test_tiny_eps_scales_on_the_floor_of_one(mode):
    """Magnitudes floor at 1 (`maxAbsEPS`): dimes never blow up to the top of the chart."""
    svg = _chart(_tl([100.0, 100.0], [0.1, 0.2]), mode)
    factor = 100.0 * 0.70 / 1.0
    d_max = 100.0 * 1.15
    assert _dots(svg)[1][1] == pytest.approx(_y_for(0.2 * factor, 0.0, d_max), abs=0.06)


def test_a_point_at_the_floor_is_kept_inside_the_band():
    """`epsY` clamps into [topPad + 2, plotBottom - 2]: a cent of EPS sits 2pt above the
    bottom, never on (or under) the year labels."""
    svg = _chart(_tl([100.0, 100.0], [0.01, 0.02]))
    assert [cy for _, cy in _dots(svg)] == [pytest.approx(_PLOT_BOTTOM - 2, abs=0.06)] * 2


def test_legacy_prints_the_eps_label_and_its_chip_under_each_point():
    items = _tl([10.0, 11.0], [1.0, 1.25])
    items[1].update(eps_label="$1.25", eps_yoy_text="+25%", eps_yoy_tone="up")
    items[0].update(eps_label="$1.00")
    svg = _chart(items, "legacy")
    labels = _by_class(svg, "text", "eps-value")
    assert [t.text for t in labels] == ["$1.00", "$1.25"]
    assert all(t.get("fill") == pc.EPS_COLOR for t in labels)
    chips = _by_class(svg, "text", "eps-chip")
    assert [(t.text, t.get("fill")) for t in chips] == [("+25%", "#0F7A3D")]
    dot_y = _dots(svg)[1][1]
    assert dot_y < float(labels[1].get("y")) < float(chips[0].get("y"))
    # The timeline prints neither (its popup carries them in the app).
    assert "eps-value" not in _chart(items, "timeline")


def test_a_point_the_legacy_chart_does_not_draw_never_stretches_its_domain():
    items = _tl([10.0, 10.0, 10.0], [1.0, -5.0, 2.0], shown=[True, False, True])
    svg = _chart(items, "legacy")
    for rect in _bars(svg):        # still standing on the plot's floor: no negative domain
        assert float(rect.get("y")) + float(rect.get("height")) == pytest.approx(_PLOT_BOTTOM, abs=0.11)
    assert len(_dots(svg)) == 2


@pytest.mark.parametrize("mode", ["timeline", "legacy"])
def test_huge_values_stay_on_the_page(mode):
    svg = _chart(_tl([1e300, 2e300, -1e300], [1e300, -1e300, 5.0]), mode)
    assert svg
    _assert_finite_geometry(svg)


def test_a_domain_past_the_float_range_draws_nothing_and_says_so(caplog):
    with caplog.at_level(logging.WARNING, logger="app.services.pdf_charts"):
        assert _chart(_tl([1.7e308, 1.7e308], [1.0, 2.0])) == ""
    assert "value domain not finite" in caplog.text


def test_an_unknown_mode_is_a_programming_error():
    with pytest.raises(ValueError):
        pc.bars_actuals_forecast(_tl([1.0, 2.0], [1.0, 2.0]), eps_mode="price")


def test_without_an_eps_mode_the_old_chart_is_unchanged():
    assert pc.bars_actuals_forecast([{"label": "2024", "value": 1.0}]) == ""
    svg = pc.bars_actuals_forecast([{"label": "2024", "value": -1.0}, {"label": "2025", "value": 2.0}])
    assert pc._RED in svg and "eps-line" not in svg


def test_no_price_mark_in_the_forecast_chart():
    svg = _chart(_tl([10.0, 11.0, 12.0], [1.0, 1.1, 1.2]))
    assert "price" not in svg.lower()


# — through build_context —

def _row(period, rev, eps, *, label=None, fc=False, yoy=None, eps_yoy=None, end=None, basis=None,
         gaap=None):
    r = {"period": period, "revenue": rev, "revenue_label": f"${rev}B", "eps": eps,
         "eps_label": label if label is not None else (f"${eps:.2f}" if isinstance(eps, float) else "N/A"),
         "revenue_yoy_pct": yoy, "eps_yoy_pct": eps_yoy, "is_forecast": fc}
    if end:
        r["period_end"] = end
    if basis:
        r["eps_basis"] = basis
    if gaap:
        r["eps_gaap_label"] = gaap
    return r


def _x_labels(svg):
    return [t.text for t in _by_class(svg, "text", "x-label")]


def _forecast_ctx(annual=None, projections=None):
    fc = {}
    if annual is not None:
        fc["annual_timeline"] = annual
    if projections is not None:
        fc["projections"] = projections
    return build_context({"symbol": "ZZQ", "revenue_forecast": fc})


def test_the_annual_chart_keeps_only_whole_year_columns():
    """`points`: `Int(p.period)` — "2023E", "FY2024", " 2027" and a bool are not years and the
    app drops their columns; a signed year is one ("+2026" → 2026)."""
    rows = [_row(p, 10.0 + i, 1.0 + i / 10) for i, p in
            enumerate(["2022", "2023E", "FY2024", 2025, "+2026", True, " 2027", "2028"])]
    svg = _forecast_ctx(rows)["charts"]["earnings_timeline"]
    assert _x_labels(svg) == ["2022", "2025", "2026", "2028"]
    assert len(_bars(svg)) == 4 and len(_dots(svg)) == 4


def test_an_off_calendar_filer_reads_fiscal_years():
    rows = [_row(str(y), 10.0, 1.0, end=f"{y}-01-31") for y in (2024, 2025, 2026)]
    assert _x_labels(_forecast_ctx(rows)["charts"]["earnings_timeline"]) == [
        "FY2024", "FY2025", "FY2026"]


def test_an_na_year_breaks_the_pdf_line_like_the_app():
    rows = [_row("2022", 10.0, 1.0), _row("2023", 11.0, 0.0, label="N/A"),
            _row("2024", 12.0, 1.2), _row("2025", 13.0, 1.3, fc=True)]
    svg = _forecast_ctx(rows)["charts"]["earnings_timeline"]
    assert [m[0] for m in _moves(_path(svg))] == ["M", "M", "L"]
    assert len(_dots(svg)) == 3


@pytest.mark.parametrize("label", [None, 5, ""])
def test_an_eps_label_that_is_not_text_draws_no_point(label):
    rows = [_row("2022", 10.0, 1.0), _row("2023", 11.0, 1.1), _row("2024", 12.0, 1.2)]
    rows[1]["eps_label"] = label
    svg = _forecast_ctx(rows)["charts"]["earnings_timeline"]
    if label == "":
        assert len(_dots(svg)) == 3          # "" is a label, and not "N/A": the app draws it
    else:
        assert len(_dots(svg)) == 2


def test_the_chips_are_the_apps():
    """`yoyChipText`: whole percent, half to even, sign from the rounded value, muted "0%";
    no anchor → no chip at all (never the table's "—")."""
    pcts = [None, 0.4, -12.6, 2.5, 3.5, float("nan")]
    rows = [_row(str(2020 + i), 10.0 + i, 1.0, yoy=p) for i, p in enumerate(pcts)]
    svg = _forecast_ctx(rows)["charts"]["earnings_timeline"]
    chips = [(t.text, t.get("fill")) for t in _by_class(svg, "text", "rev-chip")]
    assert chips == [("0%", pc.MUTED), ("-13%", "#CC1F1F"), ("+2%", "#0F7A3D"),
                     ("+4%", "#0F7A3D")]
    assert "—" not in svg


def test_legacy_projections_derive_the_yoy_the_app_derives():
    """`TickerReportResponse` mapping: a projection with no stored YoY gets (cur - prev) / prev
    from the previous projection when prev > 0; a stored YoY wins; the first has none."""
    rows = [_row("FY2025", 100.0, 2.0), _row("FY2026", 110.0, 2.2),
            _row("FY2027", 121.0, 2.0, yoy=50.0, eps_yoy=None),
            _row("FY2028", 130.0, -1.0)]
    svg = _forecast_ctx(projections=rows)["charts"]["earnings_timeline"]
    assert _x_labels(svg) == ["FY2025", "FY2026", "FY2027", "FY2028"]   # the raw period
    assert [t.text for t in _by_class(svg, "text", "rev-chip")] == ["+10%", "+50%", "+7%"]
    # EPS: +10%, then (2.0 - 2.2) / 2.2 = -9%, then (-1 - 2) / 2 = -150%.
    assert [t.text for t in _by_class(svg, "text", "eps-chip")] == ["+10%", "-9%", "-150%"]
    assert [t.text for t in _by_class(svg, "text", "eps-value")] == [
        "$2.00", "$2.20", "$2.00", "$-1.00"]


def test_legacy_never_derives_from_a_non_positive_previous_year():
    rows = [_row("2024", 0.0, 1.0), _row("2025", -5.0, -1.0), _row("2026", 10.0, 1.0),
            _row("2027", 12.0, 0.0), _row("2028", 13.0, 1.0)]
    svg = _forecast_ctx(projections=rows)["charts"]["earnings_timeline"]
    # Revenue: none after a 0 or a negative year. EPS: -200% and -100% after 1.0; none after a
    # loss (-1.0) or a 0.0 year.
    assert [t.text for t in _by_class(svg, "text", "rev-chip")] == ["+20%", "+8%"]
    assert [t.text for t in _by_class(svg, "text", "eps-chip")] == ["-200%", "-100%"]


def test_an_annual_timeline_wins_over_the_projections():
    ctx = _forecast_ctx([_row("2024", 10.0, 1.0), _row("2025", 11.0, 1.1)],
                        [_row("FY2030", 99.0, 9.0), _row("FY2031", 99.0, 9.0)])
    svg = ctx["charts"]["earnings_timeline"]
    assert _x_labels(svg) == ["2024", "2025"] and "eps-value" not in svg


def test_build_context_never_writes_into_the_forecast_rows():
    report = {"symbol": "ZZQ", "revenue_forecast": {
        "annual_timeline": [_row("2024", 10.0, 1.0), _row("2025E", 11.0, 1.1)],
        "projections": [_row("FY2025", 100.0, 2.0), _row("FY2026", 110.0, 2.2)]}}
    before = copy.deepcopy(report)
    build_context(report)
    report["revenue_forecast"].pop("annual_timeline")
    before["revenue_forecast"].pop("annual_timeline")
    build_context(report)
    assert report == before


@pytest.mark.parametrize("annual,word", [
    ([_row("2024", 10.0, 1.0, basis="gaap"), _row("2025", 11.0, 1.1, fc=True, basis="consensus")],
     "EPS"),
    ([_row("2024", 10.0, 1.0, basis="adjusted", gaap="$0.80"),
      _row("2025", 11.0, 1.1, fc=True, basis="consensus")], "Adj. EPS"),
])
def test_the_forecast_legend_is_the_apps(annual, word):
    legend = _legend_with(render_html(_forecast_ctx(annual)), "Revenue")
    plain = re.sub(r"<[^>]+>", "|", legend)
    assert [w for w in plain.split("|") if w.strip()] == ["Revenue", word]
    assert "border-radius:50%" in legend          # the EPS mark is a dot, as in the app
    for gone in ("Reported actual", "Analyst forecast", "Price"):
        assert gone not in legend


def test_the_legacy_legend_says_eps():
    rows = [_row("FY2025", 100.0, 2.0), _row("FY2026", 110.0, 2.2)]
    legend = _legend_with(render_html(_forecast_ctx(projections=rows)), "Revenue")
    assert "EPS" in legend and "Adj. EPS" not in legend


# — wave 2d review: nothing the chart prints runs into the year labels or off the chart —

_ASC, _DESC = 0.72 * pc._TL_FONT, 0.24 * pc._TL_FONT     # an 8px glyph above / below its baseline


def _ys(svg, cls):
    return [float(t.get("y")) for t in _by_class(svg, "text", cls)]


def _height(svg):
    return float(_root(svg).get("viewBox").split()[3])


def _assert_eps_blocks_inside_the_plot(svg):
    """Each legacy EPS label / chip ends above the plot's floor (so above every year label) and
    inside the drawing; each sits under its own point, label first, as `ReportForecastChart`."""
    plot_bottom = _height(svg) - pc._TL_STRIP
    year_top = min(_ys(svg, "x-label")) - _ASC
    texts = _ys(svg, "eps-value") + _ys(svg, "eps-chip")
    for y in texts:
        assert y + _DESC <= plot_bottom + 0.06, (y, plot_bottom)
        assert y + _DESC < year_top
        assert y - _ASC >= 0
    _assert_finite_geometry(svg)


def test_a_low_legacy_eps_point_keeps_its_label_and_chip_off_the_year_labels():
    """The review's input: "$0.20" printed over "FY24", "$0.00" over "FY25E" and the "+12%" chip
    fell past the bottom of the drawing (lost). The scale now pads downward until each block
    fits; every figure is printed, in the app's order, under its own point."""
    rows = [_row("FY24", 40.0, 0.20), _row("FY25E", 50.0, 0.0, eps_yoy=12.0, fc=True),
            _row("FY26E", 60.0, 2.4, fc=True), _row("FY27E", 70.0, 3.0, fc=True)]
    svg = _forecast_ctx(projections=rows)["charts"]["earnings_timeline"]
    assert _height(svg) == _H
    assert [t.text for t in _by_class(svg, "text", "eps-value")] == ["$0.20", "$0.00", "$2.40", "$3.00"]
    # +12% stored on FY25E; FY26E's previous EPS is 0 (no anchor); FY27E (3.0 - 2.4) / 2.4.
    assert [t.text for t in _by_class(svg, "text", "eps-chip")] == ["+12%", "+25%"]
    _assert_eps_blocks_inside_the_plot(svg)
    dots = _dots(svg)
    labels, chips = _ys(svg, "eps-value"), _ys(svg, "eps-chip")
    assert all(cy < ly for (_, cy), ly in zip(dots, labels))
    assert dots[1][1] < labels[1] < chips[0]         # FY25E: dot, "$0.00", then "+12%"


@pytest.mark.parametrize("eps,chips", [
    ([0.0, 0.0], [None, 5.0]),                        # all zero, a stored chip on the second
    ([-3.0, 0.5, 1.0, 2.0], [40.0, None, 100.0, 100.0]),   # the deepest loss carries a chip
    ([0.01, 5.0], [None, 12.0]),                      # a cent beside a five-dollar year
    ([0.0], [3.0]),                                   # one year
    ([-1.0, -2.0, -3.0], [-10.0, -50.0, -50.0]),      # every year a loss
    ([None, 0.0, None], [None, 7.0, None]),           # undrawn years among a drawn zero
])
def test_legacy_eps_blocks_always_fit_the_plot(eps, chips):
    items = _tl([10.0 + i for i in range(len(eps))], eps)
    for it, e, c in zip(items, eps, chips):
        it["eps_label"] = "N/A" if e is None else f"${e:.2f}"
        if c is not None:
            it.update(eps_yoy_text=f"{c:+.0f}%", eps_yoy_tone="up" if c > 0 else "down")
    svg = _chart(items, "legacy")
    assert len(_dots(svg)) == sum(e is not None for e in eps)
    assert len(_by_class(svg, "text", "eps-chip")) == sum(
        c is not None and e is not None for e, c in zip(eps, chips))
    _assert_eps_blocks_inside_the_plot(svg)


def test_the_padding_keeps_one_zero_and_true_bar_proportions():
    """Bars keep their zero (one shared bottom edge) and their heights stay proportional to
    revenue: the pad only adds room under the plot, it never redraws a figure."""
    items = _tl([10.0, 20.0, 40.0], [0.0, 1.0, 4.0])
    for it in items:
        it.update(eps_label=f"${it['eps']:.2f}", eps_yoy_text="+1%", eps_yoy_tone="up")
    rects = _bars(_chart(items, "legacy"))
    bottoms = [float(r.get("y")) + float(r.get("height")) for r in rects]
    assert max(bottoms) - min(bottoms) <= 0.11                  # one zero (0.1px print rounding)
    assert max(bottoms) < _PLOT_BOTTOM - 20                     # lifted off the floor
    heights = [float(r.get("height")) for r in rects]
    assert heights[1] / heights[0] == pytest.approx(2.0, abs=0.02)
    assert heights[2] / heights[0] == pytest.approx(4.0, abs=0.03)


def test_labels_that_already_fit_leave_the_legacy_scale_alone():
    items = _tl([10.0, 11.0], [1.0, 1.25])
    items[0].update(eps_label="$1.00")
    items[1].update(eps_label="$1.25", eps_yoy_text="+25%", eps_yoy_tone="up")
    for rect in _bars(_chart(items, "legacy")):
        assert float(rect.get("y")) + float(rect.get("height")) == pytest.approx(_PLOT_BOTTOM, abs=0.11)


def test_an_unpaddable_scale_keeps_the_chart_and_says_so(caplog):
    """A pad past the float range (or a plot too short for one line) leaves the plain scale:
    the chart still prints, never "" or a NaN coordinate, and the log says why."""
    items = _tl([1.5e308, 1.5e308], [1.0, 0.0])
    small = _tl([10.0, 11.0], [1.0, 0.0])
    for it in items + small:
        it["eps_label"] = "$x"
    with caplog.at_level(logging.WARNING, logger="app.services.pdf_charts"):
        svg = _chart(items, "legacy")
        tiny = pc.bars_actuals_forecast(small, width=700, height=60, eps_mode="legacy")
    assert svg and tiny
    _assert_finite_geometry(svg)
    _assert_finite_geometry(tiny)
    assert "legacy EPS label padding not finite" in caplog.text
    assert "cannot fit" in caplog.text


@pytest.mark.parametrize("revs,eps", [
    ([-2.0, 60.0, 130.5, 200.0, 260.0], [0.1, 1.0, 2.0, 3.0, 4.0]),     # the review's input
    ([-5.0, 10.0, 12.0], [0.5, 1.0, 1.2]),                              # the review's input
    ([-5.0, -10.0, -12.0], [-0.5, -1.0, -1.2]),                         # every year a loss
    ([-5.0], [0.5]),                                                    # one loss year
    ([-5.0, 10.0], [-50.0, 1.0]),            # a deeper EPS lifts the bar's bottom off the floor
])
def test_a_loss_bars_value_line_clears_its_year_label(revs, eps):
    """Timeline: a negative bar's chip + value hang under the bar. At the deepest possible bar
    (the domain's 15% pad) the value line ended ON the year label with a 16px strip; the strip
    is now 20px and the chart 174 tall (the plot keeps its 128px)."""
    rows = [_row(str(2020 + i), r, e, yoy=-3.0) for i, (r, e) in enumerate(zip(revs, eps))]
    svg = _forecast_ctx(rows)["charts"]["earnings_timeline"]
    assert _height(svg) == 174 and 174 - pc._TL_STRIP - pc._TL_TOP == 128
    years = _ys(svg, "x-label")
    assert len(years) == len(revs)
    for r, rect, value, year in zip(revs, _bars(svg), _ys(svg, "rev-value"), years):
        if r < 0:
            assert value > float(rect.get("y")) + float(rect.get("height"))    # under the bar
            assert value + 2 <= year - _ASC, (value, year)
        assert year + _DESC <= _height(svg)


@pytest.mark.parametrize("rows,labels", [
    # A dropped "TTM" column with no period end no longer turns the drawn years bare.
    ([_row("2024", 10.0, 1.0, end="2024-01-31"), _row("2025", 11.0, 1.1, end="2025-01-31"),
      _row("TTM", 12.0, 1.2)], ["FY2024", "FY2025"]),
    # A dropped column's off-calendar end no longer prefixes December years.
    ([_row("2024", 10.0, 1.0, end="2024-12-31"), _row("2025", 11.0, 1.1, end="2025-12-31"),
      _row("TTM", 12.0, 1.2, end="2026-01-31")], ["2024", "2025"]),
    # A dropped junk column (a bool period, an int end) changes nothing and breaks nothing.
    ([_row("2024", 10.0, 1.0, end="2024-01-31"), _row(True, 12.0, 1.2, end=20260131),
      _row("2025", 11.0, 1.1, end="2025-01-31")], ["FY2024", "FY2025"]),
])
def test_the_chart_decides_fy_over_the_columns_it_draws(rows, labels):
    """`isOffCalendarFiscalYear` reads `points` (the `Int(period)` rows), not every row."""
    assert _x_labels(_forecast_ctx(rows)["charts"]["earnings_timeline"]) == labels


# ═══ 3. Short interest: shares bars + a days-to-cover line ═════════════════════════════════

def _si(n, *, shares=None, dtc=None, start_month=1):
    out = []
    for i in range(n):
        month = (start_month - 1 + i) % 12 + 1
        year = 2025 + (start_month - 1 + i) // 12
        out.append({"date": f"{year}-{month:02d}-15",
                    "shares": (shares[i] if shares else 30e6 + i * 1e6),
                    "dtc": (dtc[i] if dtc else 1.5 + (i % 4) * 0.2)})
    return out


def _texts(svg, cls):
    return [t.text for t in _by_class(svg, "text", cls)]


@pytest.mark.parametrize("points", [[], None, "junk", _si(1),
                                    [{"date": "2025-01-15", "shares": 1e6},
                                     {"date": "2025-13-01", "shares": 1e6}],
                                    [{"date": "2025-01-15T00:00:00", "shares": 1e6},
                                     {"date": "2025-02-15", "shares": float("nan")}]])
def test_under_two_dated_points_draws_nothing(points):
    assert pc.short_interest_trend(points) == ""
    assert pc.short_interest_legend(points, None)["dtc"] is False


def test_the_bars_read_in_percent_of_float_when_computable():
    pts = _si(12)
    svg = pc.short_interest_trend(pts, pct_per_m=0.05)
    left = _texts(svg, "si-left")
    assert left and all(re.fullmatch(r"\d+\.\d%", t) for t in left)
    assert pc.short_interest_legend(pts, 0.05) == {"bars": "Short float", "dtc": True}
    plain = pc.short_interest_trend(pts)
    assert all(re.fullmatch(r"\d+M", t) for t in _texts(plain, "si-left"))
    assert pc.short_interest_legend(pts, None)["bars"] == "Short interest"
    assert pc.short_interest_legend(pts, float("nan"))["bars"] == "Short interest"


def test_left_ticks_lie_inside_the_zoomed_band():
    """Zoomed like the app: yMin = max(0, lo - span/2), yMax = hi + 0.55 span."""
    pts = _si(12, shares=[30e6 + i * 1e6 for i in range(12)])
    lo, hi = 30.0, 41.0
    span = max(hi - lo, hi * 0.08)
    y_min, y_max = max(0.0, lo - span * 0.5), hi + span * 0.55
    svg = pc.short_interest_trend(pts)
    ticks = [int(t[:-1]) for t in _texts(svg, "si-left")]
    assert ticks and all(y_min <= t <= y_max for t in ticks)
    assert 3 <= len(ticks) <= 6


def test_days_ticks_follow_the_apps_step_rule():
    """dLo 1, dHi 3: dSpan 2, dMin 0, dMax 4 → range 4 → step 0.5, at most 8 ticks."""
    pts = _si(4, dtc=[1.0, 3.0, 2.0, 1.5])
    assert _texts(pc.short_interest_trend(pts), "si-right") == [
        "0.0", "0.5", "1.0", "1.5", "2.0", "2.5", "3.0", "3.5"]
    wide = _si(3, dtc=[2.0, 9.0, 5.0])        # range > 4 → whole days
    assert all(t.endswith(".0") for t in _texts(pc.short_interest_trend(wide), "si-right"))
    flat = _si(3, dtc=[2.0, 2.0, 2.0])        # dSpan = 0.16 → quarter days
    right = _texts(pc.short_interest_trend(flat), "si-right")
    assert right == ["2.0"] or all(float(t) % 0.25 == pytest.approx(0, abs=1e-9) for t in right)
    # dLo 2, dHi 2.7: dMin 1.65, dMax 3.05 → range 1.4 (≤ 1.6) → quarter days, "%.1f" (ties
    # to even, as printf: 1.75 → "1.8", 2.25 → "2.2").
    mid = _si(2, dtc=[2.0, 2.7])
    assert _texts(pc.short_interest_trend(mid), "si-right") == [
        "1.8", "2.0", "2.2", "2.5", "2.8", "3.0"]


def test_x_ticks_by_index_with_the_edges_anchored_inward():
    pts = _si(12)
    xs = _by_class(pc.short_interest_trend(pts), "text", "si-x")
    assert [t.text for t in xs] == ["01/25", "04/25", "08/25", "12/25"]   # idx 0, 3, 7, 11
    assert [t.get("text-anchor") for t in xs] == ["start", "middle", "middle", "end"]
    two = _by_class(pc.short_interest_trend(_si(2)), "text", "si-x")
    assert [t.text for t in two] == ["01/25", "02/25"]


@pytest.mark.parametrize("n,width", [(12, "11.0"), (14, "11.0"), (15, "6.0"), (24, "6.0")])
def test_bar_width_follows_the_point_count(n, width):
    bars = _by_class(pc.short_interest_trend(_si(n)), "rect", "si-bar")
    assert len(bars) == n and {b.get("width") for b in bars} == {width}


def test_the_days_line_skips_points_without_a_figure_and_needs_two():
    dtc = [1.5, None, 2.0, float("nan"), 2.5, 1.8]
    svg = pc.short_interest_trend(_si(6, dtc=dtc))
    d = _by_class(svg, "path", "si-dtc")[0].get("d")
    assert d.count("C") == 3                       # four points → three curve pieces
    one = pc.short_interest_trend(_si(4, dtc=[None, 2.0, None, None]))
    assert "si-dtc" not in one and "si-right" not in one
    assert pc.short_interest_legend(_si(4, dtc=[None, 2.0, None, None]), 0.05)["dtc"] is False


def test_the_days_line_spans_its_own_axis():
    """`dtcToY`: the lowest and highest days land at their own padded scale's places."""
    dtc = [1.0, 3.0, 2.0, 1.5]
    svg = pc.short_interest_trend(_si(4, dtc=dtc))
    d = _by_class(svg, "path", "si-dtc")[0].get("d")
    start_y = float(re.match(r"M[-\d.]+,(-?[\d.]+)", d).group(1))
    labels = {t.text: float(t.get("y")) - 2.5 for t in _by_class(svg, "text", "si-right")}
    assert start_y == pytest.approx(labels["1.0"], abs=0.11)


@pytest.mark.parametrize("shares", [[0.0] * 4, [-5e6, -1e6, -2e6, -3e6], [1e15, 2e15, 3e15, 1e15],
                                    [5e6, 5e6, 5e6, 5e6], [1.0, 2.0, 3.0, 4.0]])
def test_outlier_share_counts_never_break_the_chart(shares):
    svg = pc.short_interest_trend(_si(4, shares=shares), pct_per_m=0.05)
    assert svg
    _assert_finite_geometry(svg)


def test_the_bars_are_clipped_to_the_plot_and_no_price_is_drawn():
    svg = pc.short_interest_trend(_si(12), pct_per_m=0.05)
    assert 'clip-path="url(#si-plot)"' in svg
    assert "price" not in svg.lower() and "$" not in svg


# — through build_context —

def _si_report(history, *, pf=2.1, ss=42e6, dtc=2.7):
    return {"symbol": "ZZQ", "hidden_market_signals": {"short_interest": {
        "percent_of_float": pf, "shares_short": ss, "days_to_cover": dtc, "change_3m": 4.0,
        "history": history}}}


def _hist(n, dtc=True):
    return [{"settlement_date": f"2025-{i + 1:02d}-15", "shares_short": 30e6 + i * 1e6,
             **({"days_to_cover": 1.5 + i * 0.1} if dtc else {})} for i in range(n)]


def _spy(monkeypatch):
    seen = {}
    real = pc.short_interest_trend

    def spy(points, **kw):
        seen["points"], seen["kw"] = copy.deepcopy(points), kw
        return real(points, **kw)

    monkeypatch.setattr(pc, "short_interest_trend", spy)
    return seen


def test_the_chart_gets_exactly_the_trend_rules_points_with_their_own_days(monkeypatch):
    hist = _hist(4)
    hist.insert(1, {"settlement_date": "2025-13-40", "shares_short": 9e9, "days_to_cover": 99.0})
    hist.insert(3, {"settlement_date": "2025-02-20", "shares_short": None, "days_to_cover": 88.0})
    hist.insert(0, "junk")
    hist[-1]["shares_short"] = "33000000"           # a numeric string counts, as in the trend
    seen = _spy(monkeypatch)
    ctx = build_context(_si_report(hist))
    assert [(p["date"], p["shares"], p["dtc"]) for p in seen["points"]] == [
        ("2025-01-15", 30e6, pytest.approx(1.5)), ("2025-02-15", 31e6, pytest.approx(1.6)),
        ("2025-03-15", 32e6, pytest.approx(1.7)), ("2025-04-15", 33e6, pytest.approx(1.8))]
    assert seen["kw"]["pct_per_m"] == pytest.approx(2.1 / 42.0)
    assert ctx["chart_legends"]["short_interest"] == {"bars": "Short float", "dtc": True}
    legend = _legend_with(render_html(ctx), "Short float")
    assert "Days to cover" in legend


@pytest.mark.parametrize("pf,ss", [(None, 42e6), (2.1, None), (2.1, 0.0), (2.1, -1e6),
                                   (float("nan"), 42e6), (1e308, 1e-300), (True, 42e6)])
def test_no_float_figure_reads_short_interest(pf, ss, monkeypatch):
    seen = _spy(monkeypatch)
    ctx = build_context(_si_report(_hist(6), pf=pf, ss=ss))
    assert seen["kw"]["pct_per_m"] is None           # never a NaN / inf / sign-flipped scale
    assert ctx["chart_legends"]["short_interest"]["bars"] == "Short interest"
    assert all(t.endswith("M") for t in _texts(ctx["charts"]["short_interest"], "si-left"))
    assert "Short interest" in _legend_with(render_html(ctx), "Short interest")


def test_no_days_figures_means_no_line_and_no_legend_item():
    ctx = build_context(_si_report(_hist(6, dtc=False)))
    assert "si-dtc" not in ctx["charts"]["short_interest"]
    assert ctx["chart_legends"]["short_interest"]["dtc"] is False
    assert "Days to cover" not in _legend_with(render_html(ctx), "Short float")


@pytest.mark.parametrize("history", [[], None, "junk", _hist(1)])
def test_under_two_points_the_section_says_so(history):
    ctx = build_context(_si_report(history))
    assert ctx["charts"]["short_interest"] == ""
    assert ctx["chart_legends"]["short_interest"]["dtc"] is False
    assert "12-month trend data unavailable" in render_html(ctx)


def test_a_trend_that_disagrees_drops_the_days_line_and_says_so(monkeypatch, caplog):
    real = pdf_signals_format.short_interest_view

    def drifted(si):
        view = real(si)
        view["trend"] = [("2024-01-15", 1e6), *view["trend"][1:]]
        return view

    monkeypatch.setattr(pdf_signals_format, "short_interest_view", drifted)
    with caplog.at_level(logging.WARNING, logger="app.services.pdf_report_service"):
        ctx = build_context(_si_report(_hist(5)))
    assert "short-interest days line dropped for ZZQ" in caplog.text
    svg = ctx["charts"]["short_interest"]
    assert len(_by_class(svg, "rect", "si-bar")) == 5 and "si-dtc" not in svg
    assert ctx["chart_legends"]["short_interest"]["dtc"] is False


def test_build_context_never_writes_into_the_history():
    report = _si_report(_hist(5))
    before = copy.deepcopy(report)
    build_context(report)
    assert report == before


# ═══ Swift parity: source scans, mutation-checked in memory ════════════════════════════════

def _strip_swift_comments(src: str) -> str:
    """Drop // and /* */ comments, leaving string literals (which may hold "//") alone."""
    out: list[str] = []
    i, n, in_str = 0, len(src), False
    while i < n:
        c = src[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c == '"':
            in_str = True
        out.append(c)
        i += 1
    return "".join(out)


def _braced(src: str, head: str) -> str | None:
    """The body of the first declaration matching ``head`` (a regex), brace-bounded."""
    m = re.search(head, src)
    if not m:
        return None
    start = src.find("{", m.end())
    if start < 0:
        return None
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start + 1:i]
    return None


def _need(problems: list[str], body: str | None, where: str, *patterns: str) -> None:
    if body is None:
        problems.append(f"{where}: declaration not found")
        return
    flat = re.sub(r"\s+", " ", body)
    for p in patterns:
        if not re.search(p, flat):
            problems.append(f"{where}: missing {p}")


def _check_timeline(raw: str) -> list[str]:
    src = _strip_swift_comments(raw)
    chart = _braced(src, r"struct EarningsTimelineChart\b")
    out: list[str] = []
    _need(out, _braced(src, r"private var robustMaxEPS: Double"), "robustMaxEPS",
          r"min\(maxAbsEPS, m \* 8\)", r", 1\)")
    _need(out, _braced(src, r"private var epsScaleFactor: Double"), "epsScaleFactor",
          r"\(maxAbsRevenue \* 0\.70\) / robustMaxEPS")
    _need(out, _braced(src, r"private var valueDomain\b"), "valueDomain",
          r"abs\(p\.eps \* factor\) <= extent", r"let axisMax = rawMax \+ span \* 0\.15",
          r"rawMin < 0 \? rawMin - span \* 0\.15 : 0")
    _need(out, _braced(src, r"private var points: \[YP\]"), "points", r"guard let y = Int\(p\.period\)")
    _need(out, _braced(src, r"private var maxAbsEPS: Double"), "maxAbsEPS", r"\?\? 1, 1\)")
    _need(out, chart, "EarningsTimelineChart",
          r'var hasEPS: Bool \{ epsLabel != "N/A" \}',
          r"min\(max\(yFor\(e \* epsFactor\), topPad \+ 2\), plotBottom - 2\)",
          r"guard pt\.hasEPS else \{ penDown = false; continue \}",
          r"AppColors\.primaryBlue\.opacity\(0\.5\)", r"if domain\.min < 0",
          r"pt\.revenue < 0 \? barBottom")
    return out


def _check_legacy_chart(raw: str) -> list[str]:
    src = _strip_swift_comments(raw)
    out: list[str] = []
    _need(out, _braced(src, r"private var epsScaleFactor: Double"), "legacy epsScaleFactor",
          r"\(maxRevenue \* 0\.70\) / maxEPS", r"abs\(\$0\.eps\) \}\.max\(\) \?\? 1, 1\)")
    _need(out, _braced(src, r"struct ReportForecastChart\b"), "ReportForecastChart",
          r"width: \.ratio\(0\.4\)", r"AppColors\.primaryBlue\.opacity\(0\.6\)",
          r"\.annotation\(position: \.bottom", r"Text\(projection\.epsLabel\)",
          r'Text\("EPS"\)')
    return out


def _check_legacy_yoy(raw: str) -> list[str]:
    src = _strip_swift_comments(raw)
    out: list[str] = []
    _need(out, _braced(src, r"return dtoProjections\.enumerated\(\)\.map"), "legacy YoY",
          r"if idx > 0", r"if revYoy == nil, prev\.revenue > 0",
          r"\(p\.revenue - prev\.revenue\) / prev\.revenue \* 100",
          r"if epsYoy == nil, prev\.eps > 0")
    return out


def _check_radar(raw: str) -> list[str]:
    src = _strip_swift_comments(raw)
    out: list[str] = []
    _need(out, _braced(src, r"private var peerDots: some View"), "peerDots",
          r"if dimension\.peerIsPlaceholder \{ Circle\(\) \.strokeBorder\(",
          r"\} else if dimension\.peerSource != nil \{ Circle\(\) \.fill\(")
    _need(out, _braced(src, r"struct ReportMoatRadarChart\b"), "ReportMoatRadarChart",
          r"fillColor: hasPlaceholderPeer \? \.clear",
          r"contains\(where: \\\.peerIsPlaceholder\)")
    return out


def _check_moat_legend(raw: str) -> list[str]:
    src = _strip_swift_comments(raw)
    out: list[str] = []
    _need(out, _braced(src, r"struct ReportMoatCompetitionSection\b"), "moat legend",
          r'if hasPlaceholderPeer \{ legendItem\(label: "Not measured"\) \{ Circle\(\) '
          r"\.strokeBorder\(AppColors\.textMuted, lineWidth: 1\.5\) \.frame\(width: 8, height: 8\)")
    return out


def _check_short_chart(raw: str) -> list[str]:
    src = _strip_swift_comments(raw)
    out: list[str] = []
    _need(out, _braced(src, r"private struct ShortInterestTrendChart\b"), "ShortInterestTrendChart",
          r"let span = max\(hi - lo, hi \* 0\.08\)", r"let yMin = max\(0, lo - span \* 0\.5\)",
          r"let yMax = hi \+ span \* 0\.55", r"points\.count > 14 \? \.fixed\(6\) : \.fixed\(11\)",
          r"\$0 \* \(n - 1\) / 3", r"let hasDTC = dtcPoints\.count >= 2",
          r"let dSpan = max\(dHi - dLo, max\(dHi \* 0\.08, 0\.0001\)\)",
          r"let dMin = max\(0, dLo - dSpan \* 0\.5\)", r"let dMax = dHi \+ dSpan \* 0\.5",
          r"dRange > 4 \? 1\.0 : \(dRange > 1\.6 \? 0\.5 : 0\.25\)",
          r"while t <= dMax \+ 0\.0001 && out\.count < 8",
          r'String\(format: "%\.1f%%", m \* k\)', r'return "\\\(Int\(m\)\)M"',
          r"\.interpolationMethod\(\.catmullRom\)", r'f\.dateFormat = "MM/yy"',
          r"startPadding: 8, endPadding: 8")
    _need(out, _braced(src, r"private func shortChart\("), "shortChart",
          r"guard let pf = s\.percentOfFloat, let ss = s\.sharesShort, ss > 0",
          r"return pf / \(ss / 1_000_000\)",
          r'pctPerM != nil \? "Short float" : "Short interest"',
          r'if hasDTC \{ legendItem\(color: AppColors\.textSecondary, label: "Days to cover"\)',
          r"if points\.count >= 2")
    return out


def _check_peer_placeholder(raw: str) -> list[str]:
    out: list[str] = []
    _need(out, _strip_swift_comments(raw), "MoatDimension",
          r'var peerIsPlaceholder: Bool \{ peerSource == "baseline" \}')
    return out


_GUARDS = {
    "timeline": ("Views/Molecules/EarningsTimelineChart.swift", _check_timeline, [
        ("m * 8", "m * 10"), ("maxAbsRevenue * 0.70) / robustMaxEPS", "maxAbsRevenue * 0.75) / robustMaxEPS"),
        ('epsLabel != "N/A"', 'epsLabel != "n/a"'), ("guard let y = Int(p.period)", "guard let y = Int(p.period.prefix(4))"),
        ("topPad + 2), plotBottom - 2)", "topPad), plotBottom)"),
        ("guard pt.hasEPS else { penDown = false; continue }", "guard pt.hasEPS else { continue }"),
        ("rawMax + span * 0.15", "rawMax + span * 0.2"), ("rawMin - span * 0.15 : 0", "rawMin : 0"),
    ]),
    "legacy_chart": ("Views/Molecules/ReportForecastChart.swift", _check_legacy_chart, [
        ("width: .ratio(0.4)", "width: .ratio(0.5)"), ("primaryBlue.opacity(0.6)", "primaryBlue.opacity(0.4)"),
        ("(maxRevenue * 0.70) / maxEPS", "(maxRevenue * 0.80) / maxEPS"),
    ]),
    "legacy_yoy": ("Models/TickerReportResponse.swift", _check_legacy_yoy, [
        ("if revYoy == nil, prev.revenue > 0", "if revYoy == nil, prev.revenue != 0"),
        ("if epsYoy == nil, prev.eps > 0", "if epsYoy == nil"),
    ]),
    "radar": ("Views/Molecules/ReportMoatRadarChart.swift", _check_radar, [
        ("} else if dimension.peerSource != nil {", "} else {"),
        ("fillColor: hasPlaceholderPeer ? .clear", "fillColor: false ? .clear"),
    ]),
    "moat_legend": ("Views/Organisms/ReportMoatCompetitionSection.swift", _check_moat_legend, [
        ('legendItem(label: "Not measured")', 'legendItem(label: "Estimated")'),
    ]),
    "short": ("Views/Organisms/ReportHiddenMarketSignalsSection.swift", _check_short_chart, [
        ("hi * 0.08", "hi * 0.1"), ("span * 0.55", "span * 0.5"), (".fixed(6) : .fixed(11)", ".fixed(8) : .fixed(11)"),
        ('"Short float" : "Short interest"', '"Short %" : "Short interest"'),
        ("dRange > 4 ? 1.0", "dRange > 5 ? 1.0"), (".catmullRom", ".linear"),
    ]),
    "placeholder": ("Models/TickerReportModels.swift", _check_peer_placeholder, [
        ('peerSource == "baseline"', 'peerSource == "placeholder"'),
    ]),
}


@pytest.mark.parametrize("name", sorted(_GUARDS))
def test_the_app_still_draws_what_the_pdf_ports(name):
    rel, check, _ = _GUARDS[name]
    assert check((_IOS / rel).read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("name", sorted(_GUARDS))
def test_each_guard_catches_a_changed_app_in_memory(name):
    """Mutation check: every edit below breaks the guard, and so does each pinned token moved
    into a comment (the guard reads code, never the explanation beside it)."""
    rel, check, mutations = _GUARDS[name]
    raw = (_IOS / rel).read_text(encoding="utf-8")
    for old, new in mutations:
        assert raw.count(old) >= 1, (name, old)
        assert check(raw.replace(old, new, 1)) != [], (name, old, new)
        commented = raw.replace(old, f"{new} /* {old} */", 1)
        assert check(commented) != [], (name, "comment", old)


def test_the_pdf_ports_the_same_constants():
    """The Python half of each pinned rule, so a change on either side fails one of these."""
    eps_src = inspect.getsource(pc._bars_with_eps)
    for token in ("med * 8", "max_abs_rev * 0.70", "span * 0.15", "_TL_TOP + 2",
                  "plot_bottom - 2", "0.5 if timeline else 0.4", 'fill-opacity="0.5"',
                  'fill-opacity="0.6"', 'it.get("eps_shown", True) is not False'):
        assert token in eps_src, token
    # The bars' domain moved into `_si_left_axis` (2026-12-22, shared with the legend's overflow check).
    si_src = (inspect.getsource(pc.short_interest_trend) + inspect.getsource(pc._si_series)
              + inspect.getsource(pc._si_left_axis))
    for token in ("hi * 0.08", "lo - span * 0.5", "hi + span * 0.55", "6.0 if n > 14 else 11.0",
                  "d_hi * 0.08, 0.0001", "d_lo - d_span * 0.5", "d_hi + d_span * 0.5",
                  "1.0 if d_range > 4 else (0.5 if d_range > 1.6 else 0.25)", "len(right_ticks) < 8",
                  'f"{m * k_pct:.1f}%"', 'f"{int(m)}M"', '"%m/%y"', "inset = 8.0"):
        assert token in si_src, token
    assert 'd.get("peer_source") == "baseline"' in inspect.getsource(pc._peer_is_placeholder)


# ═══ A real WeasyPrint render ══════════════════════════════════════════════════════════════

def _weasyprint() -> bool:
    try:
        from app.utils.weasyprint_loader import load_weasyprint
        load_weasyprint()  # never a bare import: it flips Pillow's truncated-image flag
        return True
    except Exception:  # noqa: BLE001 — a missing native lib means "skip", nothing else
        return False


def _full_report():
    annual = [_row("2022", 9.0, 1.1, basis="gaap"), _row("2023", 10.0, 0.0, label="N/A", yoy=11.1, basis="gaap"),
              _row("2024", 12.0, -0.8, yoy=20.0, basis="gaap"),
              _row("2025", 13.0, 2.0, fc=True, yoy=8.3, basis="consensus"),
              _row("2026", 15.0, 2.4, fc=True, yoy=15.4, basis="consensus")]
    rep = _si_report(_hist(12))
    rep.update({"company_name": "Test Co", "revenue_forecast": {"annual_timeline": annual},
                "moat_competition": {"dimensions": _dims(
                    ["baseline", "industry", "industry", "baseline", "industry"])}})
    return rep


def _near(page, word, nxt):
    words = page.get_text("words")
    for i, w in enumerate(words[:-1]):
        if w[4] == word and words[i + 1][4] == nxt:
            return [d for d in page.get_drawings()
                    if w[0] - 16 <= d["rect"].x0 and d["rect"].x1 <= w[0] + 1
                    and abs(d["rect"].y0 - w[1]) < 8]
    return None


def _close(rgb, hexs):
    want = tuple(int(hexs[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return rgb is not None and len(rgb) == 3 and all(abs(a - b) < 0.02 for a, b in zip(rgb, want))


@pytest.mark.skipif(not _weasyprint(), reason="WeasyPrint native libs unavailable on this host")
def test_a_real_render_prints_the_three_charts_and_their_legends():
    fitz = pytest.importorskip("fitz")
    from app.services.pdf_report_service import render_pdf_bytes

    pdf = render_pdf_bytes(render_html(build_context(_full_report())))
    doc = fitz.open(stream=pdf, filetype="pdf")
    text = " ".join(p.get_text() for p in doc)
    for gone in ("Reported actual", "Analyst forecast", "Short interest (shares)"):
        assert gone not in text
    found = {}
    for page in doc:
        for word, nxt in (("Revenue", "EPS"), ("Short", "float"), ("Days", "to"), ("Not", "measured")):
            hits = _near(page, word, nxt)
            if hits is not None:
                found[word] = hits
        strokes = [d.get("color") for d in page.get_drawings() if d.get("color")]
        fills = [d.get("fill") for d in page.get_drawings() if d.get("fill")]
        found.setdefault("eps_line", False)
        found["eps_line"] |= any(_close(c, pc.EPS_COLOR) for c in strokes)
        found.setdefault("dtc_line", False)
        found["dtc_line"] |= any(_close(c, pc.SI_DTC_COLOR) for c in strokes)
        found.setdefault("ring", False)
        found["ring"] |= any(_close(c, "#94A3B8") for c in strokes) and any(
            _close(f, "#FFFFFF") for f in fills)
    assert found["eps_line"] and found["dtc_line"] and found["ring"], found
    # Each legend mark is drawn just left of its word, in the app's colour.
    assert any(_close(d.get("fill"), "#1E40AF") for d in found["Revenue"])
    assert any(_close(d.get("fill"), "#1E40AF") for d in found["Short"])
    assert any(_close(d.get("fill"), "#4B5563") for d in found["Days"])
    ring = found["Not"]
    assert any(_close(d.get("fill"), "#FFFFFF") for d in ring)
    assert any(_close(d.get("fill"), "#5F6875") or _close(d.get("color"), "#5F6875") for d in ring)
