"""The "View Detailed Analysis" PDF, wave 2d (2026-12-22, owner: "make sure the data on the pdf
must match with the report"; the iOS SwiftUI code is the reference).

1. Overflow hardening — one huge or tiny JSONB number never fails the WHOLE PDF: a flat series at
   ~1e16+ (``+1.0`` does not move the float), a sub-normal spread (``hi/2 - lo/2`` underflows to
   0), a 400-digit int (``float()`` raises OverflowError), NaN / ±inf. A revenue-engine amount
   that is not a number prints "—" with no rate, never "$0" and "-100%".
2. The cover's gap words take the app's ink (`CaydexFairValue.gapEmphasis`): "N% above" loss
   red, "N% below" gain green, "in line" neutral — on the cover AND in section 11.
3. The cover's estimate cell is the app's `CaydexFairValueRow` framing: the title as the key, the
   RANGE as the headline, "Estimate $X" under it; "Price vs the estimate" beside it.
4. The moat radar's legend says the app's words: "Company", "Peer Avg".
5. Revenue and EPS analysts are counted separately, in the app's popup words.
6. Dead code is gone (`.lead`, `_fmt_date_label`).

Each new guard is mutation-checked IN MEMORY (the function or template is recompiled from its
source with the guard broken, never a repo file edited) so none of these tests is vacuous.
"""

from __future__ import annotations

import copy
import inspect
import math
import pathlib
import re
import textwrap

import pytest
from markupsafe import escape

from app.services import pdf_charts as pc
from app.services import pdf_report_service as svc
from app.services.pdf_report_service import build_context, render_html

# Module level, never inside a test (a test-time `from tests… import` of a WeasyPrint-probing
# module segfaulted a full run): the rich fuzz reports and their leaf walkers.
import test_pdf_wave2c_robustness_2026_12_21 as _rb  # noqa: E402

NAN, INF = float("nan"), float("inf")
_LOSS, _GAIN, _MUTED = "#CC1F1F", "#0F7A3D", "#64748B"
_BAD = re.compile(r"\b(nan|inf|infinity)\b", re.I)


@pytest.fixture
def dcf_on(monkeypatch):
    monkeypatch.setattr(svc.settings, "DCF_ENABLED", True)


def _weasyprint() -> bool:
    try:
        from app.utils.weasyprint_loader import load_weasyprint
        load_weasyprint()  # never a bare import: it flips Pillow's truncated-image flag
        import fitz  # noqa: F401
        return True
    except Exception:  # noqa: BLE001 — a missing native lib means "skip", nothing else
        return False


_needs_render = pytest.mark.skipif(not _weasyprint(), reason="WeasyPrint / fitz unavailable")


# ── In-memory mutants ────────────────────────────────────────────────────────────────────────

def _mutant(module, fn_name: str, old: str, new: str, *rebind: str) -> dict:
    """A copy of ``module``'s globals with ``fn_name`` recompiled from its source with ``old``
    replaced by ``new``; each name in ``rebind`` is recompiled into the same namespace so it
    calls the mutant. Never touches a file."""
    ns = dict(vars(module))
    src = textwrap.dedent(inspect.getsource(getattr(module, fn_name)))
    assert src.count(old) == 1, (fn_name, old)
    exec(compile(src.replace(old, new, 1), module.__file__, "exec"), ns)  # noqa: S102
    for name in rebind:
        exec(compile(textwrap.dedent(inspect.getsource(getattr(module, name))),  # noqa: S102
                     module.__file__, "exec"), ns)
    return ns


def _template_source() -> str:
    env = svc._env()
    return env.loader.get_source(env, "report.html")[0]


def _render_mutant(ctx: dict, old: str, new: str) -> str:
    src = _template_source()
    assert src.count(old) == 1, old
    return svc._env().from_string(src.replace(old, new, 1)).render(**ctx)


def _breaks(fn) -> bool:
    """True when ``fn()`` raises (the mutant crashed); the caller checks a wrong value itself."""
    try:
        fn()
    except Exception:  # noqa: BLE001 — any raise is the mutant failing
        return True
    return False


# ═══ 1. Overflow hardening ═══════════════════════════════════════════════════════════════════

def _growth_report(*yoys, values=(100.0, 120.0), sector=None) -> dict:
    rows = [{"period": str(2024 + i), "value": v, "yoy_change_percent": y,
             "sector_average_yoy": sector}
            for i, (v, y) in enumerate(zip(values, yoys))]
    return {"symbol": "TST", "growth_chart": {"revenue_annual": rows}}


def _growth_items(yoy, value=100.0, n=2):
    return [{"label": str(2024 + i), "value": value, "yoy": yoy, "sector": None} for i in range(n)]


@pytest.mark.parametrize("yoy", [1e16, 1e17, -1e17, 1e300, 1e308, -1e308])
def test_two_years_of_the_same_huge_yoy_draw_the_chart(yoy):
    """The repro: two rows whose YoY is 1e17 made `phi = plo + 1.0` a no-op, and py() divided
    by zero — the WHOLE PDF failed."""
    ctx = build_context(_growth_report(yoy, yoy))
    svg = ctx["charts"]["growth"]
    assert svg.startswith("<svg") and not _BAD.search(svg)
    assert not _BAD.search(render_html(ctx))


@pytest.mark.parametrize("values", [(5e-324, 5e-324), (5e-324, 1e-323), (-5e-324, 0.0),
                                    (2.2e-308, 2.2e-308)])
def test_a_sub_normal_growth_axis_draws_never_divides_by_zero(values):
    """``hi/2 - lo/2`` underflows to 0 on a ~5e-324 axis: every bar sits on the floor."""
    svg = pc.growth_bars_line([{"label": "a", "value": values[0], "yoy": 5e-324, "sector": None},
                               {"label": "b", "value": values[1], "yoy": 5e-324, "sector": None}])
    assert svg.startswith("<svg") and not _BAD.search(svg)


def test_a_flat_band_sits_on_its_floor_at_any_magnitude():
    """Flat YoY = every point on the band's floor, as `+1.0` drew it for ordinary values."""
    def points(yoy):
        svg = pc.growth_bars_line(_growth_items(yoy))
        return re.findall(r'<circle cx="[^"]+" cy="([^"]+)"', svg)
    assert points(5.0) and points(5.0) == points(1e17) == points(-1e308)


