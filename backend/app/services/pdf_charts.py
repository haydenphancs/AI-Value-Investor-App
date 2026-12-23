"""
Server-side SVG chart helpers for the detailed-analysis PDF.

Every function is a PURE `data -> str` transform that returns an inline ``<svg>``
fragment (no JS, no external refs) so WeasyPrint can rasterize it natively. Each
returns ``""`` on empty/degenerate input so the PDF template can render a graceful
"no data" fallback instead of crashing.

Design tokens are passed in (accent colour, size) so the same helpers can be
themed per persona later. Colours default to the Caydex print palette.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime
from typing import Any, Iterable, Optional

from app.utils.display_score import display_score

logger = logging.getLogger(__name__)

# ── Print palette ─────────────────────────────────────────────────────────────
ACCENT = "#1E40AF"          # deep blue — primary brand accent
INK = "#0F172A"             # slate-900 — body text
MUTED = "#64748B"           # slate-500 — captions
GRID = "#E2E8F0"            # slate-200 — hairlines / gridlines
TRACK = "#EEF2F6"           # gauge / bar track

# Score bands (0-100): blue = strong, amber = mixed, red = weak
_GOOD = "#2563EB"
_AMBER = "#F59E0B"
_RED = "#DC2626"
# The app's text tokens (light hexes, AppTheme.swift): primaryBlue (the growth value row) and
# textMuted (the growth peer row and a missing YoY's "—").
_PRIMARY_BLUE = "#2563EB"
_TEXT_MUTED = "#5F6875"


def band_color(score: float) -> str:
    """Blue / amber / red by score band — the vitals bars (the headline gauge uses
    ``quality_band_color``, the app's bands)."""
    try:
        s = float(score)
    except (TypeError, ValueError, OverflowError):
        return MUTED
    if s >= 70:
        return _GOOD
    if s >= 45:
        return _AMBER
    return _RED


# The headline quality bands, ported from iOS `QualityBand` (Models/TickerReportModels.swift):
# `forScore` switches on the DISPLAYED integer (80... / 65...79 / 48...64 / 33...47 / below),
# and `color` is the band's hue on a card. The PDF prints on white, so each hue is the app's
# LIGHT value: bullish = gain #0F7A3D, neutral = caution #9A6100, alertOrange #C2410C,
# bearish = loss #CC1F1F (Theme/AppTheme.swift).
_QUALITY_BAND_COLORS = {
    "excellent": "#0F7A3D",
    "strong": "#0F7A3D",
    "fair": "#9A6100",
    "weak": "#C2410C",
    "distressed": "#CC1F1F",
}


def quality_band(score: Any) -> Optional[str]:
    """The app's `QualityBand.forScore(displayScore)`: the band of the score as SHOWN (rounded
    half away from zero, ``display_score``), so the number, the label and the arc hue can never
    straddle a cut-off (64.5 shows 65 and is "strong"). None for a score that is not a finite
    number — a 400-digit int included (``display_score`` reaches ``math.isfinite``, which raised
    OverflowError on it)."""
    s = display_score(_finite(score))
    if s is None:
        return None
    if s >= 80:
        return "excellent"
    if s >= 65:
        return "strong"
    if s >= 48:
        return "fair"
    if s >= 33:
        return "weak"
    return "distressed"


def quality_band_color(score: Any) -> str:
    """The headline gauge's arc hue: `QualityBand.color` of the displayed score (MUTED for a
    score that is not a finite number)."""
    band = quality_band(score)
    return _QUALITY_BAND_COLORS[band] if band else MUTED


def _esc(text: Any) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


_NARROW_GLYPHS = frozenset("iljIJ.,:;'|!/")
_WIDE_GLYPHS = frozenset("mwMW%&@#+<=>^~")


def _est_text_width(text: str, font_size: float) -> float:
    """A conservative width (px) for ``text`` at ``font_size``: every per-glyph factor is at
    least the advance of DejaVu Sans Bold — the font the production image falls back to
    (only fonts-dejavu-core is installed) and wider than the Helvetica a Mac renders — so a
    layout sized by it never clips. Overestimating only costs a little whitespace."""
    em = 0.0
    for ch in str(text):
        if ch in _NARROW_GLYPHS:
            em += 0.42
        elif ch in _WIDE_GLYPHS or not ch.isascii():
            em += 1.11
        elif ch.isupper():
            em += 0.86
        else:
            em += 0.72
    return em * font_size


def _nums(values: Iterable[Any]) -> list[float]:
    """The finite real numbers of ``values`` as floats, in order. A bool, a non-number, NaN,
    ±inf and an int past the float range (JSONB numeric decodes to an unbounded Python int;
    ``float(10**400)`` raises OverflowError) are dropped, never drawn and never a crash."""
    out: list[float] = []
    for v in values or []:
        f = _finite(v)
        if f is not None:
            out.append(f)
    return out


def _half_span(lo: float, hi: float) -> float:
    """HALF the spread ``hi - lo``: never overflows for finite floats (``1e308 - -1e308`` is
    inf, ``1e308/2 - -1e308/2`` is not). Halving is exact, so a scale built on it maps every
    ordinary value to the very same position ``(v - lo) / (hi - lo)`` does."""
    return hi / 2 - lo / 2


def _unit(v: float, lo: float, half: float) -> float:
    """``(v - lo) / (hi - lo)`` on ``_half_span``'s half spread. A spread with no positive half
    — flat, or SUB-NORMAL (all values ~5e-324: ``hi/2 - lo/2`` underflows to 0) — puts every
    value on the domain's floor (0.0), never a ZeroDivisionError that fails the whole PDF."""
    if not half > 0:
        return 0.0
    return (v / 2 - lo / 2) / half


# ── Headline score gauge (donut) ──────────────────────────────────────────────
def score_gauge(value: float, size: int = 156) -> str:
    """A donut gauge: light track + accent arc proportional to ``value`` (0-100),
    with the number centred. Arc colour is the app's `ReportScoreGauge` hue: the
    `QualityBand` of the displayed number, the band the headline label names."""
    try:
        raw = float(value)
    except (TypeError, ValueError, OverflowError):
        return ""
    if not math.isfinite(raw):
        return ""
    v = max(0.0, min(100.0, raw))
    cx = cy = size / 2
    stroke = 13
    r = size / 2 - stroke
    circ = 2 * math.pi * r
    dash = circ * v / 100.0
    color = quality_band_color(v)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 {size} {size}">'
        f'<circle cx="{cx}" cy="{cy}" r="{r:.1f}" fill="none" stroke="{TRACK}" '
        f'stroke-width="{stroke}"/>'
        f'<circle cx="{cx}" cy="{cy}" r="{r:.1f}" fill="none" stroke="{color}" '
        f'stroke-width="{stroke}" stroke-linecap="round" '
        f'stroke-dasharray="{dash:.1f} {circ:.1f}" '
        f'transform="rotate(-90 {cx} {cy})"/>'
        f'<text x="{cx}" y="{cy - 2}" text-anchor="middle" dominant-baseline="central" '
        f'font-size="{size*0.30:.0f}" font-weight="800" fill="{INK}" '
        f'font-family="Helvetica, Arial, sans-serif">{display_score(v)}</text>'
        f'<text x="{cx}" y="{cy + size*0.20:.0f}" text-anchor="middle" '
        f'font-size="{size*0.085:.0f}" font-weight="600" fill="{MUTED}" '
        f'font-family="Helvetica, Arial, sans-serif" letter-spacing="1">OUT OF 100</text>'
        f"</svg>"
    )


# ── Price sparkline (line + area) ─────────────────────────────────────────────
def price_sparkline(
    prices: Iterable[Any],
    width: int = 700,
    height: int = 150,
    accent: str = ACCENT,
    event_index: Optional[int] = None,
    up: Optional[bool] = None,
) -> str:
    """``event_index``: position in ``prices`` where the measured move starts — a hollow dot,
    so the lead-in before it never reads as part of the move. ``up``: the PRINTED move's
    direction, for the end dot; None falls back to first vs last plotted point."""
    raw = list(prices or [])
    pts = _nums(raw)
    if len(pts) < 2:
        return ""
    # A dropped point shifts every later position: no marker rather than one on the wrong bar.
    if len(pts) != len(raw) or event_index is None or not 0 <= event_index < len(pts):
        event_index = None
    lo, hi = min(pts), max(pts)
    # Half the spread (`_half_span`): ±1e308 points never make the scale inf (and "nan" ink).
    half = _half_span(lo, hi) or 0.5
    pad_t, pad_b, pad_l, pad_r = 10, 16, 4, 4
    w = width - pad_l - pad_r
    h = height - pad_t - pad_b
    n = len(pts)

    def x(i: int) -> float:
        return pad_l + w * i / (n - 1)

    def y(v: float) -> float:
        return pad_t + h * (1 - _unit(v, lo, half))

    line = " ".join(
        f"{'M' if i == 0 else 'L'}{x(i):.1f},{y(v):.1f}" for i, v in enumerate(pts)
    )
    area = (
        f"M{x(0):.1f},{pad_t + h:.1f} "
        + " ".join(f"L{x(i):.1f},{y(v):.1f}" for i, v in enumerate(pts))
        + f" L{x(n - 1):.1f},{pad_t + h:.1f} Z"
    )
    # a few horizontal gridlines
    grid = "".join(
        f'<line x1="{pad_l}" y1="{pad_t + h*f:.1f}" x2="{pad_l + w}" '
        f'y2="{pad_t + h*f:.1f}" stroke="{GRID}" stroke-width="1"/>'
        for f in (0.0, 0.5, 1.0)
    )
    gid = "sparkfill"
    if up is None:
        up = pts[-1] >= pts[0]
    event_dot = (
        ""
        if event_index is None
        else f'<circle cx="{x(event_index):.1f}" cy="{y(pts[event_index]):.1f}" r="3.2" '
        f'fill="#FFFFFF" stroke="{accent}" stroke-width="1.6"/>'
    )
    end_color = _GOOD if up else _RED
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">'
        f'<defs><linearGradient id="{gid}" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="{accent}" stop-opacity="0.22"/>'
        f'<stop offset="100%" stop-color="{accent}" stop-opacity="0.02"/>'
        f"</linearGradient></defs>"
        f"{grid}"
        f'<path d="{area}" fill="url(#{gid})"/>'
        f'<path d="{line}" fill="none" stroke="{accent}" stroke-width="2.2" '
        f'stroke-linejoin="round" stroke-linecap="round"/>'
        f"{event_dot}"
        f'<circle cx="{x(n-1):.1f}" cy="{y(pts[-1]):.1f}" r="3.4" fill="{end_color}"/>'
        f"</svg>"
    )


