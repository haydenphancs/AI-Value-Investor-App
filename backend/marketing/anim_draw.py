"""
The ANIMATED Money Map's drawing kit (VIDEO_FEATURE_MM_ANIMATED, owner 2026-12-06: "Yes, as recommended") — pure Pillow
helpers for `anim_money_map.py`, ported from the approved mock (scratchpad `series_a/series_a.py`, round 4): easings,
box maths, ink layers cut from the approved stills, supersampled shapes (`aa`, `rrect`, `polyline`, `sheen`), and the
motion-only CAST — the faceless Clerk and the paper bills (owner decision (a): Money Map only) and the app scene's
phone mock (SAMPLE data only, its "Sample data" pill part of the phone layer).

Every size, gap and colour here is the approved mock's (rules marketing.md §5: "a size, gap or colour comes from the
family's approved mock script"); the palette is look.py's own. Nothing here draws a record's figure: the cast is shapes,
the phone draws only cards.APP_BEAT_TEXT and cards.APP_SAMPLE_VALUES. No emoji, no glyph that is not Inter Bold.

`Cast` refuses any series but "money_map" (`AnimRefused`): the Clerk and the bills are the Money Map's alone.
No app.*, no network, no I/O.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from marketing import cards, look

W, H = 1080, 1920
#: The supersampling factor of every motion-only shape (the mock's SS).
SS = 3
#: The burned-caption band (cards.CAPTION_BAND_Y): nothing of the animation's own is placed in it. news-v30 (owner
#: 2026-12-10, "we should avoid these area"): the captions moved down with every video's — was the mock's (1170, 1310).
CAP_BAND: Tuple[int, int] = cards.CAPTION_BAND_Y
#: The platform UI (TikTok / Reels / Facebook): the cover's big badge stays between these. news-v30: the top clears the
#: platforms' back / search icons (cards.TOP_CLEAR, 270; was 220).
UNSAFE_TOP, UNSAFE_BOTTOM = cards.TOP_CLEAR, 1920 - 400
#: The right-rail buttons (TikTok / Reels / Facebook) — news-v30: every video's (cards.RAIL, x ≥ 900 from y 900; was
#: x ≥ 930 for y 900-1500).
RAIL: Tuple[int, int, int, int] = cards.RAIL

# palette — look.py's own (the cards' rect identification `tuple(fill) == CARD …` depends on them being equal)
NAVY_BOT = look.NAVY_BOT
WHITE = look.WHITE
SUB = look.SUB
CARD = look.CARD
INK = look.INK
GOLD = look.GOLD
GOLD_INK = look.GOLD_INK
GREY = look.GREY
BAR_TRACK = look.BAR_TRACK
BAR_FILL = look.BAR_FILL
NOTE_PANEL = look.NOTE_PANEL
TILE = look.TILE
DIVIDER = look.DIVIDER
DETAIL = look.DETAIL
BRAND_OUTLINE = look.BRAND_OUTLINE
SEG: Tuple[Tuple[int, int, int], ...] = tuple(look.SEG_COLORS[:3])
BADGE_FILL = look.SERIES_BADGE_FILLS["money_map"]
#: The phone mock's own colours (the app's chart: cost of sales, operating expense, tax, net profit) — graphic only,
#: SAMPLE data; and its grid and baseline. The approved mock's, verbatim.
PHONE_RED = (239, 68, 68)
PHONE_ORANGE = (249, 115, 22)
PHONE_YELLOW = (234, 179, 8)
PHONE_GREEN = (34, 197, 94)
PHONE_GRID = (44, 56, 86)
PHONE_BASELINE = (110, 120, 140)
#: The phone (x0, y0, x1, y1): above the caption band. news-v30: moved down 140 px with the brand row (look.VIDEO_FRAME:
#: y 140 → 280, so the phone keeps its 26 px under the row's foot; was y 222-1100) — below the platforms' top icons,
#: above the caption band (cards.CAPTION_BAND_Y, now from 1290) and left of the rail.
PHONE_BOX: Tuple[int, int, int, int] = (236, 362, 844, 1240)
#: Every app-scene string sits this far inside its panel (the pill's text: APP_PILL_PAD).
APP_PAD = 12
APP_PILL_PAD = 8

Box = Tuple[float, float, float, float]


class AnimRefused(Exception):
    """The animation cannot be drawn faithfully for this record (`reason`, a short slug; the message says what). Always
    mapped to the declared fallback "refused" — today's build-up video. Raised explicitly (never `assert`, which
    `python -O` strips)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        super().__init__(f"{reason}: {detail}" if detail else reason)