def test_mutant_without_the_unit_guard_fails_the_repro():
    ns = _mutant(pc, "_unit", "    if not half > 0:\n        return 0.0\n", "", "growth_bars_line")
    assert _breaks(lambda: ns["growth_bars_line"](_growth_items(1e17)))
    assert _breaks(lambda: ns["growth_bars_line"](_growth_items(5e-324, value=5e-324)))


@pytest.mark.parametrize("score", [10 ** 400, -(10 ** 400), 1e308, NAN, INF, "x", None, True])
def test_a_radar_score_that_is_not_a_finite_number_is_a_zero_spoke(score):
    dims = [{"name": n, "score": score if n == "A" else 7.0, "peer_score": score}
            for n in "ABCDE"]
    svg = pc.moat_radar(dims, max_score=10.0)
    assert svg.startswith("<svg") and not _BAD.search(svg)


def test_mutant_radar_without_overflow_catch_fails_the_whole_pdf():
    dims = [{"name": n, "score": 10 ** 400, "peer_score": 5.0} for n in "ABCDE"]
    ns = _mutant(pc, "moat_radar", "except (TypeError, ValueError, OverflowError):\n            return 0.0",
                 "except (TypeError, ValueError):\n            return 0.0")
    assert _breaks(lambda: ns["moat_radar"](dims, max_score=10.0))


def test_nums_keeps_only_finite_real_numbers():
    got = pc._nums([1, 10 ** 400, -(10 ** 400), NAN, INF, -INF, True, False, "x", None, 2.5,
                    1e308, -1e308, 5e-324, 2 ** 63])
    assert got == [1.0, 2.5, 1e308, -1e308, 5e-324, float(2 ** 63)]
    assert pc._nums(None) == [] and pc._nums([]) == []


def test_mutant_nums_without_finite_check_fails():
    ns = _mutant(pc, "_nums", "f = _finite(v)",
                 "f = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None")
    assert _breaks(lambda: ns["_nums"]([1, 10 ** 400]))
    assert ns["_nums"]([1.0, NAN]) != [1.0]


@pytest.mark.parametrize("score", [10 ** 400, -(10 ** 400), NAN, INF, True, "80", None])
def test_quality_band_of_a_non_number_is_none(score):
    assert pc.quality_band(score) is None
    assert pc.quality_band_color(score) == pc.MUTED


def test_quality_band_keeps_its_cutoffs():
    assert [pc.quality_band(s) for s in (80, 79.5, 64.5, 47.5, 32.5, 0, -5, 10 ** 18)] == [
        "excellent", "excellent", "strong", "fair", "weak", "distressed", "distressed",
        "excellent"]


def test_mutant_quality_band_without_finite_check_fails():
    ns = _mutant(pc, "quality_band", "display_score(_finite(score))", "display_score(score)")
    assert _breaks(lambda: ns["quality_band"](10 ** 400))


@pytest.mark.parametrize("v, want", [(5e-324, 5e-324), (1e-310, 1e-310), (0.7, 1.0), (3.0, 5.0),
                                     (1.5e308, 1.5e308), (0, 0.0), (-1, 0.0), (NAN, 0.0),
                                     (10 ** 400, 0.0), ("x", 0.0)])
def test_nice_axis_max_never_divides_by_an_underflowed_base(v, want):
    assert pc.nice_axis_max(v) == want


def test_institution_bars_of_sub_normal_nets_draw():
    svg = pc.institution_net_bars([{"label": "Q1", "net": 5e-324}, {"label": "Q2", "net": -5e-324}])
    assert svg.startswith("<svg") and not _BAD.search(svg)


def test_mutant_nice_axis_max_without_base_guard_fails():
    ns = _mutant(pc, "nice_axis_max", "if not base > 0:", "if False:")
    assert _breaks(lambda: ns["nice_axis_max"](5e-324))


def _si_points(shares, dtc=None):
    return [{"date": f"2026-{m:02d}-15", "shares": s, "dtc": dtc}
            for m, s in enumerate(shares, start=1)]


def test_a_percent_factor_that_overflows_the_top_tick_reads_whole_millions():
    pts = _si_points([5e6, 6e6, 7e6])
    assert pc.short_interest_legend(pts, 0.5)["bars"] == "Short float"      # non-vacuity twin
    assert pc.short_interest_legend(pts, 1e308)["bars"] == "Short interest"
    svg = pc.short_interest_trend(pts, pct_per_m=1e308)
    assert svg and not _BAD.search(svg) and "%" not in "".join(
        re.findall(r'class="si-left"[^>]*>([^<]*)<', svg))


def test_mutant_percent_scale_without_overflow_check_prints_inf():
    ns = _mutant(pc, "_si_pct_scale",
                 "return k if math.isfinite(_si_left_axis(series)[1] * k) else None", "return k",
                 "short_interest_trend")
    svg = ns["short_interest_trend"](_si_points([5e6, 6e6, 7e6]), pct_per_m=1e308)
    assert _BAD.search(svg)


def test_huge_days_to_cover_print_one_tick_not_eight_copies():
    svg = pc.short_interest_trend(_si_points([5e6, 6e6, 7e6], dtc=1e17))
    right = re.findall(r'class="si-right"[^>]*>([^<]*)<', svg)
    assert right and len(right) == len(set(right))


def test_mutant_without_the_tick_step_break_repeats_the_tick():
    ns = _mutant(pc, "short_interest_trend", "if t + step == t:", "if False:")
    svg = ns["short_interest_trend"](_si_points([5e6, 6e6, 7e6], dtc=1e17))
    right = re.findall(r'class="si-right"[^>]*>([^<]*)<', svg)
    assert len(right) > len(set(right))


# A sub-normal band (2026-12-22 review): shares [0, 1e-317] → a ~1.5e-323 M axis, where
# `10 ** floor(log10(rng / 4))` underflowed to 0.0 (ZeroDivisionError) or `rng / 4` to 0
# (log10 domain error) — and build_context raised, failing the WHOLE PDF.

@pytest.mark.parametrize("lo, hi", [(0.0, 1.5e-323), (0.0, 5e-324), (0.0, 1e-323),
                                    (-5e-324, 5e-324), (1e-323, 3e-323)])
