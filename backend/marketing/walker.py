"""The WALKER (2026-12-10, owner: "for all video, can you add an "animated person" to go around do something? so we
can keep users watch our video" — "Faceless walker (Recommended)"; then "the walker. it looks too normal. can you make
it interesting? like flying to give money for each card showing? or do something"; then "for the first fly (throw
the money), fly to near and throw money to the first card, right below the first card").

The animated Money Map's faceless Clerk (`anim_draw.clerk_geometry` / `paint_clerk`: shapes only — a ring for a head,
round-capped strokes, a folder; no face, no likeness, never a real person) at half size, walking and pausing along the
free strip under the content (`STRIP`, x 80-880 — never on the platforms' button rail, cards.RAIL). At every new card
(`delivery_times`) it FLIES: a jet-pack hop (orange-and-gold flames under its feet), the arm thrown up, and a burst of
paper money (green bills — shapes, no figure, no text) that flutters up and fades. Between deliveries it walks; its
walk clock stops while it flies.

The FIRST delivery is the big one (`HighFlight`, `high_flight`): when the first card leaves room under its drawn ink
(`ink_extent`, measured from the card itself against the page it was drawn on), the Clerk flies up and across to just
under that ink, hovers there and throws its bills up toward the card — never onto it (everything stays below the
card's pushed-in ink + CEILING_GAP) — then flies home and lands where it took off, all before the second card
appears (in a build-up the next row is drawn exactly there). No room, or no time, and the first delivery is an
ordinary hop.

It draws no text and no figure, so it declares no on-screen string. It is drawn as its own RGBA frame sequence
(`write_frames`, PATTERN) that `video.build_argv` overlays at (STRIP[0], `frame_top(high)`) after the cross-fades and
BEFORE the captions, so a caption is always on top. While WALKING and on an ordinary hop it stays under the
caption's words; only the big flight crosses the caption band (on its way up and down). On the last card (the end
card's note and date, or the disclaimer card, sit in the strip) it fades out and stays away, and no flight starts that
would not land before then.

Motion is a pure function of time (`state`, `bills_at`). Deterministic: the same timeline gives the same frames, byte
for byte. Never on the animated Money Map (it has the full-size Clerk already).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from marketing import anim_draw, cards

#: Bump with any change to what the walker draws or where (it is part of the render key: `video.VIDEO_RENDER_VERSION`).
WALKER_VERSION = "walker3"
#: The frame files `write_frames` writes (5 digits: a 75 s video is 2,250 frames).
PATTERN = "walker%05d.png"
#: The strip the walker walks and hops in (x0, y0, x1, y1): from just under the content area (cards.TEXT_ZONE_Y ends
#: 1250; STRIP_TOP_MARGIN below it) to above the footer's top even when it breaks over two lines (its foot is
#: look.VIDEO_FRAME.footer_bottom, 1600 — two 24 px lines at 1.3 leading reach up to ≈1545), and inside the content
#: column x 80-880 (cards.SAFE_X): never on the rail. The overlay's frames are this strip, raised to the big flight's
#: ceiling when there is one (`frame_top`).
STRIP_TOP_MARGIN = 12
STRIP: Tuple[int, int, int, int] = (cards.SAFE_X[0], cards.TEXT_ZONE_Y[1] + STRIP_TOP_MARGIN, cards.SAFE_X[1], 1544)
#: Half the animated Money Map's Clerk.
SCALE = 0.5
#: The feet's y on the ground (frame coordinates): the head ring's top is FEET − (174 + 26 + 4) × SCALE ≈ 1434 — under
#: the caption band while walking.
FEET = 1536
#: Walking speed, the pause at each end, and how far in from the strip's ends the figure's centre turns.
WALK_PX_PER_S = 80.0
IDLE_SECONDS = 2.0
TURN_INSET = 60
#: The fade-out on the last card, seconds.
FADE_SECONDS = 0.35
#: An ordinary delivery hop: up (ease-out) RISE_SECONDS, hover HOVER_SECONDS (the arm thrown up, the bills let go),
#: down (ease-in-out) FALL_SECONDS — FLY_SECONDS in all, LIFT_PX at the top (kept low: the burned caption, ink ≈
#: 1320-1410, sits right above it — a higher figure hides behind the words). Two flights never overlap: one that would
#: start before the last one landed + FLY_GAP_SECONDS is skipped.
RISE_SECONDS = 0.35
HOVER_SECONDS = 0.6
FALL_SECONDS = 0.45
FLY_SECONDS = RISE_SECONDS + HOVER_SECONDS + FALL_SECONDS
FLY_GAP_SECONDS = 0.3
LIFT_PX = 30.0
HOVER_BOB_PX = 4.0
#: The first card's delivery (its opening beat), and how long after a later card's start its delivery takes off.
FIRST_DELIVERY_AT = 0.5
DELIVERY_LAG = 0.1
#: An ordinary hop's bills: let go from the raised hand BILL_RELEASE_AT seconds into the flight (BILL_STAGGER apart),
#: thrown up at BILL_VY px/s with the sideways speeds BILL_VX, pulled back by BILL_GRAVITY px/s², fully visible for
#: BILL_SOLID_SECONDS then fading out by BILL_LIFE_SECONDS. Size BILL_W × BILL_H (frame px), swinging ±BILL_SWING_DEG.
BILLS_PER_DELIVERY = 5
BILL_RELEASE_AT = RISE_SECONDS + 0.12
BILL_STAGGER = 0.07
BILL_VY = -315.0
BILL_VX: Tuple[float, ...] = (-170.0, -80.0, 10.0, 95.0, 180.0)
BILL_GRAVITY = 420.0
BILL_SOLID_SECONDS = 0.75
BILL_LIFE_SECONDS = 1.1
BILL_W, BILL_H = 44, 24
BILL_SWING_DEG = 18.0
#: Paper money on the navy page: a green note, a pale rim and inner border, a ring for the portrait oval (no figure,
#: no face, no text). The jet-pack flames: an orange teardrop with a gold core.
BILL_FILL = (34, 160, 90)
BILL_RIM = (187, 247, 208)
PUFF = anim_draw.GOLD
FLAME = (249, 115, 22)
#: The flames hang ~25 px under the feet: only drawn this high off the ground (they stay above the footer).
PUFF_MIN_LIFT = 24.0
#: The BIG first flight (owner 2026-12-10, "fly to near and throw money to the first card, right below the first
#: card"): up and across to its hover (ease) HIGH_RISE_SECONDS, hover HIGH_HOVER_SECONDS, home HIGH_FALL_SECONDS —
#: scaled down to fit before the second card (never below HIGH_MIN_SCALE, else an ordinary hop).
HIGH_RISE_SECONDS = 0.75
HIGH_HOVER_SECONDS = 1.0
HIGH_FALL_SECONDS = 0.7
HIGH_SECONDS = HIGH_RISE_SECONDS + HIGH_HOVER_SECONDS + HIGH_FALL_SECONDS
HIGH_MIN_SCALE = 0.75
#: It lands this long before the second card starts (the next build-up row is drawn exactly where it hovered) — far
#: enough ahead that card 2's own hop (its start + DELIVERY_LAG) is still FLY_GAP_SECONDS after the landing, so the
#: second card gets its money too (review 2026-12-10).
HIGH_LAND_BEFORE = 0.2
#: Nothing it draws comes nearer than CEILING_GAP px under the first card's ink (after the push-in's growth); the
#: bills' room between that ceiling and the figure's head at the hover is BILL_ROOM; the head ring's top is
#: HEAD_ABOVE_FEET above the feet (half of 174 + 26 + 4 + 4 px of the sprite's pad, rounded up).
CEILING_GAP = 16
BILL_ROOM = 110
HEAD_ABOVE_FEET = 106
#: The hover's feet stay at or above HIGH_MAX_FEET, so the figure and its flames hang above the caption's words
#: (ink ≈ 1320); and a big flight must rise at least HIGH_MIN_RISE px above an ordinary hop to be worth it.
HIGH_MAX_FEET = 1280
HIGH_MIN_RISE = 120
#: The big flight's bills: HIGH_BILLS of them, wider apart (HIGH_BILL_VX), thrown so their highest point sits right
#: under the ceiling.
HIGH_BILLS = 7
HIGH_BILL_VX: Tuple[float, ...] = (-260.0, -170.0, -80.0, 0.0, 85.0, 175.0, 265.0)
#: The push-in (video.PUSH_IN_ZOOM about video.PUSH_IN_ANCHOR's y, mirrored: walker.py never imports video) grows the
#: first card's ink below the anchor by this factor.
PUSH_ZOOM = 1.03
PUSH_ANCHOR_Y = 775
#: What counts as the first card's ink: a pixel differing from the page by more than INK_THRESHOLD in any channel, in
#: the content area (look.VIDEO_FRAME.area: its top to cards.TEXT_ZONE_Y[1]); the bottom band whose ink columns give
#: the hover's x is INK_BAND px tall.
INK_THRESHOLD = 30
INK_BAND = 40
_SS = anim_draw.SS


@dataclass(frozen=True)
class Pose:
    cx: float            # the figure's centre x, frame coordinates
    mode: str            # "walk" | "idle" | "fly"
    facing: int          # 1 right, -1 left
    t: float             # the clock the Clerk's step / bob reads
    opacity: float
    lift: float = 0.0    # how far above FEET the feet are (a flight)
    arm: float = 0.0     # the throwing arm, 0 (down) … 1 (up)
    puff: int = 0        # the jet-pack flames' flicker phase (a flight), 0 = none


@dataclass(frozen=True)
class Bill:
    cx: float
    cy: float
    angle: float         # degrees
    opacity: float


@dataclass(frozen=True)
class HighFlight:
    """The big first flight: take-off `t0`; its three phases (seconds); home x `x0` (where it took off and lands)
    and hover x `xt`; the hover's feet y `feet` (frame); `ceiling`: nothing it draws reaches above this y."""
    t0: float
    rise: float
    hover: float
    fall: float
    x0: float
    xt: float
    feet: float
    ceiling: int

    @property
    def end(self) -> float:
        return self.t0 + self.rise + self.hover + self.fall