def refuse_unless(ok: Any, reason: str, detail: str = "") -> None:
    """AnimRefused(reason, detail) unless `ok`."""
    if not ok:
        raise AnimRefused(reason, detail)


# ── easing ──────────────────────────────────────────────────────────────────────────────────────────────────────────


def c01(x: float) -> float:
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def ocubic(t: float) -> float:
    t = c01(t)
    return 1 - (1 - t) ** 3


def iocubic(t: float) -> float:
    t = c01(t)
    return 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def prog(t: float, a: float, d: float) -> float:
    return c01((t - a) / d) if d > 0 else float(t >= a)


def span(t: float, ab: Tuple[float, float]) -> float:
    return prog(t, ab[0], ab[1] - ab[0])


def lerp(a: float, b: float, u: float) -> float:
    return a + (b - a) * u


# ── box maths ───────────────────────────────────────────────────────────────────────────────────────────────────────


def pad(b: Sequence[float], p: float) -> Box:
    return (b[0] - p, b[1] - p, b[2] + p, b[3] + p)


def union(*bs: Optional[Sequence[float]]) -> Box:
    got = [b for b in bs if b]
    return (min(b[0] for b in got), min(b[1] for b in got), max(b[2] for b in got), max(b[3] for b in got))


def inside(inner: Sequence[float], outer: Sequence[float], p: float = 0) -> bool:
    return (inner[0] >= outer[0] + p and inner[1] >= outer[1] + p and inner[2] <= outer[2] - p
            and inner[3] <= outer[3] - p)


def overlaps(a: Sequence[float], b: Sequence[float], p: float = 0) -> bool:
    return not (a[2] + p <= b[0] or b[2] + p <= a[0] or a[3] + p <= b[1] or b[3] + p <= a[1])


def shrink(b: Sequence[float], p: float) -> Box:
    return (b[0] + p, b[1] + p, b[2] - p, b[3] - p)


def iou(a: Sequence[float], b: Sequence[float]) -> float:
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def xform(box: Sequence[float], src: Sequence[float], dst_xy: Sequence[float], s: float) -> Box:
    """`box` (frame coords, inside a layer whose top-left is src[0], src[1]) after the layer is drawn at dst_xy,
    scaled s."""
    return (dst_xy[0] + (box[0] - src[0]) * s, dst_xy[1] + (box[1] - src[1]) * s,
            dst_xy[0] + (box[2] - src[0]) * s, dst_xy[1] + (box[3] - src[1]) * s)


# ── layers (ink cut from the approved stills) ────────────────────────────────────────────────────────────────────────


def ink_layer(img: Any, box: Sequence[float], ref: Any) -> Tuple[Any, Any]:
    """(crop, mask) of what `img` draws over `ref` (an image, or a flat colour) inside `box` — a binary mask, as
    motion.frames cuts its bands."""
    from PIL import Image, ImageChops

    b = tuple(int(round(v)) for v in box)
    crop = img.crop(b)
    refc = ref.crop(b) if isinstance(ref, Image.Image) else Image.new("RGB", crop.size, ref)
    r, g, bl = ImageChops.difference(crop, refc).split()
    m = ImageChops.lighter(ImageChops.lighter(r, g), bl).point(lambda v: 255 if v else 0)
    return crop, m


