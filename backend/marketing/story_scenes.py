"""The week's one-off story videos: stories the owner PICKED on the weekend page, each with its own picture (his words,
2026-12-19: "a pair is a unique story … we can't just automatically generate them follow the template").

A scene holds one story's drawing; the spoken lines, source lines and captions come from its spec. `story_video` supplies
the voice, the clock, the captions and the encoder. The small drawing parts below (people, squares, tags, bars to scale)
are for the next week's scenes to reuse. Never `app.*`; never a face, a price or a member of Congress by name.
"""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import story_video as V
from .story_video import (BLUE, GOLD, GREEN, GREY, INK, MID, ORANGE, PANEL, RED, SUB, TEAL, VIOLET, X0, X1, StoryRefused,
                          bills, box, caption, ease, furniture, icon, lerp, logo_disc, pill, pop, put, text, two_lines)

WHITE, PAPER, SKIN = (255, 255, 255), (238, 242, 250), (150, 162, 190)
MINT = (64, 214, 130)          # a question, as in the money stories
GREEN_INK, RED_INK = (72, 206, 132), (255, 120, 120)


# ── parts ───────────────────────────────────────────────────────────────────────────────────────


def _smooth(w: int, h: int, draw: Callable[[Any, int], None]) -> Any:
    """Draw at four times the size, then shrink: round edges without teeth."""
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (4 * w, 4 * h), (0, 0, 0, 0))
    draw(ImageDraw.Draw(im), 4)
    return im.resize((w, h), Image.LANCZOS)


@lru_cache(maxsize=64)
def person(h: int, col: Tuple[int, int, int], hat: bool = False) -> Any:
    """Head and shoulders with no face."""
    w = int(h * .86)

    def go(d: Any, k: int) -> None:
        W, H = w * k, h * k
        r = .2 * H
        d.ellipse((W / 2 - r, .1 * H, W / 2 + r, .1 * H + 2 * r), fill=col)
        d.rounded_rectangle((.04 * W, .56 * H, .96 * W, 1.5 * H), int(.3 * H), fill=col)
        if hat:
            d.pieslice((W / 2 - 1.12 * r, .02 * H, W / 2 + 1.12 * r, .02 * H + 2.3 * r), 180, 360, fill=GOLD)
            d.rounded_rectangle((W / 2 - 1.5 * r, .2 * H, W / 2 + 1.5 * r, .25 * H), int(.02 * H), fill=GOLD)
    return _smooth(w, h, go)


@lru_cache(maxsize=8)
def hard_hat(h: int) -> Any:
    """The hat alone, where `person` wears it (same size, same place)."""
    from PIL import ImageChops
    on, off = person(h, SKIN, True), person(h, SKIN)
    im = on.copy()
    im.putalpha(ImageChops.difference(on.convert("RGB"), off.convert("RGB")).convert("L").point(lambda v: 255 if v > 24 else 0))
    return im


def badge(path: Path, r: int) -> Any:
    from PIL import Image, ImageDraw
    im = Image.open(path).convert("RGB").resize((2 * r, 2 * r), Image.LANCZOS).convert("RGBA")
    m = Image.new("L", (8 * r, 8 * r), 0)
    ImageDraw.Draw(m).ellipse((8, 8, 8 * r - 9, 8 * r - 9), fill=255)
    im.putalpha(m.resize(im.size, Image.LANCZOS))
    return im


def calendar(d: Any, cx: float, cy: float, month: str, day: str, q: float = 1.0, w: float = 200, h: float = 220) -> None:
    if q < .05:
        return
    w, h = w * q, h * q
    box(d, (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), 22, PAPER)
    box(d, (cx - w / 2, cy - h / 2, cx + w / 2, cy - h / 2 + .34 * h), 22, RED)
    d.rectangle((cx - w / 2, cy - h / 2 + .2 * h, cx + w / 2, cy - h / 2 + .34 * h), fill=RED)
    if q > .5:
        text(d, (cx, cy - .33 * h), month, int(.19 * h), WHITE)
        text(d, (cx, cy + .17 * h), day, int(.44 * h), INK)


