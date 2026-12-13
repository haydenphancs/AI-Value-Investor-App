"""The Myth vs Fact lesson's viral-style visuals (owner decisions 2026-12-12; worker side, WORKER_CAPABILITY_LESSON_V2).

Owner, 2026-12-12: "Two-lane animated", "Split MYTH vs FACT panel", "Yes, add comment question", mocks round 7
approved ("Approve, build it"); "Scene sheet per lesson", "Yes, reuse the cards". The approved mock scripts are the
fidelity source: `out/marketing_v2_preview/style_mocks_r7/scripts/{lesson_anim_kit,mock_lesson_anim}.py` — every size,
gap and colour here is theirs.

* The SPLIT PICTURE (`draw_split_picture`, the read-back's `lesson_picture` block): the red-scarf figure says the myth
  in a speech bubble (MYTH chip, the myth in curly quotes), then "THE FACT — what really worked" over two warm-white
  cards (the video's fact cards, title + body, verbatim) with a gold check, and the education footer. Text that does
  not fit raises SplitNoFit: the caller draws today's picture instead (never a lost day).
* The ANIMATED VIDEO (`plan` / `render`, the read-back's `lesson_anim` block, a reviewed scene): two lanes (MYTH red,
  FACT blue) under a stage stamp, the story shape's props, then the gold moral and "Did you believe the myth? Comment
  MYTH or FACT" over the dimmed lanes with the disclaimer card's text. The three stages follow the NARRATION's lines;
  the moral and the question follow its last content word. Any failure raises; the caller renders today's video and
  declares `lesson_anim` False with the reason.

No string is drawn that the server did not allow: the block's, the constants mirrored from
app.services.marketing.lesson_visuals (pinned equal by tests), the disclaimer card and the burned narration. Shapes and
Inter Bold only — no image, no face, no logo, no emoji, no music.
"""
from __future__ import annotations

import logging
import math
import os
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)

#: Bump with ANY change to what either surface draws (each is part of its render key).
SPLIT_VERSION = "lesson-split/v2"   # v2 (12-12): 2-3 fact cards
ANIM_LESSON_VERSION = "lesson-anim/v2"   # v2 (12-12): faster narration

# ── mirrors of app.services.marketing.lesson_visuals / app.schemas.marketing (pinned equal by the tests) ──────────
SHAPE_RACE, SHAPE_PILES = "race", "piles"
SHAPES: Tuple[str, ...] = (SHAPE_RACE, SHAPE_PILES)
PICTURE_MYTH_TAG = "MYTH"
PICTURE_HEAD_THE = "THE"
PICTURE_HEAD_FACT = "FACT"
PICTURE_HEAD_NOTE = "— what really worked"
LESSON_EDU_FOOTER = "For education only · Not investment advice"
ANIM_TAG_MYTH, ANIM_TAG_FACT = "MYTH", "FACT"
ANIM_QUESTION: Tuple[str, str] = ("Did you believe", "the myth?")
ANIM_COMMENT: Tuple[str, ...] = ("Comment", "MYTH", "or", "FACT")
SHAPE_MARKS: Dict[str, Tuple[str, ...]] = {SHAPE_RACE: ("=", "?"), SHAPE_PILES: ("$", "PUT IN")}
LESSON_ANIM_FALLBACK_REASONS: Tuple[str, ...] = ("refused", "render_failed", "timeout", "oom", "loudness",
                                                 "interrupted")
RUN_META_LESSON_ANIM_RENDER_TRY = "lesson_anim_render_try"
RUN_META_LESSON_ANIM_RENDER_DRAWN = "lesson_anim_render_drawn"
#: The brand row's word and the lesson kicker (cards.BRAND_ROW_WORD / LESSON_KICKER).
BRAND_WORD, LESSON_KICKER = "Caydex", "INVESTING LESSON"

#: The animation's share of the stage's ONE ffmpeg clock (render.py): its frames, loudness passes and encode end inside
#: it; today's video after any failure shares what is left (≥ PUSH_IN_FALLBACK_MIN_SECONDS of video.RENDER_TIMEOUT).
LESSON_ANIM_BUDGET_SECONDS = 200.0
#: Real seconds the moral holds (owner 2026-12-12: "too fast. i can't read it" → 4.5 s) and the comment question.
MORAL_SECONDS, QUESTION_SECONDS = 4.5, 3.5
MORAL_GAP_SECONDS = 0.3
#: The animated lesson's narration speed-up over MARKETING_TTS_SPEED (owner 2026-12-12: "looks slow. increase speed a
#: bit"), capped at voice.MAX_SPEED; the moral and the question keep their fixed real seconds.
VOICE_SPEED_UP = 1.12
TAIL_SECONDS = 0.4


class SplitNoFit(Exception):
    """The split picture's text does not fit: the caller draws today's picture."""


class LessonAnimRefused(Exception):
    """The animation refused its input or a runtime guard failed: the caller renders today's video."""


def _refuse_unless(ok: bool, what: str) -> None:
    if not ok:
        raise LessonAnimRefused(what)


def _txt(v: Any) -> Optional[str]:
    return v if isinstance(v, str) and v.strip() else None