def test_nice_ticks_of_a_sub_normal_band_is_the_floor_tick(lo, hi):
    assert pc._nice_ticks(lo, hi) == [lo]


@pytest.mark.parametrize("lo, hi, want", [
    (0.0, 10.0, [0.0, 5.0, 10.0]), (3.2, 7.9, [4.0, 5.0, 6.0, 7.0]),
    (0.0, 1.55, [0.0, 0.5, 1.0, 1.5]), (100.0, 100.5, [100.0, 100.25, 100.5]),
])
def test_nice_ticks_keep_their_steps_for_real_bands(lo, hi, want):
    assert pc._nice_ticks(lo, hi) == want
    assert len(pc._nice_ticks(0.0, 1e-320)) > 1        # a tiny but representable step still ticks


@pytest.mark.parametrize("lo, hi", [(0.0, 5e-324), (0.0, 1.5e-323)])
def test_mutants_of_nice_ticks_without_the_guards_crash(lo, hi):
    no_q = _mutant(pc, "_nice_ticks", "if not q > 0:", "if False:")
    no_pos = _mutant(pc, "_nice_ticks", "if s > 0 and math.isfinite(s)", "if True")
    assert _breaks(lambda: no_q["_nice_ticks"](0.0, 5e-324))
    assert _breaks(lambda: no_pos["_nice_ticks"](0.0, 1.5e-323))
    assert pc._nice_ticks(lo, hi) == [lo]


def _si_series(*millions):
    return [(f"0{i + 1}/26", m, None) for i, m in enumerate(millions)]


@pytest.mark.parametrize("millions", [(0.0, 1e-323), (1e-323, 3e-323), (0.0, 5e-7), (0.0, 0.0)])
def test_a_band_under_one_share_is_the_flat_one_million_axis(millions):
    assert pc._si_left_axis(_si_series(*millions)) == (0.0, 1.0)


def test_a_one_share_band_and_real_bands_still_zoom():
    lo, hi = pc._si_left_axis(_si_series(0.0, 1e-6))           # exactly one share: kept
    assert (lo, hi) != (0.0, 1.0) and hi > 1e-6
    lo, hi = pc._si_left_axis(_si_series(10.0, 12.0))
    assert lo == pytest.approx(9.0) and hi == pytest.approx(13.1)


def test_mutant_left_axis_without_the_one_share_floor_zooms_into_dust():
    ns = _mutant(pc, "_si_left_axis", "y_max - y_min < _SI_ONE_SHARE_M", "y_max <= y_min")
    assert ns["_si_left_axis"](_si_series(0.0, 1e-323)) != (0.0, 1.0)


@pytest.mark.parametrize("shares", [[0.0, 1e-317], [1e-317, 3e-317], [5e-324, 0.0, 1e-323],
                                    [0.0, 1e-317, 1e-317], [1e-317, 6e6, 7e6]])
def test_sub_normal_share_counts_never_fail_the_chart_or_the_pdf(shares, dcf_on):
    svg = pc.short_interest_trend(_si_points(shares))
    assert svg and not _BAD.search(svg)
    report = _rb._rich()
    report["hidden_market_signals"]["short_interest"]["history"] = [
        {"settlement_date": f"2026-{9 + i:02d}-15", "shares_short": s}
        for i, s in enumerate(shares)]
    html = render_html(build_context(report))
    assert not _BAD.search(_svgs(html))


def _line_ys(svg: str) -> list[str]:
    d = re.search(r'<path d="([^"]+)"', svg).group(1)
    return re.findall(r"[ML][\d.]+,([\d.]+)", d)


def test_a_flat_share_count_line_sits_mid_plot_at_any_magnitude():
    """`sharesBand`'s ±1M does not move a float of ~1e23: the band pads 8% of its own
    magnitude, so a flat line draws where it draws at 5M shares."""
    def ys(v):
        return _line_ys(pc.axed_line([{"label": str(i), "value": v} for i in range(3)],
                                     fmt="shares"))
    assert ys(5e6) == ys(1e23) == ys(1e300)


def test_mutant_band_with_a_fixed_pad_drops_the_line_to_the_floor():
    ns = _mutant(pc, "axed_line", "pad = max(abs(lo), 1.0) * 0.08", "pad = 1.0")
    pts = [{"label": str(i), "value": v} for i, v in enumerate((1e23, 1e23, 1e23))]
    ok = [{"label": str(i), "value": 5e6} for i in range(3)]
    assert _line_ys(ns["axed_line"](pts, fmt="shares")) != _line_ys(pc.axed_line(ok, fmt="shares"))


@pytest.mark.parametrize("v", [1e17, -1e17, 1e308, -1e308, 5e-324, 0.0])
def test_flat_series_at_extreme_magnitudes_never_fail_a_chart(v):
    for svg in (
        pc.price_sparkline([v, v, v, v], event_index=1),
        pc.mini_line([v, v, v]),
        pc.bars_actuals_forecast([{"label": "1", "value": v}, {"label": "2", "value": v}]),
        pc.bars_actuals_forecast([{"label": "1", "value": v, "eps": v},
                                  {"label": "2", "value": v, "eps": v, "is_forecast": True}],
                                 eps_mode="timeline"),
        pc.axed_line([{"label": "1", "value": v}, {"label": "2", "value": v}]),
        pc.axed_bars([{"label": "1", "values": [v, v]}, {"label": "2", "values": [v]}],
                     colors=["#000", "#111"]),
        pc.institution_net_bars([{"label": "Q1", "net": v}, {"label": "Q2", "net": v}]),
        pc.diverging_bars([{"label": "1", "up": v, "down": v}, {"label": "2", "up": v, "down": 0}]),
    ):
        assert not _BAD.search(svg or "")


# ── The revenue engine: an amount that is not a number is UNKNOWN ────────────────────────────

def _engine(*segments) -> list[dict]:
    return build_context({"revenue_engine": {"segments": list(segments)}})["revenue_engine"][
        "segments"]


@pytest.mark.parametrize("bad", [NAN, INF, -INF, 10 ** 400, -(10 ** 400), "x", True, None, {}])
def test_engine_amount_label_is_a_dash_for_anything_but_a_finite_number(bad):
    assert svc._fmt_engine_millions(bad, "$") == "—"


@pytest.mark.parametrize("value, want", [(1e17, "$100000000000.00T"), (0.0, "$0"),
                                         (-0.12, "$-120K"), (5e-324, "$0")])