def squares(d: Any, x: float, y: float, n: float, col: Any, p: float, cols: int, s: float = 19, gap: float = 5) -> None:
    """`n` squares, row by row (the last one cut to its fraction), the first `p` of them drawn."""
    for i in range(math.ceil(n * p - 1e-9)):
        w = s * min(1.0, n - i)
        a, b = x + (i % cols) * (s + gap), y + (i // cols) * (s + gap)
        if w >= 1:
            d.rectangle((int(a), int(b), int(a + w), int(b + s)), fill=col)


@lru_cache(maxsize=8)
def form(w: int, h: int, mark: Tuple[int, int, int]) -> Any:
    """A blank form: grey lines and one coloured bar, never a real document."""
    def go(d: Any, k: int) -> None:
        d.rounded_rectangle((0, 0, w * k - 1, h * k - 1), 8 * k, fill=PAPER)
        d.rectangle((.14 * w * k, .14 * h * k, .62 * w * k, .24 * h * k), fill=mark)
        for q in (.38, .52, .66, .8):
            d.rectangle((.14 * w * k, q * h * k, .86 * w * k, (q + .05) * h * k), fill=(176, 186, 206))
    return _smooth(w, h, go)


def head(img: Any, d: Any, logo: Any, label: str, value: str, px: int = 66, col: Any = WHITE) -> None:
    """The moment's title beside the company's logo."""
    x = 270 if logo is not None else X0 + 8
    if logo is not None:
        put(img, logo, 168, 440, .9)
    text(d, (x, 396), label, 38, SUB, "lm", X1 - x)
    text(d, (x, 468), value, px, col, "lm", X1 - x)


def bar(d: Any, y: float, w: float, h: float, col: Any, p: float) -> None:
    box(d, (X0, y, X0 + max(0.0, w * p), y + h), min(14, w / 3), col)


class Scene:
    """One story. `video` draws the moment `t`; `poster` draws the still picture for the platforms that read pictures."""

    ROLES: Tuple[str, ...] = ()
    LOGOS = 0
    ROUND = False                              # the logo is itself a round badge: it fills the disc
    TICKS: Tuple[str, ...] = ()
    WHOOSH: Tuple[str, ...] = ()

    def __init__(self, spec: Mapping[str, Any], logos: Sequence[Path], tl: V.Timeline) -> None:
        if tuple(ln["role"] for ln in spec["lines"]) != self.ROLES or len(logos) != self.LOGOS:
            raise StoryRefused("scene_and_spec_differ")
        self.s, self.tl = spec, tl
        disc = badge if self.ROUND else logo_disc
        self.logos = [disc(p, 78) for p in logos]
        self._paths, self._big = list(logos), {}

    def big(self, r: int) -> Any:
        """The first logo as the hero of the picture."""
        if r not in self._big:
            self._big[r] = (badge if self.ROUND else logo_disc)(self._paths[0], r)
        return self._big[r]

    def said(self, role: str, word: str) -> float:
        """When `word` is spoken in the line `role`; a reworded line fails loudly instead of drifting."""
        for w, a, _ in self.tl._w[role]:
            if w.lower().strip(".,?!") == word:
                return a
        raise StoryRefused(f"word_not_said: {role}/{word}")

    def sfx(self) -> List[Tuple[float, str]]:
        return [(self.tl.at(r), "whoosh") for r in self.WHOOSH] + [(self.tl.at(r), "tick") for r in self.TICKS]

    def hook(self, img: Any, d: Any, t: float) -> None:
        raise NotImplementedError

    def video(self, img: Any, d: Any, t: float) -> None:
        raise NotImplementedError

    def poster(self, img: Any, d: Any) -> None:
        raise NotImplementedError

    def _blank(self) -> Tuple[Any, Any]:
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (V.W, V.H), INK)
        return img, ImageDraw.Draw(img)

    def frame(self, t: float) -> Any:
        img, d = self._blank()
        loop = t > self.tl.end - .5            # the last half second is the first picture: it loops
        if loop or t < self.tl.at(self.ROLES[1]) - .03:
            self.hook(img, d, 0.0 if loop else t)
        else:
            self.video(img, d, t)
            pill(d, 1296, self.s["follow"], pop(t, self.tl.at("follow")), GOLD, 370, 100)
        furniture(img, d, self.s)
        caption(d, self.tl.words, 99999 if loop else t)
        return img

    def still(self) -> Any:
        img, d = self._blank()
        self.poster(img, d)
        return img


# ── 1. a father and a son ───────────────────────────────────────────────────────────────────────


class FatherAndSon(Scene):
    ROLES = ("hook", "named", "both", "cost", "sold", "follow")
    LOGOS = 1
    WHOOSH, TICKS = ("named", "sold"), ("both", "cost", "follow")
    CX = (262, 698)

    def people(self, img: Any, t_hat: Optional[float], t: float, cy: float, h: int) -> None:
        p = 0.0 if t_hat is None else ease((t - t_hat) / .7)
        for cx, col in zip(self.CX, (GREY, (104, 120, 158))):
            put(img, person(h, col), cx, cy)
        put(img, hard_hat(h), lerp(*self.CX, p), cy - 190 * math.sin(math.pi * p))

    def hook(self, img: Any, d: Any, t: float) -> None:
        put(img, self.logos[0], MID, 424)
        two_lines(d, 584, "A father and son run one steel company", 58, WHITE)
        self.people(img, None, 0, 900, 360)
        calendar(d, MID, 850 + 6 * math.sin(t * 3), "DEC", "10", .9)
        for cx, s in zip(self.CX, ("Father", "Son")):
            text(d, (cx, 1114), s, 40, SUB)
        pill(d, 1226, "What did both do that day?", 1.0, MINT, 385, 112)

    def video(self, img: Any, d: Any, t: float) -> None:
        tl = self.tl
        if t < tl.at("both"):
            head(img, d, self.logos[0], "December 2, 2026", "The son is named next CEO")
            hat = self.said("named", "son")
            self.people(img, hat, t, 830, 360)
            text(d, (self.CX[0], 1050), "Father", 40, SUB)
            text(d, (self.CX[0], 1108), "CEO until Dec 31", 40, WHITE, maxw=380)
            if t > hat + .5:
                text(d, (self.CX[1], 1050), "Son", 40, SUB)
                text(d, (self.CX[1], 1108), "CEO from Jan 1", 40, GOLD, maxw=380)
        elif t < tl.at("sold"):
            head(img, d, self.logos[0], "December 10, 2026", "100,000 shares each")
            t0 = self.said("both", "hundred") - .2
            for k, cx in enumerate(self.CX):
                put(img, person(210, (GREY, (104, 120, 158))[k]), cx, 650)
                for i in range(10):
                    q = ease((t - t0 - .07 * i - .12 * k) / .3)
                    if q > 0:
                        y = 1112 - 34 * i - 260 * (1 - q)
                        box(d, (cx - 135, y - 28, cx + 135, y), 10, GREEN if i % 2 else (44, 184, 108))
                q = pop(t, tl.at("cost") + .25 * k)
                if q <= 0:
                    text(d, (cx, 1170), ("Father", "Son")[k], 40, SUB)
                else:
                    text(d, (cx, 1176), "about $1.1M", max(8, int(58 * q)), GREEN_INK)
        else:
            head(img, d, self.logos[0], "But earlier in 2026", "Both sold more", col=RED_INK)
            self.compare(d, 586, ease((t - self.said("sold", "three")) / 1.2), ease((t - self.said("sold", "two")) / .7))

    def compare(self, d: Any, y: float, p1: float, p2: float) -> None:
        for x, who, put_in, k, n, cols, sold, when, p, w in (
                (X0, "Father", "Dec 10: 100,000", 10, 300, 20, "Sold 3,000,000", "February, held in a trust", p1, 480),
                (600, "Son", "Dec 10 + 15: 150,000", 15, 21.4308, 11, "Sold 214,308", "June", p2, 280)):
            text(d, (x, y), who, 40, SUB, "lm")
            text(d, (x, y + 52), put_in, 34, GREEN_INK, "lm", w, 24)
            squares(d, x, y + 80, k, GREEN, 1, min(cols, 11))       # the same square everywhere: 10,000 shares
            if p > 0:
                text(d, (x, y + 164), sold, 46 if n > 99 else 36, RED_INK, "lm", w, 30)
                text(d, (x, y + 210), when, 32, SUB, "lm", w, 28)
                squares(d, x, y + 238, n, RED, p, cols)
        text(d, (600, y + 400), "1 square =", 32, SUB, "lm")
        text(d, (600, y + 440), "10,000 shares", 32, SUB, "lm", 240)

    def poster(self, img: Any, d: Any) -> None:
        put(img, self.logos[0], 150, 420, .85)
        text(d, (244, 386), "A father and son run Cleveland-Cliffs.", 36, SUB, "lm", 636)
        text(d, (244, 436), "Each disclosed a Dec 10 purchase:", 40, WHITE, "lm", 636)
        text(d, (244, 486), "100,000 shares, about $1.1M", 40, GREEN_INK, "lm", 636)
        self.compare(d, 592, 1, 1)
        pill(d, 1268, "Earlier in 2026, both sold more", 1.0, GOLD, 390, 96)