def picture_block(script: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The read-back's `lesson_picture` block when it reads (the closed shape the web composes), else None (logged)."""
    b = script.get("lesson_picture") if isinstance(script, dict) else None
    if b is None:
        return None
    ok = (isinstance(b, dict) and set(b) == {"v", "myth", "facts"} and b["v"] == 1 and _txt(b["myth"])
          and isinstance(b["facts"], list) and 2 <= len(b["facts"]) <= 3
          and all(isinstance(f, dict) and set(f) == {"title", "body"} and _txt(f["title"]) and _txt(f["body"])
                  for f in b["facts"]))
    if not ok:
        logger.warning("lesson picture: the read-back's lesson_picture block does not read — today's picture")
        return None
    return b


def scene_block(script: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The read-back's `lesson_anim` block when it reads, else None (logged)."""
    b = script.get("lesson_anim") if isinstance(script, dict) else None
    if b is None:
        return None
    ok = (isinstance(b, dict) and set(b) == {"v", "key", "shape", "stamps", "myth_label", "fact_label", "moral"}
          and b["v"] == 1 and b["shape"] in SHAPES and isinstance(b["stamps"], list) and len(b["stamps"]) == 3
          and all(_txt(s) for s in b["stamps"]) and _txt(b["myth_label"]) and _txt(b["fact_label"])
          and isinstance(b["moral"], list) and 2 <= len(b["moral"]) <= 5 and all(_txt(s) for s in b["moral"]))
    if not ok:
        logger.warning("lesson anim: the read-back's lesson_anim block does not read — today's video")
        return None
    return b


def picture_strings(block: Dict[str, Any]) -> List[str]:
    """Exactly what the split picture draws, in order (its `metadata.onscreen_text`)."""
    out = [BRAND_WORD, LESSON_KICKER, PICTURE_MYTH_TAG, block["myth"], PICTURE_HEAD_THE, PICTURE_HEAD_FACT,
           PICTURE_HEAD_NOTE]
    for f in block["facts"]:
        out += [f["title"], f["body"]]
    out.append(LESSON_EDU_FOOTER)
    return list(dict.fromkeys(out))


# ── the kit (lesson_anim_kit.py) ─────────────────────────────────────────────────────────────────────────────────

S = 2                                  # supersample factor
W, H = 1080, 1920
PW, PH = 1080, 1350
TOP_CLEAR, COL_L, COL_R = 270, 80, 880
RAIL_X, RAIL_Y = 900, 900
CX = (COL_L + COL_R) // 2

BG = (10, 17, 34)
NAVY_TOP, NAVY_BOT, GLOW = (14, 24, 48), (6, 9, 18), (60, 50, 10)
GROUND = (51, 65, 85)
PLATE = (17, 27, 52)
PLATE_EDGE = (120, 100, 50)
CARD = (250, 248, 242)
INK2 = (75, 85, 99)
PILL = (40, 52, 84)
WHITE = (255, 255, 255)
GREY = (148, 163, 184)
NOTE = (203, 213, 225)
RED = (248, 113, 113)
BLUE = (96, 165, 250)
GOLD = (246, 196, 69)
GREEN = (74, 222, 128)
BILL = (52, 168, 83)
BILL_DARK = (22, 101, 52)
CAR = (226, 232, 240)
RIVAL = (120, 130, 148)
INK = (10, 12, 18)


def _clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def prog(t, t0, t1):
    return _clamp((t - t0) / (t1 - t0)) if t1 > t0 else float(t >= t1)


def ocubic(p):
    p = _clamp(p)
    return 1 - (1 - p) ** 3


def oback(p):
    p = _clamp(p)
    c1 = 1.70158
    c3 = c1 + 1
    return 1 + c3 * (p - 1) ** 3 + c1 * (p - 1) ** 2


def lerp(a, b, p):
    return a + (b - a) * p


def mix(a, b, t):
    t = _clamp(t)
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


_FONTS: Dict[Tuple[str, int], Any] = {}
_BG: Dict[Tuple[int, int], Any] = {}


def _font(path: str, size: float):
    from PIL import ImageFont

    k = (path, int(round(size * S)))
    if k not in _FONTS:
        _FONTS[k] = ImageFont.truetype(path, k[1])
    return _FONTS[k]


def navy_background(w: int, h: int):
    """House look: navy → black vertical gradient, a soft gold glow top-right (style_kit.canvas). Cached."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter

    if (w, h) not in _BG:
        g = Image.linear_gradient("L").resize((w, h))
        img = Image.composite(Image.new("RGB", (w, h), NAVY_BOT), Image.new("RGB", (w, h), NAVY_TOP), g)
        glow = Image.new("RGB", (w, h), (0, 0, 0))
        ImageDraw.Draw(glow).ellipse([w - 0.48 * w, -0.14 * h, w + 0.24 * w, 0.22 * h], fill=GLOW)
        _BG[(w, h)] = ImageChops.add(img, glow.filter(ImageFilter.GaussianBlur(w * 0.11)))
    return _BG[(w, h)]


class Canvas:
    """Frame pixels; drawn at S×. `drawn` collects every DECLARED string drawn (its whole logical string)."""

    def __init__(self, font_path: str, w: int = W, h: int = H):
        from PIL import ImageDraw

        self.font_path, self.w, self.h = font_path, w, h
        self.im = navy_background(w * S, h * S).copy()
        self.d = ImageDraw.Draw(self.im)
        self.alpha = 1.0
        self.drawn: List[str] = []

    def c(self, col):
        return mix(BG, col, self.alpha)

    def line(self, pts, col, w=6):
        pts = [(x * S, y * S) for x, y in pts]
        ww = max(1, int(round(w * S)))
        self.d.line(pts, fill=self.c(col), width=ww, joint="curve")
        r = ww / 2
        for x, y in (pts[0], pts[-1]):
            self.d.ellipse([x - r, y - r, x + r, y + r], fill=self.c(col))

    def circle(self, cx, cy, r, fill=None, outline=None, w=0):
        self.d.ellipse([(cx - r) * S, (cy - r) * S, (cx + r) * S, (cy + r) * S],
                       fill=self.c(fill) if fill else None, outline=self.c(outline) if outline else None,
                       width=int(round(w * S)))

    def rrect(self, box, r, fill=None, outline=None, w=0):
        x0, y0, x1, y1 = box
        self.d.rounded_rectangle([x0 * S, y0 * S, x1 * S, y1 * S], radius=r * S,
                                 fill=self.c(fill) if fill else None, outline=self.c(outline) if outline else None,
                                 width=int(round(w * S)))

    def poly(self, pts, fill, outline=None, w=0):
        self.d.polygon([(x * S, y * S) for x, y in pts], fill=self.c(fill),
                       outline=self.c(outline) if outline else None, width=int(round(w * S)))

    def tw(self, s, size):
        return self.d.textlength(s, font=_font(self.font_path, size)) / S

    def text(self, x, y, s, size, col, anchor="la", stroke=0, decl: Optional[str] = None):
        if size < 1 or not s.strip():
            return
        self.d.text((x * S, y * S), s, font=_font(self.font_path, size), fill=self.c(col), anchor=anchor,
                    stroke_width=int(round(stroke * S)), stroke_fill=self.c(INK) if stroke else None)
        name = (decl if decl is not None else s).strip()
        if name not in self.drawn:
            self.drawn.append(name)

    def dim(self, amount):
        from PIL import Image, ImageDraw

        if amount > 0:
            self.im = Image.blend(self.im, Image.new("RGB", self.im.size, (5, 8, 18)), _clamp(amount))
            self.d = ImageDraw.Draw(self.im)

    def image(self):
        from PIL import Image

        # a box reduce of the S× drawing (the mock used LANCZOS; the box filter is ~4× cheaper per frame and
        # visually the same on flat shapes and text at 2×)
        return self.im.reduce(S) if self.im.size == (self.w * S, self.h * S) else self.im.resize((self.w, self.h),
                                                                                                 Image.LANCZOS)


def wrap(cv: Canvas, s: str, size: float, max_w: float) -> List[str]:
    out: List[str] = []
    cur = ""
    for word in s.split():
        cand = (cur + " " + word).strip()
        if cur and cv.tw(cand, size) > max_w:
            out.append(cur)
            cur = word
        else:
            cur = cand
    if cur:
        out.append(cur)
    if any(cv.tw(ln, size) > max_w for ln in out):
        raise SplitNoFit(f"a word of {s[:40]!r} is wider than {max_w:.0f}px at {size}px")
    return out


# ── the cast ─────────────────────────────────────────────────────────────────────────────────────────────────────


def figure(cv: Canvas, x, feet, accent, pose="stand", t=0.0, face=1, k=1.0):
    """A faceless stick figure, white, with one scarf in the lane's colour."""
    F = feet
    head = (x, F - 152 * k)
    neck, sh, hip = (x, F - 130 * k), (x, F - 120 * k), (x, F - 70 * k)
    s = face
    if pose == "walk":
        ph = math.sin(t * 2 * math.pi * 2.2)
        legs = [[hip, (x + 10 * k * ph, F - 36 * k), (x + 26 * k * ph, F)],
                [hip, (x - 10 * k * ph, F - 36 * k), (x - 26 * k * ph, F)]]
        hands = [(x - 22 * k * ph, F - 78 * k), (x + 22 * k * ph, F - 78 * k)]
    else:
        legs = [[hip, (x - 9 * k, F - 36 * k), (x - 16 * k, F)], [hip, (x + 9 * k, F - 36 * k), (x + 16 * k, F)]]
        if pose == "polish":
            hands = [(x - 18 * s * k, F - 76 * k), (x + (52 + 16 * math.sin(t * 9)) * s * k, F - 72 * k)]
        elif pose == "hold":
            hands = [(x - 18 * s * k, F - 76 * k), (x + 40 * s * k, F - 104 * k)]
        elif pose == "drop":
            hands = [(x - 18 * s * k, F - 76 * k), (x + 50 * s * k, F - 118 * k + 6 * math.sin(t * 7) * k)]
        elif pose == "shrug":
            hands = [(x - 44 * k, F - 128 * k), (x + 44 * k, F - 128 * k)]
        elif pose == "cheer":
            b = 8 * math.sin(t * 8) * k
            hands = [(x - 38 * k, F - 186 * k + b), (x + 38 * k, F - 186 * k - b)]
        else:
            hands = [(x - 18 * k, F - 74 * k), (x + 18 * k, F - 74 * k)]
    lw = 7 * k
    cv.line([neck, hip], WHITE, lw)
    for leg in legs:
        cv.line(leg, WHITE, lw)
    for hd in hands:
        el = ((sh[0] + hd[0]) / 2 + (4 * k if hd[0] > x else -4 * k), (sh[1] + hd[1]) / 2 + 6 * k)
        cv.line([sh, el, hd], WHITE, lw)
    flutter = 5 * math.sin(t * 6) * k
    cv.line([(x - 12 * k, F - 128 * k), (x + 12 * k, F - 128 * k)], accent, 9 * k)
    cv.line([(x - 6 * s * k, F - 127 * k), (x - 34 * s * k, F - 120 * k + flutter),
             (x - 52 * s * k, F - 126 * k - flutter)], accent, 8 * k)
    cv.circle(head[0], head[1], 20 * k, fill=WHITE)
    return hands


def car(cv: Canvas, x, ground, w=170, col=CAR, wheel_turn=0.0):
    h = w * 0.30
    body_top = ground - 22 - h * 0.62
    cv.poly([(x - w * 0.26, body_top + 2), (x - w * 0.14, body_top - h * 0.62), (x + w * 0.16, body_top - h * 0.62),
             (x + w * 0.32, body_top + 2)], col)
    cv.poly([(x - w * 0.20, body_top), (x - w * 0.12, body_top - h * 0.48), (x - w * 0.01, body_top - h * 0.48),
             (x - w * 0.01, body_top)], mix(col, BG, 0.75))
    cv.poly([(x + w * 0.02, body_top), (x + w * 0.02, body_top - h * 0.48), (x + w * 0.14, body_top - h * 0.48),
             (x + w * 0.25, body_top)], mix(col, BG, 0.75))
    cv.rrect((x - w / 2, body_top, x + w / 2, ground - 16), r=h * 0.30, fill=col)
    for wx in (x - w * 0.30, x + w * 0.30):
        cv.circle(wx, ground - 16, w * 0.105, fill=(30, 34, 44))
        cv.circle(wx, ground - 16, w * 0.045, fill=mix(col, BG, 0.3))
        cv.line([(wx, ground - 16), (wx + math.cos(wheel_turn) * w * 0.07, ground - 16 + math.sin(wheel_turn) * w * 0.07)],
                (30, 34, 44), 3)


def sparkle(cv: Canvas, x, y, r, col=WHITE):
    if r <= 0.5:
        return
    q = r * 0.28
    cv.poly([(x, y - r), (x + q, y - q), (x + r, y), (x + q, y + q), (x, y + r), (x - q, y + q), (x - r, y),
             (x - q, y - q)], col)


def phone(cv: Canvas, x, y, glow=0.0):
    cv.rrect((x - 15, y - 26, x + 15, y + 26), r=6, fill=(30, 41, 59), outline=GREY, w=2)
    cv.rrect((x - 11, y - 20, x + 11, y + 18), r=3, fill=mix((40, 70, 120), BLUE, glow))


def badge(cv: Canvas, x, y, r=17, col=BLUE):
    cv.circle(x, y, r, fill=col)
    cv.line([(x, y - r * 0.5), (x, y + r * 0.4)], INK, r * 0.22)
    cv.line([(x - r * 0.4, y + r * 0.05), (x, y + r * 0.45), (x + r * 0.4, y + r * 0.05)], INK, r * 0.22)


def store(cv: Canvas, x, ground, w=150, h=120, rise=1.0):
    top = ground - h * rise
    cv.rrect((x - w / 2, top, x + w / 2, ground), r=6, fill=(51, 65, 85))
    n = 6
    for i in range(n):
        x0 = x - w / 2 - 8 + i * (w + 16) / n
        cv.poly([(x0, top - 2), (x0 + (w + 16) / n, top - 2), (x0 + (w + 16) / n - 4, top + 26), (x0 + 4, top + 26)],
                BLUE if i % 2 == 0 else WHITE)
    cv.rrect((x - 20, ground - 56 * rise, x + 20, ground), r=3, fill=(15, 23, 42))


def coin(cv: Canvas, x, y, r=14):
    cv.circle(x, y, r, fill=(180, 130, 20))
    cv.circle(x, y - 3, r, fill=GOLD)
    cv.circle(x, y - 3, r * 0.55, outline=(200, 150, 30), w=2)


def pot(cv: Canvas, x, ground, w=110, h=70):
    cv.poly([(x - w / 2, ground - h), (x + w / 2, ground - h), (x + w * 0.38, ground), (x - w * 0.38, ground)],
            (180, 92, 48))
    cv.rrect((x - w / 2 - 8, ground - h - 14, x + w / 2 + 8, ground - h + 4), r=4, fill=(150, 75, 38))


def bill(cv: Canvas, x, y, ang, s=1.0):
    w, h = 34 * s, 18 * s
    ca, sa = math.cos(ang), math.sin(ang)
    pts = [(x + dx * ca - dy * sa, y + dx * sa + dy * ca) for dx, dy in
           ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2))]
    cv.poly(pts, BILL, outline=BILL_DARK, w=2)