def _span() -> Tuple[float, float]:
    return STRIP[0] + TURN_INSET, STRIP[2] - TURN_INSET


def ink_extent(card: Any) -> Optional[Tuple[int, int, int]]:
    """(bottom y, left x, right x) of a 9:16 card's drawn ink in the content area — the lowest inked row, and the
    horizontal extent of the ink in its bottom INK_BAND rows — found by comparing `card` (a PIL image, 1080 × 1920)
    with the page it was drawn on (`look.canvas(look.VIDEO_FRAME)`, the same pixels). None when nothing is drawn there
    or the card is not that size. A card on another page reads as inked to the area's bottom (no room: an ordinary
    hop). Pure."""
    from PIL import ImageChops

    from marketing import look

    if getattr(card, "size", None) != look.VIDEO_FRAME.canvas:
        return None
    page = look.canvas(look.VIDEO_FRAME)
    y0, y1 = look.VIDEO_FRAME.area[1], cards.TEXT_ZONE_Y[1]
    w = page.width
    diff = ImageChops.difference(card.convert("RGB").crop((0, y0, w, y1)), page.crop((0, y0, w, y1)))
    # any channel over the threshold: the per-channel maximum (an L conversion would average them)
    r, g, b = diff.split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v > INK_THRESHOLD else 0)
    box = mask.getbbox()
    if box is None:
        return None
    bottom = box[3] - 1
    band = mask.crop((0, max(0, bottom - INK_BAND + 1), w, bottom + 1)).getbbox()
    xl, xr = (band[0], band[2] - 1) if band else (box[0], box[2] - 1)
    return y0 + bottom, xl, xr


