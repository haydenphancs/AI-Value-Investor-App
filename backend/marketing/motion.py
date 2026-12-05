"""
The OPENING ENTRANCE (video feature `entrance`, owner decision 2026-12-05 "do first 2 second fix"): card 0's first
half second, drawn frame by frame in Pillow so the video MOVES from frame 0 — the measured problem it answers is a
1-5 s average watch on TikTok against a still, dense first card (the 3 % push-in alone was not visible).

What moves, and what never does:
* The HEADER (the brand row, the kicker pill, the title with the company's name, the subtitle, the header's logo plate
  and chip — `HEADER_FIELDS`, and everything that overlaps them vertically) and the FOOTER (at and below the layout's
  `footer_top`) are on screen, whole and still, from frame 0: the viewer reads WHO this is about before anything moves.
* The BODY between them is cut into horizontal BANDS (`bands`: every drawn primitive grouped by vertical overlap, two
  bands holding lines of one text field merged — a wrapped string always enters whole). Each band slides in from the
  right by ENTRANCE_DX px while it fades in, the bands staggered top to bottom; every band is home, the card exactly
  the still card, by frame ENTRANCE_FRAMES − 1 (0.47 s), before the platforms' pinned cover frame (Upload-Post's
  VIDEO_COVER_MS = 500 ms, frame 15) — the cover is always the whole card.
* Nothing is ever clipped or drawn in part: a band is a crop of the FINISHED card moved sideways (never vertically, so
  no band crosses another, the caption band or the footer) and blended; it draws exactly the strings the still card
  draws (`cards.onscreen_strings` is unchanged — the server's allow-list does not move). No figure counts (video.py:
  a count-up draws numbers nobody declared).
* With the push-in frozen (and drawn: never on a build-up, whose frame 2 would make every row jump), the same frames
  carry it: card 0 zooms from 1.00 to video.PUSH_IN_ZOOM about video.PUSH_IN_ANCHOR over video.PUSH_IN_FRAMES frames,
  EASED OUT (most of the movement in the first half second, where the viewer decides) — in Pillow, on a float crop
  box, so it never judders (zoompan's whole-pixel crop is why video.py upscaled 2×) and its bytes are the same on
  every host.

Stdlib + Pillow only; nothing here imports app.* (tests/test_marketing_worker.py scans the package). PURE functions:
`bands` and `schedule` decide; `frames` draws.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any, Iterator, List, Optional, Sequence, Tuple

logger = logging.getLogger("marketing.motion")

Box = Tuple[int, int, int, int]

#: The frames of the entrance (0 … ENTRANCE_FRAMES − 1): every band is home on the last one. 15 frames = 0.5 s at
#: 30 fps, and Upload-Post's pinned cover (500 ms, frame 15) is the first frame after it.
ENTRANCE_FRAMES = 15
#: How long ONE band takes to arrive, in frames.
BAND_FRAMES = 9
#: Frames of progress band 0 already has at frame 0 — so frame 0 already shows the first band arriving (the body is
#: never empty on the first frame a viewer sees).
LEAD_FRAMES = 3
#: The latest frame a band may START on so it is home by the last entrance frame.
LAST_START = ENTRANCE_FRAMES - 1 + LEAD_FRAMES - BAND_FRAMES
#: The most frames between two bands' starts (a short list does not trickle in).
MAX_STAGGER = 3
#: How far right of home a band starts, px (it slides LEFT into place).
ENTRANCE_DX = 96
#: The pixels around a band's primitives that travel with it (anti-aliased edges, glyph overhangs).
BAND_PAD = 4
#: The least room, px, between a moving band's text and the frame's right edge at its farthest.
TEXT_EDGE_MARGIN = 8
#: The text fields of the header (on screen, still, from frame 0) — any field starting "header" too.
HEADER_FIELDS = frozenset({"brand", "kicker", "title", "subtitle", "art_label", "headline"})
#: The text fields of the footer.
FOOTER_FIELDS = frozenset({"footer"})
#: More bands than this and the body enters as fewer, taller bands (neighbours merged) — a cascade of 12 one-frame
#: steps reads as flicker, not motion.
MAX_BANDS = 8


@dataclass(frozen=True)
class Band:
    """One horizontal slice of the body that enters as a unit: its `box` on the card (padded, whole pixels) and the
    frame it starts on."""

    box: Box
    start: int


def _boxes(layout: Any) -> List[Tuple[Box, Optional[str]]]:
    """Every drawn primitive of a laid-out page as (box, its text field or None): rectangles, stacked bars, ellipses,
    logo discs and tiles, icons, the brand tile, the kicker pill, the art band and its label — and every text line's
    ink box with its field."""
    out: List[Tuple[Box, Optional[str]]] = []
    for name in ("rects", "stacks", "ellipses", "discs", "icons"):
        for p in getattr(layout, name, ()) or ():
            out.append((tuple(int(v) for v in p.box), None))  # type: ignore[arg-type]
    for t in getattr(layout, "tiles", ()) or ():
        out.append((tuple(int(v) for v in t[0]), None))  # type: ignore[arg-type]
    for name in ("brand", "pill", "band", "label"):
        b = getattr(layout, name, None)
        if b is not None:
            out.append((tuple(int(v) for v in b), name if name in ("brand",) else None))  # type: ignore[arg-type]
    for line in getattr(layout, "lines", ()) or ():
        out.append((tuple(int(v) for v in line.ink), str(line.field)))  # type: ignore[arg-type]
    return out


def bands(layout: Any, size: Tuple[int, int], *, header_fields: frozenset = HEADER_FIELDS) -> List[Box]:
    """The body's bands, top to bottom (padded boxes, whole pixels) — [] when the page has nothing that can safely
    enter (no body, a primitive straddling the header or the footer, a band that would leave the frame when moved):
    the caller then draws no entrance, only the still card (and its push-in). `header_fields`: the text fields that
    stay still (a lesson's HOOK card passes only the brand row's: its hook is the body that enters). PURE."""
    w, h = size
    items = _boxes(layout)
    if not items:
        return []
    for (x0, y0, x1, y1), _f in items:
        if not (0 <= x0 <= x1 <= w and 0 <= y0 <= y1 <= h):
            return []
    # The header: every line of a header field, the brand tile, the pill, the art band and its label — then anything
    # that overlaps the header's rows (a logo plate beside the title, its chip), until nothing more does.
    header_bottom = -1
    pill = getattr(layout, "pill", None)
    for box, field in items:
        if field is not None and (field in header_fields or field == "brand" or field.startswith("header")):
            header_bottom = max(header_bottom, box[3])
    for name in ("pill", "band", "label"):
        b = getattr(layout, name, None)
        if b is not None:
            header_bottom = max(header_bottom, int(b[3]))
    if header_bottom < 0 and pill is None:
        return []
    footer_top = int(getattr(layout, "footer_top", 0) or 0) or h
    for box, field in items:
        if field in FOOTER_FIELDS:
            footer_top = min(footer_top, box[1])
    changed = True
    while changed:
        changed = False
        for box, _f in items:
            if box[1] <= header_bottom < box[3]:
                header_bottom, changed = box[3], True
    body = [(box, field) for box, field in items if box[1] > header_bottom and box[3] < footer_top]
    rest = [(box, field) for box, field in items
            if not (box[3] <= header_bottom or box[1] >= footer_top) and (box, field) not in body]
    if rest:
        # something straddles the header's or the footer's edge: never move half of it
        logger.info("motion: %d primitive(s) straddle the header/footer edge — no entrance", len(rest))
        return []
    if not body:
        return []
    # bands: vertical overlap clusters …
    body.sort(key=lambda it: (it[0][1], it[0][3]))
    clusters: List[List[Tuple[Box, Optional[str]]]] = []
    bottom = -1
    for it in body:
        if clusters and it[0][1] < bottom:
            clusters[-1].append(it)
            bottom = max(bottom, it[0][3])
        else:
            clusters.append([it])
            bottom = it[0][3]
    # … two clusters holding lines of ONE text field merge (a wrapped string enters whole), and so does everything
    # between them
    merged = True
    while merged:
        merged = False
        for i in range(len(clusters)):
            fields_i = {f for _b, f in clusters[i] if f is not None}
            for j in range(i + 1, len(clusters)):
                if fields_i & {f for _b, f in clusters[j] if f is not None}:
                    clusters[i:j + 1] = [[it for c in clusters[i:j + 1] for it in c]]
                    merged = True
                    break
            if merged:
                break
    while len(clusters) > MAX_BANDS:
        # merge the pair of neighbours with the smallest gap
        gaps = [min(b[1] for b, _ in clusters[i + 1]) - max(b[3] for b, _ in clusters[i])
                for i in range(len(clusters) - 1)]
        i = gaps.index(min(gaps))
        clusters[i:i + 2] = [clusters[i] + clusters[i + 1]]
    spans = [(min(b[0] for b, _ in c), min(b[1] for b, _ in c), max(b[2] for b, _ in c), max(b[3] for b, _ in c))
             for c in clusters]
    out: List[Box] = []
    for i, (c, (x0, y0, x1, y1)) in enumerate(zip(clusters, spans)):
        above = spans[i - 1][3] if i else header_bottom
        below = spans[i + 1][1] if i + 1 < len(spans) else footer_top
        pad_top = max(0, min(BAND_PAD, (y0 - above) // 2))
        pad_bottom = max(0, min(BAND_PAD, (below - y1) // 2))
        box = (max(0, x0 - BAND_PAD), y0 - pad_top, min(w, x1 + BAND_PAD), y1 + pad_bottom)
        text_right = max((b[2] for b, f in c if f is not None), default=0)
        if text_right + BAND_PAD + ENTRANCE_DX > w - TEXT_EDGE_MARGIN:
            # moved right by ENTRANCE_DX its TEXT would reach the frame's edge: no entrance (a string is never shown
            # cut by the frame, even for a frame). A card's own edge may pass the frame's for the first frames.
            logger.info("motion: band %s — its text would reach the frame's edge when moved %d px — no entrance",
                        box, ENTRANCE_DX)
            return []
        out.append(box)
    return out


def schedule(count: int) -> List[int]:
    """Each band's start frame (band i of `count`), staggered evenly over [0, LAST_START], at most MAX_STAGGER apart.
    PURE."""
    if count <= 0:
        return []
    if count == 1:
        return [0]
    step = min(float(MAX_STAGGER), LAST_START / (count - 1))
    return [int(math.floor(i * step + 0.5)) for i in range(count)]


def _ease_out_cubic(t: float) -> float:
    t = 0.0 if t < 0 else 1.0 if t > 1 else t
    return 1.0 - (1.0 - t) ** 3


def band_state(k: int, start: int) -> Tuple[float, int]:
    """(opacity 0..1, x offset px) of a band starting on frame `start`, at frame `k`. PURE."""
    p = (k + LEAD_FRAMES - start) / float(BAND_FRAMES)
    p = 0.0 if p < 0 else 1.0 if p > 1 else p
    alpha = _ease_out_cubic(min(1.0, p * 1.5))
    dx = int(math.floor(ENTRANCE_DX * (1.0 - _ease_out_cubic(p)) + 0.5))
    return alpha, dx


def zoom_at(k: int, zoom: float, zoom_frames: int) -> float:
    """The push-in's zoom on frame `k`: 1.00 → `zoom` over `zoom_frames` frames, eased out, then held. PURE."""
    if zoom_frames <= 1:
        return zoom
    t = min(1.0, max(0.0, k / float(zoom_frames - 1)))
    return 1.0 + (zoom - 1.0) * _ease_out_cubic(t)