def test_engine_amount_label_keeps_its_format_for_real_numbers(value, want):
    assert svc._fmt_engine_millions(value, "$") == want


def test_mutant_engine_amount_without_the_number_check_fails():
    ns = _mutant(svc, "_fmt_engine_millions", "    value = _num(value)\n", "")
    assert _breaks(lambda: ns["_fmt_engine_millions"](10 ** 400, "$")) or \
        ns["_fmt_engine_millions"](10 ** 400, "$") != "—"
    assert ns["_fmt_engine_millions"](NAN, "$") != "—"


@pytest.mark.parametrize("bad", [NAN, INF, 10 ** 400, "x", None, True])
def test_an_unknown_current_amount_prints_no_figure_no_rate_and_no_role(bad):
    rows = _engine({"name": "Ghost", "current_revenue": bad, "previous_revenue": 40.0},
                   {"name": "Real", "current_revenue": 60.0, "previous_revenue": 50.0})
    ghost, real = rows
    assert (ghost["amount_label"], ghost["pct_label"], ghost["growth_text"]) == ("—", "—", "—")
    assert ghost["growth_rate"] is None and ghost["growth"] is None
    assert ghost["growth_tone"] == "muted" and ghost["bar_pct"] == 0.0
    assert ghost["role"] == "" and ghost["revenue_known"] is False
    # One bad row among good ones: the good row keeps its figure, its rate and its role.
    assert real["amount_label"] == "$60M" and real["role"] == "Rising Segment"
    assert real["revenue_known"] is True


def test_the_rendered_unknown_row_reads_no_decline():
    html = render_html(build_context({"revenue_engine": {"segments": [
        {"name": "Ghost", "current_revenue": NAN, "previous_revenue": 40.0},
        {"name": "Real", "current_revenue": 60.0, "previous_revenue": 50.0}]}}))
    row = html[html.index(">Ghost<") - 200:html.index(">Ghost<") + 600]
    assert "-100" not in row and "decline" not in row.lower() and "$0" not in row
    assert "— of total" in row


def test_mutant_growth_from_a_stand_in_zero_reads_a_decline():
    ns = _mutant(svc, "build_context",
                 "_segment_growth(cur, prev) if cur_known is not None else (None, \"—\", \"muted\"))",
                 "_segment_growth(cur, prev) if True else (None, \"—\", \"muted\"))")
    ctx = ns["build_context"]({"revenue_engine": {"segments": [
        {"name": "Ghost", "current_revenue": NAN, "previous_revenue": 40.0}]}})
    assert ctx["revenue_engine"]["segments"][0]["growth_rate"] is not None


def test_mutant_roles_ranking_an_unknown_row_gives_it_a_role():
    ns = _mutant(svc, "_segment_roles",
                 'return not _is_catch_all_segment(r.get("name")) and r.get("revenue_known", True)',
                 'return not _is_catch_all_segment(r.get("name"))', "build_context")
    ctx = ns["build_context"]({"revenue_engine": {"segments": [
        {"name": "Ghost", "current_revenue": NAN},
        {"name": "Real", "current_revenue": 60.0, "previous_revenue": 50.0}]}})
    assert ctx["revenue_engine"]["segments"][0]["role"] != ""


# ── The fuzz: every numeric leaf, then every leaf of a block at once ────────────────────────

_EXTREMES = [10 ** 400, -(10 ** 400), 1e17, 1e308]


def _svgs(html: str) -> str:
    return " ".join(re.findall(r"<svg.*?</svg>", html, flags=re.S))


@pytest.mark.parametrize("make", [_rb._rich, _rb._render_sample], ids=["rich", "render_sample"])
def test_no_extreme_leaf_fails_the_pdf_or_draws_nan(make, dcf_on):
    base = make()
    paths = list(_rb._paths(base))
    assert len(paths) > 100
    crashes, bad = [], []
    for path in paths:
        for big in _EXTREMES:
            doc = copy.deepcopy(base)
            _rb._set(doc, path, big)
            try:
                html = render_html(build_context(doc))
            except Exception as e:  # noqa: BLE001 — every raise is the finding
                crashes.append((path, repr(big)[:8], f"{type(e).__name__}: {e}"[:120]))
                continue
            if _BAD.search(_svgs(html)) or _BAD.search(_rb._visible(html)):
                bad.append((path, repr(big)[:8]))
    assert crashes == [] and bad == []


def _flood(node, v):
    items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(
        node, list) else ()
    for k, x in list(items):
        if isinstance(x, (int, float)) and not isinstance(x, bool):
            node[k] = v
        else:
            _flood(x, v)


@pytest.mark.parametrize("v", _EXTREMES + [-1e308, -1e17, 5e-324, -5e-324, 0])
def test_a_whole_block_of_one_extreme_value_never_fails_the_pdf(v, dcf_on):
    """Flat series at extreme magnitudes: every number under a block set to the SAME value (the
    one-leaf fuzz cannot make a flat 1e17 series or a sub-normal span)."""
    base = _rb._rich()
    problems = []
    for key in [None, *base]:
        doc = copy.deepcopy(base)
        if key is None:
            _flood(doc, v)
        elif isinstance(doc[key], (dict, list)):
            _flood(doc[key], v)
        else:
            continue
        try:
            html = render_html(build_context(doc))
        except Exception as e:  # noqa: BLE001 — every raise is the finding
            problems.append((key, f"{type(e).__name__}: {e}"[:120]))
            continue
        if _BAD.search(_svgs(html)) or _BAD.search(_rb._visible(html)):
            problems.append((key, "nan/inf"))
    assert problems == []


@_needs_render
def test_an_extreme_report_still_renders_a_real_pdf(dcf_on):
    doc = _rb._rich()
    _flood(doc["growth_chart"], 1e17)
    _flood(doc["hidden_market_signals"], 1e308)
    pdf_bytes = svc.render_pdf_bytes(render_html(build_context(doc)))
    assert pdf_bytes[:5] == b"%PDF-" and len(pdf_bytes) > 10_000


# ═══ 2 + 3. The cover's estimate cell and its gap words ══════════════════════════════════════

def _est(**block) -> dict:
    return {"status": "ok", "fair_value": 100.0, "range_low": 80.0, "range_high": 120.0,
            "as_of": "2026-12-18", **block}