# ── Analyst consensus stacked bar ─────────────────────────────────────────────
def analyst_consensus_stacked_bar(
    counts: dict, width: int = 330, height: int = 24
) -> str:
    order = [
        ("strong_buy", "#1E3A8A"),
        ("buy", "#60A5FA"),
        ("hold", "#F59E0B"),
        ("sell", "#F87171"),
        ("strong_sell", "#B91C1C"),
    ]

    if not isinstance(counts, dict):
        return ""

    def g(k: str) -> int:
        try:
            return max(0, int(counts.get(k, 0) or 0))
        except (TypeError, ValueError, OverflowError):     # int(inf) raises OverflowError
            return 0

    total = sum(g(k) for k, _ in order)
    if total <= 0:
        return ""
    clip = "consclip"
    segs = ""
    x = 0.0
    for k, c in order:
        v = g(k)
        if v <= 0:
            continue
        sw = width * v / total
        segs += f'<rect x="{x:.1f}" y="0" width="{sw:.2f}" height="{height}" fill="{c}"/>'
        x += sw
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">'
        f'<defs><clipPath id="{clip}">'
        f'<rect x="0" y="0" width="{width}" height="{height}" rx="6" ry="6"/>'
        f"</clipPath></defs>"
        f'<g clip-path="url(#{clip})">{segs}</g>'
        f"</svg>"
    )


# ── Moat radar ────────────────────────────────────────────────────────────────
# Pillar names wrap like the app's 72pt label frame (ReportMoatRadarChart) and the canvas is
# solved around them, so no name is ever cut at the SVG edge: the five production pillars
# ("Intangible Assets", "Network Effects", ...) used to print as "e Assets" / "Network".
_RADAR_FONT = 9.5
_RADAR_LINE_H = 11.5      # > ascent + descent (≈ 1.17 em): wrapped lines never touch
_RADAR_WRAP_W = 66.0      # a label line wraps past this (≈ 7 em, the app's 72pt frame)
_RADAR_GAP = 7.0          # vertex → label
_RADAR_MARGIN = 4.0       # canvas edge → nearest ink
_RADAR_MAX_WIDTH = 330    # the PDF's moat column is ~346px wide


def _wrap_label(name: str, max_w: float, font_size: float) -> list[str]:
    """Greedy word wrap at ``max_w``; a single word wider than that keeps its own line (a word
    is never broken or truncated)."""
    lines: list[str] = []
    for word in str(name).split():
        if lines and _est_text_width(f"{lines[-1]} {word}", font_size) <= max_w:
            lines[-1] = f"{lines[-1]} {word}"
        else:
            lines.append(word)
    return lines or [str(name)]


def _radar_dims(dimensions: Any) -> list[dict]:
    """The pillars the radar plots: dict rows with a name (a list only — a stored scalar or a
    dict is no pillar list)."""
    if not isinstance(dimensions, list):
        return []
    return [d for d in dimensions if isinstance(d, dict) and d.get("name")]


def _radar_has_peer(dims: list[dict]) -> bool:
    """The PDF draws the peer layer (outline + points) only when some pillar carries a peer
    figure; build_context blanks every one for a moat with no measured pillar (commit 1943256e,
    "the PDF prints no peer figure")."""
    return any(d.get("peer_score") for d in dims)


def _peer_is_placeholder(d: dict) -> bool:
    """iOS `MoatDimension.peerIsPlaceholder`: `peerSource == "baseline"`, the 5.0 midpoint (no
    peer figure at all). The tag decodes with `try?`, so a non-string is nil, never a match."""
    return d.get("peer_source") == "baseline"


def radar_draws_placeholder_peer(dimensions: Any) -> bool:
    """True when ``moat_radar`` draws a HOLLOW peer point: a plottable radar (>= 3 named
    pillars) with a peer layer and a pillar on the 5.0 placeholder. The legend's "Not measured"
    item keys on this, so it never names a point the drawing does not have."""
    dims = _radar_dims(dimensions)
    return len(dims) >= 3 and _radar_has_peer(dims) and any(_peer_is_placeholder(d) for d in dims)


def moat_radar(
    dimensions: list[dict],
    size: int = 300,
    max_score: float = 100.0,
    accent: str = ACCENT,
    peer_color: str = "#94A3B8",
    max_width: int = _RADAR_MAX_WIDTH,
) -> str:
    """``size`` is the chart's height; the canvas is as wide as its labels need, at most
    ``max_width`` (wider only for a name no radius can fit, and then the whole SVG is drawn
    smaller instead of cut). The radius is the largest at which every pillar name fits.

    The peer layer is the app's (`ReportMoatRadarChart`, 2026-12-21 parity): a dashed outline
    with a faint fill only when every peer point is real (`hasPlaceholderPeer`), then one point
    per pillar (`peerDots`) — HOLLOW on the 5.0 placeholder (`peer_source` "baseline"), filled
    on any other tagged peer, none on an untagged one (a report from before 2026-10-28) — drawn
    under the company polygon, as the app's ZStack orders them."""
    dims = _radar_dims(dimensions)
    n = len(dims)
    if n < 3:
        return ""
    angles = [-math.pi / 2 + i * 2 * math.pi / n for i in range(n)]
    labels_lines = [_wrap_label(str(d["name"]), _RADAR_WRAP_W, _RADAR_FONT) for d in dims]
    blocks = [
        (max(_est_text_width(ln, _RADAR_FONT) for ln in lines), len(lines) * _RADAR_LINE_H)
        for lines in labels_lines
    ]

    def placements(R: float) -> list[tuple[float, float, float, float, str]]:
        """Each label's box (x0, y0, x1, y1) relative to the centre, and its anchor: a label
        sits OUTWARD of its vertex, so it can never cross into the plot."""
        out = []
        for a, (bw, bh) in zip(angles, blocks):
            c, s = math.cos(a), math.sin(a)
            px, py = (R + _RADAR_GAP) * c, (R + _RADAR_GAP) * s
            if abs(c) <= 0.3:
                anchor, x0 = "middle", px - bw / 2
            elif c > 0:
                anchor, x0 = "start", px
            else:
                anchor, x0 = "end", px - bw
            if s < -0.5:
                y0 = py - bh
            elif s > 0.5:
                y0 = py
            else:
                y0 = py - bh / 2
            out.append((x0, y0, x0 + bw, y0 + bh, anchor))
        return out

    def extent(R: float) -> tuple[float, float, float, float]:
        xs = [0.0] + [R * math.cos(a) for a in angles]
        ys = [0.0] + [R * math.sin(a) for a in angles]
        for x0, y0, x1, y1, _ in placements(R):
            xs += [x0, x1]
            ys += [y0, y1]
        return min(xs), min(ys), max(xs), max(ys)

    def need(R: float) -> tuple[float, float]:
        x0, y0, x1, y1 = extent(R)
        return x1 - x0 + 2 * _RADAR_MARGIN, y1 - y0 + 2 * _RADAR_MARGIN

    r_min = 20.0
    r_top = max(size / 2.0 - _RADAR_MARGIN, r_min)
    radii = [r_top - 0.5 * k for k in range(int((r_top - r_min) / 0.5) + 1)]
    # The largest radius at which the labels fit the canvas; when a name is too wide for
    # any, the largest that fits the height, and the whole drawing is scaled down below.
    R = next((r for r in radii if need(r)[0] <= max_width and need(r)[1] <= size), None)
    if R is None:
        R = next((r for r in radii if need(r)[1] <= size), r_min)
    min_x, min_y, max_x, max_y = extent(R)
    w_need, h_need = need(R)
    # The canvas holds every label whatever happens: a name no radius can fit widens the
    # viewBox, and the drawn size shrinks to stay inside the column instead of clipping.
    vb_w = max(w_need, float(min(size, max_width)))
    vb_h = max(h_need, float(size))
    scale = min(1.0, max_width / vb_w, size / vb_h)
    cx = (vb_w - (max_x - min_x)) / 2 - min_x
    cy = (vb_h - (max_y - min_y)) / 2 - min_y

    def at(angle: float, rad: float) -> tuple[float, float]:
        return cx + rad * math.cos(angle), cy + rad * math.sin(angle)

    def unit(d: dict, key: str) -> float:
        """0...1, and 0 for a value that is not a finite number (the app's `clampedUnit`) — a
        400-digit JSONB score (OverflowError) included, never a failed PDF."""
        try:
            raw = float(d.get(key, 0) or 0)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        if not math.isfinite(raw) or max_score <= 0:
            return 0.0
        return max(0.0, min(max_score, raw)) / max_score

    rings = ""
    for frac in (0.25, 0.5, 0.75, 1.0):
        poly = " ".join(
            f"{cx + R*frac*math.cos(a):.1f},{cy + R*frac*math.sin(a):.1f}"
            for a in angles
        )
        rings += f'<polygon points="{poly}" fill="none" stroke="{GRID}" stroke-width="1"/>'

    axes = ""
    for a in angles:
        ax, ay = at(a, R)
        axes += (
            f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{ax:.1f}" y2="{ay:.1f}" '
            f'stroke="{GRID}" stroke-width="1"/>'
        )

    def poly_for(key: str) -> str:
        out = []
        for d, a in zip(dims, angles):
            px, py = at(a, R * unit(d, key))
            out.append(f"{px:.1f},{py:.1f}")
        return " ".join(out)

    has_peer = _radar_has_peer(dims)
    # `hasPlaceholderPeer`: one placeholder point and a shaded peer area would imply a measured
    # average, so the fill goes (the app's `textMuted.opacity(0.08)` otherwise).
    has_placeholder = any(_peer_is_placeholder(d) for d in dims)
    peer_fill = (
        'fill="none"' if has_placeholder else f'fill="{MUTED}" fill-opacity="0.08"'
    )
    peer_poly = (
        f'<polygon points="{poly_for("peer_score")}" {peer_fill} '
        f'stroke="{peer_color}" stroke-width="1" stroke-dasharray="4 3"/>'
        if has_peer
        else ""
    )
    # `peerDots`: a 6pt ring (1pt stroke inside it, so r 2.5 + half the stroke = 3) on the
    # placeholder, a 4pt filled point on any other TAGGED peer, nothing on an untagged one.
    # The ring is white-filled so the dashed outline does not run through it on paper.
    peer_dots = ""
    if has_peer:
        for d, a in zip(dims, angles):
            px, py = at(a, R * unit(d, "peer_score"))
            if _peer_is_placeholder(d):
                peer_dots += (
                    f'<circle class="peer-placeholder" cx="{px:.1f}" cy="{py:.1f}" r="2.5" '
                    f'fill="#FFFFFF" stroke="{peer_color}" stroke-width="1"/>'
                )
            elif isinstance(d.get("peer_source"), str):
                peer_dots += (
                    f'<circle class="peer-point" cx="{px:.1f}" cy="{py:.1f}" r="2" '
                    f'fill="{peer_color}"/>'
                )
    comp_poly = (
        f'<polygon points="{poly_for("score")}" fill="{accent}" fill-opacity="0.18" '
        f'stroke="{accent}" stroke-width="2"/>'
    )

    dots = ""
    labels = ""
    for d, a, lines, (x0, y0, x1, _y1, anchor) in zip(
        dims, angles, labels_lines, placements(R)
    ):
        dx, dy = at(a, R * unit(d, "score"))
        dots += f'<circle cx="{dx:.1f}" cy="{dy:.1f}" r="2.6" fill="{accent}"/>'
        tx = cx + {"start": x0, "end": x1, "middle": (x0 + x1) / 2}[anchor]
        for k, line in enumerate(lines):
            # Baseline one ascent (0.93 em) into its line box, so the glyphs' whole height
            # (ascent + 0.24 em descent) lies inside the box the layout reserved.
            ty = cy + y0 + k * _RADAR_LINE_H + 0.93 * _RADAR_FONT
            labels += (
                f'<text x="{tx:.1f}" y="{ty:.1f}" text-anchor="{anchor}" '
                f'font-size="{_RADAR_FONT}" font-weight="600" '
                f'fill="{MUTED}" font-family="Helvetica, Arial, sans-serif">'
                f"{_esc(line)}</text>"
            )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{vb_w * scale:.0f}" '
        f'height="{vb_h * scale:.0f}" viewBox="0 0 {vb_w:.1f} {vb_h:.1f}">'
        f"{rings}{axes}{peer_poly}{peer_dots}{comp_poly}{dots}{labels}"
        f"</svg>"
    )