# ── 2. a list without Microsoft ─────────────────────────────────────────────────────────────────


class TrustList(Scene):
    ROLES = ("hook", "start", "drops", "zero", "now", "rest", "follow")
    LOGOS = 6                                  # Microsoft, then the five on the list, biggest pictures first
    WHOOSH, TICKS = ("start", "now"), ("zero", "follow")
    BARS = (("$13.0B", 13.03, "Jun 2025", "26.2M shares"), ("$4.8B", 4.76, "Sep 2025", "9.2M shares"),
            ("$3.7B", 3.72, "Dec 2025", "7.7M shares"), ("$0", 0.0, "Mar 2026", "no shares"))
    #: (amount of every $100, name, colour, logo) bottom first
    ROWS = ((21, "Berkshire Hathaway", VIOLET, 1), (21, "Canadian National Railway", BLUE, 2), (17, "Caterpillar", ORANGE, 3),
            (14, "Waste Management", TEAL, 4), (8, "Deere", GREEN, 5), (19, "20 other holdings", GREY, None))

    def __init__(self, *a: Any) -> None:
        super().__init__(*a)
        if sum(r[0] for r in self.ROWS) != 100:
            raise StoryRefused("amounts_do_not_add_up")

    def hook(self, img: Any, d: Any, t: float) -> None:
        if t:
            bills(img, t, 420, 540, 420, 2.4, 5)
        put(img, self.logos[0], MID, 424)
        two_lines(d, 590, "Microsoft money started the Gates Foundation", 58, WHITE)
        cy = 856 + 6 * math.sin(t * 3)
        box(d, (200, cy - 150, 760, cy + 150), 34, PANEL)
        text(d, (MID, cy - 72), "On its trust's list now:", 42, SUB)
        text(d, (MID, cy + 44), "$ ?", 170, GOLD)
        pill(d, 1180, "How much Microsoft is left?", 1.0, MINT, 385, 112)

    def stack(self, img: Any, d: Any, top: float, bot: float, p: Sequence[float]) -> None:
        u, y = (bot - top) / 100, bot
        for (n, name, col, lg), q in zip(self.ROWS, p):
            if q <= 0:
                break
            h = n * u
            box(d, (X0, y - h * q, X1, y - 4), 12, col)
            if q > .8:
                m, r = y - h / 2 - 2, min(38, h * .42)
                if lg is not None:
                    put(img, self.logos[lg], X0 + 62, m, r / 78)
                text(d, (X0 + 122, m), name, int(min(44, h * .72)), WHITE, "lm", 500, 28)
                text(d, (X1 - 26, m), f"${n}", int(min(66, h * .86)), WHITE, "rm")
            y -= h * q

    def video(self, img: Any, d: Any, t: float) -> None:
        tl = self.tl
        if t < tl.at("now"):
            at = [tl.at("start"), self.said("drops", "under"), self.said("drops", "december"), tl.at("zero")]
            k = max(i for i in range(4) if i == 0 or t >= at[i])
            head(img, d, self.logos[0], "Microsoft on the trust's list", self.BARS[k][0], 92, GOLD if k == 3 else WHITE)
            for i, (usd, v, when, sh) in enumerate(self.BARS):
                cx, q = X0 + 88 + 208 * i, ease((t - at[i]) / .5)
                d.rectangle((cx - 84, 1120, cx + 84, 1123), fill=GREY)
                text(d, (cx, 1158), when, 34, WHITE if q > 0 else GREY, maxw=190)
                if q > 0:
                    h = 450 * v / 13.03 * q
                    box(d, (cx - 78, 1118 - h, cx + 78, 1118), 14, BLUE)
                    text(d, (cx, 1118 - h - 42), usd, 56 if v else 84, GOLD if not v else WHITE, maxw=196)
                    text(d, (cx, 1202), sh, 28, SUB, maxw=196, floor=24)
        else:
            head(img, d, None, "Sept 30, 2026: every $100 on its list", "No Microsoft", 66)
            at = [self.said("now", "berkshire"), self.said("now", "railroad"), self.said("rest", "caterpillar"),
                  self.said("rest", "garbage"), self.said("rest", "deere"), self.said("rest", "deere") + .7]
            box(d, (X0, 545, X1, 1215), 16, PANEL)
            self.stack(img, d, 545, 1215, [ease((t - a + .25) / .4) for a in at])

    def poster(self, img: Any, d: Any) -> None:
        put(img, self.logos[0], 150, 424, .85)
        text(d, (244, 388), "The Gates Foundation Trust's list", 38, SUB, "lm", 636)
        text(d, (244, 452), "$0 of Microsoft left", 62, GOLD, "lm", 636)
        text(d, (X0, 536), "It was $13.0B in June 2025. Now, every $100 listed:", 34, WHITE, "lm", 800, 28)
        self.stack(img, d, 570, 1318, [1] * 6)