def frame_count(*, n_bands: int, push_in: bool, push_in_frames: int, count: int) -> int:
    """How many frames the entrance draws for a card-0 stream of `count` frames (0: none — nothing moves, or the
    stream is too short to show the entrance whole, in which case the still card is better than a half-built one
    held). PURE."""
    need = max(ENTRANCE_FRAMES if n_bands else 0, push_in_frames if push_in else 0)
    if need == 0:
        return 0
    if n_bands and count < ENTRANCE_FRAMES + 1:
        return 0
    return min(need, count)


def frames(final: Any, background: Any, band_boxes: Sequence[Box], n: int, *, zoom: Optional[float] = None,
           zoom_frames: int = 0, anchor: Tuple[int, int] = (540, 640)) -> Iterator[Any]:
    """The entrance's `n` frames (PIL RGB images, the card's size): frame k = the still card with each band at its
    state on frame k (`band_state`), zoomed when `zoom` is given (`zoom_at`). `background` is the card's page with
    nothing drawn on it (the same canvas, the same decoration). Frame k once every band is home and the zoom is done
    is the still card itself — byte for byte the same pixels."""
    from PIL import Image, ImageChops

    if final.size != background.size:
        raise ValueError(f"the card {final.size} and its background {background.size} differ in size")
    w, h = final.size
    starts = schedule(len(band_boxes))
    crops = [final.crop(b) for b in band_boxes]
    # what MOVES is the band's ink only — every pixel the card draws over its page — never a rectangle of the page
    # itself (the gradient and the glow stay where they are: no seam travels with a band)
    masks = []
    for b, crop in zip(band_boxes, crops):
        r, g, bl = ImageChops.difference(crop, background.crop(b)).split()
        masks.append(ImageChops.lighter(ImageChops.lighter(r, g), bl).point(lambda v: 255 if v else 0))
    base = final.copy()
    for b in band_boxes:
        base.paste(background.crop(b), (b[0], b[1]))
    ax, ay = anchor
    for k in range(n):
        states = [band_state(k, s) for s in starts]
        if all(a >= 1.0 and dx == 0 for a, dx in states):
            img = final.copy()
        else:
            img = base.copy()
            for (box, crop, mask, (alpha, dx)) in zip(band_boxes, crops, masks, states):
                if alpha <= 0.0:
                    continue
                level = int(math.floor(255 * alpha + 0.5))
                img.paste(crop, (box[0] + dx, box[1]),
                          mask if level >= 255 else mask.point(lambda v, lv=level: lv if v else 0))
        if zoom is not None:
            z = zoom_at(k, zoom, zoom_frames)
            if z != 1.0:
                box = (ax - ax / z, ay - ay / z, ax + (w - ax) / z, ay + (h - ay) / z)
                img = img.resize((w, h), Image.BICUBIC, box=box)
        yield img