# ── Earnings timeline (actuals → forecast bars) ───────────────────────────────
# The app's EPS line colour: `AppColors.accentYellow`, its LIGHT value (the PDF prints on white).
EPS_COLOR = "#8F6100"
# The YoY chip inks (`RevenueProjection.yoyChipColor`: bullish / bearish / textMuted, light hexes,
# the same three the template's `tone_color` prints in the forecast table).
_CHIP_INK = {"up": "#0F7A3D", "down": "#CC1F1F", "muted": MUTED}
_EPS_MODES = ("timeline", "legacy")


def _finite(v: Any) -> Optional[float]:
    """A finite real number (never a bool) as float, else None — an int past the float range
    (``10**400``: ``float()`` raises OverflowError) included, so one huge JSONB number never
    fails the whole PDF."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return f if math.isfinite(f) else None


def _median(vals: list[float]) -> float:
    s = sorted(vals)
    n = len(s)
    if n == 0:
        return 0.0
    return s[n // 2] if n % 2 == 1 else (s[n // 2 - 1] + s[n // 2]) / 2


def bars_actuals_forecast(
    items: list[dict],
    width: int = 700,
    height: int = 150,
    accent: str = ACCENT,
    forecast_color: str = "#93C5FD",
    *,
    eps_mode: Optional[str] = None,
    eps_color: str = EPS_COLOR,
) -> str:
    """Vertical bars; actuals solid accent, forecast lighter. Each item:
    {label, value, is_forecast, value_label?}.

    ``eps_mode`` adds the app's EPS line over the revenue bars (2026-12-21 parity), reading
    each item's ``eps`` (a number, else no point), ``eps_shown`` (default True; False = no
    point, the line BREAKS there and is never bridged), ``yoy_text`` / ``yoy_tone`` (the
    revenue YoY chip above the value label) and, in "legacy" mode, ``eps_label`` /
    ``eps_yoy_text`` / ``eps_yoy_tone`` (the labels under each EPS point):

    - "timeline": iOS `EarningsTimelineChart` (a report with `annual_timeline`) — EPS scaled
      into the revenue domain on a ROBUST reference (a lone year past 8x the median |EPS| is
      capped and pinned to the band edge), one shared zero baseline, a revenue+EPS domain with
      15% headroom, bars coloured by forecast only.
    - "legacy": iOS `ReportForecastChart` (an older report's curated `projections`) — EPS on
      `maxAbsRevenue * 0.70 / maxAbsEPS` with no cap and no clamp, every point joined, its
      label + YoY chip UNDER each point (the scale is padded downward until each block ends
      above the year labels: ``_legacy_label_floor``).

    No price line: the app's share-price overlay is market price data the PDF never prints."""
    if eps_mode is not None:
        if eps_mode not in _EPS_MODES:
            raise ValueError(f"bars_actuals_forecast: unknown eps_mode {eps_mode!r}")
        return _bars_with_eps(items, width, height, accent, eps_color, eps_mode)
    rows = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        # A finite number only: NaN / ±inf / a 400-digit int is no bar (it drew "nan" geometry
        # or failed the PDF with an OverflowError).
        v = _finite(it.get("value"))
        if v is None:
            continue
        rows.append(
            (str(it.get("label", "")), v, bool(it.get("is_forecast")),
             str(it.get("value_label") or ""))
        )
    if len(rows) < 2:
        return ""
    # Sign-aware domain anchored on zero so a loss year (negative EPS/revenue)
    # draws a real downward bar instead of a broken negative-height rect, and an
    # all-negative series still charts (mirrors the iOS GrowthChartView fix).
    vals = [v for _, v, _, _ in rows]
    lo = min(min(vals), 0.0)
    hi = max(max(vals), 0.0)
    if hi == lo:
        hi = lo + 1.0
    half = _half_span(lo, hi)        # ±1e308 bars: hi - lo is inf, its half is not
    pad_t, pad_b, pad_l, pad_r = 18, 20, 6, 6
    w = width - pad_l - pad_r
    h = height - pad_t - pad_b
    n = len(rows)
    slot = w / n
    bw = min(slot * 0.62, 46)

    def _y_of(val: float) -> float:
        return pad_t + h * (1 - _unit(val, lo, half))

    base_y = _y_of(0.0)
    out = ""
    for i, (lbl, v, fc, vlabel) in enumerate(rows):
        cx = pad_l + slot * (i + 0.5)
        yv = _y_of(v)
        # Bar spans between the value and the zero baseline (downward for losses).
        bar_top = min(yv, base_y)
        bar_h = max(abs(yv - base_y), 0.6)
        color = (forecast_color if fc else accent) if v >= 0 else _RED
        out += (
            f'<rect x="{cx - bw/2:.1f}" y="{bar_top:.1f}" width="{bw:.1f}" height="{bar_h:.1f}" '
            f'rx="2" fill="{color}"/>'
        )
        if vlabel:
            out += (
                f'<text x="{cx:.1f}" y="{bar_top - 4:.1f}" text-anchor="middle" font-size="8" '
                f'font-weight="700" fill="{INK}" '
                f'font-family="Helvetica, Arial, sans-serif">{_esc(vlabel)}</text>'
            )
        out += (
            f'<text x="{cx:.1f}" y="{height - 6:.1f}" text-anchor="middle" font-size="8" '
            f'fill="{MUTED}" font-family="Helvetica, Arial, sans-serif">{_esc(lbl)}</text>'
        )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">{out}</svg>'
    )


_TL_SIDE = 10.0       # `sidePad`
_TL_TOP = 26.0        # headroom for the two-line (chip + value) block over the tallest bar
# The year-label strip under the plot (the app's 24pt at 11pt type; 16 let a loss bar's value
# line touch the year under it). The forecast chart's height grows with it (build_context: 174).
_TL_STRIP = 20.0
_TL_LINE = 9.5        # one 8px label line
_TL_GAP = 3.0         # `labelGap`: bar edge -> label block
_TL_FONT = 8
_TL_MAX_BAR = 34.0    # the app's 68pt column x 0.5
_TL_TEXT = "#4B5563"  # `AppColors.textSecondary` (light): the value and year labels


def _legacy_label_room(lines: int, dot_r: float) -> float:
    """Pixels from a legacy EPS point's centre to the bottom of its label block (``lines`` text
    lines hung under the dot, as drawn in ``_bars_with_eps``), plus half a point of air."""
    return dot_r + 4 + 0.93 * _TL_FONT + (lines - 1) * _TL_LINE + 0.24 * _TL_FONT + 0.5


def _legacy_label_floor(
    rows: list[dict], factor: float, d_min: float, d_max: float, plot_h: float, dot_r: float,
) -> float:
    """The legacy chart's domain floor, padded so every EPS label block fits INSIDE the plot.

    `ReportForecastChart` hangs the EPS label and its YoY chip under each point. A low point (a
    small or zero EPS beside a big one, or the deepest loss) printed that block over the year
    labels and pushed the chip past the chart's bottom edge, so the figure was silently lost.
    The block keeps the app's place and order; the scale is padded DOWNWARD instead (bars keep
    their zero, the top is untouched). Each point needs ``(v - floor) / (d_max - floor) * plot_h
    >= room``, i.e. ``floor <= v - room * (d_max - v) / (plot_h - room)``; that bound only grows
    as the floor drops, so the lowest bound serves every point."""
    floor = d_min
    for r in rows:
        lines = bool(r["eps_label"]) + bool(r["eps_chip"])
        if not r["drawn"] or not lines:
            continue
        room = _legacy_label_room(lines, dot_r)
        if room >= plot_h:
            logger.warning(
                "pdf_charts: legacy EPS labels cannot fit a %.1fpx plot (need %.1fpx); "
                "scale left unpadded", plot_h, room)
            return d_min
        v = r["eps"] * factor
        floor = min(floor, v - room * (d_max - v) / (plot_h - room))
    if floor < d_min and not math.isfinite(d_max - floor):
        logger.warning(
            "pdf_charts: legacy EPS label padding not finite (%s..%s); scale left unpadded",
            floor, d_max)
        return d_min
    return floor