# ── 3. five members, one stock ──────────────────────────────────────────────────────────────────


class FiveMembers(Scene):
    ROLES = ("hook", "reveal", "sales", "both", "others", "follow")
    LOGOS = 6                                  # Microsoft, then the five companies said in `others`, in that order
    WHOOSH, TICKS = ("reveal", "others", "sales"), ("both", "follow")
    STEP = 134
    SAID = ("nvidia", "alphabet", "micron", "marvell", "and")   # the fifth row comes in on "and K L A"

    def __init__(self, spec: Mapping[str, Any], logos: Sequence[Path], tl: V.Timeline) -> None:
        super().__init__(spec, logos, tl)
        if len(spec["rows"]) != self.LOGOS - 1:
            raise StoryRefused("scene_and_spec_differ")

    def board(self, img: Any, d: Any, y: float, p: Sequence[float], new: int = -1, step: int = 0) -> None:
        FirstPurchase.rows(self, img, d, y, p, new, first=1, step=step)  # the same rows as the CEO story
    CARD = (104, 120, 158)

    def hook(self, img: Any, d: Any, t: float) -> None:
        two_lines(d, 440, "5 members of Congress reported purchases of one stock", 58, WHITE)
        for i in range(5):
            cx = 160 + 160 * i
            put(img, person(150, self.CARD), cx, 640)
            p = ((t * .8 + .23 * i) % 1.0) if t else .25 + .1 * i
            if p < .8:
                put(img, form(62, 78, GREEN), lerp(cx, MID, ease(p / .8)), lerp(740, 900, p / .8), 1 - .35 * p)
        box(d, (290, 880, 670, 1120), 30, GOLD)
        text(d, (MID, 1004), "?", 190, INK)
        pill(d, 1226, "Which company is it?", 1.0, MINT, 385, 112)

    def rows(self, img: Any, d: Any, y: float, q_sales: float, q_both: float) -> None:
        """Six people across: 1-5 reported purchases, 4-6 sales; 4 and 5 stand in both rows."""
        xs = [X0 + 66 + 133.6 * i for i in range(6)]
        if q_both > 0:
            box(d, (xs[3] - 66, y + 54, xs[4] + 66, y + 54 + 496 * q_both), 24, (48, 58, 88))
        text(d, (X0, y + 24), "5 reported purchases", 42, GREEN_INK, "lm", 520)
        for i in range(5):
            put(img, person(140, GREEN), xs[i], y + 136)
        if q_sales > 0:
            text(d, (X0, y + 290), "3+ reported sales", 42, RED_INK, "lm", 520)
            for i in (3, 4, 5):
                put(img, person(140, RED), xs[i], y + 402, min(1, q_sales))
        if q_both > .9:
            text(d, ((xs[3] + xs[4]) / 2, y + 512), "2+ did both", 42, WHITE, maxw=250, floor=26)

    def video(self, img: Any, d: Any, t: float) -> None:
        tl = self.tl
        t_s = tl.at("sales")
        if t >= tl.at("others"):
            text(d, (X0, 396), "3 members each, among them", 40, SUB, "lm", 800)
            text(d, (X0, 466), "More purchases reported", 62, WHITE, "lm", 800)
            p = [pop(t, self.said("others", w)) for w in self.SAID]
            self.board(img, d, 600, p, sum(q > 0 for q in p) - 1 if t < tl.at("follow") else -1)
            return
        if t < t_s:
            put(img, self.big(150), MID, 560, pop(t, tl.at("reveal")))
            text(d, (MID, 780), "Microsoft", 92, WHITE)
            for i in range(5):
                put(img, person(120, GREEN), 160 + 160 * i, 920)
            text(d, (MID, 1030), "5 members reported purchases", 44, GREEN_INK, maxw=780)
            if t >= self.said("reveal", "other"):
                text(d, (MID, 1104), "No other company had more than 3", 40, SUB, maxw=780)
            return
        head(img, d, self.logos[0], "Forms filed Nov 20 to Dec 15", "The other side")
        self.rows(img, d, 580, pop(t, t_s + .2), ease((t - tl.at("both")) / .4))

    def poster(self, img: Any, d: Any) -> None:
        put(img, self.logos[0], 150, 400, .85)
        text(d, (244, 366), "Congress, purchases reported", 36, SUB, "lm", 636)
        text(d, (244, 428), "Microsoft: 5 members", 52, WHITE, "lm", 636)
        text(d, (X0, 540), "Others had 3 members each, among them:", 40, SUB, "lm", 800)
        self.board(img, d, 638, [1.0] * 5, step=126)
        pill(d, 1268, "Microsoft: at least 3 also reported sales", 1.0, GOLD, 395, 80)


# ── 4. sixteen sold, one purchased ──────────────────────────────────────────────────────────────────────


