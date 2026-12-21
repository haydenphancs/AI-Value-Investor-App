"""The two "money story" videos (owner-approved looks, 2026-12-19), drawn from a story dict and nothing else.

Input: the `spec` of `app/services/marketing/money_stories.py` (this process never imports `app.*`), one logo image per
company, the spoken lines. Every word on screen is the spec's own; a word that does not fit at a readable size raises
`StoryRefused` so the caller tries the next company — never clipped, never shrunk to nothing.

* ``money_one``: a question with the surprising number → the blocks of every $100 of revenue → the same blocks become one
  $100 and the costs come out of it → what is left → the answer.
* ``money_rivals`` / ``money_pair``: two TRUE rivals, circles to scale by revenue, gold = profit in real dollars.

NOT a worker stage yet: only `scripts/marketing_story_samples.py` calls it.
"""

from __future__ import annotations

import json
import math
import subprocess
import wave
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

W, H, FPS = 1080, 1920, 30
STORY_VIDEO_VERSION = "story-video/v1"
SPEC_VERSION = "money-story/v1"
ASSETS = Path(__file__).parent / "assets"
X0, X1, MID = 80, 880, 480                    # inside every platform's buttons (cards.RAIL)
TOP, BOT = 675, 1320
CAPTION_Y = 1430
MIN_PX = 30
INK, GOLD, SUB = (13, 18, 30), (255, 205, 64), (184, 194, 214)
GREEN, BLUE, RED, VIOLET, TEAL = (34, 160, 92), (47, 111, 237), (200, 52, 52), (122, 84, 214), (20, 132, 150)
ORANGE, GREY, PANEL = (196, 104, 28), (74, 84, 110), (28, 35, 54)
BLOCK_COLORS = (GREEN, BLUE, VIOLET, TEAL)
MAX_SECONDS = 32.0                           # the approved length is 24-30 s

Words = List[Tuple[str, float, float]]


class StoryRefused(ValueError):
    """This story cannot be drawn honestly and readably; try the next company."""


@lru_cache(maxsize=256)
def _font(px: int) -> Any:
    from PIL import ImageFont
    return ImageFont.truetype(str(ASSETS / "fonts" / "Inter-Bold.ttf"), max(8, px))


def fit(s: str, px: int, maxw: float, floor: int = MIN_PX) -> int:
    """The largest size ≤ ``px`` at which ``s`` fits ``maxw``; refuses below ``floor``."""
    while _font(px).getlength(s) > maxw:
        px -= 2
        if px < floor:
            raise StoryRefused(f"text_too_wide: {s!r}")
    return px


def text(d: Any, xy: Tuple[float, float], s: str, px: int, fill: Any, anchor: str = "mm",
         maxw: Optional[float] = None, floor: int = MIN_PX) -> None:
    d.text(xy, s, font=_font(fit(s, px, maxw, floor) if maxw else px), fill=fill, anchor=anchor)


def two_lines(d: Any, y: float, s: str, px: int, fill: Any, maxw: float = 780) -> None:
    """One line at ``px``; else two balanced ones; else refused."""
    if _font(px).getlength(s) <= maxw:
        return text(d, (MID, y), s, px, fill)
    ws = s.split()
    if len(ws) < 2:
        return text(d, (MID, y), s, px, fill, maxw=maxw)
    cut = min(range(1, len(ws)), key=lambda i: max(_font(px).getlength(" ".join(ws[:i])),
                                                    _font(px).getlength(" ".join(ws[i:]))))
    a, b = " ".join(ws[:cut]), " ".join(ws[cut:])
    size = min(fit(a, px, maxw), fit(b, px, maxw))
    text(d, (MID, y - size * .58), a, size, fill)
    text(d, (MID, y + size * .58), b, size, fill)


def clamp(x: float) -> float:
    return min(1.0, max(0.0, x))


def ease(x: float) -> float:
    return 1 - (1 - clamp(x)) ** 3


def lerp(a: float, b: float, x: float) -> float:
    return a + (b - a) * x


def pop(t: float, t0: float, d: float = .3) -> float:
    x = (t - t0) / d
    return 0.0 if x <= 0 else 1.0 if x >= 1 else 1 + 2.2 * (x - 1) ** 3 + 1.2 * (x - 1) ** 2


def mix(a: Sequence[int], b: Sequence[int], x: float) -> Tuple[int, ...]:
    return tuple(int(lerp(p, q, x)) for p, q in zip(a, b))


def box(d: Any, b: Sequence[float], r: float, fill: Any) -> None:
    if b[2] - b[0] >= 2 and b[3] - b[1] >= 2:
        d.rounded_rectangle([int(x) for x in b], int(r), fill=fill)