def _bars_with_eps(
    items: Any, width: int, height: int, accent: str, eps_color: str, mode: str,
) -> str:
    """``bars_actuals_forecast`` with the app's EPS line (see its docstring for ``mode``)."""
    rows: list[dict] = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        rev = _finite(it.get("value"))
        if rev is None:
            continue
        eps = _finite(it.get("eps"))
        rows.append({
            "label": str(it.get("label") if it.get("label") is not None else ""),
            "rev": rev,
            "fc": it.get("is_forecast") is True,
            "vlabel": it.get("value_label") if isinstance(it.get("value_label"), str) else "",
            "eps": eps,
            # `hasEPS` (the timeline's "N/A" year): no point, and the line breaks over it.
            "drawn": eps is not None and it.get("eps_shown", True) is not False,
            "chip": it.get("yoy_text") if isinstance(it.get("yoy_text"), str) else "",
            "chip_ink": _CHIP_INK.get(it.get("yoy_tone"), MUTED),
            "eps_label": it.get("eps_label") if isinstance(it.get("eps_label"), str) else "",
            "eps_chip": it.get("eps_yoy_text") if isinstance(it.get("eps_yoy_text"), str) else "",
            "eps_chip_ink": _CHIP_INK.get(it.get("eps_yoy_tone"), MUTED),
        })
    n = len(rows)
    if n == 0:
        return ""
    timeline = mode == "timeline"

    # The EPS scale. Magnitudes floored at 1 (`maxAbsRevenue` / `maxAbsEPS`); every column's
    # EPS counts, a "N/A" year's stored 0.0 included, exactly as the app's `points` do.
    max_abs_rev = max(max(abs(r["rev"]) for r in rows), 1.0)
    eps_abs = [abs(r["eps"]) for r in rows if r["eps"] is not None]
    max_abs_eps = max(max(eps_abs, default=1.0), 1.0)
    if timeline:
        # `robustMaxEPS`: a lone extreme year past 8x the median non-zero |EPS| is capped (and
        # pinned to the band edge below) instead of flattening every other year.
        med = _median([e for e in eps_abs if e > 0])
        ref = max(min(max_abs_eps, med * 8) if med > 0 else max_abs_eps, 1.0)
    else:
        ref = max_abs_eps
    factor = (max_abs_rev * 0.70) / ref

    # `valueDomain`: revenue always; an EPS point only inside the normal extent (a capped
    # outlier never stretches the domain). Zero always in, 15% headroom on a populated side.
    extent = max_abs_rev * 0.70
    vals = [r["rev"] for r in rows]
    for r in rows:
        if r["eps"] is None:
            continue
        scaled = r["eps"] * factor
        if not timeline and r["drawn"]:
            vals.append(scaled)
        elif timeline and abs(scaled) <= extent:
            vals.append(scaled)
    raw_max = max(max(vals), 0.0)
    raw_min = min(min(vals), 0.0)
    span = max(raw_max - raw_min, 0.0001)
    d_max = raw_max + span * 0.15
    d_min = raw_min - span * 0.15 if raw_min < 0 else 0.0
    if not math.isfinite(d_max - d_min) or d_max <= d_min:
        logger.warning(
            "pdf_charts: earnings timeline skipped, value domain not finite (%s..%s)",
            d_min, d_max)
        return ""

    plot_h = height - _TL_TOP - _TL_STRIP
    plot_bottom = _TL_TOP + plot_h
    dot_r = 3.0 if timeline else 3.5
    if not timeline:
        d_min = _legacy_label_floor(rows, factor, d_min, d_max, plot_h, dot_r)
    col_w = (width - 2 * _TL_SIDE) / n
    bar_w = min(col_w * (0.5 if timeline else 0.4), _TL_MAX_BAR)

    def cx(i: int) -> float:
        return _TL_SIDE + (i + 0.5) * col_w

    def y_for(v: float) -> float:
        return plot_bottom - (v - d_min) / (d_max - d_min) * plot_h

    def eps_y(e: float) -> float:
        y = y_for(e * factor)
        # The timeline CLAMPS a point into the band (a capped outlier pins to the edge).
        return min(max(y, _TL_TOP + 2), plot_bottom - 2) if timeline else y

    zero_y = y_for(0.0)
    font = (f'font-size="{_TL_FONT}" font-family="Helvetica, Arial, sans-serif" '
            f'text-anchor="middle"')
    parts: list[str] = []
    if timeline and d_min < 0:
        # The shared zero baseline, only when something dips below it.
        parts.append(
            f'<line class="zero-baseline" x1="{_TL_SIDE:.1f}" y1="{zero_y:.1f}" '
            f'x2="{width - _TL_SIDE:.1f}" y2="{zero_y:.1f}" stroke="{MUTED}" '
            f'stroke-opacity="0.25" stroke-width="1"/>'
        )
    for i, r in enumerate(rows):
        v_y = y_for(r["rev"])
        top, bottom = min(v_y, zero_y), max(v_y, zero_y)
        h = max(bottom - top, 1.0)
        # Coloured by forecast only (the app draws a loss year blue, below the baseline).
        opacity = (' fill-opacity="0.5"' if timeline else ' fill-opacity="0.6"') if r["fc"] else ""
        parts.append(
            f'<rect class="rev-bar" x="{cx(i) - bar_w / 2:.1f}" y="{top:.1f}" '
            f'width="{bar_w:.1f}" height="{h:.1f}" rx="3" fill="{accent}"{opacity}/>'
        )
        # The chip + value block. The timeline keeps the chip's line even when blank (the
        # value labels stay aligned) and puts a negative bar's block UNDER it; the legacy chart
        # annotates the top of every bar and drops a missing chip.
        if timeline and r["rev"] < 0:
            chip_y = bottom + _TL_GAP + 0.93 * _TL_FONT
            value_y = chip_y + _TL_LINE
        else:
            value_y = top - _TL_GAP - 0.24 * _TL_FONT
            chip_y = value_y - _TL_LINE
        if r["chip"]:
            parts.append(f'<text class="rev-chip" x="{cx(i):.1f}" y="{chip_y:.1f}" {font} '
                         f'font-weight="700" fill="{r["chip_ink"]}">{_esc(r["chip"])}</text>')
        if r["vlabel"]:
            parts.append(f'<text class="rev-value" x="{cx(i):.1f}" y="{value_y:.1f}" {font} '
                         f'fill="{_TL_TEXT}">{_esc(r["vlabel"])}</text>')
        if r["label"]:
            parts.append(f'<text class="x-label" x="{cx(i):.1f}" y="{height - 5:.1f}" {font} '
                         f'fill="{_TL_TEXT}">{_esc(r["label"])}</text>')

    # The EPS line: a "N/A" year (or a point that is not a number) lifts the pen, so the line
    # BREAKS over it and never dips to a false zero or bridges the gap.
    segments: list[str] = []
    pen_down = False
    for i, r in enumerate(rows):
        if not r["drawn"]:
            pen_down = False
            continue
        segments.append(f"{'L' if pen_down else 'M'}{cx(i):.1f},{eps_y(r['eps']):.1f}")
        pen_down = True
    if segments:
        parts.append(
            f'<path class="eps-line" d="{" ".join(segments)}" fill="none" stroke="{eps_color}" '
            f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
        )
    for i, r in enumerate(rows):
        if not r["drawn"]:
            continue
        y = eps_y(r["eps"])
        parts.append(f'<circle class="eps-dot" cx="{cx(i):.1f}" cy="{y:.1f}" r="{dot_r}" '
                     f'fill="{eps_color}"/>')
        if not timeline:
            # `ReportForecastChart`: the EPS label, then its YoY chip, under each point.
            label_y = y + dot_r + 4 + 0.93 * _TL_FONT
            if r["eps_label"]:
                parts.append(f'<text class="eps-value" x="{cx(i):.1f}" y="{label_y:.1f}" {font} '
                             f'fill="{eps_color}">{_esc(r["eps_label"])}</text>')
                label_y += _TL_LINE
            if r["eps_chip"]:
                parts.append(f'<text class="eps-chip" x="{cx(i):.1f}" y="{label_y:.1f}" {font} '
                             f'fill="{r["eps_chip_ink"]}">{_esc(r["eps_chip"])}</text>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">{"".join(parts)}</svg>'
    )


# ── Growth: sign-aware bars + YoY% line + dashed sector line ───────────────────
def _fmt_yoy(p: float) -> str:
    """iOS `GrowthChartView.fmtYoY`: no "+", whole percent from 100% up, else one decimal
    ("33.6%", "-0.4%", "150%"). A value that ROUNDS to zero prints "0.0%", never "-0.0%":
    -0.04 is no decline at the shown precision (the app normalises the same way)."""
    s = f"{p:.0f}" if abs(p) >= 100 else f"{p:.1f}"
    if s.startswith("-") and float(s) == 0:
        s = s[1:]
    return f"{s}%"


def _yoy_label_color(p: float) -> str:
    """iOS `GrowthChartView.yoyPercentageLabels`: the label is gain-green when the PRINTED value
    is not negative, loss-red otherwise (light hexes, as `_QUALITY_BAND_COLORS`). The sign is
    read from ``_fmt_yoy``'s text, so -0.04 (printed "0.0%") is green, like the app's shownYoY."""
    return "#CC1F1F" if _fmt_yoy(p).startswith("-") else "#0F7A3D"


def _compact_scaled(v: float) -> str:
    """iOS `CompactNumberFormat.scaled`: whole units from 10 ("%.0f", printf's rounding), else
    one decimal rounded half AWAY from zero (`(v * 10).rounded() / 10`), never a trailing ".0"."""
    if v >= 10:
        return "%.0f" % v
    tenths = display_score(v * 10)
    one = (tenths or 0) / 10
    return "%.0f" % one if one == float(display_score(one) or 0) else "%.1f" % one


def compact_number(value: Any) -> str:
    """iOS `CompactNumberFormat.string` (Core/Utilities/CompactNumberFormat.swift): "1.2B",
    "847M", "9.5K", "-3.4B", "0" — T/B/M/K tiers on the magnitude, the sign in front; "—" for
    anything that is not a finite number (a bool, a string, NaN, ±inf).

    2026-12-22 (GROWTH-I-7, the app's `roundsToNextTier`): a value that ROUNDS (half away from
    zero, Swift's `.rounded()`) to 1,000 of the unit below takes the next tier — 999.6e6 → "1B",
    999.7e3 → "1M", 999.6 → "1K", never "1000M" / "1000K" / "1000". T is the top tier and keeps
    "1000T"; 999.4e6 stays "999M"."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    try:
        v = float(value)
    except OverflowError:
        return "—"
    if not math.isfinite(v):
        return "—"
    mag = abs(v)
    sign = "-" if v < 0 else ""
    # (tier divisor, the unit below it, suffix): the app's four `if` arms, in its order.
    for div, below, unit in ((1e12, 1e9, "T"), (1e9, 1e6, "B"), (1e6, 1e3, "M"), (1e3, 1.0, "K")):
        if mag >= div or (display_score(mag / below) or 0) >= 1000:
            return sign + _compact_scaled(mag / div) + unit
    return sign + _compact_scaled(mag)


def growth_value_label(number: Any) -> str:
    """iOS `GrowthChartView.formatLargeNumber`, the value row under each bar: "0" for an exact
    zero; below 1,000 (a per-share figure) cents rounded half away from zero first ("0.02",
    never "-0.00"); else `compact_number` ("366B"). No currency sign, as the app's row."""
    if isinstance(number, bool) or not isinstance(number, (int, float)):
        return "—"
    try:
        n = float(number)
    except OverflowError:
        return "—"
    if not math.isfinite(n):
        return "—"
    if n == 0:
        return "0"
    if abs(n) < 1000:
        cents = (display_score(n * 100) or 0) / 100
        return "%.2f" % (0.0 if cents == 0 else cents)
    return compact_number(n)


# iOS `GrowthChartView` (2026-12-22, GROWTH-I-7 review): the bar domain's headroom, the plot
# height and the smallest gap between two y-axis labels. The spacing test runs on the app's own
# numbers, so the PDF keeps exactly the app's tick VALUES at its own plot height.
_GROWTH_HEADROOM = 1.15
_GROWTH_APP_CHART_HEIGHT = 220.0
_GROWTH_APP_MIN_TICK_SPACING = 24.0


def _growth_snap_to_label(value: float, toward_zero: bool) -> float:
    """iOS `GrowthChartView.snapToLabel`: ``value`` rounded (toward zero, else to the nearest
    with halves away from zero) to the precision `formatLargeNumber` prints it at, so a tick IS
    the number its label shows: the cent below 1,000; else, by CompactNumberFormat's unit
    (K/M/B/T), one decimal while the scaled value is below 10 and whole units from 10."""
    if not math.isfinite(value):
        return value

    def rounded(x: float) -> float:
        return float(math.trunc(x)) if toward_zero else float(display_score(x) or 0)

    magnitude = abs(value)
    if magnitude < 1000:
        return rounded(value * 100) / 100
    if magnitude >= 1e12:
        unit = 1e12
    elif magnitude >= 1e9:
        unit = 1e9
    elif magnitude >= 1e6:
        unit = 1e6
    else:
        unit = 1e3
    step = unit if magnitude / unit >= 10 else unit / 10
    return rounded(value / step) * step