class FirstPurchase(Scene):
    """One CEO's first purchase, then other CEOs' purchases, one company at a time. Purchases only, no totals."""
    ROLES = ("hook", "in", "others", "c1", "c2", "c3", "c4", "follow")
    LOGOS = 5                                  # Build-A-Bear, then the four in the order they are said
    WHOOSH, TICKS = ("in", "others"), ("c1", "c2", "c3", "c4", "follow")
    YEARS = ("2018", "2021", "2022", "2023", "2024", "2025")
    STEP = 134

    def __init__(self, spec: Mapping[str, Any], logos: Sequence[Path], tl: V.Timeline) -> None:
        super().__init__(spec, logos, tl)
        if len(spec["rows"]) != self.LOGOS:
            raise StoryRefused("scene_and_spec_differ")
        self.logos[0] = badge(logos[0], 78)    # its logo is itself a round badge

    def big(self, r: int) -> Any:
        if r not in self._big:
            self._big[r] = badge(self._paths[0], r)
        return self._big[r]

    def hook(self, img: Any, d: Any, t: float) -> None:
        two_lines(d, 420, "He sold his company's stock for years. Then he became CEO.", 56, WHITE)
        put(img, self.big(170), 262, 800, 1 + .02 * math.sin(t * 4))
        for i, yr in enumerate(self.YEARS):
            a = 580 + 74 * i
            box(d, (500, a, X1, a + 62), 14, RED)
            text(d, (526, a + 31), yr, 38, WHITE, "lm")
            text(d, (X1 - 26, a + 31), "sold", 38, WHITE, "rm")
        pill(d, 1180, "What did he do next?", 1.0, MINT, 385, 112)

    def rows(self, img: Any, d: Any, y: float, p: Sequence[float], new: int = -1, first: int = 0, step: int = 0) -> None:
        """Company, day and dollars; the one being said has a green edge. `first`: the logo of row 0."""
        for i, (row, q) in enumerate(zip(self.s["rows"], p)):
            if q <= 0:
                continue
            a, x = y + (step or self.STEP) * i, 260 * (1 - min(1, q))
            if i == new:
                box(d, (X0 + x - 5, a - 64, X1 + 5, a + 64), 29, GREEN)
            box(d, (X0 + x, a - 59, X1, a + 59), 24, PANEL)
            if q > .6:
                put(img, self.logos[first + i], X0 + x + 64, a, .62)
                text(d, (X0 + x + 130, a - 20), row["name"], 44, WHITE, "lm", 385)
                text(d, (X0 + x + 130, a + 28), row["day"], 34, SUB, "lm", 385)
                text(d, (X1 - 24, a), row["usd"], 60, GREEN_INK, "rm", 260)

    def video(self, img: Any, d: Any, t: float) -> None:
        tl = self.tl
        if t < tl.at("others"):
            head(img, d, self.logos[0], "Build-A-Bear's new CEO", "Made his first purchase", 60, GREEN_INK)
            put(img, self.big(190), MID, 770)
            q = pop(t, self.said("in", "two"))
            if q > 0:
                box(d, (MID - 400 * min(1, q), 1010, MID + 400 * min(1, q), 1210), 28, GREEN)
                if q > .9:
                    text(d, (MID, 1076), self.s["rows"][0]["exact"], 104, WHITE)
                    text(d, (MID, 1166), "December 8 · first on file", 40, WHITE)
            return
        text(d, (X0, 396), "December 2026", 40, SUB, "lm")
        text(d, (X0, 466), "CEOs who purchased their own stock", 62, WHITE, "lm", 800)
        p = [1.0] + [pop(t, tl.at(f"c{i}")) for i in range(1, 5)]
        self.rows(img, d, 600, p, sum(q > 0 for q in p) - 1 if t < tl.at("follow") else -1)

    def poster(self, img: Any, d: Any) -> None:
        text(d, (X0, 392), "December 2026", 40, SUB, "lm")
        text(d, (X0, 462), "5 CEOs purchased their own stock", 62, WHITE, "lm", 800)
        self.rows(img, d, 606, [1.0] * 5)
        pill(d, 1270, "Build-A-Bear: his first on file", 1.0, GOLD, 385, 84)


# ── 5. an airline that sells miles ──────────────────────────────────────────────────────────────


class SellsMiles(Scene):
    ROLES = ("hook", "miles", "swipe", "tickets", "left", "honest", "follow")
    LOGOS = 2                                  # Delta, American Express
    WHOOSH, TICKS = ("miles", "tickets"), ("left", "honest", "follow")
    BARS = (("Plane tickets", "$45.5B", 45.488, BLUE), ("From American Express", "$8.2B", 8.2, GOLD),
            ("Operating profit", "$5.8B", 5.822, GREEN))

    def hook(self, img: Any, d: Any, t: float) -> None:
        if t:
            bills(img, t, 610, 750, 420, 2.6, 4)
        put(img, self.logos[1], 280, 440)
        put(img, self.logos[0], 680, 440)
        d.line((376, 440, 560, 440), fill=GOLD, width=12)
        d.polygon([(556, 412), (596, 440), (556, 468)], fill=GOLD)
        two_lines(d, 616, "In 2025 American Express paid Delta", 58, WHITE)
        text(d, (MID, 850), "$8.2", 250, GOLD)
        text(d, (MID, 1018), "billion", 90, GOLD)
        pill(d, 1180, "What did the money buy?", 1.0, MINT, 385, 112)

    def steps(self, img: Any, d: Any, t: float) -> None:
        tl = self.tl
        at = [tl.at("swipe"), self.said("swipe", "american"), self.said("swipe", "gives")]
        for i, (title, sub) in enumerate((("You swipe a Delta card", "at any store"), ("American Express pays Delta", "to get miles for you"),
                                          ("You get the miles", "for a later flight"))):
            q = pop(t, at[i])
            if q <= 0:
                continue
            y = 640 + 205 * i
            box(d, (MID - 400 * min(1, q), y - 84, MID + 400 * min(1, q), y + 84), 28, GOLD if i == 1 else PANEL)
            if q < .9:
                continue
            ink = INK if i == 1 else WHITE
            if i == 0:
                box(d, (X0 + 34, y - 44, X0 + 166, y + 44), 12, BLUE)
                d.rectangle((X0 + 34, y - 22, X0 + 166, y - 4), fill=INK)
            else:
                put(img, self.logos[2 - i] if i == 1 else self.logos[0], X0 + 100, y, .78)
            text(d, (X0 + 196, y - 24), title, 46, ink, "lm", 580)
            text(d, (X0 + 196, y + 34), sub, 36, ink if i == 1 else SUB, "lm", 580)

    def chart(self, d: Any, y: float, p: Sequence[float]) -> None:
        for (name, usd, v, col), q, sub in zip(self.BARS, p, ("money in", "money in", "left after the costs of running it")):
            if q > 0:
                text(d, (X0, y), name, 46, WHITE, "lm", 560)
                text(d, (X0, y + 48), sub, 34, SUB, "lm", 600)
                w = 800 * v / 45.488
                bar(d, y + 80, w, 84, col, min(1, q))
                if v > 30:
                    text(d, (X1 - 26, y + 122), usd, 64, WHITE, "rm")
                else:
                    text(d, (X0 + w + 24, y + 122), usd, 64, col if col == GOLD else GREEN_INK, "lm")
            y += 212

    def video(self, img: Any, d: Any, t: float) -> None:
        tl = self.tl
        if t < tl.at("tickets"):
            head(img, d, self.logos[0], "What Delta sells the bank", "Miles, and its name", 66, GOLD)
            self.steps(img, d, t)
            return
        head(img, d, self.logos[0], "Delta in 2025", "Money in, and what is left", 52)
        self.chart(d, 580, [ease((t - a) / .5) for a in (tl.at("tickets"), self.said("tickets", "card"), tl.at("left"))])
        if t < tl.at("follow"):
            pill(d, 1296, "Sales, not profit", pop(t, tl.at("honest")), WHITE, 370, 100)

    def poster(self, img: Any, d: Any) -> None:
        put(img, self.logos[0], 150, 430, .85)
        text(d, (244, 390), "Delta sells miles to American Express", 36, SUB, "lm", 636)
        text(d, (244, 452), "It was paid $8.2 billion in 2025", 46, GOLD, "lm", 636)
        self.chart(d, 590, [1, 1, 1])
        pill(d, 1284, "The $8.2B is sales, not profit", 1.0, WHITE, 385, 88)