def logo_disc(path: Path, r: int) -> Any:
    """The logo whole inside a white disc (a dark one when the logo itself is white: Disney's vanished)."""
    from PIL import Image, ImageDraw
    im = Image.open(path).convert("RGBA")
    bb = im.getchannel("A").getbbox()
    if bb is None:
        raise StoryRefused(f"logo_empty: {path.name}")
    im = im.crop(bb)
    out = Image.new("RGBA", (4 * r, 4 * r), (255, 255, 255, 0))
    grey, alpha = im.convert("L").getdata(), im.getchannel("A").getdata()
    inked = [g for g, o in zip(grey, alpha) if o > 128]
    pale = bool(inked) and sum(g > 225 for g in inked) > .5 * len(inked) and im.getpixel((0, 0))[3] < 128
    ImageDraw.Draw(out).ellipse((0, 0, 4 * r - 1, 4 * r - 1), fill=(38, 62, 140) if pale else "white")
    k = 2 * r * 1.62 / math.hypot(*im.size)   # its diagonal stays inside the circle
    k = k if im.size[0] != im.size[1] else 2 * r * 1.5 / math.hypot(*im.size)
    im = im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))), Image.LANCZOS)
    out.alpha_composite(im, ((out.width - im.width) // 2, (out.height - im.height) // 2))
    return out.resize((2 * r, 2 * r), Image.LANCZOS)


def put(img: Any, im: Any, cx: float, cy: float, scale: float = 1.0) -> None:
    from PIL import Image
    if scale <= .02:
        return
    if abs(scale - 1) > .001:
        im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.LANCZOS)
    img.paste(im, (int(cx - im.width / 2), int(cy - im.height / 2)), im)


def icon(d: Any, kind: str, x: float, y: float, s: float, c: Any, bg: Any) -> None:
    """Simple shapes only: no emoji, no brand artwork, no person."""
    w = max(3, int(.07 * s))

    def line(*p: Tuple[float, float], k: float = 1) -> None:
        d.line([(x + a * s, y + b * s) for a, b in p], fill=c, width=max(3, int(w * k)), joint="curve")

    def rect(a: float, b: float, e: float, f: float, r: float = .05, hollow: bool = False, col: Any = None) -> None:
        d.rounded_rectangle((x + a * s, y + b * s, x + e * s, y + f * s), max(1, int(r * s)),
                            fill=None if hollow else (col or c), outline=c if hollow else None, width=w)

    def dot(a: float, b: float, r: float, col: Any = None, hollow: bool = False) -> None:
        d.ellipse((x + (a - r) * s, y + (b - r) * s, x + (a + r) * s, y + (b + r) * s),
                  fill=None if hollow else (col or c), outline=c if hollow else None, width=w)

    def poly(*p: Tuple[float, float], col: Any = None) -> None:
        d.polygon([(x + a * s, y + b * s) for a, b in p], fill=col or c)

    if kind == "cart":
        line((-.5, -.36), (-.34, -.36), (-.2, .16), (.36, .16))
        poly((-.3, -.22), (.48, -.22), (.38, .06), (-.22, .06))
        dot(-.12, .34, .08), dot(.28, .34, .08)
    elif kind == "screen":
        rect(-.5, -.36, .5, .22, hollow=True), line((-.2, .38), (.2, .38)), line((0, .22), (0, .38))
    elif kind == "cloud":
        dot(-.22, .06, .2), dot(.04, -.1, .27), dot(.28, .08, .18), rect(-.24, .04, .3, .26, .1)
    elif kind == "work":
        rect(-.46, -.2, .46, .36, .06), rect(-.17, -.36, .17, -.1, .05, hollow=True)
        d.rectangle((x - .46 * s, y + .04 * s, x + .46 * s, y + .09 * s), fill=bg)
    elif kind == "chip":
        for q in (-.2, 0, .2):
            line((q, -.46), (q, .46), k=.8), line((-.46, q), (.46, q), k=.8)
        rect(-.32, -.32, .32, .32, .06), rect(-.15, -.15, .15, .15, .03, col=bg)
    elif kind == "game":
        rect(-.5, -.24, .5, .28, .22), line((0, 0), (0, 0))
        d.rectangle((x - .32 * s, y - .02 * s, x - .1 * s, y + .05 * s), fill=bg)
        d.rectangle((x - .245 * s, y - .095 * s, x - .175 * s, y + .125 * s), fill=bg)
        dot(.17, .08, .055, bg), dot(.3, -.05, .055, bg)
    elif kind == "search":
        dot(-.08, -.08, .3, hollow=True), line((.14, .14), (.42, .42), k=1.5)
    elif kind == "ad":
        poly((-.1, -.16), (.34, -.42), (.34, .38), (-.1, .14)), rect(-.46, -.16, -.06, .14, .05)
        line((-.28, .14), (-.2, .42), k=1.4)
    elif kind == "tag":
        poly((-.44, -.4), (.06, -.4), (.46, .04), (.04, .44), (-.44, -.02)), dot(-.22, -.2, .07, bg)
    elif kind == "ticket":
        rect(-.5, -.28, .5, .28, .06), dot(-.5, 0, .1, bg), dot(.5, 0, .1, bg)
        for q in (-.18, -.02, .14):
            d.rectangle((x + .12 * s, y + q * s, x + .17 * s, y + (q + .08) * s), fill=bg)
    elif kind == "home":
        poly((-.5, -.02), (0, -.46), (.5, -.02)), rect(-.34, -.06, .34, .42, .03), rect(-.1, .12, .1, .42, .02, col=bg)
    elif kind == "drink":
        poly((-.28, -.24), (.28, -.24), (.2, .46), (-.2, .46)), rect(-.34, -.32, .34, -.2, .03)
        line((.02, -.3), (.12, -.5), (.28, -.5), k=.9)
    elif kind == "drop":
        poly((0, -.5), (.27, .06), (-.27, .06)), dot(0, .14, .29)
    elif kind == "car":
        poly((-.3, -.04), (-.18, -.3), (.18, -.3), (.32, -.04)), rect(-.5, -.06, .5, .22, .08)
        dot(-.27, .24, .12, bg), dot(.27, .24, .12, bg), dot(-.27, .24, .08), dot(.27, .24, .08)
    elif kind == "bolt":
        poly((.12, -.5), (-.3, .08), (-.02, .08), (-.12, .5), (.3, -.1), (.02, -.1))
    elif kind == "globe":
        dot(0, 0, .44, hollow=True), line((-.42, 0), (.42, 0), k=.8)
        d.ellipse((x - .2 * s, y - .44 * s, x + .2 * s, y + .44 * s), outline=c, width=max(3, int(w * .8)))
    else:                                     # "more"
        for q in (-.3, 0, .3):
            dot(q, 0, .1)


def bills(img: Any, t: float, x0: float, x1: float, floor_y: float, span: float, seed: int) -> None:
    """Paper bills falling behind the hero picture; gone before they reach a word below it."""
    import numpy as np
    from PIL import Image, ImageDraw
    rng = np.random.default_rng(seed)
    n = 16
    for k in range(n):
        a = span * k / n
        x, sw, sz = rng.uniform(x0, x1), rng.uniform(-1, 1), rng.uniform(.8, 1.2)
        p = (t + .3 - a) / .75
        if not 0 < p < 1:
            continue
        b = Image.new("RGBA", (int(170 * sz), int(84 * sz)), (0, 0, 0, 0))
        d = ImageDraw.Draw(b)
        d.rounded_rectangle((0, 0, b.width - 1, b.height - 1), 10, fill=(150, 224, 172), outline=(12, 96, 54), width=5)
        d.ellipse((b.width / 2 - 22, b.height / 2 - 22, b.width / 2 + 22, b.height / 2 + 22), outline=(12, 96, 54), width=5)
        b = b.rotate(30 * sw + 220 * sw * p, expand=True, resample=Image.BICUBIC)
        img.paste(b, (int(x + 60 * sw * math.sin(p * 5) - b.width / 2), int(-100 + (floor_y + 100) * p * p - b.height / 2)), b)


def caption(d: Any, lines: Sequence[Words], t: float) -> None:
    for ws in lines:
        if not ws or not ws[0][1] - .02 <= t <= ws[-1][2] + .12:
            continue
        for i in range(0, len(ws), 3):
            g = ws[i:i + 3]
            end = ws[i + 3][1] if i + 3 < len(ws) else g[-1][2] + .12
            if g[0][1] - .02 <= t < end:
                s = " ".join(w for w, _, _ in g)
                f = _font(fit(s, 62, 760))
                x = MID - f.getlength(s) / 2
                for w, a, b in g:
                    d.text((x, CAPTION_Y), w, font=f, fill=GOLD if a <= t < b + .03 else "white", anchor="lm")
                    x += f.getlength(w + " ")
                return


@lru_cache(maxsize=1)
def _brand_mark() -> Any:
    from PIL import Image
    return Image.open(ASSETS / "brand" / "caydex-logo.png").convert("RGBA").resize((44, 44), Image.LANCZOS)


def furniture(img: Any, d: Any, spec: Mapping[str, Any]) -> None:
    b = _brand_mark()
    img.paste(b, (88, 282), b)
    d.text((144, 304), "Caydex", font=_font(30), fill="white", anchor="lm")
    for i, s in enumerate(spec["foot"]):
        text(d, (MID, (1546 if len(spec["foot"]) < 3 else 1524) + 29 * i), s, 25, (170, 180, 202), maxw=800, floor=20)


def pill(d: Any, cy: float, s: str, q: float, fill: Any, half: float = 370, h: float = 108, cx: float = MID) -> None:
    if q > 0:
        px = fit(s, 50, 2 * half - 60)
        box(d, (cx - half * q, cy - h / 2 * min(1, q), cx + half * q, cy + h / 2 * min(1, q)), h / 2, fill)
        if q > .25:
            text(d, (cx, cy), s, int(px * min(1, q)), INK)


class Timeline:
    """Spoken lines by role: the pictures follow the voice, never a fixed clock."""

    def __init__(self, spec: Mapping[str, Any], words: Sequence[Words], end: float) -> None:
        roles = [ln["role"] for ln in spec["lines"]]
        if len(roles) != len(words) or any(not w for w in words) or len(set(roles)) != len(roles):
            raise StoryRefused("lines_and_voice_differ")
        self.words, self.end = list(words), end
        self._at = {r: w[0][1] for r, w in zip(roles, words)}
        self._w = dict(zip(roles, words))

    def at(self, role: str) -> float:
        return self._at[role]

    def part_number(self, role: str) -> float:
        """When the amount of the FIRST part is said (its line opens with "Of every hundred dollars …")."""
        ws = self._w[role]
        comma = next((i for i, w in enumerate(ws) if w[0].endswith(",")), -1)
        return ws[comma + 1][1] if 0 <= comma < len(ws) - 1 else ws[0][1]


class OneCompany:
    """``money_one``."""

    MIN_H = 7.0

    def __init__(self, spec: Mapping[str, Any], logos: Sequence[Path], tl: Timeline) -> None:
        self.s, self.tl = spec, tl
        self.logo = logo_disc(logos[0], 78)
        bl = spec["blocks"]
        self.n = [int(b["amount"].lstrip("$")) for b in bl]
        left, costs = spec["left"]["n"], [c["n"] for c in spec["costs"]]
        if sum(self.n) != 100 or sum(costs) + left != 100:
            raise StoryRefused("amounts_do_not_add_up")
        tiles = [i for i, b in enumerate(bl) if b["gold"] and b["share"] < 12]
        self.tile = tiles[0] if tiles else None
        if self.tile is not None and self.tile != len(bl) - 1:
            raise StoryRefused("tile_not_last")
        self.at = [tl.part_number("part0")] + [tl.at(f"part{i}") for i in range(1, len(bl))]
        col, k = [], 0
        for b in bl:
            col.append(GOLD if b["gold"] else GREY if b["label"] == "Everything else" else BLOCK_COLORS[k % 4])
            k += 0 if b["gold"] or b["label"] == "Everything else" else 1
        self.col = col
        self.top = TOP if self.tile is not None else 600
        self.u = (BOT - self.top) / 100
        # Heights follow the shares, except that a labelled sliver is made tall enough to read, taken from the largest.
        self.h = [b["share"] for b in bl]
        for i in range(len(bl)):
            if i != self.tile and self.h[i] < self.MIN_H:
                self.h[self.h.index(max(self.h))] -= self.MIN_H - self.h[i]
                self.h[i] = self.MIN_H

    def sfx(self) -> List[Tuple[float, str]]:
        t = self.tl
        return [(a, "whoosh") for a in self.at] + [(t.at(r), "whoosh") for r in ("all", "goods", "running", "left")] + \
               [(t.at("payoff"), "tick"), (t.at("follow"), "tick")]

    def head(self, img: Any, d: Any, label: str, v: str) -> None:
        put(img, self.logo, 168, 446, .95)
        text(d, (270, 388), label, 40, SUB, "lm", 600)
        text(d, (270, 470), v, 84, "white", "lm", 600)

    def question(self, img: Any, d: Any, t: float, moving: bool) -> None:
        h, p = self.s["hook"], ease(t / .35) if moving else 1.0
        if moving:
            bills(img, t, 420, 540, 420, 2.6, sum(map(ord, self.s["symbols"][0])))
        put(img, self.logo, MID, 428)
        two_lines(d, 590, h["top"], 62, "white")
        cy, w, hh = 830 + 8 * math.sin(t * 3), lerp(240, 270, p), lerp(130, 145, p)
        if h["icon"] == "question":            # one hundred dollars, most of it gone: the question itself
            n = int(h["big"].lstrip("$"))
            box(d, (MID - w, cy - hh, MID + w, cy + hh), 34, PANEL)
            x = MID - w + 2 * w * ease(t / 1.1 if moving else 1) * n / 100
            box(d, (MID - w, cy - hh, max(MID - w + 40, x), cy + hh), 34, GOLD)
            text(d, (MID, cy), "?", 210, "white" if n < 45 else INK)
        else:
            box(d, (MID - w, cy - hh, MID + w, cy + hh), 34, GOLD)
            icon(d, h["icon"], MID, cy, 210, INK, GOLD)
        text(d, (MID, 1110), h["big"], 200 if h["big"].startswith("$") else 88, GOLD, maxw=790)
        two_lines(d, 1290, h["bottom"], 58, "white")

    def blocks(self, img: Any, d: Any, t: float, merge: float) -> None:
        y = float(BOT)
        for i, b in enumerate(self.s["blocks"]):
            p = ease((t - self.at[i]) / .5)
            if p <= 0:
                break
            h = self.h[i] * self.u * p
            if h >= 4:
                box(d, (X0, y - h, X1, y - 3 * (1 - merge)), min(18, h / 3), mix(self.col[i], GREEN, merge))
            full = self.h[i] * self.u
            if i != self.tile and p > .75 and merge < .35:
                ink = INK if self.col[i] == GOLD else "white"
                m, s = y - h / 2, min(120, full * .62)
                icon(d, b["icon"], X0 + 92, m, s, ink, self.col[i])
                text(d, (X0 + 176, m), b["label"], int(min(46, max(28, full * .74))), ink, "lm", 385, 28)
                d.text((X1 - 30, m), b["amount"], font=_font(int(min(104, max(34, full * .62)))), fill=ink, anchor="rm")
            y -= h

    def gold_tile(self, d: Any, label: str, amount: str, ic: Optional[str], y: float, h: float, q: float,
                  fill: Any = GOLD, ink: Any = INK) -> None:
        box(d, (MID - 400 * q, y - h / 2, MID + 400 * q, y + h / 2), 28, fill)
        if q < .95:
            return
        if ic:
            icon(d, ic, X0 + 92, y, 96, ink, fill)
        x = X0 + (176 if ic else 40)
        text(d, (x, y), label, 48, ink, "lm", X1 - 34 - _font(92).getlength(amount) - 24 - x, 28)
        d.text((X1 - 34, y), amount, font=_font(92), fill=ink, anchor="rm")

    def money(self, img: Any, d: Any, t: float) -> None:
        s, tl = self.s, self.tl
        t_all, t_goods, t_run, t_left, t_pay = (tl.at(r) for r in ("all", "goods", "running", "left", "payoff"))
        goods, run = s["costs"]
        out, merge = ease((t - t_left - .1) / .45), ease((t - t_all) / .45)
        if t < t_all:
            seen = sum(n * ease((t - a) / .5) for n, a in zip(self.n, self.at))
            self.head(img, d, s["head"] if seen < .5 or seen > 99.5 else "Added up so far", f"${seen:.0f}")
        else:
            answer = s["kind"] != "thin" and t >= t_pay
            now = 100 if answer else 100 - goods["n"] * ease((t - t_goods) / .6) - run["n"] * ease((t - t_run) / .6)
            self.head(img, d, s["head"], f"${now:.0f} left" if t >= t_goods and not answer else "$100")
        box(d, (X0, self.top, X1, BOT), 24, mix(PANEL, INK, out))
        if t < self.at[0]:
            text(d, (MID, (self.top + BOT) / 2), "$100", 250, (70, 82, 112))
        if merge < 1:
            self.blocks(img, d, t, merge)
        if self.tile is not None and t > self.at[self.tile] and merge < 1:
            b = s["blocks"][self.tile]
            self.gold_tile(d, b["label"], b["amount"], b["icon"], 604, 120, pop(t, self.at[self.tile] + .1))
            d.polygon([(445, 662), (515, 662), (480, 692)], fill=GOLD)
        if merge >= .35:
            if out <= 0 and merge >= 1:
                box(d, (X0, self.top, X1, BOT), 18, GREEN)
            if t < t_goods:
                text(d, (MID, (self.top + BOT) / 2 + 20), "$100", 250, "white")
                text(d, (MID, self.top + 90), s["sum"], 56, "white", maxw=740)
            y = float(BOT)
            for c, at, col in ((goods, t_goods, RED), (run, t_run, ORANGE)):
                full, p = c["n"] * self.u, ease((t - at) / .6)
                if p > 0 and out < 1:
                    ink = mix((255, 255, 255), INK, out)
                    box(d, (X0, y - full * p, X1, y), min(18, full / 3), mix(col, INK, out))
                    if p > .7:
                        m = y - full * p / 2
                        num = _font(int(min(112, max(34, full * .74))))
                        room = X1 - 30 - num.getlength(c["amount"]) - 28 - (X0 + 36)
                        text(d, (X0 + 36, m), c["label"], int(min(54, max(30, full * .72))), ink, "lm", room, 28)
                        d.text((X1 - 30, m), c["amount"], font=num, fill=ink, anchor="rm")
                y -= full * p + (3 if p > 0 else 0)
            left = s["left"]
            if t < t_left and t > t_run + .6 and left["n"] >= 14:
                m = self.top + left["n"] * self.u / 2
                d.text((X1 - 30, m), left["amount"], font=_font(int(min(112, left["n"] * self.u * .74))), fill="white", anchor="rm")
            if out > 0:
                self.ending(d, t, out, t_pay)
        pill(d, 1238, s["follow"], pop(t, tl.at("follow")), GOLD)

    def panel(self, d: Any, b: Sequence[float], amount: str, label: str, q: float) -> None:
        """One big figure on its own: what is left, or the one thing that pays for everything."""
        box(d, b, 34, GREEN)
        if q > .8:
            m = (b[1] + b[3]) / 2
            text(d, (MID, m - 40), amount, 250, "white")
            text(d, (MID, m + 140), label, 54, "white", maxw=720)

    def ending(self, d: Any, t: float, out: float, t_pay: float) -> None:
        s, gold = self.s, next((b for b in self.s["blocks"] if b["gold"]), None)
        left, top = s["left"], s["blocks"][s["top"]]
        full = left["n"] * self.u
        back = ease((t - t_pay) / .4)
        if back < .5 or s["kind"] == "thin":   # the part that is left opens into a panel of its own
            b = [X0, lerp(self.top, 640, out), X1, lerp(self.top + max(6, full), 1100, out)]
            return self.panel(d, b, left["amount"], left["label"], out)
        if gold is None:
            return self.panel(d, [X0, 640, X1, 1100], top["amount"], f"of every $100: {top['label'].lower()}", 1)
        rows = sorted((b for b in s["blocks"] if b["label"] != "Everything else"), key=lambda b: -b["share"])[:2]
        pair = rows if gold in rows else [top, gold]
        for k, b in enumerate(pair):           # the answer: the line people think of beside the biggest one
            self.gold_tile(d, b["label"], b["amount"], b["icon"], 750 + 235 * k, 205, 1 if back > .8 else .94,
                           GOLD if b["gold"] else GREEN, INK if b["gold"] else "white")

    def frame(self, t: float) -> Any:
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (W, H), INK)
        d = ImageDraw.Draw(img)
        loop = t > self.tl.end - .5            # the last half second is the first picture: it loops
        if loop or t < self.tl.at("part0") - .03:
            self.question(img, d, 9 if loop else t, not loop)
        else:
            self.money(img, d, t)
        furniture(img, d, self.s)
        caption(d, self.tl.words, t)
        return img


