"""The WALKER (2026-12-10, owner: "Faceless walker (Recommended)"): the half-size faceless Clerk walking under the
burned captions on every video but the animated Money Map (marketing/walker.py). Pins: it stays in its strip (under
the caption band, above the footer, off the platforms' button rail), it is the Clerk's own shapes (no face, no
text), it fades out on the last card, it is deterministic, ffmpeg overlays it BEFORE the captions, and only a
safe_zone_v1 holder is sent it."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from app.schemas import marketing as sch
from marketing import cards, look, video
from marketing import walker as W


def _overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def test_the_strip_sits_under_the_captions_above_the_footer_and_off_the_rail():
    x0, y0, x1, y1 = W.STRIP
    assert y0 >= cards.TEXT_ZONE_Y[1] + 10                     # under the content area (flights and bills only)
    assert (x0, x1) == cards.SAFE_X                             # the content column
    assert not _overlap(W.STRIP, cards.RAIL)                    # never on the button rail
    # above a footer that breaks over two lines (its foot on the frame's footer line)
    # (look.footer: the last line's foot at footer_bottom; its height = (lines − 1) × pitch + ascent + descent; the
    # first line's ink starts a cap height above its baseline)
    from PIL import ImageFont
    font = ImageFont.truetype(str(Path(__file__).resolve().parents[1] / "marketing" / "assets" / "fonts"
                                  / "Inter-Bold.ttf"), look.FOOTER_PX)
    asc, desc = font.getmetrics()
    pitch = int(round(look.FOOTER_PX * look.FOOTER_LEADING))
    box_top = look.VIDEO_FRAME.footer_bottom - (pitch + asc + desc)
    ink_top = box_top + asc + font.getbbox("H", anchor="ls")[1]
    assert y1 <= ink_top, (y1, ink_top)


def test_every_pose_over_two_minutes_stays_inside_the_strip_and_walks_under_the_captions():
    cache: dict = {}
    flown = W.delivery_times([0.0] + [3.0 + 2.1 * i for i in range(50)], None)
    assert len(flown) == 51                                    # a card every 2.1 s still gets its delivery
    assert len(W.delivery_times([0.0, 1.2, 2.0], None)) == 1   # cards faster than a flight: skipped, never stacked
    flying = 0
    for k in range(0, 120 * video.FPS):
        t = k / video.FPS
        pose = W.state(t, None, flown)
        box = W.frame_box(pose, cache)
        assert W.STRIP[0] <= box[0] and W.STRIP[1] <= box[1] and box[2] <= W.STRIP[2] and box[3] <= W.STRIP[3], (k, box)
        if pose.mode == "fly":
            flying += 1
            # a flying figure stays below the burned caption's words (96 px at y 1360: ink ends ≈ 1400), never hidden
            assert box[1] >= 1398, (k, box)
        else:
            assert box[1] >= cards.CAPTION_BAND_Y[1], (k, box)  # on the ground: under the burned captions
        for bill in W.bills_at(t, flown, None):
            b = W.bill_box(bill, cache)
            assert W.STRIP[0] <= b[0] and W.STRIP[1] <= b[1] and b[2] <= W.STRIP[2] and b[3] <= W.STRIP[3], (k, b)
            assert not _overlap(b, cards.RAIL)
    assert flying > 0


def test_it_flies_and_throws_money_at_every_new_card(tmp_path):
    """Owner 2026-12-10: "like flying to give money for each card showing" — one delivery per card (the first at
    its opening beat), each a hop with jet-pack puffs, the arm up, then BILLS_PER_DELIVERY bills rising and fading."""
    seg = video.Segment
    segs = [seg(0, 0.0, 4.0), seg(1, 4.0, 8.0), seg(2, 8.0, 12.0), seg(3, 12.0, 14.0)]
    fade_at = W.fade_at_for(segs, "end")
    flown = W.delivery_times([s.start for s in segs], fade_at)
    assert flown == (W.FIRST_DELIVERY_AT, 4.0 + W.DELIVERY_LAG, 8.0 + W.DELIVERY_LAG)   # none on the end card
    top = W.state(flown[1] + W.RISE_SECONDS + 0.2, fade_at, flown)
    assert top.mode == "fly" and top.lift > W.LIFT_PX - W.HOVER_BOB_PX - 1e-6 and top.arm == 1.0 and top.puff
    assert W.state(flown[1] + W.FLY_SECONDS + 0.01, fade_at, flown).mode != "fly"
    peak = W.bills_at(flown[1] + W.BILL_RELEASE_AT + 0.3, flown, fade_at)
    assert len(peak) == W.BILLS_PER_DELIVERY and all(b.opacity == 1.0 for b in peak)
    assert W.bills_at(flown[1] + W.BILL_RELEASE_AT + W.BILL_STAGGER * (W.BILLS_PER_DELIVERY - 1) + W.BILL_LIFE_SECONDS + 0.05, flown,
                      fade_at) == ()
    # the walk stands still in the air: it lands where it took off
    assert W.state(flown[1] - 1e-6, None, flown).cx == pytest.approx(W.state(flown[1] + W.FLY_SECONDS, None, flown).cx,
                                                                      abs=1e-3)
    # the frames carry the bills (green) above the figure's head height
    W.write_frames(tmp_path, int(14.0 * 30), 30, fade_at, flown)
    from PIL import Image
    im = Image.open(tmp_path / (W.PATTERN % int((flown[1] + W.BILL_RELEASE_AT + 0.3) * 30))).convert("RGBA")
    greens = [(x, y) for y in range(im.height) for x in range(im.width)
              if (lambda p: p[3] > 200 and p[1] > p[0] + 60 and p[1] > p[2] + 40)(im.getpixel((x, y)))]
    assert greens and min(y for _, y in greens) + W.STRIP[1] < cards.CAPTION_BAND_Y[1] - 60


def test_flights_never_overlap_and_land_before_the_last_card():
    assert W.flights([1.0, 1.5, 1.0 + W.FLY_SECONDS + W.FLY_GAP_SECONDS], None) == (
        1.0, 1.0 + W.FLY_SECONDS + W.FLY_GAP_SECONDS)
    assert W.flights([5.0], 5.0 + W.FLY_SECONDS - 0.01) == ()
    assert W.flights([-1.0, float("nan"), float("inf"), True, "2", 3.0], None) == (3.0,)
    assert W.delivery_times([], None) == () and W.bills_at(1.0, (), None) == ()


def test_it_walks_pauses_and_turns():
    walk = (W._span()[1] - W._span()[0]) / W.WALK_PX_PER_S
    assert W.state(0.5, None).mode == "walk"                   # no delivery asked: it only walks
    a, b = W.state(0.5, None), W.state(walk / 2, None)
    assert a.mode == b.mode == "walk" and a.facing == 1 and b.cx > a.cx
    idle = W.state(walk + W.IDLE_SECONDS / 2, None)
    assert idle.mode == "idle" and idle.cx == W._span()[1]
    back = W.state(walk + W.IDLE_SECONDS + 1.0, None)
    assert back.mode == "walk" and back.facing == -1 and back.cx < idle.cx


def test_it_fades_out_on_the_last_card_and_stays_away(tmp_path):
    assert W.state(10.0, 10.0).opacity == 1.0
    assert 0 < W.state(10.0 + W.FADE_SECONDS / 2, 10.0).opacity < 1
    assert W.state(10.0 + W.FADE_SECONDS + 1e-6, 10.0).opacity == 0.0 and W.state(30.0, 10.0).opacity == 0.0
    seg = video.Segment
    assert W.fade_at_for([seg(0, 0.0, 5.0), seg(1, 5.0, 9.0)], "end") == 5.0
    assert W.fade_at_for([seg(0, 0.0, 5.0), seg(1, 5.0, 9.0)], "disclaimer") == 5.0
    assert W.fade_at_for([seg(0, 0.0, 5.0)], "text") is None
    n = W.write_frames(tmp_path, 60, 30, 1.0)
    from PIL import Image
    assert n == 60 and Image.open(tmp_path / (W.PATTERN % 59)).getchannel("A").getextrema() == (0, 0)
    assert Image.open(tmp_path / (W.PATTERN % 0)).getchannel("A").getextrema()[1] > 0


def test_frames_are_strip_sized_and_deterministic(tmp_path):
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        W.write_frames(tmp_path / d, 45, 30, None)
    from PIL import Image
    for k in (0, 22, 44):
        a, b = (tmp_path / "a" / (W.PATTERN % k)).read_bytes(), (tmp_path / "b" / (W.PATTERN % k)).read_bytes()
        assert a == b
        im = Image.open(tmp_path / "a" / (W.PATTERN % k))
        assert im.size == (W.STRIP[2] - W.STRIP[0], W.STRIP[3] - W.STRIP[1]) and im.mode == "RGBA"
    assert W.clear(tmp_path / "a") == 45 and not list((tmp_path / "a").glob("walker*.png"))


def test_a_pose_that_would_leave_the_strip_raises_never_clips():
    with pytest.raises(ValueError, match="leaves its strip"):
        W.draw(W.Pose(cx=W.STRIP[2] + 10, mode="walk", facing=1, t=0.0, opacity=1.0), {})


def _argv(**kw):
    segs = [video.Segment(0, 0.0, 3.0), video.Segment(1, 3.0, 6.0)]
    return video.build_argv(ffmpeg="ffmpeg", card_files=["card00.png", "card01.png"], segments=segs,
                            audio_file="narration.m4a", ass_file="captions.ass", fonts_dir="fonts",
                            out_file="video.mp4", threads=2, **kw)


def test_ffmpeg_overlays_the_walker_before_the_captions_and_only_when_asked():
    plain = _argv()
    assert W.PATTERN not in plain and "overlay" not in plain[plain.index("-filter_complex") + 1]
    argv = _argv(walker_frames=180, sfx_file="sfx.wav")
    graph = argv[argv.index("-filter_complex") + 1]
    assert W.PATTERN in argv
    # the walker is the last input (after the cards, the narration and the SFX bed): index 4
    assert argv[argv.index(W.PATTERN) - 5:argv.index(W.PATTERN)] == ["-framerate", "30", "-start_number", "0", "-i"]
    assert "[4:v]format=rgba" in graph
    assert f"overlay=x={W.STRIP[0]}:y={W.STRIP[1]}:eof_action=pass[wv]" in graph
    assert graph.index("overlay=") < graph.index("ass=filename=") and "[wv]ass=filename=" in graph
    with pytest.raises(ValueError):
        _argv(walker_frames=-1)


def test_only_a_safe_zone_holder_is_sent_the_walker():
    assert sch.VIDEO_FEATURE_WALKER in sch.VIDEO_FEATURES
    assert sch.VIDEO_FEATURE_WALKER in sch.LESSON_VIDEO_FEATURES and sch.VIDEO_FEATURE_WALKER in sch.TEMPLATE_VIDEO_FEATURES
    assert sch.VIDEO_SAFE_ZONE_FEATURES == (sch.VIDEO_FEATURE_WALKER,)
    assert (cards.VIDEO_FEATURES, cards.LESSON_VIDEO_FEATURES, cards.TEMPLATE_VIDEO_FEATURES) == (
        sch.VIDEO_FEATURES, sch.LESSON_VIDEO_FEATURES, sch.TEMPLATE_VIDEO_FEATURES)
    from app.services.marketing import script_service as ss
    src = Path(ss.__file__).read_text(encoding="utf-8")
    body = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    # the read-back strips it from any other holder, and the freeze never asks an older worker for it
    assert ("if capabilities is not None and WORKER_CAPABILITY_SAFE_ZONE not in capabilities:\n"
            "        stripped = [f for f in features if f in VIDEO_SAFE_ZONE_FEATURES]") in body
    assert ("walk = [f for f in can if f in VIDEO_SAFE_ZONE_FEATURES]\n"
            "        if walk and WORKER_CAPABILITY_SAFE_ZONE not in declared:") in body


def test_the_settings_know_the_walker_token():
    from app.config import Settings
    assert Settings(MARKETING_VIDEO_FEATURES="walker,sfx").MARKETING_VIDEO_FEATURES == "sfx,walker"


def test_the_walker_is_the_clerks_shapes_and_draws_no_text():
    src = Path(W.__file__).read_text(encoding="utf-8")
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "anim_draw.clerk_geometry(" in code and "anim_draw.paint_clerk(" in code
    for banned in ("ImageFont", ".text(", "truetype", "Image.open("):
        assert banned not in code


def test_the_render_asks_for_a_delivery_at_every_card():
    from marketing import render
    src = Path(render.__file__).read_text(encoding="utf-8")
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "walker_mod.delivery_times([seg.start for seg in segments], fade_at, high), high)" in code
    # the big flight is MEASURED from this video's own first card, never a per-series position
    assert "with Image.open(workdir / names[segments[0].card]) as first:" in code
    assert "ink = walker_mod.ink_extent(first.convert(\"RGB\"))" in code
    assert "high = walker_mod.high_flight(ink, segments[1].start if len(segments) > 1 else None, fade_at)" in code
    assert 'extra["walker_top"] = walker_top' in code


@pytest.mark.parametrize("facing", [1, -1])
def test_every_flying_pose_fits_the_strip_at_any_lift_arm_and_flame(facing):
    """Not one schedule's luck: every lift a flight can reach, every arm tenth and both flame phases, at both ends of
    the walk — inside the strip, its top under the caption's words."""
    cache: dict = {}
    x0, x1 = W._span()
    lifts = [i / 4 for i in range(0, int((W.LIFT_PX + W.HOVER_BOB_PX) * 4) + 1)]
    for cx in (x0, x1):
        for lift in lifts:
            for arm in [a / 10 for a in range(11)]:
                for puff in ((1, 2) if lift >= W.PUFF_MIN_LIFT else (0,)):
                    box = W.frame_box(W.Pose(cx=cx, mode="fly", facing=facing, t=0.0, opacity=1.0, lift=lift,
                                             arm=arm, puff=puff), cache)
                    assert W.STRIP[0] <= box[0] and W.STRIP[1] <= box[1] and box[2] <= W.STRIP[2] \
                        and box[3] <= W.STRIP[3], (cx, lift, arm, puff, box)
                    assert box[1] >= 1398