def high_flight(ink: Optional[Tuple[int, int, int]], second_card_at: Optional[float],
                fade_at: Optional[float]) -> Optional[HighFlight]:
    """The big first flight under the first card whose ink is `ink` (`ink_extent`), or None (an ordinary hop): no ink
    measured; the hover would hang too low (feet below HIGH_MAX_FEET: in the caption's words) or not much higher than
    a hop (HIGH_MIN_RISE); or it cannot land HIGH_LAND_BEFORE ahead of the second card (`second_card_at`) and the
    last card's fade (`fade_at`) even at HIGH_MIN_SCALE of its time. Pure."""
    if ink is None:
        return None
    bottom, xl, xr = ink
    grown = bottom + max(0.0, bottom - PUSH_ANCHOR_Y) * (PUSH_ZOOM - 1)
    ceiling = int(math.ceil(grown)) + CEILING_GAP
    feet = float(ceiling + BILL_ROOM + HEAD_ABOVE_FEET + HOVER_BOB_PX)
    if feet > HIGH_MAX_FEET or FEET - feet < LIFT_PX + HIGH_MIN_RISE:
        return None
    t0 = FIRST_DELIVERY_AT
    limits = [x for x in (second_card_at, fade_at) if isinstance(x, (int, float)) and math.isfinite(x)]
    room = (min(limits) - HIGH_LAND_BEFORE - t0) if limits else HIGH_SECONDS
    scale = min(1.0, room / HIGH_SECONDS)
    if scale < HIGH_MIN_SCALE:
        return None
    sx0, sx1 = _span()
    x0 = state(t0, None).cx
    xt = min(max((xl + xr) / 2.0, sx0), sx1)
    return HighFlight(t0=t0, rise=HIGH_RISE_SECONDS * scale, hover=HIGH_HOVER_SECONDS * scale,
                      fall=HIGH_FALL_SECONDS * scale, x0=x0, xt=xt, feet=feet, ceiling=ceiling)