def _growth_y_ticks(values: list[float], lo: float, hi: float) -> list[float]:
    """iOS `GrowthChartView.yTicks`, top → bottom: ONE list for the gridlines and the labels.
    Always 0; each domain end snapped TOWARD zero (and clamped inside the domain); the interior
    thirds of each side snapped to the nearest printable value; a candidate is kept only where
    it clears every tick already kept by the app's 24 pt on its 220 pt plot. An all-zero series
    (or a span that is not a positive finite number) labels only its baseline."""
    if all(v == 0 for v in values):
        return [0.0]
    span = hi - lo
    if not (span > 0 and math.isfinite(span)):
        return [0.0]
    snap = _growth_snap_to_label
    ticks: list[float] = [0.0]
    candidates: list[float] = []
    if hi > 0:
        candidates.append(min(snap(hi, True), hi))
    if lo < 0:
        candidates.append(max(snap(lo, True), lo))
    if hi > 0:
        candidates += [snap(2 * hi / 3, False), snap(hi / 3, False)]
    if lo < 0:
        candidates += [snap(lo / 3, False), snap(2 * lo / 3, False)]
    for c in candidates:
        if not (math.isfinite(c) and lo <= c <= hi):
            continue
        if all(abs(k - c) / span * _GROWTH_APP_CHART_HEIGHT >= _GROWTH_APP_MIN_TICK_SPACING
               for k in ticks):
            ticks.append(c)
    return sorted(ticks, reverse=True)


def _growth_axis_label(tick: float, value_fmt: str, prefix: str) -> str:
    """The app's y-axis label (`tick == 0 ? "0" : formatLargeNumber(tick)`), behind the PDF's
    money prefix with the sign first: "$4.3T", "TWD 1.5T", "-$1.2B", "$0"."""
    text = "0" if tick == 0 else growth_value_label(tick)
    pre = prefix if value_fmt == "money" else ""
    return "-" + pre + text[1:] if text.startswith("-") else pre + text


def growth_bars_line(
    items: list[dict],
    *,
    width: int = 700,
    height: int = 184,
    bar_color: str = ACCENT,
    yoy_color: str = "#F59E0B",
    sector_color: str = MUTED,
    value_fmt: str = "money",
    prefix: str = "$",
) -> str:
    """Combined growth chart for the PDF — mirrors the app's Growth card.

    Absolute-value BARS (sign-aware: a loss period draws RED and downward from a
    visible zero baseline, and an all-negative series still charts) plus a YoY%
    overlay line and a dashed sector-average line — both BROKEN at periods whose
    value is "not meaningful" (None) instead of bridging a fabricated point. The
    % lines are normalized into a band (no second axis) like the app overlay.
    ``items``: ``{label, value, yoy, sector}`` (value finite float; yoy/sector
    Optional). ``prefix`` is the money prefix of the value axis (``money_prefix``: "TWD " for a
    TWD filer). Returns "" when there are < 2 charted periods.

    Under the bars, the app's four label rows (`GrowthChartView`, 2026-12-21 parity): EVERY
    period (the app scrolls past six columns, it never thins them), the bar's value
    (`growth_value_label`), its YoY ("—" muted when there is none) and the peer average
    ("—" when none). The YoY figures live in that row, never over the line's points."""
    # `_finite`: a 400-digit int (OverflowError in `float()`), NaN or ±inf is no figure.
    rows: list[tuple[str, float, "float | None", "float | None"]] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        v = _finite(it.get("value"))
        if v is None:
            continue
        rows.append(
            (str(it.get("label", "")), v, _finite(it.get("yoy")), _finite(it.get("sector")))
        )
    if len(rows) < 2:
        return ""

    # iOS `GrowthChartView.yDomain`: 15% headroom on each side of zero, then an all-zero
    # series gets a 0...1 band.
    vals = [v for _, v, _, _ in rows]
    lo = min(min(vals), 0.0)
    hi = max(max(vals), 0.0)
    if hi > 0:
        hi *= _GROWTH_HEADROOM
    if lo < 0:
        lo *= _GROWTH_HEADROOM
    if lo == hi:
        hi = lo + 1.0
    if not (math.isfinite(lo) and math.isfinite(hi)):
        # A bar past ~1.56e308: the 15% headroom overflows, so no axis can hold it. No chart
        # (the template's "unavailable" line), never "nan" geometry or an inf tick.
        logger.warning("pdf_charts: growth chart skipped, value axis not finite (%s..%s)", lo, hi)
        return ""
    rng_half = _half_span(lo, hi)

    # Four label rows under the plot (period, value, YoY, peer average), 11px each.
    pad_t, pad_b, pad_l, pad_r = 16, 50, _axis_pad(42, value_fmt, prefix), 8
    w = width - pad_l - pad_r
    h = height - pad_t - pad_b
    n = len(rows)
    slot = w / n
    bw = min(slot * 0.5, 30)

    def cx(i: int) -> float:
        return pad_l + slot * (i + 0.5)

    def vy(val: float) -> float:
        return pad_t + h * (1 - _unit(val, lo, rng_half))

    base_y = vy(0.0)
    parts: list[str] = []

    # Value gridlines + left-axis ticks: the app's `yTicks`, each label on its own gridline.
    for tv in _growth_y_ticks(vals, lo, hi):
        gy = vy(tv)
        parts.append(
            f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + w}" y2="{gy:.1f}" '
            f'stroke="{GRID}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{pad_l - 4}" y="{gy + 3:.1f}" text-anchor="end" font-size="7" '
            f'fill="{MUTED}" font-family="Helvetica, Arial, sans-serif">'
            f'{_esc(_growth_axis_label(tv, value_fmt, prefix))}</text>'
        )

    # Bars (sign-aware: red & downward for losses).
    for i, (_, v, _, _) in enumerate(rows):
        yv = vy(v)
        bar_top = min(yv, base_y)
        bar_h = max(abs(yv - base_y), 0.6)
        col = bar_color if v >= 0 else _RED
        parts.append(
            f'<rect x="{cx(i) - bw / 2:.1f}" y="{bar_top:.1f}" width="{bw:.1f}" '
            f'height="{bar_h:.1f}" rx="2" fill="{col}" opacity="0.85"/>'
        )

    # % overlay lines, normalized into a band (no second axis — like the app).
    pcts = [p for _, _, y, s in rows for p in (y, s) if p is not None]
    if pcts:
        plo, phi = min(pcts), max(pcts)
        # HALF the band's spread (`_half_span`): `phi - plo` overflows for ±1e308. A flat
        # series used `phi = plo + 1.0`, which does not move a float of 1e16 or more, so py()
        # divided by zero and the whole PDF failed (two years of YoY 1e17). Now a flat (or
        # sub-normal) band has no positive half and `_unit` puts every point on the band's
        # floor, as the +1.0 did for ordinary values.
        p_half = _half_span(plo, phi)
        band_top = pad_t + h * 0.12
        band_bot = pad_t + h * 0.88

        def py(p: float) -> float:
            return band_bot - _unit(p, plo, p_half) * (band_bot - band_top)

        def overlay(idx: int, color: str, dashed: bool, label_pts: bool) -> None:
            run: list[tuple[float, float]] = []

            def flush() -> None:
                if len(run) >= 2:
                    d = " ".join(
                        f"{'M' if k == 0 else 'L'}{x:.1f},{yv:.1f}"
                        for k, (x, yv) in enumerate(run)
                    )
                    dash = ' stroke-dasharray="5,3"' if dashed else ""
                    parts.append(
                        f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.8" '
                        f'stroke-linejoin="round" stroke-linecap="round"{dash}/>'
                    )
                run.clear()

            for i, row in enumerate(rows):
                p = row[idx]
                if p is None:
                    flush()
                    continue
                x, yv = cx(i), py(p)
                run.append((x, yv))
                parts.append(f'<circle cx="{x:.1f}" cy="{yv:.1f}" r="2" fill="{color}"/>')
                if label_pts:
                    parts.append(
                        f'<text x="{x:.1f}" y="{yv - 4:.1f}" text-anchor="middle" font-size="6.5" '
                        f'font-weight="700" fill="{_yoy_label_color(p)}" '
                        f'font-family="Helvetica, Arial, sans-serif">{_fmt_yoy(p)}</text>'
                    )
            flush()

        overlay(3, sector_color, True, False)   # sector dashed line (behind)
        overlay(2, yoy_color, False, False)      # YoY solid line (front); figures in the row

    # The app's label rows, one column per bar, none thinned. A narrow slot (more than ~19
    # periods) takes a smaller type so neighbours never overlap.
    small = slot < 34
    fs, yoy_fs = ("6", "5.5") if small else ("7", "6.5")
    row_top = pad_t + h
    font = 'font-family="Helvetica, Arial, sans-serif"'
    for i, (lbl, v, yoy, sector) in enumerate(rows):
        x = cx(i)
        if lbl:
            parts.append(
                f'<text x="{x:.1f}" y="{row_top + 10:.1f}" text-anchor="middle" '
                f'font-size="{fs}" fill="{MUTED}" {font}>{_esc(lbl)}</text>'
            )
        parts.append(
            f'<text x="{x:.1f}" y="{row_top + 21:.1f}" text-anchor="middle" font-size="{fs}" '
            f'font-weight="700" fill="{_PRIMARY_BLUE}" {font}>{_esc(growth_value_label(v))}</text>'
        )
        yoy_text, yoy_ink = (_fmt_yoy(yoy), _yoy_label_color(yoy)) if yoy is not None \
            else ("—", _TEXT_MUTED)
        parts.append(
            f'<text x="{x:.1f}" y="{row_top + 32:.1f}" text-anchor="middle" font-size="{yoy_fs}" '
            f'font-weight="700" fill="{yoy_ink}" {font}>{yoy_text}</text>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{row_top + 43:.1f}" text-anchor="middle" font-size="{fs}" '
            f'fill="{_TEXT_MUTED}" {font}>{_fmt_yoy(sector) if sector is not None else "—"}</text>'
        )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">{"".join(parts)}</svg>'
    )