_TREE_SEED = random.Random(7)
_TREE_SPOTS = [(_TREE_SEED.uniform(-1, 1), _TREE_SEED.uniform(-1, 1), _TREE_SEED.uniform(-0.6, 0.6)) for _ in range(60)]


def money_tree(cv: Canvas, x, base, g, t=0.0):
    if g <= 0.01:
        return
    trunk_h = 30 + 130 * g
    top = base - trunk_h
    cv.line([(x, base), (x, top)], (120, 72, 36), 6 + 8 * g)
    if g > 0.25:
        cv.line([(x, top + trunk_h * 0.35), (x - 40 * g, top + trunk_h * 0.15)], (120, 72, 36), 4 + 5 * g)
        cv.line([(x, top + trunk_h * 0.45), (x + 46 * g, top + trunk_h * 0.22)], (120, 72, 36), 4 + 5 * g)
    rx, ry = 22 + 110 * g, 16 + 60 * g
    n = int(4 + 52 * g)
    for i, (u, v, a) in enumerate(_TREE_SPOTS[:n]):
        if u * u + v * v > 1:
            u, v = u * 0.7, v * 0.7
        sway = 2.5 * math.sin(t * 3 + i)
        bill(cv, x + u * rx + sway, top + v * ry, a + 0.05 * math.sin(t * 2 + i), s=0.6 + 0.5 * g)


