"""The PDF's charts match the in-app report and never cut their own labels (2026-12-21).

- The headline gauge's arc takes the app's `QualityBand` hue of the DISPLAYED score (cut-offs
  80 / 65 / 48 / 33), the band the label beside it names — it used 70 / 45 on the raw score,
  so a 66 "Strong" profile drew an amber arc and a 40 "Weak" one a red arc.
- The moat radar printed "e Assets", "ost Advantage" and "Network" for the five production
  pillars: the labels ran past a 210px canvas. The canvas is now solved around wrapped labels
  and stays inside the moat column.
- The shares chart cut its newest quarter ("Q3 '2") and labelled 1000M → 1037M as
  "997M / 1.0B / 1.0B"; `fmt="shares"` labels the real low / middle / high in ONE unit, as
  the app's `CapitalAllocationMiniChart` does.
- The Growth chart's YoY points read "+34%" / "-0%" where the app reads "33.6%" / "-0.4%".

Swift parity is pinned by source scans (comments stripped, each declaration brace-bounded),
so an app-side change fails here instead of drifting silently.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from app.services import pdf_charts as pc
from app.services.moat_scoring_service import PILLAR_ORDER
from app.services.pdf_report_service import _quality_profile_label, build_context

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_SVG = "{http://www.w3.org/2000/svg}"

# DejaVu Sans (the production fallback font) vertical metrics, in em.
_ASCENT, _DESCENT = 0.93, 0.24


# ── Swift source helpers ─────────────────────────────────────────────────────

def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def _braced(src: str, head: str) -> str:
    """The body of the first declaration matching ``head`` (a regex), brace-bounded."""
    m = re.search(head, src)
    assert m, f"declaration not found: {head}"
    start = src.index("{", m.end())
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start + 1:i]
    raise AssertionError(f"unbalanced braces after {head}")


def _swift(rel: str) -> str:
    return _strip_comments((_IOS / rel).read_text(encoding="utf-8"))


def _swift_quality_bands(models_src: str) -> list[tuple[int, int, str]]:
    """`QualityBand.forScore`'s integer ranges: [(lo, hi, band)], hi inclusive."""
    body = _braced(_braced(models_src, r"enum QualityBand\b"), r"static func forScore\(")
    out = []
    for lo, hi, band in re.findall(r"case\s+(\d+)\.\.\.(\d*)\s*:\s*return\s+\.(\w+)", body):
        out.append((int(lo), int(hi) if hi else 10**9, band))
    m = re.search(r"default\s*:\s*return\s+\.(\w+)", body)
    assert m and out, "QualityBand.forScore no longer reads as `case a...b: return .x`"
    out.append((-(10**9), min(lo for lo, _, _ in out) - 1, m.group(1)))
    return out


def _swift_light_hex(theme_src: str, token: str, depth: int = 0) -> str:
    """Resolve an `AppColors` token to its LIGHT hex through aliases (`bullish` → `gain`)."""
    assert depth < 5, f"alias loop at {token}"
    m = re.search(rf"static\s+(?:let|var)\s+{token}\b[^\n]*", theme_src)
    assert m, f"AppColors.{token} not found"
    line = m.group(0)
    hexm = re.search(r'lightHex:\s*"([0-9A-Fa-f]{6})"', line)
    if hexm:
        return "#" + hexm.group(1).upper()
    alias = re.search(r"\{\s*(\w+)\s*\}", line)
    assert alias, f"cannot resolve AppColors.{token}: {line}"
    return _swift_light_hex(theme_src, alias.group(1), depth + 1)


def _swift_band_colors(models_src: str, theme_src: str) -> dict[str, str]:
    body = _braced(_braced(models_src, r"enum QualityBand\b"), r"var color: Color")
    out: dict[str, str] = {}
    for cases, token in re.findall(r"case\s+([.\w,\s]+?):\s*return\s+AppColors\.(\w+)", body):
        for case in re.findall(r"\.(\w+)", cases):
            out[case] = _swift_light_hex(theme_src, token)
    return out


# ── 1. the headline gauge ────────────────────────────────────────────────────