class Pair:
    """``money_pair``: both keep the same of every $100; index 1 is bigger, so it makes more."""

    BIG = 300
    COLS = (((200, 32, 44), (0, 93, 170)), ((122, 84, 214), (20, 132, 150)), ((196, 104, 28), (47, 111, 237)))

    def __init__(self, spec: Mapping[str, Any], logos: Sequence[Path], tl: Timeline) -> None:
        self.s, self.tl = spec, tl
        self.logos = [logo_disc(p, 74) for p in logos]
        k = spec["size"] ** -.5                # areas to scale: equal gold areas are equal profits
        self.big = min(self.BIG, (X1 - X0 - 30) / 2 / (1 + k))
        self.small = self.big * k
        self.cols = self.COLS[sum(map(ord, "".join(spec["symbols"]))) % len(self.COLS)]
        if self.small < 45:
            raise StoryRefused("circle_too_small")

    def sfx(self) -> List[Tuple[float, str]]:
        t = self.tl
        return [(t.at("question"), "whoosh"), (t.at("a"), "tick"), (t.at("b"), "tick"), (t.at("size"), "whoosh"),
                (t.at("profit"), "tick"), (t.at("follow"), "tick")]

    @staticmethod
    def pie(img: Any, cx: float, cy: float, r: float, share: float, col: Any, p: float = 1.0) -> None:
        from PIL import Image, ImageDraw
        k, s = 3, int(2 * r * 3) + 6
        im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        b = (3, 3, s - 4, s - 4)
        d.ellipse(b, fill=col)
        if p > 0:
            d.pieslice(b, -90, -90 + 360 * share / 100 * p, fill=GOLD)
        im = im.resize((s // k, s // k), Image.LANCZOS)
        img.paste(im, (int(cx - im.width / 2), int(cy - im.height / 2)), im)

    def frame(self, t: float) -> Any:
        from PIL import Image, ImageDraw
        s, tl, end = self.s, self.tl, self.tl.end
        img = Image.new("RGB", (W, H), INK)
        d = ImageDraw.Draw(img)
        loop = t > end - .5
        t_q, t_a, t_b, t_size, t_pro = (tl.at(r) for r in ("question", "a", "b", "size", "profit"))
        g = ease((t - t_size) / .7) if not loop else 1 - ease((t - (end - .5)) / .4)
        rb, ra = lerp(175, self.big, g), lerp(175, self.small, g)
        cb, cs = X0 + self.big + 2, X1 - self.small - 2
        xb, xa = lerp(275, cb, g), lerp(685, cs, g)
        yb, ya = lerp(850, 878, g), lerp(850, 878 + self.big - self.small, g)
        grow = 1.0 if loop else .35 + .65 * ease(t / 1.0)
        self.pie(img, xb, yb, rb, s["shares"][1], self.cols[1], grow)
        self.pie(img, xa, ya, ra, s["shares"][0], self.cols[0], grow)
        la_x, la_y = lerp(685, min(cs, X1 - 84), g), lerp(460, ya - ra - 200, g)
        put(img, self.logos[1], lerp(275, 168, g), 460)
        put(img, self.logos[0], la_x, la_y, lerp(1, .85, g))
        if g < .5:
            if t < t_q and not loop:
                bills(img, t, 625, 745, 440, 2.6, 8)
            for x, v in ((685, s["keeps"][0]), (275, s["keeps"][1])):
                text(d, (x, 605), v, 118, GOLD)
            text(d, (MID, 1080), s["under"], 46, SUB, maxw=780)
            if t < t_q - .02 or loop:
                pill(d, 1206, s["hook"]["label"], 1.0, "white", 360, 112)
            elif t < t_a - .02:
                pill(d, 1206, s["hook"]["question"], pop(t, t_q), (64, 214, 130), 380, 112)
            elif t < t_b:
                pill(d, 1206, s["why_both"], pop(t, t_a), "white", 360, 112)
            else:
                pill(d, 1206, s["difference"], pop(t, t_b), GOLD, 360, 112)
        else:
            text(d, (262, 420), s["takes_in"], 44, SUB, "lm", 400)
            text(d, (262, 503), s["revenue"][1], 84, "white", "lm")
            text(d, (la_x, ya - ra - 92), s["revenue"][0], 50, "white")
            if t < t_pro:
                pill(d, 908, s["size_label"], pop(t, t_size + .9), "white", self.big - 36, 124, cb)
            else:
                text(d, (cb, 958), s["gold"], 42, "white")
                q1, q2 = pop(t, t_pro + .5), pop(t, t_pro + 1.6)
                if q1 > .1:
                    text(d, (cb, 873), s["profit"][1], int(112 * q1), GOLD)
                if q2 > .1:
                    text(d, (la_x, ya + ra + 38), s["profit"][0], int(50 * q2), GOLD)
            pill(d, 1304, s["follow"], pop(t, tl.at("follow")), GOLD, 330, 96)
        furniture(img, d, s)
        caption(d, tl.words, t)
        return img


class Rivals:
    """``money_rivals``: index 0 takes in more (or the same), index 1 makes more. One picture that changes in place:
    circles to scale by revenue, the gold slice of each, then that gold in real dollars."""

    CY = 862

    def __init__(self, spec: Mapping[str, Any], logos: Sequence[Path], tl: Timeline) -> None:
        self.s, self.tl = spec, tl
        self.logos = [logo_disc(p, 62) for p in logos]
        k = spec["size"] ** .5
        self.r = [min(208, (X1 - X0 - 24) / 2 / (1 + k))]
        self.r.append(self.r[0] * k)
        if min(self.r) < 60 or max(self.r) > 212:
            raise StoryRefused("circle_size")
        self.cx = [X0 + max(self.r[0], 190), X1 - max(self.r[1], 190)]
        if self.cx[1] - self.cx[0] < sum(self.r) + 20:
            self.cx = [X0 + self.r[0], X1 - self.r[1]]
        self.cols = Pair.COLS[sum(map(ord, "".join(spec["symbols"]))) % len(Pair.COLS)]

    def sfx(self) -> List[Tuple[float, str]]:
        t = self.tl
        return [(t.at("question"), "whoosh"), (t.at("a"), "tick"), (t.at("b"), "tick"), (t.at("profit"), "whoosh"),
                (t.at("follow"), "tick")]

    def frame(self, t: float) -> Any:
        from PIL import Image, ImageDraw
        s, tl = self.s, self.tl
        img = Image.new("RGB", (W, H), INK)
        d = ImageDraw.Draw(img)
        loop = t > tl.end - .5
        t_q, t_a, t_b, t_p = (tl.at(x) for x in ("question", "a", "b", "profit"))
        if loop:
            t = 0.0
        said, grow = (t_a, t_b), 1.0 if loop else .55 + .45 * ease(t / .6)
        if t < t_q and not loop:
            bills(img, t, self.cx[1] - 60, self.cx[1] + 60, 402, 2.6, 8)
        for i in (0, 1):
            x, r, kept = self.cx[i], self.r[i] * grow, ease((t - said[i]) / .6)
            Pair.pie(img, x, self.CY, r, s["shares"][i], self.cols[i], kept)
            put(img, self.logos[i], x, 402)
            text(d, (x, 496), s["names"][i], 42, "white", maxw=300)
            if t >= t_p:
                q = pop(t, t_p + (1.6 if i == 0 else .5))
                num, col = (s["profit"][i], GOLD) if q > 0 else (s["keeps"][i], GOLD)
                px = int(92 * (q if q > 0 else 1))
            elif kept > 0:
                num, col, px = s["keeps"][i], GOLD, int(98 * max(.1, pop(t, said[i])))
            else:
                num, col, px = s["revenue"][i], "white", 88
            text(d, (x, 578), num, max(8, px), col)
            if kept > .9 and s["shares"][i] < 40 and r > 110:
                text(d, (x, self.CY + r * .48), s["revenue"][i], 44, "white")   # what it took in stays in sight
        text(d, (MID, 1112), s["under"][2 if t >= t_p else 1 if t >= t_a else 0], 44, SUB, maxw=780)
        focus = 0 if t_a <= t < t_b else 1 if t_b <= t < t_p else None
        if focus is not None:                      # the one not being talked about steps back
            x, r = self.cx[1 - focus], max(self.r[1 - focus], 130)
            mid = (self.cx[0] + self.r[0] + self.cx[1] - self.r[1]) / 2
            bx = (40, 330, int(mid), 1070) if focus == 1 else (int(mid), 330, 920, 1070)
            reg = img.crop(bx)
            img.paste(Image.blend(reg, Image.new("RGB", reg.size, INK), .62 * ease((t - said[focus]) / .35)), bx[:2])
            pill(d, 1212, s["why"][focus], pop(t, said[focus] + 1.1), "white", 385, 108)
        elif t < t_q:
            pill(d, 1212, s["hook"]["label"], 1.0, "white", 385, 108)
        elif t < t_a:
            pill(d, 1212, s["hook"]["question"], pop(t, t_q), (64, 214, 130), 380, 112)
        else:
            pill(d, 1212, s["follow"], pop(t, tl.at("follow")), GOLD, 330, 100)
        furniture(img, d, s)
        caption(d, tl.words, 99999 if loop else t)
        return img


def check_spec(spec: Mapping[str, Any]) -> None:
    if spec.get("version") != SPEC_VERSION:
        raise StoryRefused(f"spec_version: {spec.get('version')!r}")
    from .story_scenes import SCENES
    if spec.get("template") not in ("money_one", "money_pair", "money_rivals", *SCENES):
        raise StoryRefused(f"template: {spec.get('template')!r}")


def scene(spec: Mapping[str, Any], logos: Sequence[Path], words: Sequence[Words], end: float) -> Any:
    check_spec(spec)
    tl = Timeline(spec, words, end)
    from .story_scenes import SCENES
    return {"money_one": OneCompany, "money_pair": Pair, "money_rivals": Rivals, **SCENES}[spec["template"]](spec, logos, tl)


def preflight(spec: Mapping[str, Any], logos: Sequence[Path]) -> None:
    """Draw one picture of every moment with a made-up clock: a layout that cannot fit is refused BEFORE the voice."""
    words, end = _clock(spec)
    sc = scene(spec, logos, words, end)
    for i in range(int(end / .4)):
        sc.frame(i * .4)


def _clock(spec: Mapping[str, Any]) -> Tuple[List[Words], float]:
    """A made-up reading of the lines, for a picture that needs no voice."""
    words: List[Words] = []
    t = 0.0
    for ln in spec["lines"]:
        ws = []
        for w in ln["text"].split():
            ws.append((w, t, t + .3))
            t += .34
        words.append(ws)
        t += .3
    return words, t + .75


#: The part of the 9:16 frame a 4:5 post picture shows, enlarged 1.25 times: every drawing sits inside it.
STILL_BOX, STILL_SIZE = (48, 328, 912, 1408), (1080, 1350)


def still(spec: Mapping[str, Any], logos: Sequence[Path], out: Path) -> None:
    """The story as one 1080x1350 picture for the platforms that read pictures: the moment all its figures are up."""
    from PIL import Image, ImageDraw
    from . import story_frame
    check_spec(spec)
    fr = story_frame.derive(spec)
    if fr is not None:                             # the Money Map frame (owner, 2026-12-20)
        img = story_frame.draw(fr, logos, spec["foot"])
        return _save_still(img, out)
    words, end = _clock(spec)
    sc = scene(spec, logos, words, end)
    if hasattr(sc, "still"):
        img = sc.still()
    else:
        sc.tl.words = []                           # no spoken caption on a picture
        sc.s = {**spec, "foot": []}
        img = sc.frame(sc.tl.at("all" if spec["template"] == "money_one" else "follow") - .04)
    if spec["template"] in ("money_pair", "money_rivals"):            # the question the figures raise, where the video says "Follow"
        pill(ImageDraw.Draw(img), 1212, spec["hook"]["question"], 1.0, (64, 214, 130), 385, 112)
    img = img.crop(STILL_BOX).resize(STILL_SIZE, Image.LANCZOS)
    d = ImageDraw.Draw(img)
    for i, s in enumerate([*spec["foot"][:-1], "Caydex · Not investment advice"]):
        rows = len(spec["foot"])
        text(d, (540, 1322 - 30 * (rows - 1 - i)), s, 24, (170, 180, 202), maxw=1000, floor=20)
    _save_still(img, out)


def _save_still(img: Any, out: Path) -> None:
    for q in (90, 84, 76):
        img.save(out, "JPEG", quality=q, optimize=True)
        if out.stat().st_size <= 950_000:
            return
    raise StoryRefused("picture_too_big")


def narrate(lines: Sequence[str], workdir: Path, *, voice: str = "af_heart", speed: float = 1.05,
            gap: float = .35) -> Tuple[List[Words], Any, int, float]:
    """The voice with its silences trimmed to ``gap`` → (words per line with times, samples, rate, spoken end)."""
    import numpy as np
    from . import voice as tts
    workdir.mkdir(parents=True, exist_ok=True)
    tts.run_child(list(lines), voice=voice, speed=speed, out_dir=workdir)
    timed = json.loads((workdir / "lines.json").read_text())
    with wave.open(str(workdir / "narration.wav")) as w:
        sr = w.getframerate()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32)
    pos, t, out, words = 0, 0.0, [], []
    for ws, dur, _ in timed:
        n = int(round(dur * sr))
        seg = pcm[pos:pos + n]
        pos += n + int(.28 * sr)
        loud = np.flatnonzero(np.abs(seg) > 320)
        if not len(loud):
            raise StoryRefused("voice_silent")
        a, b = max(0, loud[0] - int(.02 * sr)), min(n, loud[-1] + int(.05 * sr))
        seg = seg[a:b].copy()
        f = int(.01 * sr)
        seg[:f] *= np.linspace(0, 1, f)
        seg[-f:] *= np.linspace(1, 0, f)
        words.append([(x[0], t + max(0, x[1] - a / sr), t + min((b - a) / sr, x[2] - a / sr)) for x in ws])
        out += [seg, np.zeros(int(gap * sr))]
        t += len(seg) / sr + int(gap * sr) / sr
    return words, np.concatenate(out), sr, t - gap


def _mix_sfx(pcm: Any, sr: int, sfx: Sequence[Tuple[float, str]]) -> Any:
    """Code-made unpitched noise only (no sample, no note), like the live videos."""
    import numpy as np
    rng = np.random.default_rng(3)
    for at, kind in sfx:
        m = int((.07 if kind == "tick" else .32) * sr)
        x = rng.normal(0, 1, m)
        env = np.exp(-np.linspace(0, 7, m)) if kind == "tick" else np.sin(np.linspace(0, np.pi, m)) ** 2
        if kind != "tick":
            x = np.convolve(x, np.ones(9) / 9, "same")
        i = int(at * sr)
        k = min(m, len(pcm) - i)
        if k > 0:
            pcm[i:i + k] += (x * env * (2600 if kind == "tick" else 2400))[:k]
    return pcm


def render(spec: Mapping[str, Any], logos: Sequence[Path], out: Path, workdir: Path) -> Dict[str, Any]:
    """The finished MP4. Raises `StoryRefused` when the story cannot be drawn, before any voice is made."""
    import numpy as np
    preflight(spec, logos)
    words, pcm, sr, spoken = narrate([ln["text"] for ln in spec["lines"]], workdir, speed=spec.get("speed", 1.05))
    end = spoken + .75
    if end > MAX_SECONDS:
        raise StoryRefused(f"too_long: {end:.1f}s")
    sc = scene(spec, logos, words, end)
    need = int(end * sr)
    pcm = np.concatenate([pcm, np.zeros(max(0, need - len(pcm)))])[:need]
    wav = workdir / "mix.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(sr)
        w.writeframes(np.clip(_mix_sfx(pcm, sr, sc.sfx()), -32767, 32767).astype("<i2").tobytes())
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
           "-i", "-", "-i", str(wav), "-c:v", "libx264", "-crf", "20", "-preset", "medium", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "128k", "-af", "loudnorm=I=-14:TP=-1.5", "-ar", "48000", "-movflags", "+faststart",
           str(out)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert p.stdin is not None
    try:
        for i in range(int(end * FPS)):
            p.stdin.write(sc.frame(i / FPS).tobytes())
    finally:
        p.stdin.close()
        code = p.wait()
    if code != 0:
        raise RuntimeError(f"ffmpeg exited {code} for {'-'.join(spec['symbols'])}")
    n = sum(len(w) for w in words)
    return {"seconds": round(end, 2), "words": n, "wpm": round(60 * n / spoken), "version": STORY_VIDEO_VERSION}


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``python -m marketing.story_video <plan.json> <logo dir> <out dir> [--only N]`` — samples for review, never a post."""
    import argparse
    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("plan", type=Path)
    ap.add_argument("logos", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--only", type=int, default=0, help="render just the Nth story of the plan (1-based)")
    ap.add_argument("--stills", action="store_true", help="only draw each story's post picture (no voice, no video)")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    bad = 0
    for i, spec in enumerate(json.loads(a.plan.read_text()), 1):
        if a.only and i != a.only:
            continue
        name = spec.get("slug") or f"{i:02d}-{'-'.join(x.lower() for x in spec['symbols'])}"
        try:
            still(spec, [a.logos / f"{x}.png" for x in spec["symbols"]], a.out / f"{name}-post.jpg")
            if a.stills:
                continue
            got = render(spec, [a.logos / f"{x}.png" for x in spec["symbols"]], a.out / f"{name}.mp4", a.out / "work" / name)
            print(name, json.dumps(got), flush=True)
        except StoryRefused as e:
            bad += 1
            print(name, "REFUSED", e, flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