def _report(price=112.5, estimate=None, **extra) -> dict:
    d = {"symbol": "TST", "company_name": "Test Co", "quality_score": 60,
         "price_action": {"current_price": price},
         "wall_street_consensus": {"caydex_fair_value": _est() if estimate is None else estimate,
                                   "dcf_source": "caydex"}}
    d.update(extra)
    return d


def _hero(html: str) -> str:
    start = html.index('<table class="hero">')
    return html[start:html.index("</table>", html.index("</table>", start) + 1)]


def _est_section(html: str) -> str:
    start = html.index('<div class="sub-h">Caydex Fair Value Estimate – DCF Model</div>')
    return html[start:html.index("</table>", start)]


@pytest.mark.parametrize("price, words, ink", [
    (112.5, "13% above", _LOSS),          # 12.5 % → 13, half AWAY from zero (the app's rounding)
    (87.5, "13% below", _GAIN),
    (102.0, "2% above", _LOSS),
    (98.0, "2% below", _GAIN),
    (250.0, "150% above", _LOSS),
])
def test_the_gap_words_take_the_apps_ink_on_the_cover_and_in_section_11(price, words, ink,
                                                                       dcf_on):
    html = render_html(build_context(_report(price)))
    want = f'Price <span style="color:{ink}">{words}</span> the estimate (at report time)'
    assert want in _hero(html)
    assert want in _est_section(html)
    # The big figure stays neutral: the app has no counterpart to colour.
    assert re.search(rf'class="v" style="color:{_MUTED}">[+-]\d+%<', _hero(html))


@pytest.mark.parametrize("price", [100.0, 100.4, 99.6])
def test_in_line_stays_neutral(price, dcf_on):
    hero = _hero(render_html(build_context(_report(price))))
    assert "Price in line with the estimate (at report time)" in hero
    assert _LOSS not in hero and _GAIN not in hero


@pytest.mark.parametrize("price", [None, 0, -5.0, NAN, 10 ** 400, "x"])
def test_no_price_no_gap_words(price, dcf_on):
    ctx = build_context(_report(price))
    hero = _hero(render_html(ctx))
    assert ctx["price_gap_pct"] is None
    assert "Price vs the estimate" in hero and _LOSS not in hero and _GAIN not in hero
    assert "above" not in hero and "below" not in hero


def test_mutant_hero_without_the_shared_gap_words_loses_the_ink(dcf_on):
    ctx = build_context(_report(112.5))
    html = _render_mutant(ctx, "{{ gap_words(wall_street.estimate) }}", "{{ valuation_word }}")
    assert f'<span style="color:{_LOSS}">13% above</span>' not in _hero(html)


def test_the_cover_cell_is_the_apps_row(dcf_on):
    ctx = build_context(_report(2890.12, _est(fair_value=1789.01, range_low=1234.56,
                                              range_high=2345.67)))
    assert ctx["fair_value_title"] == "Caydex Fair Value Estimate"
    assert ctx["fair_value_row_title"] == "Caydex Fair Value Estimate – DCF Model"
    assert ctx["fair_value_range_label"] == "Range:"
    assert ctx["fair_value_range_text"] == "$1,234.56 – $2,345.67"
    assert ctx["fair_value_estimate_text"] == "Estimate $1,789.01"
    # The app's `CaydexFairValue.subtitle`, verbatim — section 11's caption's words too.
    assert ctx["fair_value_basis"] == (
        "DCF model estimate · not a price target · not a recommendation")
    hero = _hero(render_html(ctx))
    assert '<div class="k">Caydex Fair Value Estimate</div>' in hero
    assert ('<span class="rl">Range:</span> <span class="nw">$1,234.56</span> – '
            '<span class="nw">$2,345.67</span>') in hero
    assert '<div class="fv-est">Estimate $1,789.01</div>' in hero
    assert '<div class="k">Price vs the estimate</div>' in hero
    assert ">Fair Value<" not in hero and "Price vs Fair Value" not in hero


@pytest.mark.parametrize("lo, hi, px", [
    # Sized for DejaVu Sans, the production image's only font (2026-12-22 review: a
    # Helvetica-sized 14px wrapped "$1,234.56 – / $2,345.67" there).
    (12.34, 56.78, 14.0),                   # most reports: full size
    (1.0, 2.0, 14.0),
    (123.45, 234.56, 12.6),
    (1234.56, 2345.67, 10.6),
    (12345.67, 98765.43, 9.8),              # the app's 0.7 floor, then a wrap at the dash
    (1e9, 2e9, 9.8),
    (1e300, 2e300, 9.8),
])
def test_the_range_shrinks_like_minimum_scale_factor(lo, hi, px, dcf_on):
    ctx = build_context(_report(lo, _est(fair_value=lo, range_low=lo, range_high=hi)))
    assert ctx["fair_value_range_px"] == px
    # Never above the app's 14pt, never below its 0.7 floor.
    assert 9.8 <= ctx["fair_value_range_px"] <= 14.0


def test_mutant_range_scale_without_the_floor_goes_below_07(dcf_on):
    ns = _mutant(svc, "build_context", "max(_EST_RANGE_MIN_PX, min(", "max(0.0, min(")
    ctx = ns["build_context"](_report(1e9, _est(fair_value=1e9, range_low=1e9, range_high=2e9)))
    assert ctx["fair_value_range_px"] < 9.8


def test_mutant_range_scale_without_the_cap_goes_above_14pt(dcf_on):
    ns = _mutant(svc, "build_context", "_EST_RANGE_PX,\n", "1e9,\n")
    ctx = ns["build_context"](_report(1.5, _est(fair_value=1.5, range_low=1.0, range_high=2.0)))
    assert ctx["fair_value_range_px"] > 14.0