def _arc_color(svg: str) -> str:
    strokes = re.findall(r'<circle [^>]*stroke="(#[0-9A-Fa-f]{6})"', svg)
    assert len(strokes) == 2, svg
    return strokes[1].upper()


@pytest.mark.parametrize("score,band", [
    (0, "distressed"), (32.4, "distressed"), (32.5, "weak"), (33, "weak"),
    (47.4, "weak"), (47.5, "fair"), (48, "fair"),
    (64.4, "fair"), (64.5, "strong"), (65, "strong"), (69.6, "strong"),
    (79.4, "strong"), (79.5, "excellent"), (80, "excellent"), (100, "excellent"),
])
def test_the_gauge_arc_is_the_band_of_the_shown_number(score, band):
    assert pc.quality_band(score) == band
    assert _arc_color(pc.score_gauge(score)) == pc._QUALITY_BAND_COLORS[band].upper()


def test_the_gauge_bands_and_hues_are_the_apps():
    models = _swift("Models/TickerReportModels.swift")
    theme = _swift("Theme/AppTheme.swift")
    ranges = _swift_quality_bands(models)
    for s in range(0, 101):
        expected = next(b for lo, hi, b in ranges if lo <= s <= hi)
        assert pc.quality_band(s) == expected, s
    assert _swift_band_colors(models, theme) == {
        k: v.upper() for k, v in pc._QUALITY_BAND_COLORS.items()}


def test_the_swift_band_reader_has_teeth():
    """Mutation check, in memory: a moved app cut-off must stop matching the PDF."""
    models = _swift("Models/TickerReportModels.swift")
    moved = models.replace("65...79", "70...79", 1).replace("48...64", "48...69", 1)
    assert moved != models
    ranges = _swift_quality_bands(moved)
    assert next(b for lo, hi, b in ranges if lo <= 66 <= hi) != pc.quality_band(66)


@pytest.mark.parametrize("score", [x / 2 for x in range(0, 201)])
def test_the_arc_never_disagrees_with_the_label(score):
    """The label adjective and the arc hue key off the same displayed integer."""
    adjective = _quality_profile_label(score).split()[0]
    band = {"Excellent": "excellent", "Strong": "strong", "Fair": "fair",
            "Weak": "weak", "Poor": "distressed"}[adjective]
    assert pc.quality_band(score) == band
    assert _arc_color(pc.score_gauge(score)) == pc._QUALITY_BAND_COLORS[band].upper()


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), "66", True])
def test_an_unusable_score_has_no_band(bad):
    assert pc.quality_band(bad) is None
    assert pc.quality_band_color(bad) == pc.MUTED


def test_the_report_gauge_uses_the_app_band():
    ctx = build_context({"quality_score": 66, "agent": "lynch"})
    assert ctx["quality_label"] == "Strong GARP Profile"
    assert _arc_color(ctx["charts"]["gauge"]) == "#0F7A3D"
    ctx = build_context({"quality_score": 40})
    assert ctx["quality_label"].startswith("Weak")
    assert _arc_color(ctx["charts"]["gauge"]) == "#C2410C"


def test_the_vitals_bars_keep_their_own_bands():
    assert pc.band_color(85) == pc._GOOD
    assert pc.band_color(55) == pc._AMBER
    assert pc.band_color(30) == pc._RED


# ── SVG geometry helpers ─────────────────────────────────────────────────────

def _parse(svg: str) -> tuple[ET.Element, float, float]:
    root = ET.fromstring(svg)
    _, _, vw, vh = (float(v) for v in root.get("viewBox").split())
    return root, vw, vh


def _text_boxes(root: ET.Element) -> list[tuple[str, float, float, float, float]]:
    """(text, x0, y0, x1, y1) per <text>, from the conservative width estimate."""
    out = []
    for t in root.iter(f"{_SVG}text"):
        txt = t.text or ""
        fs = float(t.get("font-size"))
        x, y = float(t.get("x")), float(t.get("y"))
        w = pc._est_text_width(txt, fs)
        anchor = t.get("text-anchor") or "start"
        x0 = {"start": x, "middle": x - w / 2, "end": x - w}[anchor]
        out.append((txt, x0, y - _ASCENT * fs, x0 + w, y + _DESCENT * fs))
    return out