def frame_top(high: Optional[HighFlight]) -> int:
    """The overlay frames' top y: the strip's, raised to the big flight's ceiling when there is one."""
    return STRIP[1] if high is None else min(STRIP[1], int(high.ceiling))


def flights(deliveries: Sequence[float], fade_at: Optional[float],
            after: Optional[float] = None) -> Tuple[float, ...]:
    """The ordinary hops actually flown: sorted, non-negative, none before `after` (the big flight's landing +
    FLY_GAP_SECONDS), each at least FLY_SECONDS + FLY_GAP_SECONDS after the previous one, and each landing before
    `fade_at` (the last card's start). Pure."""
    out: List[float] = []
    ok = [float(x) for x in deliveries
          if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x >= 0]
    for t0 in sorted(ok):
        if after is not None and t0 < after:
            continue
        if out and t0 < out[-1] + FLY_SECONDS + FLY_GAP_SECONDS:
            continue
        if fade_at is not None and t0 + FLY_SECONDS > fade_at:
            continue
        out.append(t0)
    return tuple(out)


def delivery_times(starts: Sequence[float], fade_at: Optional[float],
                   high: Optional[HighFlight] = None) -> Tuple[float, ...]:
    """The ordinary hops of a video whose cards start at `starts` (seconds, the first one 0): the first card's at
    FIRST_DELIVERY_AT (none when the big flight `high` is its delivery), every later card's DELIVERY_LAG after it
    starts — then thinned by `flights`. Pure."""
    want = [FIRST_DELIVERY_AT if i == 0 else float(s) + DELIVERY_LAG for i, s in enumerate(starts)]
    if high is not None:
        return flights(want[1:], fade_at, after=high.end + FLY_GAP_SECONDS)
    return flights(want, fade_at)


def _walk_clock(t: float, flown: Sequence[float], high: Optional[HighFlight] = None) -> float:
    """`t` minus the time spent flying before it: the walk stands still in the air."""
    spent = 0.0
    if high is not None and t > high.t0:
        spent += min(t, high.end) - high.t0
    for t0 in flown:
        if t <= t0:
            break
        spent += min(t - t0, FLY_SECONDS)
    return t - spent


def _ease_out(u: float) -> float:
    return 1 - (1 - u) ** 2


def _ease_in_out(u: float) -> float:
    return u * u * (3 - 2 * u)


def _arm(h: float, hover: float) -> float:
    ramp = min(0.15, hover / 4)
    return min(1.0, h / ramp) if h < hover - ramp else max(0.0, (hover - h) / ramp)


def _flight(t: float, flown: Sequence[float]) -> Optional[Tuple[float, float]]:
    """(lift px, arm 0-1) when `t` is inside an ordinary hop of `flown`, else None."""
    for t0 in flown:
        u = t - t0
        if 0 <= u < FLY_SECONDS:
            if u < RISE_SECONDS:
                return LIFT_PX * _ease_out(u / RISE_SECONDS), 0.0
            if u < RISE_SECONDS + HOVER_SECONDS:
                h = u - RISE_SECONDS
                return LIFT_PX + HOVER_BOB_PX * math.sin(2 * math.pi * h / HOVER_SECONDS), _arm(h, HOVER_SECONDS)
            return LIFT_PX * (1 - _ease_in_out((u - RISE_SECONDS - HOVER_SECONDS) / FALL_SECONDS)), 0.0
    return None