def question_marks(cv: Canvas, x, y, p):
    if p <= 0:
        return
    for i, dx in enumerate((-24, 0, 24)):
        q = oback(prog(p, i * 0.15, i * 0.15 + 0.5))
        if q > 0:
            cv.text(x + dx, y - 8 * q, "?", 40 * q, RED, anchor="ms")


def money_sack(cv: Canvas, x, y, k=1.0):
    cv.circle(x, y + 8 * k, 40 * k, fill=(176, 128, 40))
    cv.poly([(x - 16 * k, y - 26 * k), (x + 16 * k, y - 26 * k), (x + 26 * k, y - 46 * k), (x - 26 * k, y - 46 * k)],
            (176, 128, 40))
    cv.line([(x - 18 * k, y - 28 * k), (x + 18 * k, y - 28 * k)], (110, 76, 20), 6 * k)
    cv.text(x, y + 10 * k, "$", 46 * k, (90, 60, 10), anchor="mm")


def flight(t, t_start, dur, p0, p1, lift, draw):
    u = (t - t_start) / dur
    if 0 <= u < 1:
        e = ocubic(u) if lift < 0 else u
        draw(lerp(p0[0], p1[0], e), lerp(p0[1], p1[1], e) - lift * 4 * e * (1 - e))
    return 0 <= t - (t_start + dur) < 0.35


# ── frame furniture ──────────────────────────────────────────────────────────────────────────────────────────────

GA, GB = 790, 1220


def lane(cv: Canvas, y_label, ground, tag, label, col):
    size = 40
    pw = cv.tw(tag, size) + 28
    cv.rrect((COL_L, y_label, COL_L + pw, y_label + size + 18), r=10, fill=col)
    cv.text(COL_L + 14, y_label + 8, tag, size, INK)
    cv.text(COL_L + pw + 18, y_label + 8, label.upper(), size, col)
    cv.line([(COL_L, ground), (COL_R, ground)], GROUND, 4)


def stamp(cv: Canvas, text, pop):
    cv.text(CX, 346, text, 92 * (0.85 + 0.15 * oback(pop)), WHITE, anchor="mm")


def takeaway(cv: Canvas, lines: Sequence[str], p):
    if p <= 0:
        return
    a = cv.alpha
    cv.alpha = ocubic(p)
    size = 72
    while size > 48 and max(cv.tw(ln, size) for ln in lines) > COL_R - COL_L - 40:
        size -= 2
    y0 = 760 - (len(lines) - 1) * 46
    cv.rrect((COL_L - 10, y0 - 70, COL_R + 10, y0 + (len(lines) - 1) * 92 + 70), r=28, fill=PLATE, outline=PLATE_EDGE,
             w=2)
    for i, ln in enumerate(lines):
        cv.text(CX, y0 + i * 92 - 20 * (1 - ocubic(p)), ln, size, GOLD, anchor="mm")
    cv.alpha = a