def _moat_column_px() -> float:
    """Content width of the moat chart's column in report.html: Letter at 96 dpi, minus the
    @page side margins, halved by the two-col table, minus col-l's right padding."""
    html = (_REPO / "backend/app/templates/pdf/report.html").read_text(encoding="utf-8")
    page = re.search(r"size:\s*Letter;\s*margin:\s*([\d.]+)mm\s+([\d.]+)mm", html)
    pad = re.search(r"\.two-col \.col-l\s*\{\s*padding-right:\s*(\d+)px", html)
    assert page and pad, "report.html's page / moat-column CSS changed: re-derive the width"
    side = float(page.group(2)) * 96 / 25.4
    return (8.5 * 96 - 2 * side) / 2 - float(pad.group(1))


# ── 2. the moat radar ────────────────────────────────────────────────────────

_LONG = "Regulatory Licences And Government Permits"
_ONE_WORD = "Interoperability-Certification-Requirements"


def _dims(names):
    return [{"name": n, "score": 7.5 - i, "peer_score": 5.0} for i, n in enumerate(names)]


def test_the_width_estimate_is_never_narrower_than_the_production_font():
    """`_est_text_width` sizes every layout; it must cover DejaVu Sans Bold, the font the
    production image falls back to (only fonts-dejavu-core is installed)."""
    ttlib = pytest.importorskip("fontTools.ttLib")
    mpl = pytest.importorskip("matplotlib")
    path = Path(mpl.get_data_path()) / "fonts/ttf/DejaVuSans-Bold.ttf"
    if not path.exists():
        pytest.skip("DejaVuSans-Bold.ttf not available")
    font = ttlib.TTFont(str(path))
    upm, cmap, hmtx = font["head"].unitsPerEm, font.getBestCmap(), font["hmtx"]
    words = [w for n in PILLAR_ORDER + [_LONG] for w in n.split()] + PILLAR_ORDER + [
        _LONG, "Q4 '26", "125.93B", "1037M", "-100.0%", "WWMM@@##%%&&++", "0123456789"]
    for text in words:
        real = sum(hmtx[cmap[ord(c)]][0] for c in text) / upm * 9.5
        assert pc._est_text_width(text, 9.5) >= real, text


@pytest.mark.parametrize("names", [
    PILLAR_ORDER,
    PILLAR_ORDER + [_LONG],
    PILLAR_ORDER[:3],
    PILLAR_ORDER[:4] + [_ONE_WORD],
    ["A", "B", "C"],
])
def test_no_radar_label_leaves_the_canvas(names):
    svg = pc.moat_radar(_dims(names), size=210, max_score=10.0)
    root, vw, vh = _parse(svg)
    boxes = _text_boxes(root)
    for txt, x0, y0, x1, y1 in boxes:
        assert x0 >= 0 and y0 >= 0 and x1 <= vw and y1 <= vh, (txt, x0, y0, x1, y1, vw, vh)
    # every name is drawn whole, word for word, in order
    drawn = " ".join(t for t, *_ in boxes)
    for n in names:
        assert n in drawn, n
    # the drawn size fits the moat column (the viewBox scales down rather than spill)
    assert float(root.get("width")) <= _moat_column_px()
    assert float(root.get("height")) <= 210


def test_radar_labels_never_overlap_each_other():
    root, _, _ = _parse(pc.moat_radar(_dims(PILLAR_ORDER + [_LONG]), size=210, max_score=10))
    boxes = _text_boxes(root)
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            overlap = min(a[3], b[3]) - max(a[1], b[1]) > 0 and min(a[4], b[4]) - max(a[2], b[2]) > 0
            assert not overlap, (a, b)