# ── Diverging buy/sell flow bars (insider + institutional) ────────────────────
def diverging_bars(
    items: list[dict],
    width: int = 330,
    height: int = 130,
    up_color: str = ACCENT,
    down_color: str = _RED,
) -> str:
    """items: {label, up, down} in RAW shares (the axis labels read K/M/B off the magnitude).
    `up` plotted above the zero line, `down` below.
    Used for insider buy/sell flow and institutional net flow."""
    rows = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        # A finite number or nothing (`_finite`): `float()` used to raise on a 400-digit int or
        # a word and fail the PDF, and a NaN / inf side became the axis top ("nan" ticks).
        rows.append((
            str(it.get("label", "")),
            abs(_finite(it.get("up")) or 0.0),
            abs(_finite(it.get("down")) or 0.0),
        ))
    # No rows, or nothing but zeros: an empty "1 / 0 / 1" axis is not a chart.
    if not any(u > 0 or d > 0 for _, u, d in rows):
        return ""
    mx = max([u for _, u, _ in rows] + [d for _, _, d in rows] + [1.0])
    pad_t, pad_b, pad_l, pad_r = 6, 18, 30, 6
    w = width - pad_l - pad_r
    h = height - pad_t - pad_b
    zero = pad_t + h / 2
    n = len(rows)
    slot = w / n
    bw = min(slot * 0.5, 18)
    # A dominant outlier (e.g. one giant insider sale) can shrink every other bar
    # to nothing — floor non-zero bars at a visible sliver. Thin x-axis labels so
    # many monthly buckets don't overlap in the narrow print width.
    min_bar = 2.0
    label_step = max(1, math.ceil(n / 8))
    # Left y-axis: share magnitude at top (buys) and bottom (sells), 0 at centre.
    top_y, bot_y = pad_t, pad_t + h
    out = (
        f'<line x1="{pad_l}" y1="{top_y:.1f}" x2="{pad_l + w}" y2="{top_y:.1f}" '
        f'stroke="{GRID}" stroke-width="1"/>'
        f'<line x1="{pad_l}" y1="{bot_y:.1f}" x2="{pad_l + w}" y2="{bot_y:.1f}" '
        f'stroke="{GRID}" stroke-width="1"/>'
    )
    for yy, txt in ((top_y, _fmt_compact(mx)), (zero, "0"), (bot_y, _fmt_compact(mx))):
        out += (f'<text x="{pad_l - 4}" y="{yy + 3:.1f}" text-anchor="end" font-size="7" '
                f'fill="{MUTED}" font-family="Helvetica, Arial, sans-serif">{_esc(txt)}</text>')
    for i, (lbl, u, d) in enumerate(rows):
        cx = pad_l + slot * (i + 0.5)
        uh = (h / 2) * (u / mx)
        dh = (h / 2) * (d / mx)
        if u > 0:
            uh = max(uh, min_bar)
            out += (f'<rect x="{cx - bw/2:.1f}" y="{zero - uh:.1f}" width="{bw:.1f}" '
                    f'height="{uh:.1f}" rx="1.5" fill="{up_color}"/>')
        if d > 0:
            dh = max(dh, min_bar)
            out += (f'<rect x="{cx - bw/2:.1f}" y="{zero:.1f}" width="{bw:.1f}" '
                    f'height="{dh:.1f}" rx="1.5" fill="{down_color}"/>')
        if lbl and (i % label_step == 0 or i == n - 1):
            out += (f'<text x="{cx:.1f}" y="{height - 5:.1f}" text-anchor="middle" '
                    f'font-size="7" fill="{MUTED}" '
                    f'font-family="Helvetica, Arial, sans-serif">{_esc(lbl)}</text>')
    out += (f'<line x1="{pad_l}" y1="{zero:.1f}" x2="{pad_l + w}" y2="{zero:.1f}" '
            f'stroke="{INK}" stroke-width="1"/>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">{out}</svg>'
    )


# ── Institutions (13F): one signed net bar per quarter, the app's axis ─────────
def nice_axis_max(value: float) -> float:
    """iOS `ReportConsensusBar.niceAxisMax`: round a positive value UP to 1 / 2 / 2.5 / 5 / 10
    × 10ⁿ; 0 for anything not above zero (or not finite)."""
    if not isinstance(value, (int, float)):
        return 0.0
    try:
        v = float(value)
    except OverflowError:       # a 400-digit int: math.isfinite() itself raised here
        return 0.0
    if not math.isfinite(v) or v <= 0:
        return 0.0
    base = 10.0 ** math.floor(math.log10(v))
    if not base > 0:
        # A sub-normal value (5e-324): 10**-324 underflows to 0.0 and `v / base` raised
        # ZeroDivisionError. Too small to round: the value itself is the top.
        return v
    frac = v / base
    nice = 1 if frac <= 1 else 2 if frac <= 2 else 2.5 if frac <= 2.5 else 5 if frac <= 5 else 10
    top = nice * base
    # Rounding up past the float range (1.5e308 → 2e308 = inf) keeps the value itself as the
    # top: an inf axis put "nan" in every bar and tick.
    return top if math.isfinite(top) else v


def _trimmed_number(value: float, places: int) -> str:
    """iOS `ChartDomain.trimmedNumber`: printf to `places`, trailing zeros and a bare "." cut,
    "-0" read as "0"."""
    text = f"{value:.{max(places, 0)}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def volume_axis_label(millions: float) -> str:
    """iOS `ReportConsensusBar.formatVolumeAxis` (shares in MILLIONS): "2.5M", "-1.25M", "500K",
    "0" — the tick's OWN value to two places, signed, B / M / K by magnitude."""
    millions = _finite(millions)        # math.isfinite(10**400) itself raises OverflowError
    if millions is None:
        return "0"
    mag = abs(millions)
    if mag <= 0:
        return "0"
    if mag >= 1000:
        return _trimmed_number(millions / 1000, 2) + "B"
    if mag >= 1:
        return _trimmed_number(millions, 2) + "M"
    if mag >= 0.001:
        return _trimmed_number(millions * 1000, 2) + "K"
    return _trimmed_number(millions * 1_000_000, 2)


def institution_net_bars(
    items: list[dict],
    width: int = 330,
    height: int = 118,
    up_color: str = "#16A34A",
    down_color: str = _RED,
) -> str:
    """iOS `ReportConsensusBar` volume chart, the 13F net bars (2026-12-21 parity): the axis tops
    out at `nice_axis_max` of the largest |net| (1 when every quarter is 0), five ticks
    (+max, +max/2, 0, −max/2, −max) labelled by `volume_axis_label` — the selling side SIGNED —
    and each non-zero bar `max(min(|net| / max, 1) × (zeroY − 10), 1.5)` tall, green up for net
    buying, red down for net selling. Period labels every quarter, every second one past
    eight. ``items``: ``{label, net}`` with `net` in MILLIONS of shares (``{label, up, down}``
    in raw shares is read as up − down). "" when no quarter has a finite net figure."""
    rows: list[tuple[str, float]] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        net = it.get("net")
        if isinstance(net, bool) or not isinstance(net, (int, float)):
            up, down = _finite(it.get("up")) or 0.0, _finite(it.get("down")) or 0.0
            net = (up - down) / 1e6
        # `_finite`: `float()` raised OverflowError on a 400-digit int and failed the PDF; a
        # NaN / inf net (or an up − down that overflows) is no bar.
        net = _finite(net)
        if net is None:
            continue
        label = it.get("label")
        rows.append((label if isinstance(label, str) else "", net))
    if not rows:
        return ""
    data_max = max(abs(n) for _, n in rows)
    axis_max = nice_axis_max(data_max) if data_max > 0 else 1.0
    if axis_max <= 0:
        axis_max = 1.0
    pad_l, pad_r, strip = 34, 6, 16
    w = width - pad_l - pad_r
    plot_h = height - strip
    zero = plot_h / 2
    max_bar = max(zero - 10, 1)
    n = len(rows)
    slot = w / n
    bw = min(slot * 0.5, 22)
    stride = 2 if n > 8 else 1
    font = 'font-family="Helvetica, Arial, sans-serif"'
    out = ""
    for tick in (axis_max, axis_max / 2, 0.0, -axis_max / 2, -axis_max):
        y = zero - (tick / axis_max) * max_bar
        out += (f'<line x1="{pad_l}" y1="{y:.1f}" x2="{pad_l + w}" y2="{y:.1f}" '
                f'stroke="{INK if tick == 0 else GRID}" stroke-width="{1 if tick == 0 else 0.75}"/>')
        out += (f'<text x="{pad_l - 4}" y="{y + 2.5:.1f}" text-anchor="end" font-size="7" '
                f'fill="{MUTED}" {font}>{_esc(volume_axis_label(tick))}</text>')
    for i, (label, net) in enumerate(rows):
        cx = pad_l + (i + 0.5) * slot
        if net != 0:
            bh = max(min(abs(net) / axis_max, 1.0) * max_bar, 1.5)
            y = zero - bh if net > 0 else zero
            out += (f'<rect x="{cx - bw / 2:.1f}" y="{y:.1f}" width="{bw:.1f}" '
                    f'height="{bh:.1f}" rx="1.5" fill="{up_color if net > 0 else down_color}"/>')
        if label and i % stride == 0:
            out += (f'<text x="{cx:.1f}" y="{height - 4:.1f}" text-anchor="middle" font-size="7" '
                    f'fill="{MUTED}" {font}>{_esc(label)}</text>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">{out}</svg>'
    )


# ── Short interest: shares bars + days-to-cover line (dual axis) ──────────────
# iOS `ShortInterestTrendChart` (ReportHiddenMarketSignalsSection, 2026-12-21 parity). Bars =
# shares short in millions on a ZOOMED left axis, labelled as % of float when `pctPerM` is
# known; a days-to-cover line on its OWN scale, normalised onto the bars' domain, with a right
# axis in days. Neither is a market price.
SI_BAR_COLOR = ACCENT       # the app's primaryBlue bars, in the PDF's blue
SI_DTC_COLOR = "#4B5563"    # the app's textSecondary line (light hex)
_SI_FONT = 7


def _si_series(points: Any) -> tuple[list[tuple[str, float, Optional[float]]], Optional[dict]]:
    """The plotted points — (MM/yy label, shares in MILLIONS, days to cover or None), each with
    a "yyyy-MM-dd" date and a finite share count (0 kept), in order — and the days-to-cover
    scale: None unless two or more points carry one (`hasDTC`) on a usable range."""
    out: list[tuple[str, float, Optional[float]]] = []
    for p in points if isinstance(points, list) else []:
        if not isinstance(p, dict):
            continue
        date, shares = p.get("date"), _finite(p.get("shares"))
        if not isinstance(date, str) or shares is None:
            continue
        try:
            day = datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            continue
        out.append((day.strftime("%m/%y"), shares / 1e6, _finite(p.get("dtc"))))
    dtcs = [d for _, _, d in out if d is not None]
    if len(dtcs) < 2:
        return out, None
    d_lo, d_hi = min(dtcs), max(dtcs)
    d_span = max(d_hi - d_lo, max(d_hi * 0.08, 0.0001))
    d_min = max(0.0, d_lo - d_span * 0.5)
    d_max = d_hi + d_span * 0.5
    # A range that is not positive (only negative days, which no feed reports) has no axis.
    if not math.isfinite(d_max - d_min) or d_max <= d_min:
        return out, None
    return out, {"min": d_min, "max": d_max}


def short_interest_legend(points: Any, pct_per_m: Optional[float]) -> dict:
    """The app's legend under the chart: the bars are "Short float" when the left axis reads in
    % of float, else "Short interest"; "Days to cover" only beside a drawn line."""
    series, dtc_scale = _si_series(points)
    return {"bars": "Short float" if _si_pct_scale(series, pct_per_m) is not None
            else "Short interest",
            "dtc": dtc_scale is not None}


# One share, in the bars' unit (millions of shares).
_SI_ONE_SHARE_M = 1e-6