# ── walker3 (owner 2026-12-10: "for the first fly (throw the money), fly to near and throw money to the first card,
# right below the first card" — "be careful, because each video or each topic has different card position. make sure
# the walker doesn't fly to the wrong position") ───────────────────────────────────────────────────────────────────

def _card(box=None, colour=(250, 248, 242), page=True):
    """A 9:16 card: the real page (look.canvas) with one inked box drawn on it (or a foreign page)."""
    from PIL import Image, ImageDraw

    img = look.canvas(look.VIDEO_FRAME) if page else Image.new("RGB", look.VIDEO_FRAME.canvas, (40, 40, 40))
    if box is not None:
        ImageDraw.Draw(img).rectangle(box, fill=colour)
    return img


def _ink_mask(card):
    from PIL import ImageChops

    d = ImageChops.difference(card, look.canvas(look.VIDEO_FRAME))
    r, g, b = d.split()
    return ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v > W.INK_THRESHOLD else 0)


def test_the_first_cards_ink_is_measured_from_the_card_itself():
    assert W.ink_extent(_card((100, 500, 859, 899))) == (899, 100, 859)
    assert W.ink_extent(_card((300, 400, 500, 640))) == (640, 300, 500)
    # the bottom band's columns give the hover's x, not the whole card's
    from PIL import ImageDraw
    two = _card((100, 400, 860, 600))
    ImageDraw.Draw(two).rectangle((600, 700, 840, 760), fill=(21, 128, 61))
    assert W.ink_extent(two) == (760, 600, 840)
    assert W.ink_extent(_card()) is None                                    # nothing drawn in the content area
    assert W.ink_extent(_card((100, 50, 900, 300))) is None                 # the brand row is not the content
    from PIL import Image
    assert W.ink_extent(Image.new("RGB", (1080, 1350))) is None             # not a 9:16 card
    assert W.ink_extent(_card(page=False))[0] == cards.TEXT_ZONE_Y[1] - 1   # another page reads as full: no room
    assert W.high_flight(W.ink_extent(_card(page=False)), 10.0, None) is None