def end_question(cv: Canvas, p, disclaimer: str):
    if p <= 0:
        return
    a = cv.alpha
    cv.alpha = ocubic(p)
    cv.rrect((COL_L - 10, 640, COL_R + 10, 990), r=28, fill=PLATE, outline=PLATE_EDGE, w=2)
    cv.text(CX, 720, ANIM_QUESTION[0], 80, WHITE, anchor="mm")
    cv.text(CX, 810, ANIM_QUESTION[1], 80, WHITE, anchor="mm")
    parts = [(ANIM_COMMENT[0] + " ", WHITE), (ANIM_COMMENT[1], RED), (" " + ANIM_COMMENT[2] + " ", WHITE),
             (ANIM_COMMENT[3], BLUE)]
    size = 58
    x = CX - sum(cv.tw(s, size) for s, _ in parts) / 2
    for s, col in parts:
        cv.text(x, 930, s, size, col, anchor="lm")
        x += cv.tw(s, size)
    # the disclaimer card's text (every video burns it): small, in the caption band (no content word is captioned now)
    size = 34
    lines = wrap(cv, disclaimer, size, COL_R - COL_L)
    while len(lines) > 4 and size > 24:
        size -= 2
        lines = wrap(cv, disclaimer, size, COL_R - COL_L)
    _refuse_unless(len(lines) <= 4, "the disclaimer card does not fit under the question")
    for i, ln in enumerate(lines):
        cv.text(CX, 1290 + i * size * 1.3, ln, size, GREY, anchor="ma", decl=disclaimer)
    cv.alpha = a


# ── the two scenes (mock_lesson_anim.py; story time 0-16: stages at 0 / 4 / 8, the moral 11.5, the question 13.7) ──

STAGE_T = (0.0, 4.0, 8.0)
T_STAGES_END, T_MORAL_END, T_END = 11.5, 13.7, 16.0


def _stage(t):
    return 0 if t < 4.0 else 1 if t < 8.0 else 2


def _common(cv: Canvas, t, b):
    st = _stage(min(t, 11.49))
    stamp(cv, b["stamps"][st], prog(t, STAGE_T[st], STAGE_T[st] + 0.45))
    lane(cv, 420, GA, ANIM_TAG_MYTH, b["myth_label"], RED)
    lane(cv, 840, GB, ANIM_TAG_FACT, b["fact_label"], BLUE)
    return st


def _end(cv: Canvas, t, b, disclaimer):
    cv.alpha = 1.0
    cv.dim(dim_at(t))
    takeaway(cv, b["moral"], prog(t, 11.7, 12.2) * (1 - prog(t, 13.6, 13.9)))
    end_question(cv, prog(t, 13.9, 14.4), disclaimer)


def scene_race(cv: Canvas, t: float) -> None:
    """Shape 4 — race / copycats (the approved Tesla mock)."""
    st = _stage(min(t, 11.49))
    figure(cv, 170, GA, RED, "polish" if st == 0 else ("stand" if st == 1 else "shrug"), t, k=1.3)
    car(cv, 375, GA, w=190)
    for ph, dx, dy in ((0.0, -60, -96), (2.1, 40, -112), (4.2, 92, -70)):
        sparkle(cv, 375 + dx * 1.1, GA + dy * 1.15, 17 * max(0.0, math.sin(t * 3.6 + ph)))
    for k, (x1, t0) in enumerate(((577, 4.3), (777, 5.0))):
        p = ocubic(prog(t, t0, t0 + 1.1))
        if p > 0:
            a = cv.alpha
            cv.alpha = _clamp(p * 1.6)
            car(cv, lerp(900, x1, p), GA, w=180, col=RIVAL,
                wheel_turn=-t * 10 * (1 - p))
            if t > t0 + 1.4:
                for ph, dx, dy in ((1.0, -50, -100), (3.0, 60, -80)):
                    sparkle(cv, x1 + dx, GA + dy, 12 * max(0.0, math.sin(t * 3.6 + ph + k)))
            cv.alpha = a
    if st == 2:
        q = ocubic(prog(t, 8.4, 9.0))
        for xm in (474, 677):
            cv.text(xm, GA - 60, "=", 54 * q, GREY, anchor="mm")
        question_marks(cv, 170, GA - 250, prog(t, 8.6, 9.6))
    hands = figure(cv, 165, GB, BLUE, "hold" if st < 2 else "cheer", t, k=1.3)
    if st < 2:
        phone(cv, hands[1][0] + 6, hands[1][1] - 10, glow=0.5 + 0.5 * math.sin(t * 5))
    cars_b = [(400.0, 185.0)]
    sp = ocubic(prog(t, 4.2, 4.9))
    fade_store = 1 - prog(t, 8.0, 8.5)
    if sp > 0 and fade_store > 0:
        a = cv.alpha
        cv.alpha = fade_store
        store(cv, 630, GB, w=170, h=140, rise=sp)
        cv.alpha = a
    p2 = ocubic(prog(t, 5.2, 6.4))
    if p2 > 0:
        cars_b.append((lerp(630, 790, p2), 150.0))
    p3 = oback(prog(t, 8.4, 9.0))
    if p3 > 0:
        cars_b.append((602.0, 150 * _clamp(p3, 0, 1.08)))
    pulse: Set[int] = set()
    if t < 8.0:
        for n, ts in enumerate([0.6 + 0.9 * i for i in range(9)]):
            idx = 0 if (n % 2 == 0 or len(cars_b) == 1) else 1
            tgt = cars_b[min(idx, len(cars_b) - 1)]
            src = (hands[1][0] + 6, hands[1][1] - 40)
            if flight(t, ts, 0.7, src, (tgt[0], GB - 120), 110, lambda x, y: badge(cv, x, y)):
                pulse.add(idx)
    else:
        for n, ts in enumerate([8.6 + 0.55 * i for i in range(6)]):
            idx = n % len(cars_b)
            tgt = cars_b[idx]
            if flight(t, ts, 0.55, (tgt[0], GB - 300), (tgt[0], GB - 110), 0, lambda x, y: badge(cv, x, y)):
                pulse.add(idx)
    for i, (x, w) in enumerate(cars_b):
        if i in pulse:
            cv.rrect((x - w / 2 - 12, GB - w * 0.55 - 30, x + w / 2 + 12, GB + 6), r=18, outline=BLUE, w=4)
        car(cv, x, GB, w=w)