# ── 6. two hits ─────────────────────────────────────────────────────────────────────────────────


@lru_cache(maxsize=8)
def vehicle(w: int, col: Tuple[int, int, int], pickup: bool = False) -> Any:
    """A plain side view with a charging bolt; no make, no badge."""
    h = int(w * .46)

    def go(d: Any, k: int) -> None:
        W, H = w * k, h * k
        if pickup:
            d.polygon([(.2 * W, .46 * H), (.3 * W, .06 * H), (.58 * W, .06 * H), (.6 * W, .46 * H)], fill=col)
            d.polygon([(.32 * W, .42 * H), (.37 * W, .15 * H), (.54 * W, .15 * H), (.55 * W, .42 * H)], fill=INK)
        else:
            d.polygon([(.18 * W, .46 * H), (.34 * W, .06 * H), (.68 * W, .06 * H), (.86 * W, .46 * H)], fill=col)
            d.polygon([(.28 * W, .42 * H), (.38 * W, .15 * H), (.64 * W, .15 * H), (.75 * W, .42 * H)], fill=INK)
        d.rounded_rectangle((.02 * W, .4 * H, .98 * W, .8 * H), int(.1 * H), fill=col)
        for x in (.22, .78):
            d.ellipse((x * W - .19 * H, .62 * H, x * W + .19 * H, H - 1), fill=PAPER, outline=INK, width=int(.06 * H))
        c = .5 * W
        d.polygon([(c + .05 * H, .42 * H), (c - .12 * H, .63 * H), (c - .01 * H, .63 * H), (c - .05 * H, .79 * H),
                   (c + .12 * H, .57 * H), (c + .01 * H, .57 * H)], fill=GOLD)
    return _smooth(w, h, go)