@pytest.mark.parametrize("ink, why", [(None, "no ink"), ((1100, 100, 860), "too low: the caption's words"),
                                      ((1250, 100, 860), "a full card")])
def test_no_room_under_the_first_card_is_an_ordinary_hop(ink, why):
    assert W.high_flight(ink, 10.0, None) is None, why
    assert W.delivery_times([0.0, 4.0], None, None)[0] == W.FIRST_DELIVERY_AT


def test_the_big_flight_lands_before_the_second_card_or_is_not_flown():
    ink = (700, 100, 860)
    full = W.high_flight(ink, 10.0, None)
    assert full is not None and full.end == pytest.approx(W.FIRST_DELIVERY_AT + W.HIGH_SECONDS)
    tight = W.high_flight(ink, 2.7, None)                                    # scaled to land before card 2
    assert tight is not None and tight.end == pytest.approx(2.7 - W.HIGH_LAND_BEFORE)
    edge = W.FIRST_DELIVERY_AT + W.HIGH_SECONDS * W.HIGH_MIN_SCALE + W.HIGH_LAND_BEFORE
    assert W.high_flight(ink, edge + 1e-6, None) is not None and W.high_flight(ink, edge - 0.01, None) is None
    assert W.high_flight(ink, 10.0, 2.0) is None                            # nor across the last card's fade
    # the ordinary hops start only after it landed; the first card's own hop is the big flight
    hops = W.delivery_times([0.0, 1.0, 4.0, 8.0], None, full)
    assert hops == (4.0 + W.DELIVERY_LAG, 8.0 + W.DELIVERY_LAG)
    # review 2026-12-10: whatever the second card's start, a big flight that is flown leaves card 2 its own hop
    flown_for = 0
    for s1 in [2.4 + i * 0.05 for i in range(40)]:
        h = W.high_flight(ink, s1, None)
        if h is not None:
            flown_for += 1
            assert h.end + W.FLY_GAP_SECONDS <= s1 + W.DELIVERY_LAG + 1e-9
            assert W.delivery_times([0.0, s1], None, h) == (pytest.approx(s1 + W.DELIVERY_LAG),), s1
    assert flown_for >= 30