K_GROW = 0.28
COINS_TOTAL = 16
_NORM = math.exp(K_GROW * 11.5) - 1


def _growth(t):
    return (math.exp(K_GROW * min(t, 11.5)) - 1) / _NORM


def _growth_late(t):
    t = min(t, 11.5)
    return 0.12 * ocubic(prog(t, 5.4, 5.9)) + 2.4 * (math.exp(K_GROW * max(0.0, t - 5.6)) - 1) / _NORM


def scene_piles(cv: Canvas, t: float) -> None:
    """Shape 1 — diverging piles (the approved Compound Interest mock): the myth waits, then pours a sack in; the fact
    drops one coin at a time from the start; both PUT IN the same 16 coins; the early tree ends taller."""
    pot(cv, 610, GA)
    if t < 4.0:
        hands = figure(cv, 200, GA, RED, "hold", t, k=1.3)
        phone(cv, hands[1][0] + 6, hands[1][1] - 10, glow=0.7)
        for i in range(4):
            u = ((t * 0.9 + i * 0.25) % 1.0)
            a = cv.alpha
            cv.alpha = 1 - u
            cv.rrect((hands[1][0] + 20 + 14 * i - 8, hands[1][1] - 50 - 90 * u - 8,
                      hands[1][0] + 20 + 14 * i + 8, hands[1][1] - 50 - 90 * u + 8), r=4,
                     fill=(RED, GOLD, BLUE, GREEN)[i])
            cv.alpha = a
    else:
        wp = prog(t, 4.0, 5.0)
        fx = lerp(200, 450, ocubic(wp))
        pose = "walk" if wp < 1 else ("drop" if t < 5.6 else "stand")
        hands = figure(cv, fx, GA, RED, pose, t, k=1.3)
        if t < 5.2:
            money_sack(cv, hands[1][0] + 22, hands[1][1] - 34, k=1.15)
        for i in range(10):
            flight(t, 5.15 + i * 0.05, 0.5, (hands[1][0] + 30, hands[1][1] - 40), (610 + (i % 5 - 2) * 10, GA - 84),
                   90 + 8 * i, lambda x, y, i=i: bill(cv, x, y, 0.7 * math.sin(i * 1.7 + t * 6), 1.0))
    money_tree(cv, 610, GA - 84, _growth_late(t), t)
    for i in range(int(round(COINS_TOTAL * ocubic(prog(t, 5.2, 5.8))))):
        coin(cv, 792, GA - 14 - i * 5, 22)
    cv.text(792, GA + 28, "PUT IN", 24, GREY, anchor="mm")
    hands = figure(cv, 380, GB, BLUE, "drop" if t < 11.5 else "cheer", t, k=1.3)
    pot(cv, 545, GB)
    if t < 11.5:
        k0 = int(max(0.0, t - 0.6) / 0.7)
        for k in range(max(0, k0 - 2), k0 + 1):
            flight(t, 0.6 + k * 0.7, 0.45, (hands[1][0] + 8, hands[1][1] - 8), (545, GB - 80), 50,
                   lambda x, y: coin(cv, x, y, 12))
    money_tree(cv, 545, GB - 84, _growth(t), t)
    n_b = 0 if t < 1.05 else min(COINS_TOTAL, int((min(t, 11.5) - 1.05) / 0.7) + 1)
    for i in range(n_b):
        coin(cv, 792, GB - 14 - i * 5, 22)
    cv.text(792, GB + 28, "PUT IN", 24, GREY, anchor="mm")


SCENES: Dict[str, Callable[[Canvas, float], None]] = {SHAPE_RACE: scene_race, SHAPE_PILES: scene_piles}


# ── the plan: the narration's clock → story time ─────────────────────────────────────────────────────────────────


@dataclass
class LessonPlan:
    block: Dict[str, Any]
    disclaimer: str
    font_path: str
    knots: Tuple[Tuple[float, float], ...]       # (story t, real t), increasing
    frames: int
    caption_words: List[Dict[str, Any]]
    events: List[Tuple[float, str]]
    run_id: str = "?"
    drawn: List[str] = field(default_factory=list)

    @property
    def total(self) -> float:
        return self.frames / FPS


FPS = 30


def _line_spans(words: Sequence[Dict[str, Any]], skip: Optional[int]) -> List[Tuple[int, float, float]]:
    spans: Dict[int, List[float]] = {}
    for w in words:
        line = w.get("line")
        if not isinstance(line, int) or isinstance(line, bool) or line == skip:
            continue
        s, e = float(w["s"]), float(w["e"])
        if line in spans:
            spans[line][0], spans[line][1] = min(spans[line][0], s), max(spans[line][1], e)
        else:
            spans[line] = [s, e]
    return [(ln, a, b) for ln, (a, b) in sorted(spans.items())]