class TwoHits(Scene):
    ROLES = ("hook", "stop", "hit", "cash", "left", "follow")
    LOGOS = 1
    WHOOSH, TICKS = ("stop", "hit", "left"), ("cash", "follow")
    CAR = (104, 120, 158)
    ROWS = (("Before the two hits", "+$2.0B", 2.0, GREEN), ("Cancelled electric plans", "\u2212$10.7B", -10.657, RED),
            ("Battery partnership", "\u2212$3.2B", -3.173, RED), ("Tax benefit", "+$3.7B", 3.668, GREEN))

    def hook(self, img: Any, d: Any, t: float) -> None:
        if t:
            bills(img, t, 300, 660, 420, 2.6, 4)
        put(img, self.logos[0], MID, 420)
        text(d, (MID, 552), "Ford in 2025", 48, SUB)
        text(d, (MID, 660), "$187 billion in", 92, WHITE, maxw=780)
        box(d, (X0 + 40, 760, X1 - 40, 1060), 34, PANEL)
        text(d, (MID, 826), "and still a loss of", 44, SUB)
        text(d, (MID, 950), "$8 billion", 120, RED_INK, maxw=660)
        pill(d, 1180, "Where did it go?", 1.0, MINT, 385, 112)

    def stop(self, img: Any, d: Any, t: float) -> None:
        a, b = self.said("stop", "cancelled"), self.said("stop", "stopped")
        for i in range(3):
            q, cx = pop(t, a + .16 * i), 200 + 280 * i
            put(img, vehicle(230, GREY if t > a + .7 else self.CAR), cx, 660, q)
            if t > a + .7:
                self.tag(d, cx, 740, "cancelled", pop(t, a + .7 + .1 * i), 112, 30, 38)
            elif q > 0:
                text(d, (cx, 760), "planned", 36, SUB)
        q = pop(t, b)
        if q > 0:
            put(img, vehicle(520, self.CAR, True), MID, 960, q)
            self.tag(d, MID, 1140, "Current electric F-150: production ended", pop(t, b + .5), 385, 46, 46)

    @staticmethod
    def tag(d: Any, cx: float, y: float, s: str, q: float, w: float, h: float, px: int) -> None:
        if q > .05:
            box(d, (cx - w * q, y - h * q, cx + w * q, y + h * q), h * q, RED)
            if q > .7:
                text(d, (cx, y), s, px, WHITE, maxw=2 * w - 30)

    def blocks(self, d: Any, t: float) -> None:
        """The two hits to scale, 42 points a billion; then the same blocks split into cash and not cash."""
        top, k, c = 570, 42, ease((t - self.tl.at("cash") - .2) / .6)
        h1, h2 = 10.657 * k, 3.173 * k
        p1, p2 = ease((t - self.said("hit", "ten")) / .6), ease((t - self.said("hit", "three")) / .5)
        if c <= 0:
            box(d, (X0, top, X1, top + h1 * p1), 22, RED)
            if p1 > .7:
                text(d, (MID, top + 170), "$10.7B", 130, WHITE)
                text(d, (MID, top + 280), "the cancelled electric plans", 42, WHITE, maxw=740)
            if p2 > 0:
                box(d, (X0, top + h1 + 12, X1, top + h1 + 12 + h2 * p2), 22, RED)
            if p2 > .7:
                text(d, (X0 + 36, top + h1 + 12 + h2 / 2), "leaving a battery partnership", 38, WHITE, "lm", 500)
                text(d, (X1 - 30, top + h1 + 12 + h2 / 2), "$3.2B", 72, WHITE, "rm")
            return
        tall, cash = h1 + h2 + 12, 1.2 * k + 34      # the cash strip is a little taller than scale so its words fit
        box(d, (X0, top, X1, top + tall - cash - 12), 22, V.mix(RED, GREY, c))
        text(d, (MID, top + 190), "$12.6B", 130, WHITE)
        text(d, (MID, top + 310), "marked down on the books:", 44, WHITE, maxw=740)
        text(d, (MID, top + 366), "factories, equipment, a battery stake", 40, WHITE, maxw=740)
        box(d, (X0, top + tall - cash, X1, top + tall), 22, RED)
        text(d, (X0 + 36, top + tall - cash / 2), "to be paid in cash", 42, WHITE, "lm", 480)
        text(d, (X1 - 30, top + tall - cash / 2), "$1.2B", 60, WHITE, "rm")

    def table(self, d: Any, y: float, p: Sequence[float], step: float = 136) -> None:
        for i, (name, usd, v, col) in enumerate(self.ROWS):
            if p[i] > 0:
                text(d, (X0, y), name, 42, WHITE, "lm", 540)
                text(d, (X1, y), usd, 56, GREEN_INK if v > 0 else RED_INK, "rm")
                bar(d, y + 38, 800 * abs(v) / 10.657, 34, col, min(1, p[i]))
            y += step
        if p[4] > 0:
            d.rectangle((X0, y - 26, X1, y - 22), fill=GREY)
            text(d, (X0, y + 46), "Ford's 2025 loss", 50, WHITE, "lm", 440)
            text(d, (X1, y + 46), "\u2212$8.2B", 92, GOLD, "rm")

    def video(self, img: Any, d: Any, t: float) -> None:
        tl = self.tl
        if t < tl.at("hit"):
            head(img, d, self.logos[0], "December 2025", "Ford changes its plans", 56)
            self.stop(img, d, t)
        elif t < tl.at("left"):
            cash = t >= tl.at("cash")
            head(img, d, self.logos[0], "Two hits: $13.8 billion", "Most of it isn't cash" if cash else "What that cost Ford", 56)
            self.blocks(d, t)
        else:
            head(img, d, self.logos[0], "How the year added up", "From +$2.0B to \u2212$8.2B", 56)
            t0 = tl.at("left")
            self.table(d, 590, [ease((t - t0 - .45 * i) / .35) for i in range(5)])

    def poster(self, img: Any, d: Any) -> None:
        put(img, self.logos[0], 150, 424, .85)
        text(d, (244, 388), "Ford took in $187 billion in 2025", 38, SUB, "lm", 636)
        text(d, (244, 450), "It still lost $8.2 billion", 52, WHITE, "lm", 636)
        self.table(d, 572, [1] * 5, 126)
        pill(d, 1250, "Only $1.2B of the two hits is cash", 1.0, GOLD, 390, 84)


# ── 7. a profitable bank, shut in two weeks (Learn) ─────────────────────────────────────────────


@lru_cache(maxsize=4)
def bank(w: int, col: Tuple[int, int, int] = PAPER) -> Any:
    """A plain bank building: a roof, four columns, a step. No name, no sign."""
    h = int(w * .78)

    def go(d: Any, k: int) -> None:
        W, H = w * k, h * k
        d.polygon([(.04 * W, .3 * H), (W / 2, 0), (.96 * W, .3 * H)], fill=col)
        d.rectangle((.08 * W, .32 * H, .92 * W, .38 * H), fill=col)
        for i in range(4):
            x = .16 * W + i * .2 * W
            d.rectangle((x, .42 * H, x + .1 * W, .84 * H), fill=col)
        d.rectangle((.04 * W, .88 * H, .96 * W, H - 1), fill=col)
    return _smooth(w, h, go)