def test_the_production_radar_keeps_a_readable_radius():
    """Solving the canvas must not buy the fit by shrinking the plot below the old one."""
    root, _, _ = _parse(pc.moat_radar(_dims(PILLAR_ORDER), size=210, max_score=10))
    outer = list(root.iter(f"{_SVG}polygon"))[3]       # the 100% ring
    pts = [tuple(map(float, p.split(","))) for p in outer.get("points").split()]
    cx = sum(x for x, _ in pts) / len(pts)
    cy = sum(y for _, y in pts) / len(pts)
    radius = max(math.hypot(x - cx, y - cy) for x, y in pts)
    assert radius >= 60, radius        # it was 53


def test_a_non_finite_pillar_score_draws_at_the_centre():
    """The app's `clampedUnit`: NaN is 0, never a full spike (Python's min() kept 100)."""
    svg = pc.moat_radar([{"name": "A", "score": float("nan")}, {"name": "B", "score": 5},
                         {"name": "C", "score": 5}], size=210, max_score=10)
    root, _, _ = _parse(svg)
    comp = [p for p in root.iter(f"{_SVG}polygon") if p.get("fill") == pc.ACCENT][0]
    first = tuple(map(float, comp.get("points").split()[0].split(",")))
    axis = next(iter(root.iter(f"{_SVG}line")))
    assert first == pytest.approx((float(axis.get("x1")), float(axis.get("y1"))), abs=0.11)


def _weasyprint():
    try:
        from app.utils.weasyprint_loader import load_weasyprint
        load_weasyprint()  # never a bare import: it flips Pillow's truncated-image flag
        return True
    except Exception:  # noqa: BLE001 — a missing native lib means "skip", nothing else
        return False


@pytest.mark.skipif(not _weasyprint(), reason="WeasyPrint native libs unavailable on this host")
@pytest.mark.parametrize("names", [PILLAR_ORDER, PILLAR_ORDER + [_LONG]])
def test_a_real_render_prints_every_pillar_name_whole(names):
    """A WeasyPrint render read back with PyMuPDF: the clipped names came back as
    'e Assets' / 'ost Advantage' / 'Network'. Each wrapped line must come back whole, and
    inside the moat column (left of the page's centre line)."""
    fitz = pytest.importorskip("fitz")
    from app.services.pdf_report_service import render_html, render_pdf_bytes

    data = {"symbol": "ORCL", "company_name": "Oracle", "quality_score": 70,
            "moat_competition": {"dimensions": _dims(names)}}
    pdf = render_pdf_bytes(render_html(build_context(data)))
    expected = [ln for n in names for ln in pc._wrap_label(n, pc._RADAR_WRAP_W, pc._RADAR_FONT)]
    doc = fitz.open(stream=pdf, filetype="pdf")
    spans = [(s["text"].strip(), s["bbox"], page.rect.width)
             for page in doc for b in page.get_text("dict")["blocks"]
             for ln in b.get("lines", []) for s in ln["spans"]]
    for line in expected:
        hits = [(bbox, pw) for t, bbox, pw in spans if t == line]
        assert hits, f"{line!r} not printed whole; spans: {[t for t, _, _ in spans][:80]}"
        assert any(bbox[2] <= pw / 2 for bbox, pw in hits), (line, hits)


# ── 3. the shares chart ──────────────────────────────────────────────────────

def _series(millions, labels=None):
    labels = labels or [f"Q{i % 4 + 1} '{24 + i // 4}" for i in range(len(millions))]
    return [{"label": lb, "value": m * 1e6} for lb, m in zip(labels, millions)]


def _y_ticks(svg: str) -> list[str]:
    return re.findall(r'text-anchor="end"[^>]*>([^<]*)</text>', svg)


def _x_labels(svg: str, height: int) -> list[tuple[str, float]]:
    root, _, _ = _parse(svg)
    return [(t.text, float(t.get("x"))) for t in root.iter(f"{_SVG}text")
            if float(t.get("y")) == pytest.approx(height - 4)]


