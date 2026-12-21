"""The story's post picture in the Money Map frame (owner-approved 2026-12-20: "Redo all nine").

One 1080x1350 picture: the Caydex mark and a series tag, a two-line title (white, then gold), the company's logo in a
gold ring with its stock code under it, the story on light cards, one callout card, the source lines.

Every word and number comes from the story spec. ``money_one`` and ``money_rivals`` derive the frame from their own
figures (`derive`); every other template carries a ``frame`` dict written with the story and reviewed with it
(`check_frame`). A word that cannot fit at a readable size, or cards taller than the page, raise `StoryRefused`:
never clipped. No frame → the caller keeps the older picture (a frame of the video).

Card kinds: ``bars`` (labelled bars to one scale, optional total line), ``list`` (logo, name, code, detail, value),
``columns`` (dated bars side by side), ``circles`` (two circles to scale, gold slice = profit), ``rows`` (name, code,
why, value). A company name always shows its stock code when it has one (owner, 2026-12-20).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .story_video import ASSETS, StoryRefused, _font, box, fit, logo_disc, put, text

W, H = 1080, 1350
X0, X1 = 64, 1016
NAVY, GOLD, WHITE = (12, 17, 32), (250, 200, 64), (255, 255, 255)
CARD, INK, SUB, TRACK = (247, 246, 240), (22, 28, 44), (92, 100, 120), (226, 228, 234)
GOLD_INK = (190, 140, 10)                      # gold that reads on a light card
COLORS = {"green": (26, 140, 72), "red": (200, 52, 52), "blue": (47, 111, 237), "violet": (122, 84, 214),
          "gold": (214, 160, 20), "grey": (120, 128, 148), "orange": (196, 104, 28), "crimson": (176, 36, 58),
          "teal": (20, 132, 150)}
INKED = {"green", "red"}                       # the value takes the bar's colour; others stay ink
FOOT_TOP = 1236                                # cards end above the source lines
GAP = 22
KINDS = ("bars", "list", "columns", "circles", "rows")
TAGS = {"company": "MONEY MAP", "rivals": "MATCH-UP", "lesson": "LEARN", "insiders": "INSIDERS",
        "funds": "BIG FUNDS", "congress": "CONGRESS", "news": "COMPANY NEWS"}


def _col(name: str) -> Any:
    if name not in COLORS:
        raise StoryRefused(f"frame_colour: {name!r}")
    return COLORS[name]


def check_frame(fr: Any) -> None:
    """A hand-written frame has every field the drawing reads, of the right kind."""
    if not isinstance(fr, Mapping):
        raise StoryRefused("frame_not_a_dict")
    t = fr.get("title")
    if fr.get("tag") not in TAGS.values() or not (isinstance(t, list) and len(t) == 2 and all(isinstance(x, str) and x for x in t)):
        raise StoryRefused("frame_head")
    if not isinstance(fr.get("sub"), str) or fr.get("badge") not in ("logo", "pair", "bank", None):
        raise StoryRefused("frame_head")
    cards = fr.get("cards")
    if not isinstance(cards, list) or not cards or any(not isinstance(c, Mapping) or c.get("kind") not in KINDS for c in cards):
        raise StoryRefused("frame_cards")
    co = fr.get("callout")
    if co is not None and not (isinstance(co, list) and len(co) == 3 and all(isinstance(x, str) for x in co)):
        raise StoryRefused("frame_callout")


# ── drawing ────────────────────────────────────────────────────────────────────────────────────────


def _page() -> Any:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (W, H), NAVY)
    glow, mask = Image.new("RGB", (W, H), (70, 62, 40)), Image.new("L", (W, H), 0)
    md = ImageDraw.Draw(mask)
    for i in range(60):
        r = 900 - i * 14
        md.ellipse((W - r, -r * .7, W + r, r * .7), fill=int(i * 2.6))
    img.paste(glow, (0, 0), mask)
    return img


def _badge(kind: Optional[str], logos: Sequence[Path]) -> Any:
    from PIL import Image
    if kind == "logo":
        return logo_disc(logos[0], 72)
    if kind == "pair":
        b = Image.new("RGBA", (170, 170), (0, 0, 0, 0))
        a, c = logo_disc(logos[0], 46), logo_disc(logos[1], 46)
        b.paste(a, (8, 14), a)
        b.paste(c, (70, 66), c)
        return b
    if kind == "bank":
        from .story_scenes import bank
        b, bi = Image.new("RGBA", (150, 150), (0, 0, 0, 0)), bank(110)
        b.paste(bi, ((150 - bi.width) // 2, (150 - bi.height) // 2), bi)
        return b
    return None


def _header(img: Any, d: Any, fr: Mapping[str, Any], logos: Sequence[Path]) -> float:
    from PIL import Image
    mark = Image.open(ASSETS / "brand" / "caydex-logo.png").convert("RGBA").resize((52, 52))
    img.paste(mark, (X0, 58), mark)
    text(d, (X0 + 66, 84), "Caydex", 34, WHITE, "lm")
    tag = fr["tag"]
    tw = _font(26).getlength(tag) + 40
    box(d, (X1 - tw, 62, X1, 106), 12, (30, 40, 70))
    text(d, (X1 - tw / 2, 84), tag, 26, GOLD)
    badge = _badge(fr.get("badge"), logos)
    l1, l2 = fr["title"]
    maxw = 700 if badge is not None else 950
    px = min(fit(l1, 82, maxw, 44), fit(l2, 82, maxw, 44))
    text(d, (X0, 188), l1, px, WHITE, "lm")
    text(d, (X0, 188 + px * 1.08), l2, px, GOLD, "lm")
    text(d, (X0, 188 + px * 1.08 + 70), fr["sub"], 32, (200, 206, 222), "lm", maxw if badge is not None else 950)
    if badge is not None:
        d.ellipse((X1 - 170, 150, X1, 320), outline=GOLD, width=3)
        put(img, badge, X1 - 85, 235)
        code = fr.get("code")
        if code:
            w = _font(28).getlength(code) + 36
            box(d, (X1 - 85 - w / 2, 302, X1 - 85 + w / 2, 344), 12, GOLD)
            text(d, (X1 - 85, 323), code, 28, NAVY)
    return 188 + px * 1.08 + 120


def _named(d: Any, x: float, y: float, name: str, code: Optional[str], px: int, maxw: float) -> float:
    """A company name with its stock code after it, in grey; returns where it ends."""
    cpx = int(px * .72)
    room = maxw - ((_font(cpx).getlength(code) + 14) if code else 0)
    size = fit(name, px, room)
    text(d, (x, y), name, size, INK, "lm")
    end = x + _font(size).getlength(name)
    if code:
        text(d, (end + 14, y + 2), code, cpx, SUB, "lm")
        end += 14 + _font(cpx).getlength(code)
    return end


def _title(d: Any, y: float, s: str, right: Optional[str] = None) -> None:
    text(d, (X0 + 32, y + 44), s, 30, SUB, "lm", 640 if right else 880)
    if right:
        text(d, (X1 - 32, y + 44), right, 28, GOLD_INK, "rm")


PAD_BOTTOM = 30        # space between a card's last ink and its bottom edge (the title sits ~40 below its top)


def _bars(d: Any, y: float, c: Mapping[str, Any]) -> float:
    rows = c["rows"]
    step = int(c.get("step", 80))
    big = step >= 78
    t, lpx, vpx = (22, 34, 40) if big else (16, 32, 36)
    scale = 820 / float(c.get("scale") or max(abs(float(r[3])) for r in rows))
    bars_end = 100 + step * (len(rows) - 1) + 28 + t     # the last bar's bottom edge
    h = bars_end + (92 if c.get("total") else PAD_BOTTOM)  # owner 2026-12-20: room under the last bar, not flush
    box(d, (X0 - 8, y, X1 + 8, y + h), 30, CARD)
    _title(d, y, c["title"])
    for i, (label, code, usd, v, col) in enumerate(rows):
        yy = y + 100 + step * i
        _named(d, X0 + 32, yy, label, code, lpx, 560)
        text(d, (X1 - 32, yy), usd, vpx, _col(col) if col in INKED else INK, "rm")
        box(d, (X0 + 32, yy + 28, X1 - 32, yy + 28 + t), t / 2, TRACK)
        box(d, (X0 + 32, yy + 28, X0 + 32 + max(14, scale * abs(float(v))), yy + 28 + t), t / 2, _col(col))
    if c.get("total"):
        label, usd, col = c["total"]
        yy = y + h - 44
        d.line((X0 + 32, yy - 38, X1 - 32, yy - 38), fill=TRACK, width=3)
        text(d, (X0 + 32, yy), label, 38, INK, "lm", 560)
        text(d, (X1 - 32, yy), usd, 50, _col(col) if col in INKED else INK, "rm")
    return h


def _list(img: Any, d: Any, y: float, c: Mapping[str, Any], logos: Sequence[Path]) -> float:
    rows = c["rows"]
    two = any(r[3] for r in rows)                        # a detail line under the name
    step = 92 if two else 72
    h = 70 + step * len(rows) + (30 if two else 18)
    box(d, (X0 - 8, y, X1 + 8, y + h), 30, CARD)
    _title(d, y, c["title"])
    for i, (logo, name, code, detail, usd, col) in enumerate(rows):
        yy = y + (130 if two else 112) + step * i
        if logo is not None:
            put(img, logo_disc(logos[int(logo)], 32 if two else 27), X0 + 66, yy)
        if two:
            _named(d, X0 + 118, yy - 18, name, code, 38, 560)
            text(d, (X0 + 118, yy + 22), detail, 28, SUB, "lm", 520)
        else:
            _named(d, X0 + 110, yy, name, code, 34 if len(rows) > 5 else 36, 640)
        text(d, (X1 - 32, yy), usd, 46 if two else 38, _col(col) if col in INKED else INK, "rm")
        if i < len(rows) - 1:
            d.line((X0 + 32, yy + step / 2, X1 - 32, yy + step / 2), fill=TRACK, width=2)
    return h


def _columns(d: Any, y: float, c: Mapping[str, Any]) -> float:
    rows = c["rows"]
    h = 300                             # its columns sit 10 px higher than before: room under the dates
    box(d, (X0 - 8, y, X1 + 8, y + h), 30, CARD)
    _title(d, y, c["title"])
    top = max(float(r[2]) for r in rows) or 1.0
    w = 880 / len(rows)
    for i, (when, usd, v, col) in enumerate(rows):
        x = X0 + 40 + w * i
        hgt = 120 * float(v) / top
        if hgt >= 2:
            box(d, (x, y + 240 - hgt, x + w - 80, y + 240), 8, _col(col))
        text(d, (x + (w - 80) / 2, y + 264), when, 26, SUB)
        text(d, (x + (w - 80) / 2, y + 218 - hgt), usd, 34, _col(col) if col in INKED else INK)
    return h


def _circles(d: Any, y: float, c: Mapping[str, Any]) -> float:
    h = 432 + 21 + PAD_BOTTOM           # the profit line's centre, half its height, the room under it
    box(d, (X0 - 8, y, X1 + 8, y + h), 30, CARD)
    _title(d, y, c["title"], "gold = profit")
    rows = c["rows"]
    top = max(float(r[3]) for r in rows)
    for cx, (name, code, usd, v, profit, share, col) in zip((X0 + 250, X0 + 700), rows):
        r, cy = 140 * math.sqrt(float(v) / top), y + 255
        cpx = int(36 * .72)
        w = _font(36).getlength(name) + 14 + _font(cpx).getlength(code)
        if w > 420:
            raise StoryRefused(f"text_too_wide: {name!r}")
        _named(d, cx - w / 2, y + 92, name, code, 36, 440)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_col(col))
        if float(share) > 0:
            d.pieslice((cx - r, cy - r, cx + r, cy + r), -90, -90 + 3.6 * float(share), fill=GOLD)
        text(d, (cx, cy + r * .35), usd, 40 if r > 120 else 32, WHITE)
        pw = _font(28).getlength("Profit ") + _font(42).getlength(profit)
        text(d, (cx - pw / 2, y + 432), "Profit ", 28, SUB, "lm")
        text(d, (cx + pw / 2, y + 430), profit, 42, GOLD_INK, "rm")
    return h


def _rows(d: Any, y: float, c: Mapping[str, Any]) -> float:
    rows = c["rows"]
    h = 84 + 62 * len(rows)
    box(d, (X0 - 8, y, X1 + 8, y + h), 30, CARD)
    _title(d, y, c["title"])
    for i, (name, code, why, usd, col) in enumerate(rows):
        yy = y + 102 + 62 * i
        _named(d, X0 + 32, yy, name, code, 34, 260)
        text(d, (X0 + 300, yy), why, 30, SUB, "lm", 500)
        text(d, (X1 - 32, yy), usd, 42, _col(col) if col in INKED else INK, "rm")
    return h


def _callout(d: Any, y: float, co: Sequence[str]) -> float:
    a, b, col = co
    h = 130                             # was 150: its room went under the cards' last bars (owner 2026-12-20)
    box(d, (X0 - 8, y, X1 + 8, y + h), 30, CARD)
    box(d, (X0 + 22, y + 26, X0 + 32, y + h - 26), 5, _col(col))
    text(d, (X0 + 60, y + h * .34), a, 36, INK, "lm", 880)
    text(d, (X0 + 60, y + h * .68), b, 48, _col(col), "lm", 880)
    return h


def draw(fr: Mapping[str, Any], logos: Sequence[Path], foot: Sequence[str]) -> Any:
    """The whole picture; ``foot`` = the spec's source lines (the last, the video's own line, is replaced)."""
    from PIL import ImageDraw
    check_frame(fr)
    img = _page()
    d = ImageDraw.Draw(img)
    y = _header(img, d, fr, logos)
    for c in fr["cards"]:
        k = c["kind"]
        h = (_bars(d, y, c) if k == "bars" else _list(img, d, y, c, logos) if k == "list" else
             _columns(d, y, c) if k == "columns" else _circles(d, y, c) if k == "circles" else _rows(d, y, c))
        y += h + GAP
    if fr.get("callout"):
        y += _callout(d, y, fr["callout"]) + GAP
    if fr.get("note"):
        text(d, (W / 2, y + 12), fr["note"], 26, (170, 178, 198), maxw=900)
        y += 40
    lines = [*foot[:-1], "Caydex · Not investment advice"]
    first = H - 34 - 30 * (len(lines) - 1)
    if y - GAP > first - 22:
        raise StoryRefused("picture_too_tall")
    for i, s in enumerate(lines):
        text(d, (W / 2, first + 30 * i), s, 23, (150, 160, 184), maxw=980, floor=18)
    return img


# ── frames the money templates derive from their own figures ──────────────────────────────────────


def _usd(s: str) -> float:
    return float(s.replace("$", "").replace("−", "").replace("B", "").replace(",", ""))


def derive(spec: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """``money_one`` and ``money_rivals``: the frame from the spec's own figures. Anything else: its ``frame``."""
    t = spec.get("template")
    if t == "money_one":
        name, sym = spec["names"][0], spec["symbols"][0]
        blocks = spec["blocks"]
        gold = next(b for b in blocks if b.get("gold"))
        big = max(blocks, key=lambda b: float(b["share"]))
        order = sorted(blocks, key=lambda b: (b["label"] == "Everything else", -float(b["share"])))
        rest = iter(("blue", "violet", "teal", "orange"))
        tint = {id(b): ("gold" if b is gold else "grey" if b["label"] == "Everything else" else "green" if b is big else next(rest))
                for b in order}
        if gold is big:
            call = [f"{gold['label']} is the biggest part,", "but not even half" if float(gold["share"]) < 50 else "more than half",
                    "green"]
        else:
            call = [f"{gold['label']} is just {gold['amount']} of every $100.", f"{big['label']}: {big['amount']}", "green"]
        return {"tag": "MONEY MAP", "title": ["WHAT MAKES", f"{name.upper()} MONEY?"],
                "sub": f"Every $100 it took in · fiscal {spec['fiscal_year']}", "badge": "logo", "code": sym,
                "cards": [{"kind": "bars", "title": "Where each $100 came from", "scale": 100,
                           "step": 70 if len(blocks) > 3 else 78,
                           "rows": [[b["label"], None, b["amount"], float(b["share"]), tint[id(b)]] for b in order]},
                          {"kind": "bars", "title": "Then take that whole $100", "scale": 100,
                           "step": 70 if len(blocks) > 3 else 78,
                           "rows": [*[[c["label"], None, c["amount"], float(c["n"]), "red"] for c in spec["costs"]],
                                    [spec["left"]["label"], None, spec["left"]["amount"], float(spec["left"]["n"]), "green"]]}],
                "callout": call}
    if t == "money_rivals":
        (a, b), (sa, sb) = spec["names"], spec["symbols"]
        big = 0 if _usd(spec["revenue"][0]) >= _usd(spec["revenue"][1]) else 1
        more = 0 if _usd(spec["profit"][0]) >= _usd(spec["profit"][1]) else 1
        title = ([f"{spec['names'][big].upper()} TAKES IN MORE.", f"{spec['names'][more].upper()} MAKES MORE."]
                 if big != more else [spec["hook"]["label"].upper() + ".", spec["hook"]["question"].upper()])
        why = spec.get("why") or ["", ""]
        return {"tag": "MATCH-UP", "title": title, "sub": f"Fiscal {spec['fiscal_year']} · company filings",
                "badge": "pair", "code": f"{sa} · {sb}",
                "cards": [{"kind": "circles", "title": "Circles to scale: money taken in, one year",
                           "rows": [[a, sa, spec["revenue"][0], _usd(spec["revenue"][0]), spec["profit"][0], spec["shares"][0], "orange"],
                                    [b, sb, spec["revenue"][1], _usd(spec["revenue"][1]), spec["profit"][1], spec["shares"][1], "blue"]]},
                          {"kind": "rows", "title": "Profit kept of every $100 taken in",
                           "rows": [[a, sa, why[0], spec["keeps"][0], "green"], [b, sb, why[1], spec["keeps"][1], "green"]]}],
                "callout": ([f"So {spec['names'][more]} keeps more", "of each dollar it takes in", "green"]
                            if big != more else None)}
    return spec.get("frame")