def test_the_basis_line_and_section_11_say_the_apps_subtitle_verbatim(dcf_on):
    """One disclosure, never two versions: the cover's basis line, section 11's caption and
    the app's `CaydexFairValue.subtitle` are the same words."""
    swift = (pathlib.Path(__file__).resolve().parents[2]
             / "frontend/ios/ios/Models/FairValueModels.swift").read_text()
    m = re.search(r'^\s*static let subtitle = "([^"]*)"\s*$', swift, re.M)
    assert m, "CaydexFairValue.subtitle not found"
    ctx = build_context(_report())
    assert ctx["fair_value_basis"] == ctx["fair_value_subtitle"] == m.group(1)
    html = render_html(ctx)
    assert f'<div class="caption-note">{m.group(1)} · as of ' in _est_section(html)
    hero = _hero(html)
    assert "".join(re.findall(r'<span class="nw">([^<]*)</span>',
                              hero.split('class="fv-est"')[1])) == m.group(1).replace(" · ", "")
    assert "DCF model ·" not in html                 # the old shortened words are gone


def test_mutant_basis_with_the_shortened_words_fails(dcf_on):
    ns = _mutant(svc, "build_context", "fair_value_basis = _EST_SUBTITLE",
                 'fair_value_basis = "DCF model · not a price target · not a recommendation"')
    ctx = ns["build_context"](_report())
    assert ctx["fair_value_basis"] != ctx["fair_value_subtitle"]


@pytest.mark.parametrize("estimate, state", [
    ({"status": "refused", "refusal_reason": "Banks are not modelled by a cash-flow DCF."},
     "refused"),
    ({"status": "refused", "refusal_reason": None}, "refused"),
    ({}, "none"),
    (_est(range_high=None), "none"),                       # one-sided range: never a lone value
    (_est(range_low=None), "none"),
    (_est(range_low=130.0), "none"),                       # the value outside its range
    (_est(fair_value=NAN), "none"),
    (_est(fair_value=10 ** 400), "none"),
    ({"status": "weird", "fair_value": 100.0}, "none"),
])
def test_every_other_state_keeps_the_key_and_prints_no_range(estimate, state, dcf_on):
    ctx = build_context(_report(112.5, estimate))
    assert ctx["fair_value_state"] == state
    assert (ctx["fair_value_range_text"], ctx["fair_value_estimate_text"]) == ("", "")
    hero = _hero(render_html(ctx))
    assert '<div class="k">Caydex Fair Value Estimate</div>' in hero
    assert "fv-range" not in hero and "Range:" not in hero and "Estimate $" not in hero
    if state == "refused":
        assert "Not modelled" in hero and str(escape(ctx["fair_value_basis"])) in hero
        assert ctx["fair_value_basis"]
    else:
        assert '<div class="v">—</div>' in hero and ctx["fair_value_basis"] == ""


def test_the_kill_switch_strips_the_cell_to_a_dash(monkeypatch):
    monkeypatch.setattr(svc.settings, "DCF_ENABLED", False)
    ctx = build_context(_report(112.5))
    assert ctx["fair_value_state"] == "none" and ctx["fair_value"] is None
    hero = _hero(render_html(ctx))
    assert "$100.00" not in hero and "$80.00" not in hero and "Range:" not in hero


def test_section_11s_estimate_takes_the_apps_accent(dcf_on):
    sec = _est_section(render_html(build_context(_report())))
    assert '<div class="est-line" style="color:#0E7490">Estimate $100.00</div>' in sec


# ── The cover at real size, in the PRODUCTION font ──────────────────────────────────────────
# The production image installs fonts-dejavu-core ONLY (backend/Dockerfile), so every family in
# the template's stacks resolves to DejaVu Sans there; a Mac renders Helvetica Neue, narrower.
# A layout check run only with the Mac's fonts proves nothing about production (2026-12-22
# review: the 4-digit range fitted on a Mac and wrapped in DejaVu), so each real-size check
# runs in BOTH: DejaVu loaded through @font-face (matplotlib's copy of the font).

def _dejavu_dir():
    try:
        import matplotlib as mpl
    except Exception:  # noqa: BLE001 — no matplotlib means no DejaVu files: skip, nothing else
        return None
    d = pathlib.Path(mpl.get_data_path()) / "fonts/ttf"
    return d if (d / "DejaVuSans.ttf").exists() and (d / "DejaVuSans-Bold.ttf").exists() else None


_DJ = _dejavu_dir()
_needs_dejavu = pytest.mark.skipif(_DJ is None, reason="DejaVu Sans files unavailable")
_BODY_STACK = '"Helvetica Neue", Helvetica, Arial, "DejaVu Sans", sans-serif'
_FOOT_STACK = "Helvetica, Arial, sans-serif"


def _as_production(html: str) -> str:
    """The page as the production image draws it: every text family is DejaVu Sans."""
    assert _BODY_STACK in html and _FOOT_STACK in html, "the template's font stacks moved"
    face = "".join(
        f'@font-face{{font-family:"CaydexProdDejaVu";src:url("file://{_DJ}/{f}");'
        f'font-weight:{wt};}}'
        for f, wt in (("DejaVuSans.ttf", 400), ("DejaVuSans-Bold.ttf", 600),
                      ("DejaVuSans-Bold.ttf", 700), ("DejaVuSans-Bold.ttf", 800)))
    html = html.replace(_BODY_STACK, '"CaydexProdDejaVu"').replace(
        _FOOT_STACK, '"CaydexProdDejaVu"')
    return html.replace("<style>", "<style>" + face, 1)


def _cover_lines(html: str, fonts: str) -> list[tuple[str, tuple, set]]:
    import fitz

    pdf_bytes = svc.render_pdf_bytes(_as_production(html) if fonts == "production" else html)
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        return [("".join(s["text"] for s in ln["spans"]).strip(), tuple(ln["bbox"]),
                 {s["font"] for s in ln["spans"]})
                for b in doc[0].get_text("dict")["blocks"] for ln in b.get("lines", [])]


_KEYS = ("CAYDEX FAIR VALUE ESTIMATE", "PRICE VS THE ESTIMATE", "PRICE AT REPORT TIME")