def _high(t: float, high: Optional[HighFlight]) -> Optional[Tuple[float, float, float, int]]:
    """(cx, lift px, arm, facing) when `t` is inside the big flight, else None."""
    if high is None or not (high.t0 <= t < high.end):
        return None
    u = t - high.t0
    out = 1 if high.xt >= high.x0 else -1
    top = FEET - high.feet
    if u < high.rise:
        p = u / high.rise
        return high.x0 + (high.xt - high.x0) * _ease_in_out(p), top * _ease_out(p), 0.0, out
    if u < high.rise + high.hover:
        h = u - high.rise
        return high.xt, top + HOVER_BOB_PX * math.sin(2 * math.pi * h / high.hover), _arm(h, high.hover), out
    q = (u - high.rise - high.hover) / high.fall
    return high.xt + (high.x0 - high.xt) * _ease_in_out(q), top * (1 - _ease_in_out(q)), 0.0, -out


def state(t: float, fade_at: Optional[float], flown: Sequence[float] = (),
          high: Optional[HighFlight] = None) -> Pose:
    """Where the walker is at time `t` (seconds). On the ground one leg of the round trip is a walk of (x1 − x0) /
    WALK_PX_PER_S then IDLE_SECONDS standing; it starts at the left end walking right — read on the WALK clock
    (`_walk_clock`: flying time does not count). Inside an ordinary hop of `flown` (take-off times, `flights`) it
    hovers at its take-off x; inside the big flight `high` it flies out to the hover and home again. `fade_at` (the
    last card's start, or None): opacity falls to 0 over FADE_SECONDS from there. Pure."""
    x0, x1 = _span()
    walk = (x1 - x0) / WALK_PX_PER_S
    leg = walk + IDLE_SECONDS
    w = _walk_clock(t, flown, high)
    k = int(w // leg)
    u = w - k * leg
    rightward = k % 2 == 0
    if u < walk:
        frac = u / walk
        cx = x0 + (x1 - x0) * frac if rightward else x1 - (x1 - x0) * frac
        mode, facing = "walk", 1 if rightward else -1
    else:
        cx = x1 if rightward else x0
        mode, facing = "idle", 1 if rightward else -1
    lift, arm, puff = 0.0, 0.0, 0
    hi = _high(t, high)
    fl = None if hi is not None else _flight(t, flown)
    if hi is not None:
        cx, lift, arm, facing = hi
        mode = "fly"
    elif fl is not None:
        lift, arm = fl
        mode = "fly"
    if mode == "fly":
        puff = 1 + int(t * 15) % 2 if lift >= PUFF_MIN_LIFT else 0
    opacity = 1.0
    if fade_at is not None and t >= fade_at:
        opacity = max(0.0, 1.0 - (t - fade_at) / FADE_SECONDS)
        if opacity < 1e-6:
            opacity = 0.0
    return Pose(cx=cx, mode=mode, facing=facing, t=w, opacity=opacity, lift=lift, arm=arm, puff=puff)


def _hand(cx: float, facing: int, feet: float) -> Tuple[float, float]:
    """The raised hand at the top of a flight whose feet are at `feet`, frame coordinates (`clerk_geometry`'s arm
    target, scaled)."""
    return cx + 64 * facing * SCALE, feet - 196 * SCALE


def _clamp_x(x: float) -> float:
    half = math.hypot(BILL_W, BILL_H) / 2 + 2
    return min(max(x, STRIP[0] + half), STRIP[2] - half)


def _bill_half() -> float:
    """Half the tallest a swinging bill's sprite gets (its rotated box, + the sprite's 2 px pad, + rounding)."""
    a = math.radians(BILL_SWING_DEG)
    return (BILL_W * math.sin(a) + BILL_H * math.cos(a)) / 2 + 4


def _throw(t: float, release: float, hx: float, hy: float, facing: int, vxs: Sequence[float], vy: float,
           life: float, solid: float, fade: float, out: List[Bill]) -> None:
    for i, vx0 in enumerate(vxs):
        u = t - (release + i * BILL_STAGGER)
        if u < 0 or u > life:
            continue
        x = _clamp_x(hx + vx0 * facing * u)
        y = hy + vy * u + 0.5 * BILL_GRAVITY * u * u
        ang = BILL_SWING_DEG * math.sin(2 * math.pi * (u / 0.45) + i * 1.7)
        op = 1.0 if u <= solid else max(0.0, 1 - (u - solid) / max(1e-6, life - solid))
        if op * fade > 0:
            out.append(Bill(cx=x, cy=y, angle=ang, opacity=op * fade))


def bills_at(t: float, flown: Sequence[float], fade_at: Optional[float],
             high: Optional[HighFlight] = None) -> Tuple[Bill, ...]:
    """The bills in the air at `t`: each ordinary hop of `flown` throws BILLS_PER_DELIVERY from the hand it raises at
    its take-off x; the big flight `high` throws HIGH_BILLS from its hover, each rising to just under its ceiling and
    gone before it lands. A ballistic arc, a swing, a fade; x held inside the strip's columns (never clipped, never
    on the rail). Faded with the walker on the last card. Pure."""
    out: List[Bill] = []
    fade = 1.0
    if fade_at is not None and t >= fade_at:
        fade = max(0.0, 1.0 - (t - fade_at) / FADE_SECONDS)
        if fade < 1e-6:
            return ()
    if high is not None:
        release = high.t0 + high.rise + min(0.12, high.hover / 6)
        life = min(BILL_LIFE_SECONDS, high.end - release - BILL_STAGGER * (HIGH_BILLS - 1) - 0.02)
        if life > 0 and release <= t <= release + BILL_STAGGER * (HIGH_BILLS - 1) + life:
            facing = 1 if high.xt >= high.x0 else -1
            hx, hy = _hand(high.xt, facing, high.feet - HOVER_BOB_PX)
            apex = high.ceiling + _bill_half()
            vy = -math.sqrt(max(0.0, 2 * BILL_GRAVITY * (hy - apex)))
            _throw(t, release, hx, hy, facing, HIGH_BILL_VX, vy, life, min(BILL_SOLID_SECONDS, life * 0.6), fade, out)
    last = BILL_RELEASE_AT + BILL_STAGGER * (BILLS_PER_DELIVERY - 1) + BILL_LIFE_SECONDS
    for t0 in flown:
        if t < t0 + BILL_RELEASE_AT or t > t0 + last:
            continue
        at = state(t0, None, flown, high)
        hx, hy = _hand(at.cx, at.facing, FEET - LIFT_PX)
        _throw(t, t0 + BILL_RELEASE_AT, hx, hy, at.facing, BILL_VX[:BILLS_PER_DELIVERY], BILL_VY, BILL_LIFE_SECONDS,
               BILL_SOLID_SECONDS, fade, out)
    return tuple(out)


def _bill_sprite(angle_q: int, cache: Dict[Tuple[Any, ...], Any]) -> Any:
    """One bill at `angle_q` whole degrees, RGBA, centred in its own square (cached)."""
    from PIL import Image, ImageDraw

    key = ("bill", angle_q)
    got = cache.get(key)
    if got is None:
        w, h = BILL_W * _SS, BILL_H * _SS
        patch = Image.new("RGBA", (w + 4 * _SS, h + 4 * _SS), (0, 0, 0, 0))
        d = ImageDraw.Draw(patch)
        o = 2 * _SS
        d.rounded_rectangle([o, o, o + w, o + h], radius=3 * _SS, fill=BILL_FILL, outline=BILL_RIM, width=2 * _SS)
        m = 5 * _SS
        d.rectangle([o + m, o + m, o + w - m, o + h - m], outline=BILL_RIM, width=max(1, _SS))
        cx, cy, r = o + w / 2, o + h / 2, 5 * _SS
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=BILL_FILL, outline=BILL_RIM, width=2 * _SS)
        rot = patch.rotate(angle_q, resample=Image.BICUBIC, expand=True)
        got = rot.resize((max(1, rot.width // _SS), max(1, rot.height // _SS)), Image.LANCZOS)
        cache[key] = got
    return got


def bill_box(bill: Bill, cache: Optional[Dict[Tuple[Any, ...], Any]] = None) -> Tuple[int, int, int, int]:
    """The frame-coordinate box a bill covers."""
    img = _bill_sprite(int(round(bill.angle)), {} if cache is None else cache)
    x, y = int(round(bill.cx - img.width / 2)), int(round(bill.cy - img.height / 2))
    return x, y, x + img.width, y + img.height


def _sprite(pose: Pose, cache: Dict[Tuple[Any, ...], Any]) -> Tuple[Any, int, int]:
    """(RGBA image, its left x, its top y) in FRAME coordinates for `pose` at full opacity — cached by what changes
    the pixels (the step, the facing, the bob's 1/30 s phase, the arm's tenth, the flames; the sub-pixel x is rounded
    away)."""
    from PIL import Image, ImageDraw

    if pose.mode == "walk":
        key: Tuple[Any, ...] = ("walk", int(pose.t / 0.25) % 2, pose.facing)
    elif pose.mode == "fly":
        key = ("fly", pose.facing, int(round(pose.arm * 10)), pose.puff)
    else:
        key = ("idle", int(round((pose.t % 0.9) * 30)) % 27, pose.facing)
    got = cache.get(key)
    if got is None:
        if pose.mode == "fly":
            lines, head, folder, _box, tight = anim_draw.clerk_geometry(0.0, 0.0, 0.0, "stand", pose.facing,
                                                                        key[2] / 10.0)
        else:
            lines, head, folder, _box, tight = anim_draw.clerk_geometry(0.0, 0.0, pose.t, pose.mode, pose.facing)
        pad = 4
        puff_h = 40 if pose.puff else 0          # the flames hang under the feet (full-size px)
        bx0, by0, bx1, by1 = (tight[0] - pad, tight[1] - pad, tight[2] + pad, tight[3] + pad + puff_h)
        w = int(math.ceil((bx1 - bx0) * SCALE)) + 2
        h = int(math.ceil((by1 - by0) * SCALE)) + 2
        patch = Image.new("RGBA", (w * _SS, h * _SS), (0, 0, 0, 0))
        d = ImageDraw.Draw(patch)

        def f(x: float, y: float) -> Tuple[float, float]:
            return (x - bx0) * SCALE * _SS, (y - by0) * SCALE * _SS

        if pose.puff:
            ln = 34 if pose.puff == 1 else 24
            for fx in (-14.0, 14.0):
                # a flame: an orange teardrop with a gold core, pointing down
                d.polygon([f(fx - 9, 4), f(fx + 9, 4), f(fx, 4 + ln)], fill=FLAME)
                d.ellipse([*f(fx - 9, -2), *f(fx + 9, 14)], fill=FLAME)
                d.polygon([f(fx - 5, 4), f(fx + 5, 4), f(fx, 4 + ln * 0.6)], fill=PUFF)
                d.ellipse([*f(fx - 5, 0), *f(fx + 5, 10)], fill=PUFF)
        anim_draw.paint_clerk(d, f, lines, head, folder, scale=SCALE)
        small = patch.resize((w, h), Image.LANCZOS)
        got = (small, bx0 * SCALE, by0 * SCALE)
        cache[key] = got
    img, ox, oy = got
    return img, int(round(pose.cx + ox)), int(round(FEET - pose.lift + oy))


def frame_box(pose: Pose, cache: Optional[Dict[Tuple[Any, ...], Any]] = None) -> Tuple[int, int, int, int]:
    """The frame-coordinate box the sprite of `pose` covers (tests: every pose stays inside its limits)."""
    img, x, y = _sprite(pose, {} if cache is None else cache)
    return x, y, x + img.width, y + img.height


def _inside(box: Tuple[int, int, int, int], limit: int) -> bool:
    return STRIP[0] <= box[0] and limit <= box[1] and box[2] <= STRIP[2] and box[3] <= STRIP[3]


def _faded(img: Any, opacity: float) -> Any:
    if opacity >= 1:
        return img
    a = img.getchannel("A").point(lambda v: int(v * opacity))
    img = img.copy()
    img.putalpha(a)
    return img


def draw(pose: Pose, cache: Dict[Tuple[Any, ...], Any], bills: Sequence[Bill] = (), top: int = STRIP[1],
         limit: Optional[int] = None) -> Any:
    """One RGBA overlay frame (x STRIP[0]-STRIP[2], y `top`-STRIP[3]) with the walker in `pose` and the `bills` in
    the air (drawn over it). ValueError when the sprite or a bill would leave the frame or reach above `limit`
    (default: the strip's top; the big flight's ceiling while it flies) — a geometry bug: never clipped."""
    from PIL import Image

    limit = STRIP[1] if limit is None else limit
    if limit < top:
        raise ValueError(f"the walker's limit {limit} is above its frame's top {top}")
    frame = Image.new("RGBA", (STRIP[2] - STRIP[0], STRIP[3] - top), (0, 0, 0, 0))
    if pose.opacity > 0:
        img, x, y = _sprite(pose, cache)
        if not _inside((x, y, x + img.width, y + img.height), limit):
            raise ValueError(f"the walker at ({x}, {y}, {x + img.width}, {y + img.height}) leaves its strip "
                             f"({STRIP[0]}, {limit}, {STRIP[2]}, {STRIP[3]})")
        frame.alpha_composite(_faded(img, pose.opacity), (x - STRIP[0], y - top))
    for bill in bills:
        box = bill_box(bill, cache)
        if not _inside(box, limit):
            raise ValueError(f"a bill at {box} leaves the walker's strip ({STRIP[0]}, {limit}, {STRIP[2]}, {STRIP[3]})")
        img = _bill_sprite(int(round(bill.angle)), cache)
        frame.alpha_composite(_faded(img, bill.opacity), (box[0] - STRIP[0], box[1] - top))
    return frame


def write_frames(workdir: Path, n_frames: int, fps: int, fade_at: Optional[float],
                 deliveries: Sequence[float] = (), high: Optional[HighFlight] = None) -> int:
    """Write PATTERN's frames 0 … n_frames − 1 into `workdir` (frame k at time k / fps), each `frame_top(high)` to
    STRIP[3] tall; returns how many. `deliveries`: the ordinary hops wanted (`delivery_times`; thinned again by
    `flights`, after the big flight `high` when there is one). Outside the big flight nothing reaches above the strip;
    inside it nothing reaches above its ceiling. Frames after the fade are fully transparent (ffmpeg still needs them:
    the overlay never ends early)."""
    if n_frames <= 0:
        return 0
    if high is not None and (fade_at is not None and high.end > fade_at):
        raise ValueError(f"the big flight lands at {high.end:.2f}s, after the last card starts at {fade_at:.2f}s")
    flown = flights(deliveries, fade_at, after=None if high is None else high.end + FLY_GAP_SECONDS)
    top = frame_top(high)
    cache: Dict[Tuple[Any, ...], Any] = {}
    blank: Optional[bytes] = None
    for k in range(n_frames):
        t = k / float(fps)
        pose = state(t, fade_at, flown, high)
        bills = bills_at(t, flown, fade_at, high)
        limit = high.ceiling if high is not None and high.t0 <= t <= high.end else STRIP[1]
        path = Path(workdir) / (PATTERN % k)
        if pose.opacity <= 0 and not bills:
            if blank is None:
                import io

                buf = io.BytesIO()
                draw(pose, cache, top=top).save(buf, format="PNG", compress_level=1)
                blank = buf.getvalue()
            path.write_bytes(blank)
            continue
        draw(pose, cache, bills, top=top, limit=limit).save(path, format="PNG", compress_level=1)
    return n_frames


def clear(workdir: Path) -> int:
    """Remove every walker frame from `workdir`; returns how many."""
    import re

    gone = 0
    for path in Path(workdir).glob("walker*.png"):
        if re.fullmatch(r"walker\d{5}\.png", path.name):
            path.unlink()
            gone += 1
    return gone


def fade_at_for(segments: Sequence[Any], last_kind: Optional[str]) -> Optional[float]:
    """The walker fades out when the last card starts, if it is the end card or the disclaimer card (their text sits
    in the strip); None otherwise."""
    if not segments or last_kind not in ("end", "disclaimer"):
        return None
    return float(segments[-1].start)