def alpha_mask(mask: Any, alpha: float) -> Any:
    if alpha >= 1:
        return mask
    lv = int(round(255 * max(0.0, alpha)))
    return mask.point(lambda v, lv=lv: (v * lv) // 255)


def paste(frame: Any, layer: Tuple[Any, Any], xy: Sequence[float], alpha: float = 1.0) -> None:
    crop, mask = layer
    if alpha <= 0:
        return
    frame.paste(crop, (int(round(xy[0])), int(round(xy[1]))), alpha_mask(mask, alpha))


def scaled(layer: Tuple[Any, Any], s: float) -> Tuple[Any, Any]:
    from PIL import Image

    crop, mask = layer
    w, h = max(1, int(round(crop.width * s))), max(1, int(round(crop.height * s)))
    return crop.resize((w, h), Image.LANCZOS), mask.resize((w, h), Image.LANCZOS)


# ── supersampled shapes ─────────────────────────────────────────────────────────────────────────────────────────────


def aa(frame: Any, box: Sequence[float], painter: Callable[[Any, Callable[[float, float], Tuple[float, float]]], None],
       opacity: float = 1.0, clip: Any = None) -> None:
    """A supersampled RGBA patch over `box`; painter(draw, f) with f mapping frame coords → patch coords."""
    from PIL import Image, ImageChops, ImageDraw

    x0, y0 = int(math.floor(box[0])), int(math.floor(box[1]))
    x1, y1 = int(math.ceil(box[2])), int(math.ceil(box[3]))
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
    if x1 <= x0 or y1 <= y0 or opacity <= 0:
        return
    patch = Image.new("RGBA", ((x1 - x0) * SS, (y1 - y0) * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(patch)
    painter(d, lambda x, y: ((x - x0) * SS, (y - y0) * SS))
    small = patch.resize((x1 - x0, y1 - y0), Image.LANCZOS)
    a = small.getchannel("A")
    if opacity < 1:
        a = a.point(lambda v: int(v * opacity))
    if clip is not None:
        a = ImageChops.multiply(a, clip.crop((x0, y0, x1, y1)))
    frame.paste(small.convert("RGB"), (x0, y0), a)


def rrect(frame: Any, box: Sequence[float], r: float, fill: Any = None, outline: Any = None, width: float = 0,
          opacity: float = 1.0, clip: Any = None) -> None:
    def p(d: Any, f: Callable[[float, float], Tuple[float, float]]) -> None:
        d.rounded_rectangle([f(box[0], box[1]), f(box[2], box[3])], radius=max(0, r) * SS, fill=fill, outline=outline,
                            width=int(width * SS))
    aa(frame, pad(box, 2 + width), p, opacity, clip)


def polyline(frame: Any, pts: Sequence[Tuple[float, float]], color: Any, width: float, opacity: float = 1.0,
             clip: Any = None) -> None:
    if len(pts) < 2:
        return
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    pd_ = width + 2

    def p(d: Any, f: Callable[[float, float], Tuple[float, float]]) -> None:
        sp = [f(x, y) for x, y in pts]
        d.line(sp, fill=color, width=int(width * SS), joint="curve")
        r = width * SS / 2
        for (x, y) in sp:
            d.ellipse([x - r, y - r, x + r, y + r], fill=color)
    aa(frame, (min(xs) - pd_, min(ys) - pd_, max(xs) + pd_, max(ys) + pd_), p, opacity, clip)


def sheen(img: Any, box: Sequence[float], q: float, alpha: int = 90) -> None:
    """A diagonal light band crossing `box` (clipped to it) as q goes 0..1 — motion only, no new pixels outside box."""
    from PIL import Image, ImageDraw

    if not 0 <= q < 1:
        return
    clipm = Image.new("L", (W, H), 0)
    ImageDraw.Draw(clipm).rectangle(list(box), fill=255)
    cx = lerp(box[0] - 80, box[2] + 80, iocubic(q))

    def p(d: Any, f: Callable[[float, float], Tuple[float, float]]) -> None:
        d.polygon([f(cx - 40, box[1]), f(cx + 10, box[1]), f(cx + 40, box[3]), f(cx - 10, box[3])],
                  fill=(255, 255, 255, alpha))
    aa(img, tuple(box), p, 1.0, clip=clipm)


def ring_path(box: Sequence[float], radius: float = 16) -> List[Tuple[float, float]]:
    """The teaching ring's closed path around `box` (rounded corners of `radius`), clockwise from the top-left
    straight — drawn progressively (`polyline` over its first share)."""
    x0, y0, x1, y1 = box
    r = radius
    pts: List[Tuple[float, float]] = []
    segs: List[Any] = [((x0 + r, y0), (x1 - r, y0)), ("arc", (x1 - r, y0 + r), -90, 0), ((x1, y0 + r), (x1, y1 - r)),
                       ("arc", (x1 - r, y1 - r), 0, 90), ((x1 - r, y1), (x0 + r, y1)),
                       ("arc", (x0 + r, y1 - r), 90, 180), ((x0, y1 - r), (x0, y0 + r)),
                       ("arc", (x0 + r, y0 + r), 180, 270)]
    for s in segs:
        if s[0] == "arc":
            c, a0, a1 = s[1], s[2], s[3]
            for k in range(13):
                a = math.radians(lerp(a0, a1, k / 12))
                pts.append((c[0] + r * math.cos(a), c[1] + r * math.sin(a)))
        else:
            n = 40
            for k in range(n + 1):
                pts.append((lerp(s[0][0], s[1][0], k / n), lerp(s[0][1], s[1][1], k / n)))
    pts.append(pts[0])
    return pts


class Fonts:
    """Inter Bold at a size (cards._font through look: the face every card draws with) and a text's ink box."""

    def __init__(self, font_path: str, engine: str) -> None:
        self.font_path = font_path
        self.engine = engine

    def font(self, px: float) -> Any:
        return cards._font(self.font_path, int(px), self.engine)

    def text_box(self, x: float, y: float, s: str, px: float, anchor: str) -> Tuple[int, int, int, int]:
        from PIL import Image, ImageDraw

        return tuple(int(v) for v in ImageDraw.Draw(Image.new("L", (1, 1))).textbbox(  # type: ignore[return-value]
            (x, y), s, font=self.font(px), anchor=anchor))


# ── the cast (Money Map only) ───────────────────────────────────────────────────────────────────────────────────────


def clerk_geometry(cx: float, feet: float, t: float, mode: str = "walk", facing: int = 1,
                   arm: float = 0.0) -> Tuple[List[List[Tuple[float, float]]], Tuple[float, float],
                                              Tuple[float, float, float, float], Box, Box]:
    """The faceless Clerk's shapes at full size (`Cast.clerk`; 2026-12-10 also the walker, walker.py, at half size):
    (stroke polylines, head centre, folder box, the paint box, the tight box). Pure."""
    F, s = feet, facing
    head = (cx, F - 174)
    neck, hip, sh = (cx, F - 147), (cx, F - 80), (cx, F - 132)
    if mode == "walk":
        pose = int(t / 0.25) % 2
        feet_pts = [(cx - 30, F), (cx + 30, F)] if pose == 0 else [(cx - 6, F), (cx + 10, F)]
        knees = [(cx - 14, F - 40), (cx + 16, F - 40)] if pose == 0 else [(cx + 4, F - 42), (cx - 2, F - 38)]
        hands = ([(cx - 26 * s, F - 88), (cx + 26 * s, F - 92)] if pose == 0
                 else [(cx + 22 * s, F - 90), (cx - 20 * s, F - 92)])
    else:
        feet_pts = [(cx - 18, F), (cx + 18, F)]
        knees = [(cx - 10, F - 40), (cx + 10, F - 40)]
        bob = 6 * math.sin(2 * math.pi * t / 0.9) if mode == "idle" else 0.0
        hands = [(cx - 24 * s, F - 86), (cx + 30 * s, F - 96 + bob)]
    if arm > 0:
        tgt = (cx + 64 * s, F - 196)
        hands = [hands[0], (lerp(hands[1][0], tgt[0], arm), lerp(hands[1][1], tgt[1], arm))]
    lines = [[neck, hip], [hip, knees[0], feet_pts[0]], [hip, knees[1], feet_pts[1]],
             [sh, ((sh[0] + hands[0][0]) / 2, (sh[1] + hands[0][1]) / 2 + 6), hands[0]],
             [sh, ((sh[0] + hands[1][0]) / 2, (sh[1] + hands[1][1]) / 2 + (6 if arm < 0.5 else -4)), hands[1]]]
    fh = hands[0] if arm > 0 else hands[1]
    folder = (fh[0] - 22, fh[1] - 4, fh[0] + 22, fh[1] + 30)
    box = (cx - 110, F - 214, cx + 110, F + 10)
    pts_all = [q for seg in lines for q in seg]
    tight = (min(min(q[0] for q in pts_all) - 5, head[0] - 30, folder[0] - 2),
             min(min(q[1] for q in pts_all) - 5, head[1] - 30, folder[1] - 2),
             max(max(q[0] for q in pts_all) + 5, head[0] + 30, folder[2] + 2),
             max(max(q[1] for q in pts_all) + 5, head[1] + 30, folder[3] + 2))
    return lines, head, folder, box, tight


def paint_clerk(d: Any, f: Callable[[float, float], Tuple[float, float]], lines: Sequence[Sequence[Tuple[float, float]]],
                head: Tuple[float, float], folder: Sequence[float], scale: float = 1.0) -> None:
    """Paint `clerk_geometry`'s shapes through `f` (frame coords → supersampled patch coords), strokes × `scale`."""
    w = max(1, int(round(8 * SS * scale)))
    for seg in lines:
        pts = [f(*q) for q in seg]
        d.line(pts, fill=WHITE, width=w, joint="curve")
        for (x, y) in pts:
            d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=WHITE)
    hx, hy = f(*head)
    r = 26 * SS * scale
    d.ellipse([hx - r, hy - r, hx + r, hy + r], outline=WHITE, width=w)
    d.rounded_rectangle([f(folder[0], folder[1]), f(folder[2], folder[3])], radius=4 * SS * scale, fill=TILE,
                        outline=DIVIDER, width=max(1, int(round(2 * SS * scale))))


class Cast:
    """The motion-only cast of the animated Money Map (owner decision (a), 2026-12-06): the faceless Clerk, the paper
    bills and the app scene's phone mock. Refuses any series but "money_map" (AnimRefused "series")."""

    SERIES = "money_map"

    def __init__(self, series: Any, fonts: Fonts) -> None:
        refuse_unless(series == self.SERIES, "series", f"the cast is the Money Map's alone, not {str(series)[:40]}'s")
        self.fonts = fonts

    @staticmethod
    def clerk(frame: Any, cx: float, feet: float, t: float, mode: str = "walk", facing: int = 1, arm: float = 0.0,
              opacity: float = 1.0) -> Box:
        """The faceless stick figure (shapes only: a ring for the head, round-capped strokes, a folder): head radius
        26 at feet − 174, stroke 8, a walk cycle of 0.25 s, an idle bob of 6 px over 0.9 s, a folder 44×34. Returns
        its tight box (for the overlap registry)."""
        lines, head, folder, box, tight = clerk_geometry(cx, feet, t, mode, facing, arm)

        def p(d: Any, f: Callable[[float, float], Tuple[float, float]]) -> None:
            paint_clerk(d, f, lines, head, folder)
        aa(frame, box, p, opacity)
        return tight

    @staticmethod
    def bill(frame: Any, c: Sequence[float], angle: float, opacity: float) -> Tuple[int, int, int, int]:
        """A paper bill (a blank 80×42 tile, radius 5 — never a figure on it) centred on `c`, rotated `angle`°."""
        from PIL import Image, ImageDraw

        tile = Image.new("RGBA", (80 * SS, 42 * SS), (0, 0, 0, 0))
        d = ImageDraw.Draw(tile)
        d.rounded_rectangle([4 * SS, 4 * SS, 76 * SS, 38 * SS], radius=5 * SS, fill=TILE, outline=DIVIDER, width=2 * SS)
        tile = tile.rotate(angle, resample=Image.BICUBIC, expand=True)
        tile = tile.resize((tile.width // SS, tile.height // SS), Image.LANCZOS)
        a = tile.getchannel("A")
        if opacity < 1:
            a = a.point(lambda v: int(v * opacity))
        x0, y0 = int(round(c[0] - tile.width / 2)), int(round(c[1] - tile.height / 2))
        frame.paste(tile.convert("RGB"), (x0, y0), a)
        return (x0, y0, x0 + tile.width, y0 + tile.height)

    def phone(self) -> "Phone":
        """The app scene's phone mock (`Phone`): drawn, never a screenshot; SAMPLE data only."""
        return Phone(self.fonts)


class Phone:
    """The app scene's phone mock — a SIMPLIFIED illustration of the app's "How {TICKER} Makes Money" card, drawn from
    shapes over SAMPLE data only (cards.APP_SAMPLE_VALUES; never a company's figure): three bars, two legends, and the
    gold "Sample data" pill — PART of this one layer, so it is on screen whenever a sample figure is. No "%" anywhere.

    `layer` (an RGBA full frame), `strings` ([{text, bbox, panel}]), `box` (the phone), `card` (its card panel),
    `pill` (the pill's box). Layout checked at build (AnimRefused "app_layout"): every string one of cards.APP_BEAT_TEXT
    / APP_SAMPLE_VALUES, inside its panel with ≥ APP_PAD px (the pill's text ≥ APP_PILL_PAD), no two strings within
    4 px, no "%", the phone above the caption band."""

    def __init__(self, fonts: Fonts) -> None:
        from PIL import Image, ImageDraw

        PH = PHONE_BOX
        SCR = (PH[0] + 20, PH[1] + 62, PH[2] - 20, PH[3] - 20)
        CARDB = (SCR[0] + 14, SCR[1] + 20, SCR[2] - 14, SCR[3] - 96)
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        cx0, cx1 = CARDB[0] + 28, CARDB[2] - 28
        base = CARDB[1] + 420
        topy = CARDB[1] + 96
        hgt = base - topy                       # revenue = 10.0 → hgt px
        pp = hgt / 10.0
        bw = 92
        xs = [cx0 + 36, (cx0 + cx1) / 2 - bw / 2, cx1 - 36 - bw]
        segs_rev = [(6.0, SEG[0]), (4.0, SEG[1])]
        costs = [(5.5, PHONE_RED), (2.9, PHONE_ORANGE), (0.4, PHONE_YELLOW)]
        net = 1.2
        dots: List[Tuple[float, float, Tuple[int, int, int]]] = []
        strings: List[Tuple[str, Tuple[float, float], int, str, Tuple[int, int, int], str]] = []
        tsize, lsize, hsize, psize = 30, 22, 22, 26
        strings.append(("How SAMPLE Makes Money", (CARDB[0] + 24, CARDB[1] + 26), tsize, "la", WHITE, "card"))
        strings.append(("Net Profit", (xs[2] + bw / 2, base - net * pp - 12), 20, "ms", SUB, "card"))
        lx0, lx1 = CARDB[0] + 24, (CARDB[0] + CARDB[2]) / 2 - 10
        rx0, rx1 = (CARDB[0] + CARDB[2]) / 2 + 10, CARDB[2] - 24
        ly = base + 52
        strings.append(("Revenue Sources", (lx0, ly), hsize, "ls", WHITE, "card"))
        strings.append(("Costs & Profit", (rx0, ly), hsize, "ls", WHITE, "card"))
        rows_l = [("Product A", "$6.0B", SEG[0]), ("Product B", "$4.0B", SEG[1])]
        rows_r = [("Cost of Sales", "$5.5B", PHONE_RED), ("Op. Expense", "$2.9B", PHONE_ORANGE),
                  ("Tax", "$0.4B", PHONE_YELLOW), ("Net Profit", "$1.2B", PHONE_GREEN)]
        step = 34
        for k, (nm, v, col) in enumerate(rows_l):
            y = ly + 38 + k * step
            dots.append((lx0 + 8, y - 8, col))
            strings.append((nm, (lx0 + 24, y), lsize, "ls", WHITE, "card"))
            strings.append((v, (lx1, y), lsize, "rs", WHITE, "card"))
        for k, (nm, v, col) in enumerate(rows_r):
            y = ly + 38 + k * step
            dots.append((rx0 + 8, y - 8, col))
            strings.append((nm, (rx0 + 24, y), lsize, "ls", WHITE, "card"))
            strings.append((v, (rx1, y), lsize, "rs", WHITE, "card"))
        pw = fonts.font(psize).getlength("Sample data") + 44
        pill = (SCR[2] - 18 - pw, SCR[3] - 72, SCR[2] - 18, SCR[3] - 22)
        strings.append(("Sample data", ((pill[0] + pill[2]) / 2, (pill[1] + pill[3]) / 2), psize, "mm", INK, "pill"))

        def p(d: Any, f: Callable[[float, float], Tuple[float, float]]) -> None:
            d.rounded_rectangle([f(PH[0], PH[1]), f(PH[2], PH[3])], radius=64 * SS, fill=INK, outline=BRAND_OUTLINE,
                                width=8 * SS)
            d.rectangle([f(*SCR[:2]), f(*SCR[2:])], fill=NAVY_BOT)
            d.rounded_rectangle([f((PH[0] + PH[2]) / 2 - 60, PH[1] + 18), f((PH[0] + PH[2]) / 2 + 60, PH[1] + 48)],
                                radius=15 * SS, fill=NAVY_BOT)
            d.rounded_rectangle([f(*CARDB[:2]), f(*CARDB[2:])], radius=26 * SS, fill=NOTE_PANEL)
            for k in range(5):                  # grid lines (no axis labels)
                y = base - k * hgt / 4
                d.line([f(cx0, y), f(cx1, y)], fill=PHONE_GRID, width=SS)
            y = topy
            for v, col in segs_rev:             # revenue bar: segments top-down, as the app stacks them
                d.rectangle([f(xs[0], y), f(xs[0] + bw, y + v * pp)], fill=col)
                y += v * pp
            y = topy
            for v, col in costs:                # costs fall from the revenue top
                d.rectangle([f(xs[1], y), f(xs[1] + bw, y + v * pp)], fill=col)
                y += v * pp
            d.rectangle([f(xs[2], base - net * pp), f(xs[2] + bw, base)], fill=PHONE_GREEN)
            d.line([f(cx0, base), f(cx1, base)], fill=PHONE_BASELINE, width=2 * SS)
            for (cxd, cyd, col) in dots:
                r = 8 * SS
                x, y = f(cxd, cyd)
                d.ellipse([x - r, y - r, x + r, y + r], fill=col)
            d.rounded_rectangle([f(pill[0], pill[1]), f(pill[2], pill[3])], radius=12 * SS, fill=GOLD)

        ox, oy = PH[0] - 8, PH[1] - 8
        big = Image.new("RGBA", ((PH[2] - PH[0] + 16) * SS, (PH[3] - PH[1] + 16) * SS), (0, 0, 0, 0))
        p(ImageDraw.Draw(big), lambda x, y: ((x - ox) * SS, (y - oy) * SS))
        small = big.resize((big.width // SS, big.height // SS), Image.LANCZOS)
        layer.paste(small, (ox, oy), small)
        d = ImageDraw.Draw(layer)
        out: List[Dict[str, Any]] = []
        allowed = set(cards.APP_BEAT_TEXT) | set(cards.APP_SAMPLE_VALUES)
        for s, xy, px, anc, col, panel in strings:
            refuse_unless(s in allowed, "app_layout", f"{s!r} is not a declared app-scene string")
            d.text(xy, s, font=fonts.font(px), fill=col, anchor=anc)
            out.append({"text": s, "bbox": fonts.text_box(xy[0], xy[1], s, px, anc), "panel": panel})
        panels = {"card": CARDB, "pill": pill}
        for o in out:
            pb_ = panels[o["panel"]]
            pad_ = APP_PAD if o["panel"] == "card" else APP_PILL_PAD
            refuse_unless(inside(o["bbox"], pb_, pad_), "app_layout",
                          f"{o['text']!r} is not {pad_}px inside its panel")
        for i, a in enumerate(out):
            for b in out[i + 1:]:
                refuse_unless(not overlaps(a["bbox"], b["bbox"], 4), "app_layout",
                              f"{a['text']!r} and {b['text']!r} touch")
        refuse_unless(not any("%" in o["text"] for o in out), "app_layout", "a % on the phone")
        refuse_unless(PH[3] < CAP_BAND[0], "app_layout", "the phone enters the caption band")
        self.layer = layer
        self.strings = out
        self.box = PH
        self.card = CARDB
        self.pill = pill