def _assert_cover_layout(lines, fonts, lo, hi, *, may_wrap_at_dash: bool) -> None:
    if fonts == "production":                       # the swap really took: DejaVu ink only
        hero_fonts = {f for t, _, fs in lines if t in _KEYS for f in fs}
        assert hero_fonts and all("CaydexProdDejaVu" in f for f in hero_fonts), hero_fonts
    keys = {t: bb for t, bb, _ in lines if t in _KEYS}
    # Every key on ONE line (a wrapped key drops its value below its neighbours'), side by side.
    assert set(keys) == set(_KEYS), [t for t, _, _ in lines][:40]
    tops = [keys[k][1] for k in _KEYS]
    assert max(tops) - min(tops) < 0.5, tops
    assert keys[_KEYS[0]][2] < keys[_KEYS[1]][0] and keys[_KEYS[1]][2] < keys[_KEYS[2]][0]
    lo_s, hi_s = f"${lo:,.2f}", f"${hi:,.2f}"
    rng = [(t, bb) for t, bb, _ in lines if t.startswith("Range:")]
    assert len(rng) == 1, rng
    text, bb = rng[0]
    if text == f"Range: {lo_s} – {hi_s}":
        assert bb[2] < keys[_KEYS[1]][0] - 4         # ends inside its own cell
    else:
        # Only past the app's 0.7 floor, and only at the dash: never inside a bound.
        assert may_wrap_at_dash, (fonts, text)
        assert text == f"Range: {lo_s} –", text
        assert any(t == hi_s and b[1] > bb[1] for t, b, _ in lines), hi_s


@_needs_render
@_needs_dejavu
@pytest.mark.parametrize("fonts", ["production", "mac"])
@pytest.mark.parametrize("lo, hi, price, may_wrap", [
    (12.34, 56.78, 40.0, False),
    (123.45, 234.56, 150.0, False),
    (1234.56, 2345.67, 2890.12, False),          # the review's repro: wrapped in DejaVu at 14px
    (1234.56, 2345.67, 9876.54, False),          # a wide 4-digit price narrows the cell
    (2500.0, 12000.0, 4000.0, False),            # a 4- and a 5-digit bound
    (12345.67, 98765.43, 50000.0, True),         # at the 0.7 floor: may wrap, at the dash only
    (612345.67, 798765.43, 800000.0, True),      # a BRK-A-sized price squeezes the cell most
])
def test_the_cover_fits_at_real_size_in_the_production_font(lo, hi, price, may_wrap, fonts,
                                                            dcf_on):
    """WeasyPrint + fitz at the real page size, in DejaVu Sans (production) and the Mac's fonts:
    every key on one line, the range on one line inside its cell — or, past the 0.7 floor
    only, broken at its dash, never inside a bound."""
    fv = round((lo + hi) / 2, 2)
    ctx = build_context(_report(price, _est(fair_value=fv, range_low=lo, range_high=hi)))
    lines = _cover_lines(render_html(ctx), fonts)
    _assert_cover_layout(lines, fonts, lo, hi, may_wrap_at_dash=may_wrap)
    assert any(t == f"Estimate ${fv:,.2f}" for t, _, _ in lines)


@_needs_render
@_needs_dejavu
def test_mutant_the_helvetica_sized_range_wraps_in_the_production_font(dcf_on):
    """Non-vacuity: the old rule's 14px for a 4-digit range (21 characters) wraps in DejaVu."""
    ctx = build_context(_report(2890.12, _est(fair_value=1789.01, range_low=1234.56,
                                              range_high=2345.67)))
    ctx["fair_value_range_px"] = round(14.0 * max(0.7, min(1.0, 21 / 21)), 1)
    with pytest.raises(AssertionError):
        _assert_cover_layout(_cover_lines(render_html(ctx), "production"), "production",
                             1234.56, 2345.67, may_wrap_at_dash=False)


@_needs_render
@_needs_dejavu
def test_mutant_the_old_key_style_wraps_a_key_in_the_production_font(dcf_on):
    ctx = build_context(_report(2890.12, _est(fair_value=1789.01, range_low=1234.56,
                                              range_high=2345.67)))
    html = _render_mutant(ctx, "letter-spacing: .3px; font-weight: 700; white-space: nowrap;",
                          "letter-spacing: .6px; font-weight: 700;")
    texts = [t for t, _, _ in _cover_lines(html, "production")]
    assert "PRICE VS THE ESTIMATE" not in texts and "PRICE VS THE" in texts


@_needs_dejavu
@pytest.mark.parametrize("lo, hi", [
    (0.01, 0.02), (9.99, 99.99), (11.11, 88.88), (100.0, 999.99), (444.44, 888.88),
    (1000.0, 1999.99), (4444.44, 8888.88), (9999.99, 9999.99), (1111.11, 99999.99),
    (10000.0, 99999.99), (44444.44, 88888.88), (123456.78, 987654.32),
])
def test_the_range_px_fits_the_cell_by_dejavu_metrics(lo, hi, dcf_on):
    """No renderer needed: the chosen px x the range's real DejaVu Sans Bold advance, plus the
    "Range:" label in DejaVu Sans at 10px and the space, stays inside the estimate cell's
    ~186px of content with >= 8px to spare — whenever the size is above the 0.7 floor."""
    ttlib = pytest.importorskip("fontTools.ttLib")

    def em(file: str, text: str) -> float:
        font = ttlib.TTFont(str(_DJ / file))
        upm, cmap, hmtx = font["head"].unitsPerEm, font.getBestCmap(), font["hmtx"]
        return sum(hmtx[cmap[ord(c)]][0] for c in text) / upm

    ctx = build_context(_report(lo, _est(fair_value=lo, range_low=lo, range_high=hi)))
    px = ctx["fair_value_range_px"]
    need = (px * em("DejaVuSans-Bold.ttf", ctx["fair_value_range_text"])
            + 10 * em("DejaVuSans.ttf", "Range:") + px * em("DejaVuSans.ttf", " "))
    if px > 9.8:
        assert need <= 186 - 8, (px, need)
    else:
        assert px == 9.8                             # the floor; the dash takes the rest


# ═══ 4. The moat radar's legend: the app's words ═════════════════════════════════════════════

_PILLARS = ["Brand Power", "Switching Costs", "Network Effect", "Cost Advantage", "Intangibles"]


def _moat(source="deterministic", peer_source="industry", symbol="ZZQ") -> dict:
    return {"symbol": symbol, "moat_competition": {"dimensions": [
        {"name": n, "score": 7.0, "peer_score": 5.0, "source": source, "peer_source": peer_source}
        for n in _PILLARS]}}


def _legend(html: str) -> str:
    hits = [m for m in re.findall(r'<div class="chart-legend">(.*?)</div>', html, flags=re.S)
            if "Company" in m or "ZZQ" in m]
    assert len(hits) == 1, hits
    return re.sub(r"<[^>]+>", "|", hits[0])