def plan(script: Dict[str, Any], words: Sequence[Dict[str, Any]], narration_seconds: float, *, end_line: Optional[int],
         font_path: str, max_seconds: float, run_id: str = "?") -> LessonPlan:
    """The animation over the narration: its three stages start at the first word of each third of the CONTENT lines
    (every narrated line but the spoken store line, `end_line`), the moral MORAL_GAP_SECONDS after the last content
    word, the question after it; the video ends after the question and after the narration. Raises
    LessonAnimRefused on any input it cannot honour."""
    block = scene_block(script)
    _refuse_unless(block is not None, "no lesson_anim block")
    disclaimer = _txt(script.get("disclaimer_card"))
    _refuse_unless(disclaimer is not None, "no disclaimer card to burn")
    spans = _line_spans(words, end_line)
    _refuse_unless(len(spans) >= 3, f"{len(spans)} narrated content line(s): three stages need three")
    n = len(spans)
    sizes = [n // 3 + (1 if i < n % 3 else 0) for i in range(3)]
    starts = [0.0, spans[sizes[0]][1], spans[sizes[0] + sizes[1]][1]]
    content_end = spans[-1][2]
    moral = content_end + MORAL_GAP_SECONDS
    question = moral + MORAL_SECONDS
    end = max(question + QUESTION_SECONDS, float(narration_seconds) + TAIL_SECONDS)
    _refuse_unless(starts[1] > 1.0 and starts[2] > starts[1] + 1.0 and moral > starts[2] + 1.0,
                   f"stages too short ({starts}, moral {moral:.2f})")
    _refuse_unless(end <= max_seconds, f"{end:.1f}s is over the {max_seconds:.0f}s cap")
    knots = ((0.0, 0.0), (4.0, starts[1]), (8.0, starts[2]), (T_STAGES_END, moral), (T_MORAL_END, question),
             (T_END, end))
    frames = int(math.ceil(end * FPS))
    from marketing import anim_money_map

    caption = anim_money_map.caption_words([w for w in words if w.get("line") != end_line])
    from marketing import sfx

    events = sfx.events_at([(0.0, sfx.OPEN), (starts[1], sfx.SWAP), (starts[2], sfx.SWAP), (moral, sfx.SWAP),
                            (question, sfx.END)], total=frames / FPS)
    return LessonPlan(block=block, disclaimer=disclaimer, font_path=font_path, knots=knots, frames=frames,
                      caption_words=caption, events=events, run_id=run_id)


def story_t(p: LessonPlan, real: float) -> float:
    for (s0, r0), (s1, r1) in zip(p.knots, p.knots[1:]):
        if real <= r1:
            return s0 + (real - r0) * (s1 - s0) / (r1 - r0) if r1 > r0 else s1
    return T_END


def draw_frame(p: LessonPlan, real: float):
    """The frame at real time `real` (seconds) as a PIL RGB image; the strings it drew join `p.drawn`."""
    t = story_t(p, real)
    cv = Canvas(p.font_path)
    _common(cv, t, p.block)
    SCENES[p.block["shape"]](cv, t)
    _end(cv, t, p.block, p.disclaimer)
    for s in cv.drawn:
        if s not in p.drawn:
            p.drawn.append(s)
    return cv.image()


def dim_at(t: float) -> float:
    """How far the frame at story time `t` is dimmed toward deep navy (`_end`)."""
    return 0.82 * ocubic(prog(t, 11.5, 12.1))


def safe_zone_problem(img, dim: float = 0.0) -> Optional[str]:
    """Why `img` draws where the platforms' buttons sit (anything but the background above TOP_CLEAR, or on the right
    rail from RAIL_Y down), or None. The background itself is the house gradient, compared within a small tolerance."""
    from PIL import Image, ImageChops

    bg = navy_background(W * S, H * S).reduce(S)
    if dim > 0:
        bg = Image.blend(bg, Image.new("RGB", bg.size, (5, 8, 18)), _clamp(dim))
    for name, box in (("top", (0, 0, W, TOP_CLEAR)), ("rail", (RAIL_X, RAIL_Y, W, H))):
        diff = ImageChops.difference(img.crop(box), bg.crop(box)).convert("L")
        if diff.getextrema()[1] > 24:
            return f"ink in the {name} zone {box}"
    return None


#: Story times whose frames are checked against the safe zone (every stage, the moral, the question).
CHECK_STORY_T = (2.0, 5.1, 8.5, 11.2, 12.9, 15.5)


def frames(p: LessonPlan, *, deadline: Optional[float] = None, timings: Optional[List[float]] = None) -> Iterator[bytes]:
    """The frames as raw RGB 1080x1920; the frames nearest CHECK_STORY_T are checked against the safe zone
    (LessonAnimRefused). `deadline`: an absolute time.monotonic() (video.RenderTimeout past it)."""
    checks = set()
    for st in CHECK_STORY_T:
        real = next((r0 + (st - s0) * (r1 - r0) / (s1 - s0) for (s0, r0), (s1, r1) in zip(p.knots, p.knots[1:])
                     if s0 <= st <= s1 and s1 > s0), None)
        if real is not None:
            checks.add(min(p.frames - 1, int(real * FPS)))
    for k in range(p.frames):
        if deadline is not None and time.monotonic() > deadline:
            from marketing import video

            raise video.RenderTimeout(f"run {p.run_id}: the lesson animation passed its deadline at frame {k}/{p.frames}")
        t0 = time.perf_counter()
        img = draw_frame(p, k / FPS)
        if k in checks:
            problem = safe_zone_problem(img, dim_at(story_t(p, k / FPS)))
            _refuse_unless(problem is None, f"frame {k}: {problem}")
        data = img.tobytes()
        if timings is not None:
            timings.append(time.perf_counter() - t0)
        yield data


@dataclass(frozen=True)
class LessonStats:
    frames: int
    draw_ms_mean: float
    encode_s: float
    lufs: float
    true_peak: float
    tries: int


def render(p: LessonPlan, *, workdir: str, narration_file: str, fonts_dir: str, threads: int, deadline: float,
           max_seconds: float, heartbeat: Optional[Callable[[], None]] = None,
           out_file: str = "lesson_anim.mp4") -> Tuple[bytes, Any, LessonStats]:
    """The animated MP4 (video.render_anim_video: −14 LUFS two-pass, the probe gate) inside the absolute `deadline`:
    the burned captions over the content words (`captions.build_ass_anim`), the bed (`sfx.write_bed(anim=True)`), the
    guarded frames. Raises LessonAnimRefused / video.Render* / LoudnessFailed / OSError — the caller falls back."""
    from marketing import captions, sfx, video

    if time.monotonic() > deadline:
        raise video.RenderTimeout(f"run {p.run_id}: the lesson animation's deadline passed before it started")
    ass = "captions_lesson.ass"
    with open(os.path.join(workdir, ass), "w", encoding="utf-8") as fh:
        fh.write(captions.build_ass_anim(p.caption_words, captions.font_measurer(p.font_path)))
    bed: Optional[str] = None
    if p.events:
        bed = "sfx_lesson.wav"
        sfx.write_bed(os.path.join(workdir, bed), list(p.events), p.total, anim=True)
    timings: List[float] = []
    data, probe, enc = video.render_anim_video(
        workdir=workdir, frames=frames(p, deadline=deadline, timings=timings), frame_count=p.frames,
        narration_file=narration_file, ass_file=ass, fonts_dir=fonts_dir, threads=threads, deadline=deadline,
        bed_file=bed, out_file=out_file, heartbeat=heartbeat, run_id=p.run_id, max_seconds=max_seconds)
    stats = LessonStats(frames=enc.frames, draw_ms_mean=round(1000 * sum(timings) / len(timings), 2) if timings else 0.0,
                        encode_s=round(enc.encode_s, 2), lufs=round(enc.lufs, 2), true_peak=round(enc.true_peak, 2),
                        tries=enc.tries)
    logger.info("lesson_anim run_id=%s: rendered %s (%s) — %d frames, draw %.1f ms/frame, encode %.1fs, %.1f LUFS, "
                "%.1f dBTP", p.run_id, p.block["key"], p.block["shape"], stats.frames, stats.draw_ms_mean,
                stats.encode_s, stats.lufs, stats.true_peak)
    return data, probe, stats


def onscreen(p: LessonPlan) -> List[str]:
    """What the drawn animation declares (`metadata.onscreen_text`): every string its frames drew."""
    return list(p.drawn)


# ── the split picture (mock_lesson_anim.split_picture) ───────────────────────────────────────────────────────────


def _check_icon(cv: Canvas, x, y):
    cv.circle(x, y, 40, fill=PILL)
    cv.line([(x - 17, y + 1), (x - 5, y + 14), (x + 18, y - 14)], GOLD, 8)


def draw_split_picture(block: Dict[str, Any], font_path: str, logo_path: Optional[str] = None):
    """The split picture (1080x1350) as a PIL RGB image, and the strings it drew. SplitNoFit when its text cannot fit
    at the floor sizes: the caller draws today's picture."""
    from PIL import Image, ImageDraw

    cv = Canvas(font_path, PW, PH)
    if logo_path and os.path.isfile(logo_path):
        tile = Image.open(logo_path).convert("RGBA").resize((52 * S, 52 * S), Image.LANCZOS)
        mask = Image.new("L", tile.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, tile.size[0] - 1, tile.size[1] - 1], radius=11 * S, fill=255)
        cv.im.paste(tile, (64 * S, 48 * S), mask)
    cv.text(64 + 52 + 14, 48 + 26, BRAND_WORD, 32, WHITE, anchor="lm")
    kw = cv.tw(LESSON_KICKER, 26) + 28
    cv.rrect((PW - 64 - kw, 52, PW - 64, 52 + 44), r=10, fill=PILL)
    cv.text(PW - 64 - kw + 14, 52 + 22, LESSON_KICKER, 26, GOLD, anchor="lm")

    # the myth, said by the red-scarf figure: the largest size (46 → 34) at which it takes at most four lines
    bx0, by0, bx1 = 250, 134, PW - 56
    lines: List[str] = []
    size = 46
    while size >= 34:
        lines = wrap(cv, block["myth"], size, bx1 - bx0 - 72)
        if len(lines) <= (3 if size > 38 else 4):
            break
        size -= 2
    if len(lines) > 4 or size < 34:
        raise SplitNoFit(f"the myth takes {len(lines)} lines at the floor size")
    pitch = size * 1.22
    by1 = max(by0 + 250, by0 + 100 + (len(lines) - 1) * pitch + size + 34)
    figure(cv, 140, 420, RED, "hold", 0.3, face=1, k=1.0)
    cv.rrect((bx0, by0, bx1, by1), r=30, fill=PLATE, outline=(70, 88, 130), w=2)
    cv.poly([(bx0 + 1, by0 + 106), (bx0 + 1, by0 + 150), (193, by0 + 132)], (70, 88, 130))
    cv.poly([(bx0 + 4, by0 + 111), (bx0 + 4, by0 + 145), (200, by0 + 132)], PLATE)
    cv.rrect((bx0 + 36, by0 + 32, bx0 + 36 + cv.tw(PICTURE_MYTH_TAG, 26) + 26, by0 + 32 + 42), r=10, fill=RED)
    cv.text(bx0 + 36 + 13, by0 + 32 + 21, PICTURE_MYTH_TAG, 26, INK, anchor="lm")
    y = by0 + 100 + max(0, 3 - len(lines)) * 26 if by1 == by0 + 250 else by0 + 100
    for ln in lines:
        cv.text(bx0 + 36, y, ln, size, WHITE, decl=block["myth"])
        y += pitch

    # the fact: the two-tone heading, then the warm-white cards
    head_y = max(506, int(by1 + 122))
    cv.text(64, head_y, PICTURE_HEAD_THE, 52, WHITE, anchor="ls")
    cv.text(64 + cv.tw(PICTURE_HEAD_THE + " ", 52), head_y, PICTURE_HEAD_FACT, 52, GOLD, anchor="ls")
    cv.text(64 + cv.tw(PICTURE_HEAD_THE + " " + PICTURE_HEAD_FACT, 52) + 18, head_y, PICTURE_HEAD_NOTE, 30, NOTE,
            anchor="ls")
    top, bot, gap = head_y + 30, 1236, 20
    facts = block["facts"]
    h = (bot - top - gap * (len(facts) - 1)) / len(facts)
    tx = 56 + 140
    width = PW - 56 - 40 - tx
    for i, f in enumerate(facts):
        y0 = top + i * (h + gap)
        for t_size, d_size in ((40, 31), (36, 28), (32, 26), (30, 24)):
            tl = wrap(cv, f["title"], t_size, width)
            dl = wrap(cv, f["body"], d_size, width)
            block_h = len(tl) * t_size * 1.15 + 14 + len(dl) * d_size * 1.22
            if len(tl) <= 2 and block_h <= h - 48:
                break
        else:
            raise SplitNoFit(f"fact card {i} does not fit its {h:.0f}px card")
        cv.rrect((56, y0, PW - 56, y0 + h), r=26, fill=CARD)
        _check_icon(cv, 56 + 76, y0 + h / 2)
        ty = y0 + (h - block_h) / 2
        for ln in tl:
            cv.text(tx, ty, ln, t_size, INK, decl=f["title"])
            ty += t_size * 1.15
        ty += 14
        for ln in dl:
            cv.text(tx, ty, ln, d_size, INK2, decl=f["body"])
            ty += d_size * 1.22
    cv.text(PW / 2, PH - 50, LESSON_EDU_FOOTER, 24, GREY, anchor="mm")
    return cv.image(), list(cv.drawn)