def _sweep_cards():
    """First cards at many different positions — top, middle, low; full width, left, right, narrow, centre."""
    out = []
    for bottom in range(420, 1110, 30):
        for x0, x1 in ((100, 860), (88, 400), (560, 992), (430, 530), (80, 1000), (700, 880)):
            out.append((x0, max(look.VIDEO_FRAME.area[1], bottom - 180), x1, bottom))
    return out


def test_at_every_card_position_the_big_flight_stays_under_the_card_and_above_the_captions(tmp_path):
    """The owner's "make sure the walker doesn't fly to the wrong position": for first cards inked anywhere, every
    frame of the big flight keeps the figure and every bill below the card's ink (by CEILING_GAP, after the push-in),
    inside x 80-880 (never on the rail), its hover above the caption's words, and the frames are placed where ffmpeg
    puts them (frame_top) — checked pixel by pixel against the card's own ink."""
    from PIL import Image

    flown_any = 0
    for box in _sweep_cards():
        card = _card(box)
        ink = W.ink_extent(card)
        assert ink is not None and ink[0] == box[3]
        high = W.high_flight(ink, 6.0, None)
        if high is None:
            assert box[3] + max(0, box[3] - W.PUSH_ANCHOR_Y) * 0.03 + W.CEILING_GAP + W.BILL_ROOM \
                + W.HEAD_ABOVE_FEET + W.HOVER_BOB_PX > W.HIGH_MAX_FEET, box
            continue
        flown_any += 1
        grown = box[3] + max(0, box[3] - W.PUSH_ANCHOR_Y) * 0.03
        # right below the card: never touching it (≥ 12 px clear after the push-in) and never far from it (≤ 24 px)
        assert 12 <= high.ceiling - grown <= 24 and W.frame_top(high) == high.ceiling, (box, high.ceiling, grown)
        assert W.STRIP[0] + W.TURN_INSET <= high.xt <= W.STRIP[2] - W.TURN_INSET
        # under the card: the hover's x is the middle of the card's bottom ink (clamped to the walk's span)
        assert high.xt == pytest.approx(min(max((ink[1] + ink[2]) / 2, W._span()[0]), W._span()[1]))
        cache: dict = {}
        hops = W.delivery_times([0.0, 6.0], None, high)
        mask = _ink_mask(card)
        k0, k1 = int(high.t0 * 30), int(math.ceil(high.end * 30)) + 1
        for k in range(k0, k1):
            t = k / 30
            pose = W.state(t, None, hops, high)
            pb = W.frame_box(pose, cache)
            assert W.STRIP[0] <= pb[0] and pb[2] <= W.STRIP[2] and pb[3] <= W.STRIP[3] and pb[1] >= high.ceiling, (box, t, pb)
            if pose.mode == "fly" and pose.arm > 0:                   # at the hover: above the caption's words
                assert pb[3] <= 1310, (box, t, pb)
            for b in W.bills_at(t, hops, None, high):
                bb = W.bill_box(b, cache)
                assert W.STRIP[0] <= bb[0] and bb[2] <= W.STRIP[2] and bb[1] >= high.ceiling, (box, t, bb)
        # the drawn frames, placed at (STRIP[0], frame_top): no walker pixel on any card ink pixel
        for t in (high.t0 + high.rise * 0.6, high.t0 + high.rise + high.hover * 0.5, high.t0 + high.rise +
                  high.hover * 0.9):
            frame = W.draw(W.state(t, None, hops, high), cache, W.bills_at(t, hops, None, high),
                           top=W.frame_top(high), limit=high.ceiling)
            layer = Image.new("L", look.VIDEO_FRAME.canvas, 0)
            layer.paste(frame.getchannel("A"), (W.STRIP[0], W.frame_top(high)))
            from PIL import ImageChops
            assert ImageChops.multiply(layer, mask).getbbox() is None, (box, t)
    assert flown_any > 40