@pytest.mark.parametrize("millions,ticks", [
    ([1000, 1012, 1025, 1037], ["1.00B", "1.02B", "1.04B"]),    # 3.7% dilution
    ([999, 1001], ["1.00B", "1.00B", "1.00B"]),                  # ONE unit off the max
    ([400, 410, 420], ["400M", "410M", "420M"]),
    ([500, 500, 500], ["500M"]),                                 # flat: one tick, not three
    ([5186.0, 5186.5, 5186.2], ["5.19B", "5.19B", "5.19B"]),     # the app shows the same
])
def test_share_ticks_read_like_the_app(millions, ticks):
    svg = pc.axed_line(_series(millions), width=300, height=94, fmt="shares")
    assert _y_ticks(svg) == ticks


def test_share_ticks_sit_at_the_real_low_middle_and_high():
    svg = pc.axed_line(_series([1000, 1012, 1025, 1037]), width=300, height=94, fmt="shares")
    root, _, _ = _parse(svg)
    path = next(p for p in root.iter(f"{_SVG}path"))
    ys = [float(pt.split(",")[1]) for pt in re.findall(r"[\d.]+,[\d.]+", path.get("d"))]
    grid = sorted(float(ln.get("y1")) for ln in root.iter(f"{_SVG}line"))
    assert grid[0] == pytest.approx(min(ys), abs=0.1)        # the highest count
    assert grid[-1] == pytest.approx(max(ys), abs=0.1)       # the lowest count
    assert grid[1] == pytest.approx((min(ys) + max(ys)) / 2, abs=0.1)
    # 15% padding each side, as the app's `sharesBand`
    h = 94 - 10 - 16
    assert grid[0] - 10 == pytest.approx(h * 0.15 / 1.3, abs=0.1)


def test_a_huge_share_count_keeps_its_tick_inside_the_canvas():
    svg = pc.axed_line(_series([125930, 126010]), width=300, height=94, fmt="shares")
    root, _, _ = _parse(svg)
    for t in root.iter(f"{_SVG}text"):
        if t.get("text-anchor") == "end":
            assert float(t.get("x")) - pc._est_text_width(t.text, 7) >= 0, t.text


@pytest.mark.parametrize("fmt", ["num", "shares"])
@pytest.mark.parametrize("n", range(2, 13))
@pytest.mark.parametrize("label", ["Q4 '26", "FY2026 Q4"])
def test_no_x_label_is_cut_at_either_edge(fmt, n, label):
    pts = [{"label": label, "value": (1000 + i) * 1e6} for i in range(n)]
    svg = pc.axed_line(pts, width=300, height=94, fmt=fmt)
    labels = _x_labels(svg, 94)
    assert labels
    for txt, x in labels:
        half = pc._est_text_width(txt, 7) / 2
        assert x - half >= 0 and x + half <= 300, (txt, x)


@pytest.mark.parametrize("n,shown", [
    (2, [0, 1]), (4, [0, 1, 2, 3]), (5, [0, 1, 2, 3, 4]), (6, [1, 3, 5]),
    (7, [0, 2, 4, 6]), (8, [1, 3, 5, 7]), (9, [2, 5, 8]), (10, [0, 3, 6, 9]),
    (11, [1, 4, 7, 10]),
])
def test_the_shares_chart_labels_the_apps_quarters(n, shown):
    labels = [f"P{i}" for i in range(n)]
    svg = pc.axed_line(_series([1000 + i for i in range(n)], labels), width=300, height=94,
                       fmt="shares")
    assert [t for t, _ in _x_labels(svg, 94)] == [f"P{i}" for i in shown]


def test_the_shares_rules_are_still_the_apps():
    src = _swift("Views/Molecules/CapitalAllocationMiniChart.swift")
    fmt = _braced(src, r"private func formatShares\(")
    assert re.search(r"maxShares\s*>=\s*1000\b", fmt)
    assert '"%.2fB"' in fmt and "value / 1000" in fmt and '"%.0fM"' in fmt
    band = _braced(src, r"private var sharesBand\b")
    assert "spread * 0.15" in band and "(lo - 1, hi + 1)" in band
    ticks = _braced(src, r"private var xTickPeriods\b")
    assert re.search(r"guard\s+n\s*>\s*4\b", ticks)
    assert re.search(r"\(Double\(n - 1\) / 3\.0\)\.rounded\(\)", ticks)
    mids = _braced(src, r"private var sharesTicks\b")
    assert "let mid = (lo + hi) / 2" in mids