class BankRun(Scene):
    """Learn, told as "how", no dates: a bank lends its customers' money out, so a profit is not cash on hand."""

    ROLES = ("hook", "vault", "bonds", "rush", "empty", "lesson", "follow")
    LOGOS = 0
    WHOOSH, TICKS = ("vault", "bonds", "rush"), ("empty", "lesson")
    PARTS = (("Long-term bonds", "$117B", 117.4, VIOLET, "bonds"), ("Loans", "$74B", 73.6, BLUE, "loans"),
             ("Cash", "$14B", 13.8, GREEN, "fourteen"))       # 10-K, December 31, 2022 (bonds: both kinds)
    STEPS = (("Into bonds and loans", "$191B", VIOLET), ("Cash, end of 2022", "$14B", GREEN),
             ("Asked back in one day", "$42B", RED), ("The cash ran out. Shut.", "", RED))

    def hook(self, img: Any, d: Any, t: float) -> None:
        put(img, bank(250), MID, 470)
        text(d, (MID, 650), "Silicon Valley Bank, yearly profit", 46, SUB, maxw=780)
        text(d, (MID, 760), "$1.5 billion", 120, GREEN_INK, maxw=780)
        box(d, (X0 + 40, 860, X1 - 40, 1080), 34, PANEL)
        text(d, (MID, 920), "two weeks after filing it", 44, SUB, maxw=640)
        text(d, (MID, 1015), "shut down", 104, RED_INK)
        pill(d, 1180, "How?", 1.0, MINT, 200, 112)

    def money(self, img: Any, d: Any, t: float) -> None:
        """Customers' money goes in; then where it was, to scale: bonds, loans, and a thin slice of cash."""
        if t < self.tl.at("bonds"):
            put(img, bank(200), MID, 660)
            for i in range(5):
                put(img, person(96, SKIN), 160 + 160 * i, 870, pop(t, self.tl.at("vault") + .08 * i))
            q = ease((t - self.tl.at("vault")) / .6)
            box(d, (X0, 940, X0 + 800 * q, 1040), 26, BLUE)
            if q > .7:
                text(d, (MID, 990), "Customers' money", 50, WHITE)
            return
        k, y = 800 / self.PARTS[0][2], 600
        for name, usd, v, col, word in self.PARTS:
            q = ease((t - self.said("bonds", word)) / .6)
            if q > 0:
                text(d, (X0, y), name, 46, WHITE, "lm", 500)
                text(d, (X1, y), usd, 56, GREEN_INK if col == GREEN else WHITE, "rm")
                bar(d, y + 40, k * v, 90, col, q)
            y += 200
        if t >= self.said("bonds", "fourteen") + .6:
            text(d, (X0, 1220), "At the end of 2022", 34, SUB, "lm", 800)

    def rush(self, img: Any, d: Any, t: float) -> None:
        """$42B asked for against $14B of cash, to scale; the cash runs out; the bank is shut."""
        a = self.tl.at("rush")
        for i in range(7):
            put(img, person(100, SKIN), 140 + 113 * i, 590, pop(t, a + .1 * i))
        k = 800 / 42
        q = ease((t - self.said("rush", "forty-two")) / .6)
        if q > 0:
            text(d, (X0, 700), "Asked for back, in one day", 44, WHITE, "lm", 560)
            text(d, (X1, 700), "$42B", 60, RED_INK, "rm")
            bar(d, 740, 800, 90, RED, q)
        e = self.tl.at("empty")
        z = ease((t - e) / .9) if t >= e else 0.0
        text(d, (X0, 900), "Cash, end of 2022", 44, WHITE, "lm", 500)
        text(d, (X1, 900), "ran out" if z >= 1 else "$14B", 60, RED_INK if z >= 1 else GREEN_INK, "rm")
        if z < 1:
            bar(d, 940, k * 13.8 * (1 - z), 90, GREEN, 1)
        q = pop(t, self.said("empty", "shut"))
        if q > .05:
            box(d, (MID - 220 * q, 1130 - 64 * q, MID + 220 * q, 1130 + 64 * q), 64 * q, RED)
            if q > .7:
                text(d, (MID, 1130), "SHUT", 70, WHITE)
            if q >= 1:
                text(d, (MID, 1226), "Customers later got access to all their money", 30, SUB, maxw=780)

    def lesson(self, d: Any, t: float) -> None:
        for cx, top, big, col, ink in ((280, "Profit", "$1.5B", GREEN, INK), (680, "Cash today", "ran out", RED, WHITE)):
            box(d, (cx - 190, 640, cx + 190, 900), 30, col)
            text(d, (cx, 710), top, 42, ink, maxw=340)
            text(d, (cx, 810), big, 74, ink, maxw=340)
        text(d, (MID, 1000), "Profit isn't cash", 60, WHITE)
        text(d, (MID, 1085), "you can hand back today", 54, GOLD, maxw=780)

    def video(self, img: Any, d: Any, t: float) -> None:
        tl = self.tl
        if t < tl.at("rush"):
            head(img, d, None, "Where the money was", "Not in a vault", 66)
            self.money(img, d, t)
        elif t < tl.at("lesson"):
            head(img, d, None, "Then, all at once", "Everyone wants it back", 62)
            self.rush(img, d, t)
        else:
            head(img, d, None, "The lesson", "Profit and cash are not the same", 56, GOLD)
            self.lesson(d, t)

    def poster(self, img: Any, d: Any) -> None:
        put(img, bank(150), 160, 430)
        text(d, (270, 392), "A $1.5B yearly profit", 40, GREEN_INK, "lm", 610)
        text(d, (270, 456), "Shut two weeks later. How?", 50, WHITE, "lm", 610)
        y = 600
        for i, (what, usd, col) in enumerate(self.STEPS):
            box(d, (X0, y - 52, X0 + 104, y + 52), 52, col)
            text(d, (X0 + 52, y), str(i + 1), 54, WHITE)
            text(d, (X0 + 136, y), what, 44, WHITE, "lm", 420 if usd else 660)
            if usd:
                text(d, (X1, y), usd, 60, RED_INK if col == RED else WHITE, "rm")
            y += 140
        pill(d, 1250, "Profit isn't cash you can hand back today", 1.0, GOLD, 390, 84)


SCENES: Dict[str, type] = {"father_and_son": FatherAndSon, "trust_list": TrustList, "five_members": FiveMembers,
                           "first_purchase": FirstPurchase, "sells_miles": SellsMiles, "two_hits": TwoHits,
                           "bank_run": BankRun}