def test_the_big_flight_flies_out_hovers_throws_and_lands_home():
    high = W.high_flight((820, 560, 880), 6.0, None)
    assert high is not None and high.xt > high.x0                            # out to the card's right side
    up = W.state(high.t0 + high.rise + high.hover / 2, None, (), high)
    assert up.mode == "fly" and up.cx == high.xt and up.arm == 1.0 and up.puff and up.facing == 1
    assert W.FEET - up.lift == pytest.approx(high.feet, abs=W.HOVER_BOB_PX + 1e-6)
    home = W.state(high.t0 + high.rise + high.hover + high.fall * 0.5, None, (), high)
    assert home.facing == -1 and high.x0 < home.cx < high.xt
    before, after = W.state(high.t0 - 1e-6, None, (), high), W.state(high.end + 1e-6, None, (), high)
    assert after.cx == pytest.approx(before.cx, abs=0.01) and after.mode != "fly"      # lands where it took off
    peak = W.bills_at(high.t0 + high.rise + 0.12 + 0.4, (), None, high)
    assert len(peak) >= W.HIGH_BILLS - 1
    assert W.bills_at(high.end + 1e-3, (), None, high) == ()                 # gone before it lands
    # bills reach right up under the card: the highest one within 12 px of the ceiling
    tops = [W.bill_box(b)[1] for k in range(0, 60) for b in W.bills_at(high.t0 + high.rise + k / 30, (), None, high)]
    assert high.ceiling <= min(tops) <= high.ceiling + 12