def _si_left_axis(series: list[tuple[str, float, Optional[float]]]) -> tuple[float, float]:
    """The bars' zoomed domain (y_min, y_max) in millions of shares. Zoomed to the data band;
    `span` guards a flat series, the footroom keeps the lowest bar from being a sliver, the
    top headroom keeps a round tick above the peak."""
    vals = [m for _, m, _ in series]
    lo, hi = min(vals), max(vals)
    span = max(hi - lo, hi * 0.08)
    y_min = max(0.0, lo - span * 0.5)
    y_max = hi + span * 0.55
    if not math.isfinite(y_max - y_min) or y_max - y_min < _SI_ONE_SHARE_M:
        # All zero (or only negative counts), or a band under one share (a fraction of a share
        # is no short position; a sub-normal band also broke the tick maths): no band to zoom
        # to. One million shares of axis, so the bars read as the nothing they are instead of
        # a broken scale.
        y_max = y_min + 1.0
    return y_min, y_max


def _si_pct_scale(series: list[tuple[str, float, Optional[float]]],
                  pct_per_m: Any) -> Optional[float]:
    """% of float per million shares when the left axis can read in % — a finite factor whose
    top tick stays finite (an absurd factor printed "inf%" ticks), else None (whole M)."""
    k = _finite(pct_per_m)
    if k is None or len(series) < 2:
        return k
    return k if math.isfinite(_si_left_axis(series)[1] * k) else None


def _nice_ticks(lo: float, hi: float, desired: int = 4) -> list[float]:
    """Round values inside [lo, hi], about ``desired`` of them (Swift Charts'
    `.automatic(desiredCount: 4)`): the 1 / 2 / 2.5 / 5 x 10^k step whose tick count lands
    closest to ``desired`` (a tie takes the coarser step)."""
    rng = hi - lo
    if not (math.isfinite(rng) and rng > 0):
        return [lo]

    def ticks_for(step: float) -> list[float]:
        k = math.ceil(lo / step - 1e-9)
        out: list[float] = []
        while k * step <= hi + step * 1e-9 and len(out) < 12:
            out.append(k * step)
            k += 1
        return out

    # A sub-normal band (a few 5e-324 wide): `rng / desired` can underflow to 0 (log10 of 0
    # raises) and `10 ** floor(log10(…))` to 0.0 (every step 0 → ZeroDivisionError). Only a
    # positive, finite step is a step; none left → the one floor tick, never a failed PDF.
    q = rng / desired
    if not q > 0:
        return [lo]
    mag = 10.0 ** math.floor(math.log10(q))
    steps = sorted({s for s in (m * mag * f for m in (1, 2, 2.5, 5) for f in (0.1, 1.0, 10.0))
                    if s > 0 and math.isfinite(s)}, reverse=True)
    if not steps:
        return [lo]
    best = min(steps, key=lambda s: abs(len(ticks_for(s)) - desired))
    return ticks_for(best)