def test_a_non_finite_share_count_is_dropped_not_drawn():
    pts = _series([1000, 1010]) + [{"label": "Q3 '24", "value": float("nan")}]
    svg = pc.axed_line(pts, width=300, height=94, fmt="shares")
    assert "nan" not in svg.lower() and _y_ticks(svg) == ["1.00B", "1.00B", "1.01B"]


# ── 4. the Growth chart's YoY labels ─────────────────────────────────────────

@pytest.mark.parametrize("p,text", [
    (33.6, "33.6%"), (-0.4, "-0.4%"), (0.3, "0.3%"), (150.2, "150%"), (-150.6, "-151%"),
    (100.0, "100%"), (99.96, "100.0%"), (-99.96, "-100.0%"),
    (0.25, "0.2%"),          # printf's half-to-even on the binary value, as String(format:)
    (-0.05, "-0.1%"), (0.05, "0.1%"),
    (-0.04, "0.0%"), (-0.0, "0.0%"), (0.0, "0.0%"), (0.04, "0.0%"), (-0.4999, "-0.5%"),
])
def test_yoy_labels_read_like_the_app(p, text):
    assert pc._fmt_yoy(p) == text


def test_the_growth_chart_prints_the_app_labels():
    items = [{"label": str(2020 + i), "value": 1e9 * (i + 1), "yoy": y, "sector": None}
             for i, y in enumerate([None, 33.6, -0.4, 0.3, -0.04, 150.2])]
    svg = pc.growth_bars_line(items)
    # The YoY ROW under the bars (2026-12-21 parity): every period, "—" where there is none.
    yoy = re.findall(r'font-size="6.5"[^>]*>([^<]*)</text>', svg)
    assert yoy == ["—", "33.6%", "-0.4%", "0.3%", "0.0%", "150%"]
    assert "+" not in "".join(yoy) and "-0%" not in svg


def test_the_yoy_rule_is_still_the_apps():
    """Whole percent from 100 up, else one decimal, and a rounded -0 shown as 0 (the app
    re-reads its own rounded string and adds 0.0)."""
    src = _swift("Views/Molecules/GrowthChartView.swift")
    fmt = _braced(src, r"func fmtYoY\(")
    shown = _braced(src, r"func shownYoY\(")
    assert "shownYoY(v)" in fmt
    for body in (fmt, shown):
        assert re.search(r"abs\(v\)\s*>=\s*100\b", body)
        assert '"%.0f' in body and '"%.1f' in body
    assert "+ 0.0" in shown


@pytest.mark.parametrize("p, colour", [
    (12.3, "#0F7A3D"), (0.0, "#0F7A3D"), (-0.04, "#0F7A3D"), (-0.0, "#0F7A3D"),
    (-0.06, "#CC1F1F"), (-12.3, "#CC1F1F"), (-150.2, "#CC1F1F"),
])
def test_the_yoy_label_colour_follows_the_printed_sign(p, colour):
    """The app colours the YoY label from the PRINTED value (shownYoY): -0.04 prints "0.0%" in
    green. The PDF label is coloured the same way, not in the line's own colour."""
    assert pc._yoy_label_color(p) == colour
    svg = pc.growth_bars_line([
        {"label": "FY23", "value": 100.0, "yoy": 5.0},
        {"label": "FY24", "value": 101.0, "yoy": p},
    ])
    label = re.search(r'fill="(#[0-9A-F]{6})"[^>]*>' + re.escape(pc._fmt_yoy(p)) + "</text>", svg)
    assert label and label.group(1) == colour


def test_the_yoy_label_colour_matches_the_app_rule():
    src = _swift("Views/Molecules/GrowthChartView.swift")
    labels = _braced(src, r"func yoyPercentageLabels\(")
    assert "shownYoY($0) >= 0 ? AppColors.bullish : AppColors.bearish" in labels