def test_write_frames_puts_the_big_flight_in_taller_frames_and_refuses_a_late_one(tmp_path):
    from PIL import Image

    high = W.high_flight((700, 100, 860), 6.0, None)
    n = W.write_frames(tmp_path, 90, 30, None, W.delivery_times([0.0, 6.0], None, high), high)
    im = Image.open(tmp_path / (W.PATTERN % 45))
    assert n == 90 and im.size == (W.STRIP[2] - W.STRIP[0], W.STRIP[3] - W.frame_top(high))
    assert W.frame_top(None) == W.STRIP[1]
    late = W.HighFlight(t0=0.5, rise=0.75, hover=1.0, fall=0.7, x0=180, xt=480, feet=1000.0, ceiling=700)
    with pytest.raises(ValueError, match="after the last card"):
        W.write_frames(tmp_path, 30, 30, 2.0, (), late)
    with pytest.raises(ValueError, match="above its frame's top"):
        W.draw(W.state(0.0, None), {}, top=W.STRIP[1], limit=W.STRIP[1] - 1)


def test_ffmpeg_puts_the_frames_at_the_measured_top():
    argv = _argv(walker_frames=90, walker_top=700)
    graph = argv[argv.index("-filter_complex") + 1]
    assert f"overlay=x={W.STRIP[0]}:y=700:eof_action=pass[wv]" in graph
    assert f"y={W.STRIP[1]}:" in _argv(walker_frames=90)[_argv(walker_frames=90).index("-filter_complex") + 1]
    for bad in (look.VIDEO_FRAME.area[1] - 1, W.STRIP[1] + 1, True, 700.0, "700"):
        with pytest.raises(ValueError, match="walker_top"):
            _argv(walker_frames=90, walker_top=bad)