def short_interest_trend(
    points: Any,
    *,
    pct_per_m: Optional[float] = None,
    width: int = 320,
    height: int = 130,
    bar_color: str = SI_BAR_COLOR,
    dtc_color: str = SI_DTC_COLOR,
) -> str:
    """``points``: ``{date: "yyyy-MM-dd", shares: raw share count, dtc: days or None}``, oldest
    first. ``pct_per_m``: % of float per MILLION shares (the snapshot's ``percent_of_float /
    (shares_short / 1e6)``) — the left axis then reads in %, else in whole M. Returns "" under
    two plottable points (the app's "12-month trend data unavailable")."""
    series, dtc_scale = _si_series(points)
    n = len(series)
    if n < 2:
        return ""
    k_pct = _si_pct_scale(series, pct_per_m)
    y_min, y_max = _si_left_axis(series)

    def left_label(m: float) -> str:
        if k_pct is not None:
            return f"{m * k_pct:.1f}%"
        return f"{int(m)}M"

    left_ticks = [(t, left_label(t)) for t in _nice_ticks(y_min, y_max)]
    right_ticks: list[tuple[float, str]] = []
    if dtc_scale is not None:
        d_min, d_max = dtc_scale["min"], dtc_scale["max"]
        d_range = d_max - d_min
        step = 1.0 if d_range > 4 else (0.5 if d_range > 1.6 else 0.25)
        t = math.ceil(d_min / step) * step
        while t <= d_max + 0.0001 and len(right_ticks) < 8:
            right_ticks.append((t, f"{t:.1f}"))
            if t + step == t:
                # Past 2**53 days a step no longer moves the float: one tick, not eight copies.
                break
            t += step

    pad_t, pad_b = 6.0, 14.0
    pad_l = max(22.0, math.ceil(max(_est_text_width(s, _SI_FONT) for _, s in left_ticks)) + 6.0)
    pad_r = (math.ceil(max(_est_text_width(s, _SI_FONT) for _, s in right_ticks)) + 6.0
             if right_ticks else 6.0)
    plot_l, plot_r = pad_l, width - pad_r
    plot_t, plot_b = pad_t, height - pad_b
    plot_w, plot_h = plot_r - plot_l, plot_b - plot_t
    inset = 8.0           # `.plotDimension(startPadding: 8, endPadding: 8)`
    stride = (plot_w - 2 * inset) / (n - 1)

    def x(i: int) -> float:
        return plot_l + inset + stride * i

    def y(m: float) -> float:
        return plot_b - (m - y_min) / (y_max - y_min) * plot_h

    d_lo, d_hi = (dtc_scale["min"], dtc_scale["max"]) if dtc_scale else (0.0, 1.0)

    def dtc_y(days: float) -> float:
        """`dtcToY`: the days scale laid onto the bars' domain, then onto the page."""
        return y(y_min + (days - d_lo) / (d_hi - d_lo) * (y_max - y_min))

    font = f'font-size="{_SI_FONT}" fill="{MUTED}" font-family="Helvetica, Arial, sans-serif"'
    parts: list[str] = [
        f'<defs><clipPath id="si-plot"><rect x="{plot_l:.1f}" y="{plot_t:.1f}" '
        f'width="{plot_w:.1f}" height="{plot_h:.1f}"/></clipPath></defs>'
    ]
    for t, txt in left_ticks:
        gy = y(t)
        parts.append(f'<line x1="{plot_l:.1f}" y1="{gy:.1f}" x2="{plot_r:.1f}" y2="{gy:.1f}" '
                     f'stroke="{MUTED}" stroke-opacity="0.12" stroke-width="1"/>')
        parts.append(f'<text class="si-left" x="{plot_l - 4:.1f}" y="{gy + 2.5:.1f}" '
                     f'text-anchor="end" {font}>{_esc(txt)}</text>')
    for t, txt in right_ticks:
        gy = dtc_y(t)
        parts.append(f'<text class="si-right" x="{plot_r + 4:.1f}" y="{gy + 2.5:.1f}" '
                     f'text-anchor="start" {font}>{_esc(txt)}</text>')
    # 4 x ticks BY INDEX (far left, ~1/3, ~2/3, far right); the edge labels anchor inward.
    x_ticks = sorted({k * (n - 1) // 3 for k in range(4)})
    for i in x_ticks:
        parts.append(f'<line x1="{x(i):.1f}" y1="{plot_t:.1f}" x2="{x(i):.1f}" y2="{plot_b:.1f}" '
                     f'stroke="{MUTED}" stroke-opacity="0.1" stroke-width="1"/>')
        anchor = "start" if i <= 0 else ("end" if i >= n - 1 else "middle")
        parts.append(f'<text class="si-x" x="{x(i):.1f}" y="{height - 4:.1f}" '
                     f'text-anchor="{anchor}" {font}>{_esc(series[i][0])}</text>')

    # Bars anchor at ZERO and are clipped to the zoomed plot, as the app's are.
    bar_w = max(1.0, min(6.0 if n > 14 else 11.0, stride * 0.9))
    bars = ""
    for i, (_, m, _) in enumerate(series):
        vis_lo = max(min(0.0, m), y_min)
        vis_hi = min(max(0.0, m), y_max)
        if vis_hi <= vis_lo:
            continue
        top, bottom = y(vis_hi), y(vis_lo)
        bars += (f'<rect class="si-bar" x="{x(i) - bar_w / 2:.1f}" y="{top:.1f}" '
                 f'width="{bar_w:.1f}" height="{bottom - top:.1f}" rx="{min(3.0, bar_w / 2):.1f}" '
                 f'fill="{bar_color}"/>')
    line = ""
    if dtc_scale is not None:
        # Only the points that carry one, joined in order (the app filters first, so a point
        # without days to cover is bridged), as a Catmull-Rom curve.
        pts = [(x(i), dtc_y(days)) for i, (_, _, days) in enumerate(series) if days is not None]
        path_d = f"M{pts[0][0]:.1f},{pts[0][1]:.1f}"
        for j in range(len(pts) - 1):
            p0 = pts[j - 1] if j > 0 else pts[j]
            p1, p2 = pts[j], pts[j + 1]
            p3 = pts[j + 2] if j + 2 < len(pts) else pts[j + 1]
            c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
            c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
            path_d += (f" C{c1[0]:.1f},{c1[1]:.1f} {c2[0]:.1f},{c2[1]:.1f} "
                       f"{p2[0]:.1f},{p2[1]:.1f}")
        line = (f'<path class="si-dtc" d="{path_d}" fill="none" stroke="{dtc_color}" '
                f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>')
    parts.append(f'<g clip-path="url(#si-plot)">{bars}{line}</g>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">{"".join(parts)}</svg>'
    )


# ── Compact trend line (short interest / dilution) ────────────────────────────
def mini_line(
    values: Iterable[Any], width: int = 300, height: int = 76, accent: str = ACCENT
) -> str:
    """Small line+area with no sentiment colouring — end dot uses `accent`."""
    pts = _nums(values)
    if len(pts) < 2:
        return ""
    lo, hi = min(pts), max(pts)
    half = _half_span(lo, hi) or 0.5     # ±1e308: hi - lo is inf, its half is not
    pad = 9
    w = width - 2 * pad
    h = height - 2 * pad
    n = len(pts)

    def x(i: int) -> float:
        return pad + w * i / (n - 1)

    def y(v: float) -> float:
        return pad + h * (1 - _unit(v, lo, half))

    line = " ".join(f"{'M' if i == 0 else 'L'}{x(i):.1f},{y(v):.1f}" for i, v in enumerate(pts))
    area = (
        f"M{x(0):.1f},{pad + h:.1f} "
        + " ".join(f"L{x(i):.1f},{y(v):.1f}" for i, v in enumerate(pts))
        + f" L{x(n - 1):.1f},{pad + h:.1f} Z"
    )
    gid = f"ml{abs(hash(accent)) % 9999}"
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">'
        f'<defs><linearGradient id="{gid}" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="{accent}" stop-opacity="0.20"/>'
        f'<stop offset="100%" stop-color="{accent}" stop-opacity="0.02"/>'
        f"</linearGradient></defs>"
        f'<path d="{area}" fill="url(#{gid})"/>'
        f'<path d="{line}" fill="none" stroke="{accent}" stroke-width="2" '
        f'stroke-linejoin="round" stroke-linecap="round"/>'
        f'<circle cx="{x(n-1):.1f}" cy="{y(pts[-1]):.1f}" r="3" fill="{accent}"/>'
        f"</svg>"
    )


# ── Axis-label formatting (shared by the axed charts below) ────────────────────
def _axis_pad(base: int, fmt: str, prefix: str) -> int:
    """Left padding for a money axis: "-TWD 129.7B" does not fit where "$129.7B" does."""
    return max(base, 50) if fmt == "money" and len(prefix) > 1 else base


def _fmt_compact(v: float, money: bool = False, prefix: str = "$") -> str:
    """1_400_000_000 -> '$1.4B' / '340M' — compact magnitude label for an axis. ``prefix``
    (money only) is the currency's: "TWD " -> 'TWD 3.8T'."""
    sign = "-" if v < 0 else ""
    a = abs(v)
    pre = prefix if money else ""
    if a >= 1e12:
        return f"{sign}{pre}{a / 1e12:.1f}T"
    if a >= 1e9:
        return f"{sign}{pre}{a / 1e9:.1f}B"
    if a >= 1e6:
        return f"{sign}{pre}{a / 1e6:.0f}M"
    if a >= 1e3:
        return f"{sign}{pre}{a / 1e3:.0f}K"
    if a == 0 or a >= 1:
        return f"{sign}{pre}{a:.0f}"
    return f"{sign}{pre}{a:.1f}"


def _axis_label(v: float, fmt: str, prefix: str = "$") -> str:
    if fmt == "money":
        return _fmt_compact(v, money=True, prefix=prefix)
    if fmt == "pct":
        return f"{v:.1f}%"
    return _fmt_compact(v, money=False)


# ── Axed grouped bars (1-2 series) — left y-axis + thinned x-axis ──────────────
def axed_bars(
    items: list[dict],
    *,
    colors: list[str],
    width: int = 300,
    height: int = 120,
    fmt: str = "num",
    prefix: str = "$",
    top: Optional[float] = None,
    tick_label: Optional[Any] = None,
) -> str:
    """Grouped vertical bars with a labelled left y-axis (0 / mid / max ticks +
    gridlines) and thinned x-axis labels. ``items``: ``{label, values:[...]}``;
    one bar per colour. ``prefix`` is the money prefix when ``fmt`` is "money". Returns "" when
    there is no positive data.

    ``top``: the axis top when the caller owns the scale (the capital chart's materiality
    floor, iOS `CapitalAllocationMiniChart.maxBarValue`); a top below the tallest bar is
    ignored, so a bar never pokes out of the plot. ``tick_label``: a callable that prints a
    tick's value (overrides ``fmt``)."""
    rows: list[tuple[str, list[float]]] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        # A finite number, else no bar (0.0): `float()` raised OverflowError on a 400-digit int,
        # and a NaN / inf bar became the axis top ("nan" heights). A scalar is no value list.
        raw_vals = it.get("values")
        vals = [_finite(x) or 0.0 for x in (raw_vals if isinstance(raw_vals, list) else [])]
        rows.append((str(it.get("label", "")), vals))
    if not rows:
        return ""
    ns = len(colors)
    vmax = max([v for _, vals in rows for v in vals[:ns]] + [0.0])
    if vmax <= 0:
        return ""
    top_v = _finite(top)            # math.isfinite(10**400) raised OverflowError here
    if top_v is not None and top_v > vmax:
        vmax = top_v
    pad_t, pad_b, pad_l, pad_r = 10, 16, _axis_pad(34, fmt, prefix), 6
    w = width - pad_l - pad_r
    h = height - pad_t - pad_b
    n = len(rows)
    slot = w / n
    group_w = min(slot * 0.7, 26)
    bw = group_w / ns
    out = ""
    for frac in (0.0, 0.5, 1.0):
        gy = pad_t + h * (1 - frac)
        out += (f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + w}" y2="{gy:.1f}" '
                f'stroke="{GRID}" stroke-width="1"/>')
        tick = (tick_label(vmax * frac) if callable(tick_label)
                else _axis_label(vmax * frac, fmt, prefix))
        out += (f'<text x="{pad_l - 4}" y="{gy + 3:.1f}" text-anchor="end" font-size="7" '
                f'fill="{MUTED}" font-family="Helvetica, Arial, sans-serif">'
                f'{_esc(tick)}</text>')
    label_step = max(1, math.ceil(n / 6))
    for i, (lbl, vals) in enumerate(rows):
        gx = pad_l + slot * (i + 0.5) - group_w / 2
        for j in range(ns):
            v = vals[j] if j < len(vals) else 0.0
            if v <= 0:
                continue
            bh = h * (v / vmax)
            out += (f'<rect x="{gx + bw * j:.1f}" y="{pad_t + h - bh:.1f}" width="{bw:.1f}" '
                    f'height="{bh:.1f}" rx="1" fill="{colors[j]}"/>')
        if lbl and (i % label_step == 0 or i == n - 1):
            cx = pad_l + slot * (i + 0.5)
            out += (f'<text x="{cx:.1f}" y="{height - 4:.1f}" text-anchor="middle" '
                    f'font-size="7" fill="{MUTED}" '
                    f'font-family="Helvetica, Arial, sans-serif">{_esc(lbl)}</text>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">{out}</svg>'
    )


# ── Axed trend line — left y-axis + thinned x-axis ────────────────────────────
def _fmt_shares(v: float, max_shares: float) -> str:
    """iOS `CapitalAllocationMiniChart.formatShares`, on RAW share counts: ONE unit for the
    whole axis, chosen off the series max — two decimals of B from a billion shares, else
    whole M — so the ticks never mix units ("997M / 1.0B / 1.0B")."""
    if max_shares >= 1e9:
        return f"{v / 1e9:.2f}B"
    return f"{v / 1e6:.0f}M"


def _app_x_tick_indices(n: int) -> list[int]:
    """iOS `CapitalAllocationMiniChart.xTickPeriods`: every quarter up to four; past that
    ~4 labels stepping BACK from the newest by one fixed stride (Swift `.rounded()`, half
    away from zero), so the gaps are equal and the newest quarter is always labelled."""
    if n <= 4:
        return list(range(n))
    stride = max(1, display_score((n - 1) / 3.0) or 1)
    return sorted(range(n - 1, -1, -stride))


def axed_line(
    points: list[dict],
    *,
    accent: str = ACCENT,
    width: int = 300,
    height: int = 110,
    fmt: str = "num",
) -> str:
    """Single trend line with a labelled left y-axis (min / mid / max ticks +
    gridlines) and thinned x-axis labels. ``points``: ``{label, value}``.

    ``fmt="shares"`` (RAW share counts) mirrors the app's `CapitalAllocationMiniChart`: the
    ticks label the REAL lowest / middle / highest count in one unit (``_fmt_shares``) on a
    15%-padded band, and the x-axis shows the app's quarters. Every x label is kept whole
    inside the canvas (the newest one used to print "Q3 '2")."""
    rows: list[tuple[str, float]] = []
    for p in points or []:
        if not isinstance(p, dict):
            continue
        # `_finite`: `float()` raised OverflowError on a 400-digit int and failed the PDF.
        v = _finite(p.get("value"))
        if v is not None:
            rows.append((str(p.get("label", "")), v))
    if len(rows) < 2:
        return ""
    vals = [v for _, v in rows]
    font = 7

    def _band(lo: float, hi: float) -> tuple[float, float]:
        """A flat band the fixed pad could not open (±1M shares or +1 does not move a float of
        ~1e23 / 1e16, so the scale divided by zero): 8% of its own magnitude each side."""
        if hi > lo:
            return lo, hi
        pad = max(abs(lo), 1.0) * 0.08
        return lo - pad, hi + pad

    if fmt == "shares":
        lo_real, hi_real = min(vals), max(vals)
        # `sharesBand`: a flat series gets ±1M shares, else 15% of the spread each side.
        if hi_real > lo_real:
            spread_pad = (hi_real - lo_real) * 0.15
            lo, hi = lo_real - spread_pad, hi_real + spread_pad
        else:
            lo, hi = lo_real - 1e6, hi_real + 1e6
        lo, hi = _band(lo, hi)
        # The middle as two halves (exact): (lo + hi) / 2 overflows for two 1e308 counts.
        tick_vals = sorted({lo_real, lo_real / 2 + hi_real / 2, hi_real})
        ticks = [(tv, _fmt_shares(tv, hi_real)) for tv in tick_vals]
        pad_l = max(36, math.ceil(max(_est_text_width(t, font) for _, t in ticks)) + 6)
    else:
        lo, hi = min(vals), max(vals)
        if hi == lo:
            hi = lo + 1.0
        pad = (hi - lo) * 0.08
        lo, hi = _band(lo - pad, hi + pad)
        ticks = [(tv, _axis_label(tv, fmt)) for tv in (lo + (hi - lo) * f for f in (0.0, 0.5, 1.0))]
        pad_l = 36
    if not (math.isfinite(lo) and math.isfinite(hi)
            and all(math.isfinite(tv) for tv, _ in ticks)):
        # A padded domain past the float range (±1e308 values): no axis can hold it. No chart
        # (the template's fallback), never "nan" geometry or an "inf" tick.
        logger.warning("pdf_charts: trend line skipped, value axis not finite (%s..%s)", lo, hi)
        return ""
    rng_half = _half_span(lo, hi)
    pad_t, pad_b, pad_r = 10, 16, 6
    w = width - pad_l - pad_r
    h = height - pad_t - pad_b
    n = len(rows)

    def x(i: int) -> float:
        return pad_l + w * i / (n - 1)

    def y(v: float) -> float:
        return pad_t + h * (1 - _unit(v, lo, rng_half))

    out = ""
    for val, txt in ticks:
        gy = y(val)
        out += (f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + w}" y2="{gy:.1f}" '
                f'stroke="{GRID}" stroke-width="1"/>')
        out += (f'<text x="{pad_l - 4}" y="{gy + 3:.1f}" text-anchor="end" font-size="{font}" '
                f'fill="{MUTED}" font-family="Helvetica, Arial, sans-serif">'
                f'{_esc(txt)}</text>')
    line = " ".join(
        f"{'M' if i == 0 else 'L'}{x(i):.1f},{y(v):.1f}" for i, (_, v) in enumerate(rows)
    )
    out += (f'<path d="{line}" fill="none" stroke="{accent}" stroke-width="2" '
            f'stroke-linejoin="round" stroke-linecap="round"/>')
    out += f'<circle cx="{x(n - 1):.1f}" cy="{y(rows[-1][1]):.1f}" r="3" fill="{accent}"/>'
    if fmt == "shares":
        shown = set(_app_x_tick_indices(n))
    else:
        label_step = max(1, math.ceil(n / 6))
        shown = {i for i in range(n) if i % label_step == 0 or i == n - 1}
    for i, (lbl, _) in enumerate(rows):
        if lbl and i in shown:
            # Centred under its point, but never past either edge: the newest point sits
            # `pad_r` from the right edge, so a centred label there lost its last glyph.
            half = _est_text_width(lbl, font) / 2
            lx = min(max(x(i), half + 1), width - half - 1)
            out += (f'<text x="{lx:.1f}" y="{height - 4:.1f}" text-anchor="middle" '
                    f'font-size="{font}" fill="{MUTED}" '
                    f'font-family="Helvetica, Arial, sans-serif">{_esc(lbl)}</text>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">{out}</svg>'
    )