@pytest.mark.parametrize("symbol", ["ZZQ", "", None, "Peer Avg"])
def test_the_legend_says_company_and_peer_avg(symbol):
    legend = _legend(render_html(build_context(_moat(symbol=symbol or "ZZQ"))))
    assert [w for w in legend.split("|") if w] == ["Company", "Peer Avg"]


def test_a_placeholder_peer_adds_not_measured():
    legend = _legend(render_html(build_context(_moat(peer_source="baseline"))))
    assert [w for w in legend.split("|") if w] == ["Company", "Peer Avg", "Not measured"]


@pytest.mark.parametrize("source", ["ai_legacy", "grounded", "unknown"])
def test_no_measured_pillar_keeps_the_deliberate_no_peer_divergence(source):
    """Commit 1943256e (kept 2026-12-22): the app still draws its "Peer Avg" outline on a moat
    with no measured pillar; the PDF prints no peer layer, so no "Peer Avg" item."""
    ctx = build_context(_moat(source=source))
    assert "stroke-dasharray" not in ctx["charts"]["radar"]
    legend = _legend(render_html(ctx))
    assert [w for w in legend.split("|") if w] == ["Company"]


def test_mutant_legend_naming_the_ticker_fails():
    ctx = build_context(_moat())
    html = _render_mutant(ctx, "</span>Company{%", "</span>{{ symbol }}{%")
    assert "Company" not in _legend(html)


# ═══ 5. Analyst counts: revenue and EPS each their own, in the popup's words ═════════════════

@pytest.mark.parametrize("count, want", [
    (31, "31 Analysts"), (1, "1 Analyst"), (1.0, "1 Analyst"), (0, "0 Analysts"),
    (2 ** 63 - 1, f"{2 ** 63 - 1} Analysts"), (None, "n/a"), (-3, "n/a"), (2.5, "n/a"),
    ("5", "n/a"), (True, "n/a"), (NAN, "n/a"), (INF, "n/a"), (10 ** 400, "n/a"), ([3], "n/a"),
])
def test_a_forecast_column_prints_the_apps_analyst_words(count, want):
    row = svc._forecast_display_row({"period": "2027", "is_forecast": True,
                                     "revenue_analyst_count": count, "eps_analyst_count": count})
    assert (row["revenue_analysts_label"], row["eps_analysts_label"]) == (want, want)


@pytest.mark.parametrize("count", [31, 0, None, 10 ** 400])
def test_a_reported_year_has_no_analyst_line(count):
    row = svc._forecast_display_row({"period": "2025", "is_forecast": False,
                                     "revenue_analyst_count": count, "eps_analyst_count": count})
    assert (row["revenue_analysts_label"], row["eps_analysts_label"]) == ("", "")
    assert "analysts_label" not in row


def test_the_eps_count_never_stands_in_for_the_revenue_one():
    row = svc._forecast_display_row({"period": "2027", "is_forecast": True,
                                     "revenue_analyst_count": None, "eps_analyst_count": 9})
    assert (row["revenue_analysts_label"], row["eps_analysts_label"]) == ("n/a", "9 Analysts")
    row = svc._forecast_display_row({"period": "2027", "is_forecast": True,
                                     "revenue_analyst_count": 12, "eps_analyst_count": 1})
    assert (row["revenue_analysts_label"], row["eps_analysts_label"]) == ("12 Analysts", "1 Analyst")


def test_the_table_prints_each_count_under_its_value():
    timeline = [
        {"period": "2025", "is_forecast": False, "revenue_label": "$10.0B", "eps_label": "$2.10",
         "revenue_analyst_count": 7, "eps_analyst_count": 7},
        {"period": "2026", "is_forecast": True, "revenue_label": "$11.0B", "eps_label": "$2.40",
         "revenue_analyst_count": 12, "eps_analyst_count": 1},
        {"period": "2027", "is_forecast": True, "revenue_label": "$12.0B", "eps_label": "$2.70",
         "revenue_analyst_count": 0, "eps_analyst_count": None},
    ]
    html = render_html(build_context({"revenue_forecast": {"annual_timeline": timeline}}))
    sec = html[html.index("Future Forecast</div>"):]
    sec = sec[:sec.index("<!-- ═══ 7.")]
    assert ">Analysts</th>" not in sec
    assert re.findall(r'<div class="analysts">([^<]*)</div>', sec) == [
        "12 Analysts", "1 Analyst", "0 Analysts", "n/a"]
    assert '$11.0B<div class="analysts">12 Analysts</div>' in sec


def test_mutants_of_the_analyst_words_fail():
    ns = _mutant(svc, "_analysts_label", "f\"{n} Analyst{'' if n == 1 else 's'}\"",
                 'f"{n} Analysts"')
    assert ns["_analysts_label"](1, True) == "1 Analysts"
    ns = _mutant(svc, "_analysts_label", "n = _count(count)", "n = _count(count) or None")
    assert ns["_analysts_label"](0, True) == "n/a"
    ns = _mutant(svc, "_forecast_display_row",
                 '_analysts_label(p.get("revenue_analyst_count"), forecast)',
                 '_analysts_label(p.get("eps_analyst_count") or p.get("revenue_analyst_count"), '
                 'forecast)')
    row = ns["_forecast_display_row"]({"period": "2027", "is_forecast": True,
                                       "revenue_analyst_count": None, "eps_analyst_count": 9})
    assert row["revenue_analysts_label"] == "9 Analysts"


# ═══ 6. Dead code ════════════════════════════════════════════════════════════════════════════

def test_the_dead_helpers_are_gone():
    assert not hasattr(svc, "_fmt_date_label")
    src = _template_source()
    assert ".lead {" not in src and 'class="lead"' not in src
    # `_MONTH_ABBR` still serves the smart-money labels.
    assert svc._fmt_month_label("06/2025") == "Jun '25"


def test_no_market_price_or_fmp_credit_entered_the_estimate_cell(dcf_on):
    """Licence: the cell states the model's range, the estimate and the gap to the price frozen
    with the report — no new price, price chart or FMP credit."""
    hero = _hero(render_html(build_context(_report())))
    assert "FMP" not in hero and "Financial Modeling Prep" not in hero
    assert hero.count("<svg") == 1                                 # the quality gauge only
    assert math.isclose(build_context(_report())["current_price"], 112.5)
