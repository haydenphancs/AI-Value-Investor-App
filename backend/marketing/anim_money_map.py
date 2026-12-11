"""
The ANIMATED Money Map (VIDEO_FEATURE_MM_ANIMATED, owner 2026-12-06: "Yes, as recommended") — the build-up's three
panels animated in over the read-back's ANIMATED narration (`cards.mm_anim`), ported from the approved mock
(scratchpad `series_a/series_a.py`, round 4) with the mock-only scaffolding dropped (its PIL captions — libass burns
them now, `captions.build_ass_anim`; its checks harness, loudness and encode — `video.render_anim_video`; its bed —
`sfx.write_bed(anim=True)`; its contact sheets and CLI; `worker_stills`' faked script fields).

Every STILL the animation passes through is drawn by `cards` itself (`_stills`): the template's cover
(`cards.template_cover_spec`), the build-up frames 1-3 and the short end card (`cards.cards_for_script(build_up=True)`)
re-laid out WITH the read-back's money_map badge (`cards.badged_reference_specs`). Motion is cut from those stills, so
nothing is drawn that a still does not draw — plus the motion-only shapes (`anim_draw.Cast`: the faceless Clerk, the
paper bills, the phone mock of SAMPLE data), the cover's year line (`image_spec.subtitle`) and big badge (the badge's
own name), and the app scene's footer (cards.APP_FOOTER) — every one declared (`AnimPlan.onscreen`). No number ever
counts: a value is pasted whole.

Timeline (SPEC §4, from the narration's word times): the cover (frame 0: the opening card, its year line and big badge;
the Clerk walks in under a profit cover) → L2 morphs it into the header and builds panel 1 (revenue, its parts) → L3
builds panel 2 (the flow rows, a cost "ghost" and leaving bills where a cost came off; a loss year's costs card) →
L4 slides panel 3 in and plays the payoff (the cover's figure card — a loss year: both callout lines — rises in clear
space, then only the figure flies onto panel 3's figure) → L5, the teaching line, dims all but the row it RINGS (chosen
by its drawn LABEL, never by index) → L6 fades the panels out for the app scene (the phone mock, "Sample data" pill,
"Not investment advice") → the store line crossfades into the end card.

Runtime guards (`AnimRefused` → the declared fallback "refused", today's build-up video; explicit raises, never
`assert`): every drawn string is a declared one (or a piece of one); no two text boxes overlap, nor an overlay a text of
another layer (a per-frame registry); the per-$100 figure never shows without its "$100" qualifier; a sample figure only
on the phone, only in the app scene, never more visible than its "Sample data" pill; no ASCII "-" before a figure; and
the frames just before L3, L4 and L5 (L6) EQUAL the stills of frames 1-3 byte for byte (`AnimPlan.checkpoints`). The
layout checks (each app string ≥ 12 px inside its panel, the plate's "$100", the cover's free spots, the flight lane)
run once, before the first frame. Pixel metrics (ink counts, still runs) are tests, not gates.

No app.*, no network; Pillow is imported inside functions (the worker's rule).
"""
from __future__ import annotations

import dataclasses
import logging
import math
import os
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from marketing import anim_draw as D
from marketing import cards
from marketing.anim_draw import AnimRefused, refuse_unless

logger = logging.getLogger(__name__)

__all__ = ["AnimRefused", "AnimPlan", "AnimStats", "ANIM_RENDER_VERSION", "plan", "onscreen", "sfx_events", "frames",
           "render"]

#: Part of the animated video's reuse key (render.py): bump with any change to what the frames draw.
ANIM_RENDER_VERSION = "mm-anim/v2"   # v2 (2026-12-10, news-v30): the safe zone
FPS = 30
#: The animated encode's container offsets (video.build_anim_argv: x264 `-bf 3`, AAC at 48 kHz, NO edit list —
#: `-use_editlist 0`, which Instagram needs): the first video frame is PRESENTED at x264's B-frame delay (2 frames) and
#: the narration is heard late by the AAC priming (1024 samples), neither trimmed. So frame k is seen at
#: (k + 2) / FPS while a word timed `w` is heard at w + 1024/48000: frame k must draw the timeline at
#: k / FPS + CLOCK_LEAD (≈ 45 ms) — or every word-tied event (a value landing, a swap, the payoff, the ring) lands that
#: much late against the voice (and ~67 ms against its TICK), unlike the approved mock (encoded WITH an edit list).
#: Fix pass 2026-12-06; pinned against a real encode's ffprobe by tests/test_marketing_anim_money_map.py.
ENCODE_VIDEO_START = 2 / FPS
ENCODE_AUDIO_DELAY = 1024 / 48000
CLOCK_LEAD = ENCODE_VIDEO_START - ENCODE_AUDIO_DELAY


def frame_time(k: int) -> float:
    """The narration time frame k draws (it is SEEN when that narration time is HEARD — CLOCK_LEAD)."""
    return k / FPS + CLOCK_LEAD


def frame_index(t: float) -> int:
    """The frame (≥ 0) that draws narration time t — the inverse of `frame_time`, rounded."""
    return max(0, int(round((t - CLOCK_LEAD) * FPS)))


W, H = D.W, D.H
#: The end card's hold after the store line's last word (video.ANIM_END_HOLD_SECONDS, pinned equal).
TAIL = 1.0
CAP_BAND = D.CAP_BAND
DIM = 0.5                           # non-focus rows dim to ~50 %
MORPH = 0.5                         # cover -> header morph (s)
P1_IN = 0.2                         # panel 1's empty card starts sliding in this far into the morph
BADGE_OUT, BADGE_IN = 0.14, (0.30, 0.45)   # the big badge fades out in place, then in at the header slot
LOGO_XF = (0.45, 0.90)              # the cover disc -> header disc crossfade, as a share of the logo's move
FLY = 0.5                           # the payoff figure's flight (s)
PAYOFF_MIN_HOLD = 0.3              # the payoff plate holds at least this long, landed, before the figure flies
PLATE_OUT = 0.15                    # the plate's label + card fade out before the figure flies
FLY_MOVE, FLY_X_LAG = 0.78, 0.30    # flight motion ends at 78 % (then the crossfade); x starts after 30 %
ROWS_BACK = 0.25                    # the faded rows start coming back this long into the figure's flight
L1_BACK = 0.15                      # panel 3's line 1 (the per-$100 qualifier) fades back in over this
FLY_LANE_PAD = 24                   # the flying figure keeps this far clear of panel 3's line 1 (sideways)
ROW_FADE_PAD = 8                    # a text row this close to the payoff plate fades out whole while it is up
LOSS_PLATE_SCALE = 1.25             # the loss plate's two callout lines at x1.25
APP_ARM_SWAY = (0.94, 0.06, 1.2)   # the app scene's pointing arm: base, sway, period (s)
PULSE_K, PULSE_S = 0.12, 0.5
#: A panel home ≥ HOLD_SWEEP_MIN s before the next line gets one HOLD_SWEEP_S light sweep, over HOLD_SWEEP_END s early.
HOLD_SWEEP_MIN, HOLD_SWEEP_S, HOLD_SWEEP_END = 1.4, 0.8, 0.3        # the spoken-row value pulse (x1.12 at its peak, 0.5 s)
SEG0_LEAD = 0.45                    # the first part's colour starts this far before its spoken name
#: Fix pass 2026-12-06 (SPEC §4's still rule on the PepsiCo render: a long first-part name — "PepsiCo Beverages North
#: America" — held panel 1 still 1.5 s between its colour and its value): while the first part's name is spoken, a gap
#: of ≥ NAME_SWEEP_GAP s between its colour landing and its legend row gets light sweeps across the bar, one per
#: NAME_SWEEP_GAP s (at most NAME_SWEEPS_MAX), NAME_SWEEP_S long, evenly spaced — never a long still.
NAME_SWEEP_GAP, NAME_SWEEP_S, NAME_SWEEPS_MAX = 1.2, 0.8, 3
#: The costs card: its revenue bar is home COSTS_REV_HOME s into L3 (the same gap sweeps fill a long wait for the
#: spoken total); an UNSPOKEN other-items note is home COSTS_NOTE_TAIL s after the net loss starts (0.6 + its fade).
COSTS_REV_HOME, COSTS_NOTE_TAIL = 0.9, 1.1
#: A ring with less than RING_BREATH_MIN_AMP px of room to pulse breathes in OPACITY instead (down to
#: 1 − RING_BREATH_DIM at the breath's peak): the teaching line never holds a still ring for its whole length.
RING_BREATH_MIN_AMP, RING_BREATH_DIM = 2, 0.7
#: The cover's big badge: its size, and the header badge it morphs into (the animation needs the 26 px header slot).
BIG_BADGE_PX = 38
HEADER_BADGE_PX = 26
#: The cover's year line (a profit cover; a loss cover draws its own): size, x, gap under the title.
YEAR_LINE_PX, YEAR_LINE_X, YEAR_LINE_GAP = 32, 88, 20
#: The Clerk walks a profit cover only where its lower band is free; its feet sit this far under the cover card.
#: news-v30: 1080 (was 960) — the caption band it must stay above moved down 120 px (D.CAP_BAND).
COVER_CLERK_MAX_CARD_BOTTOM = 960 + (D.CAP_BAND[0] - 1170)
COVER_CLERK_FEET = 225
#: A loss cover's sweep + badge pulse repeat this often (s) while the hook is spoken.
LOSS_COVER_CYCLE = 2.4
#: The cover's bills: their seed (the mock's), never a clock.
BILLS_SEED = 20261205
#: The overlap registry: a crossfading logo / chip pair must sit on itself this well; the same string in place, this.
LOGO_XF_IOU = 0.85
SAME_TEXT_IOU = 0.7
#: The unspoken flow rows of L3 (decision (e): `mm.bu.flow.short` / `.none`) end this long before L4 (fix F6).
UNSPOKEN_ROW_MARGIN = 0.45
UNSPOKEN_ROW_STEP = 0.9

#: The teaching ring: the pads tried around the taught row (largest first), its stroke, the band the registry records
#: for each edge (the stroke's half-width + 1) and its pulse's largest growth.
RING_PADS = (12, 10, 9, 8, 7, 6, 5)
RING_STROKE = 6
RING_EDGE = 4
RING_PULSE_MAX = 5
RING_PULSE_PERIOD = 1.6
#: Fix pass 2026-12-06 (the PepsiCo gross ring): the clear margin (px) between any text of frame 3 and the ring's
#: STROKE (its full width, at every pulse amplitude) or the EDGE of the undimmed area around it — a text is either
#: wholly inside that area (lit) or wholly outside it (dimmed), never cut by it.
RING_TEXT_MARGIN = 3
#: The undimmed area around the ring: pad(ring box, 6) as the approved mock, tighter only when a neighbouring text
#: would straddle its edge (0 = the ring's own line, which the stroke check already keeps clear).
RING_HOLE_PADS = (6, 5, 4, 3, 2, 1, 0)

_SCALE_WORDS = ("billion", "million", "trillion")
_FIGURE_IN_TEXT = re.compile(r"\$[0-9][0-9.,]*[0-9]")
_ASCII_MINUS = re.compile(r"-\s?\$?[0-9]")


def norm(w: str) -> str:
    return w.strip(".,:;?!").lower()


def _fold(s: str) -> str:
    """A drawn string as the declared check compares it: a title is drawn UPPERCASE and wrapped onto lines, so a
    drawn line must be a whitespace-folded, case-folded piece of a declared string."""
    return " ".join(s.split()).casefold()


# ── the plan ────────────────────────────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class AnimPlan:
    """What the animation will draw over one narration: its frame count (`frames`, at `fps`), the three checkpoint
    frames (the last frame before L3 / L4 / L5-or-L6 — each EQUALS a still), the value words the ticks mark (`ticks`),
    the bed's effects (`events`: () without `sfx`), every drawn string (`onscreen`, ≤ cards.ONSCREEN_TEXT_MAX), the
    teaching line spoken (`teach`, None), the variant's rows, the narration variant's name, the entrance's frame count
    (`entrance_frames`, 0 without `entrance`) and the total length (s)."""

    frames: int
    checkpoints: Tuple[int, int, int]
    ticks: Tuple[float, ...]
    events: Tuple[Tuple[float, str], ...]
    onscreen: Tuple[str, ...]
    teach: Optional[str]
    rows: Tuple[int, ...]
    variant: str
    entrance_frames: int
    seconds: float
    fps: int = FPS
    animation: Any = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class AnimStats:
    """`mm_anim_stats` (run_service: ≤ MM_ANIM_STATS_MAX scalars): frames, the mean draw time per frame, the encode's
    wall, the final loudness and true peak, the loudness tries."""

    frames: int
    draw_ms_mean: float
    encode_s: float
    lufs: float
    true_peak: float
    tries: int


def _match_variant(anim: "cards.MmAnim", script: Dict[str, Any],
                   words: Sequence[Dict[str, Any]]) -> Tuple[str, "cards.MmAnimVariant", Tuple[str, ...]]:
    """(name, variant, lines incl. the store line) of the ANIMATED narration `words` is — every word, on its own line,
    in order (render.narration_match's rule, over the animated variants only) — else AnimRefused "narration"."""
    end = cards.end_card(script)
    voice = end.voice if end is not None else None
    refuse_unless(voice is not None, "narration", "the end card speaks no store line")
    got = [(w.get("line"), w.get("w")) if isinstance(w, dict) else (None, None) for w in words]
    for name in (cards.NARRATION_MM_ANIM_TEACH, cards.NARRATION_MM_ANIM):
        variant = anim.variant(name)
        if variant is None:
            continue
        lines = tuple(variant.narration) + (voice,)
        want = [(i, wd) for i, line in enumerate(lines) for wd in line.split()]
        if got == want:
            return name, variant, lines
    raise AnimRefused("narration", "the words are not an animated narration of this block")


def _stills(script: Dict[str, Any], badge: str, logos: Dict[str, Any], font_path: str,
            engine: str) -> Tuple[Dict[str, Any], Dict[str, Any], List[Any]]:
    """The animation's stills, drawn by cards itself: {name: (image, layout, page)} for the cover, frame1-3 and the end
    card, their layouts as data (`cards.layout_data`) and the specs — the build-up's own specs re-laid out with the
    money_map badge (`cards.badged_reference_specs`, at the 26 px header size the morph needs). AnimRefused "stills"
    (the build-up does not draw three frames and the short end card), "badge" (the badge does not fit, or only at a
    smaller size)."""
    report: Dict[str, Any] = {}
    try:
        specs = cards.cards_for_script(script, logos, font_path=font_path, layout_engine=engine, build_up=True,
                                       report=report)
        cover = cards.template_cover_spec(script, logos)
    except (ValueError, cards.CardOverflow, cards.MissingGlyphs) as e:
        raise AnimRefused("stills", f"{type(e).__name__}: {str(e)[:160]}") from e
    kinds = [sp.kind for sp in specs]
    refuse_unless(kinds == ["frame", "frame", "frame", "end"] and report.get("build_up_fallback") is None, "stills",
                  f"the build-up draws {kinds} ({report.get('build_up_fallback')})")
    withb = cards.badged_reference_specs(script, [cover] + list(specs), font_path, engine, badge, report)
    refuse_unless(withb is not None, "badge", str(report.get("series_badge_skipped") or "the badge does not fit"))
    refuse_unless(all(sp.series_badge_px == HEADER_BADGE_PX for sp in withb if sp.kind != "brand"), "badge",
                  f"the header badge fits only at {withb[1].series_badge_px}px, not {HEADER_BADGE_PX}px")
    names = ("cover", "frame1", "frame2", "frame3", "end")
    imgs: Dict[str, Any] = {}
    meta: Dict[str, Any] = {}
    for name, sp in zip(names, withb):
        try:
            img, lay, bg = cards.draw_card_image(sp, font_path=font_path, layout_engine=engine, with_background=True)
        except (ValueError, cards.CardOverflow, cards.MissingGlyphs, cards.CardAssetError) as e:
            raise AnimRefused("stills", f"the {name} still: {type(e).__name__}: {str(e)[:160]}") from e
        imgs[name] = (img.convert("RGB"), lay, bg.convert("RGB") if bg is not None else None)
        meta[name] = cards.layout_data(sp, lay, font_path, engine)
    refuse_unless(imgs["cover"][2] is not None and imgs["frame1"][2] is not None, "stills",
                  "the cover or frame 1 has no plain page to animate over")
    return imgs, meta, list(withb)


def plan(script: Dict[str, Any], words: Sequence[Dict[str, Any]], narration_seconds: float, *,
         features: Sequence[str], logos: Dict[str, Any], font_path: str, layout_engine: Optional[str] = None,
         run_id: str = "?") -> AnimPlan:
    """The animation of `script` (the read-back) over `words` (the voice stage's word table: {line, w, s, e}) and a
    narration of `narration_seconds`. `features` = the read-back's frozen video features: without `sfx` no bed at all
    (no OPEN/SWAP/END, no TICK); without `entrance` no entrance band (the cover still from frame 0). `logos`: the
    render's verified logo table (cards.logo_table). Draws the stills and checks every layout rule a record can break
    (AnimRefused, with a reason); draws no frame. Deterministic."""
    feats = tuple(sorted(features))
    anim = cards.mm_anim(script, feats)
    refuse_unless(anim is not None, "no_block", "the read-back's mm_anim block does not read")
    name, variant, lines = _match_variant(anim, script, words)
    engine = cards.resolve_layout_engine(layout_engine)
    imgs, meta, specs = _stills(script, anim.badge, logos, font_path, engine)
    a = _Animation(script, words, narration_seconds, variant=variant, ghost=anim.ghost, badge=anim.badge, imgs=imgs,
                   meta=meta, fonts=D.Fonts(font_path, engine), entrance=cards.VIDEO_FEATURE_ENTRANCE in feats,
                   run_id=run_id)
    declared: List[str] = []
    for sp in specs:
        declared += cards.onscreen_strings(sp)
    declared += list(cards.APP_BEAT_TEXT) + list(cards.APP_SAMPLE_VALUES) + [cards.APP_FOOTER, anim.badge]
    subtitle = script["image_spec"].get("subtitle")
    if isinstance(subtitle, str) and subtitle:
        declared.append(subtitle)
    shown = tuple(dict.fromkeys(s for s in declared if s))
    refuse_unless(len(shown) <= cards.ONSCREEN_TEXT_MAX, "onscreen",
                  f"{len(shown)} drawn strings, over the {cards.ONSCREEN_TEXT_MAX} bound")
    a.declared = tuple(_fold(x) for x in shown)
    marks = a.sfx_marks()
    ticks = tuple(t for t, k in marks if k == "tick")
    events: Tuple[Tuple[float, str], ...] = ()
    if cards.VIDEO_FEATURE_SFX in feats:
        from marketing import sfx

        try:
            events = tuple(sfx.events_at(marks, total=a.T["total"]))
        except ValueError as e:
            raise AnimRefused("sfx", str(e)[:160]) from e
    ck = a.checkpoints()
    from marketing import motion

    logger.info("mm_anim run_id=%s: planned %s (teach %s) — %d frames, %.2fs, checkpoints %s, %d effects, %d strings",
                run_id, name, variant.teach, a.n_frames, a.T["total"], ck, len(events), len(shown))
    return AnimPlan(frames=a.n_frames, checkpoints=ck, ticks=ticks, events=events, onscreen=shown,
                    teach=variant.teach, rows=variant.rows, variant=name,
                    entrance_frames=motion.ENTRANCE_FRAMES if a.entrance else 0, seconds=a.T["total"], animation=a)


def onscreen(p: AnimPlan) -> List[str]:
    """Every string the animation draws (≤ cards.ONSCREEN_TEXT_MAX; `plan` refused anything longer)."""
    return list(p.onscreen)


def sfx_events(p: AnimPlan) -> List[Tuple[float, str]]:
    """The bed's effects: OPEN / SWAP / END and a TICK before each spoken value word — [] without `sfx`."""
    return list(p.events)


def frames(p: AnimPlan, *, deadline: Optional[float] = None, timings: Optional[List[float]] = None) -> Iterator[bytes]:
    """The animation's frames — raw RGB 1080x1920, deterministic — each checked by the runtime guards (AnimRefused)
    and, at a checkpoint, compared with its still byte for byte. `deadline`: an absolute time.monotonic(), checked
    between frames (video.RenderTimeout past it). `timings`: each frame's draw + check seconds are appended."""
    a = p.animation
    refuse_unless(a is not None, "plan", "the plan carries no prepared animation")
    names = dict(zip(p.checkpoints, ("frame1", "frame2", "frame3")))
    for k in range(p.frames):
        if deadline is not None and time.monotonic() > deadline:
            from marketing import video

            raise video.RenderTimeout(f"run {a.run_id}: the animation passed its deadline at frame {k}/{p.frames}")
        t0 = time.perf_counter()
        img = a.frame(frame_time(k), check=True)
        a.check_frame(k)
        if k in names:
            refuse_unless(img.tobytes() == a.im[names[k]].tobytes(), "checkpoint",
                          f"frame {k} is not the {names[k]} still")
        data = img.tobytes()
        if timings is not None:
            timings.append(time.perf_counter() - t0)
        yield data


def render(p: AnimPlan, *, workdir: str, narration_file: str, fonts_dir: str, threads: int, deadline: float,
           heartbeat: Optional[Callable[[], None]] = None, run_id: str = "?", out_file: str = "video.mp4",
           ffmpeg: Optional[str] = None, ffprobe: Optional[str] = None) -> Tuple[bytes, Any, AnimStats]:
    """The animated MP4 (video.render_anim_video) inside ONE absolute monotonic `deadline`: the captions
    (`captions.build_ass_anim` over the plan's words, written to `workdir`), the bed (`sfx.write_bed(anim=True)`, only
    when the plan has effects), the frames (`frames`, guarded). `narration_file` and `out_file` are names inside
    `workdir`. Returns (bytes, probe, AnimStats). Raises AnimRefused (a guard), video.RenderTimeout / RenderOOM /
    RenderFailed / RenderRejected / LoudnessFailed, OSError — the caller falls back to today's build-up."""
    from marketing import captions, sfx, video

    a = p.animation
    refuse_unless(a is not None, "plan", "the plan carries no prepared animation")
    if time.monotonic() > deadline:
        raise video.RenderTimeout(f"run {run_id}: the animation's deadline passed before it started")
    ass_name = "captions_anim.ass"
    measure = captions.font_measurer(a.fonts.font_path)
    with open(os.path.join(workdir, ass_name), "w", encoding="utf-8") as fh:
        fh.write(captions.build_ass_anim(caption_words(a.words), measure))
    bed_name: Optional[str] = None
    if p.events:
        bed_name = "sfx_anim.wav"
        sfx.write_bed(os.path.join(workdir, bed_name), list(p.events), p.frames / FPS, anim=True)
    timings: List[float] = []
    data, probe, enc = video.render_anim_video(
        workdir=workdir, frames=frames(p, deadline=deadline, timings=timings), frame_count=p.frames,
        narration_file=narration_file, ass_file=ass_name, fonts_dir=fonts_dir, threads=threads, deadline=deadline,
        bed_file=bed_name, out_file=out_file, ffmpeg=ffmpeg, ffprobe=ffprobe, heartbeat=heartbeat, run_id=run_id)
    draw_ms = round(1000 * sum(timings) / len(timings), 2) if timings else 0.0
    stats = AnimStats(frames=enc.frames, draw_ms_mean=draw_ms, encode_s=round(enc.encode_s, 2),
                      lufs=round(enc.lufs, 2), true_peak=round(enc.true_peak, 2), tries=enc.tries)
    logger.info("mm_anim run_id=%s: rendered %s — %d frames, draw %.2f ms/frame, encode %.1fs, %.1f LUFS, %.1f dBTP, "
                "%d loudness tries", run_id, p.variant, stats.frames, stats.draw_ms_mean, stats.encode_s, stats.lufs,
                stats.true_peak, stats.tries)
    return data, probe, stats


def caption_words(words: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The word table the burned captions are timed on: CLOCK_LEAD earlier (libass draws on the FILTER clock, frame k
    at k / FPS, seen at (k + 2) / FPS) — so a caption shows when its word is heard, as the frames do. Never below 0."""
    return [dict(w, s=round(max(0.0, float(w["s"]) - CLOCK_LEAD), 4), e=round(max(0.0, float(w["e"]) - CLOCK_LEAD), 4))
            for w in words]


def _ring_edges(g: Sequence[float]) -> List[Tuple[float, float, float, float]]:
    """The four edge bands of a ring drawn on box g (what the registry records, what `_ring_fit` keeps clear)."""
    e = RING_EDGE
    return [(g[0] - e, g[1] - e, g[2] + e, g[1] + e), (g[0] - e, g[3] - e, g[2] + e, g[3] + e),
            (g[0] - e, g[1] - e, g[0] + e, g[3] + e), (g[2] - e, g[1] - e, g[2] + e, g[3] + e)]


# ── the per-frame registry checks (runtime guards; also called by the tests) ─────────────────────────────────────────


def qualifier_violations(R: Sequence[Tuple[Any, ...]], fig: str, badge: str) -> List[Dict[str, Any]]:
    """The payoff figure is NEVER on screen without its per-$100 qualifier: for every visible registered text (alpha
    > 0.1) holding the figure, some registered text holding "$100" — the header badge does not count — is at least as
    visible (alpha ≥ the figure's − 0.05)."""
    out: List[Dict[str, Any]] = []
    figs = [r for r in R if r[2] == "text" and r[5] and fig in _FIGURE_IN_TEXT.findall(r[5]) and r[4] > 0.1]
    if not figs:
        return out
    qual = max([r[4] for r in R if r[2] == "text" and r[5] and "$100" in r[5] and r[5] != badge] or [0.0])
    for f in figs:
        if qual < f[4] - 0.05:
            out.append({"figure": [f[1], f[5], [round(v) for v in f[3]], round(f[4], 2)],
                        "qualifier_alpha": round(qual, 2)})
    return out


def overlap_violations(R: Sequence[Tuple[Any, ...]]) -> List[Dict[str, Any]]:
    """No opaque overlay box intersects a visible (alpha > 0.1) text box of ANOTHER layer, and no two text boxes from
    different layers overlap with both alpha > 0.1 ("text" / "opaque" / "backdrop": a card its own layer's text sits
    on — bad only over a text drawn BEFORE it). The caption band is excluded. The one exemption: the SAME string
    crossfading in place (IoU ≥ SAME_TEXT_IOU; a logo / chip pair LOGO_XF_IOU)."""
    out: List[Dict[str, Any]] = []

    def grp(layer: str) -> str:
        return layer.split("/", 1)[0]

    vis = [r for r in R if r[4] > 0.1 and not (r[3][1] >= CAP_BAND[0] - 20 and r[3][3] <= CAP_BAND[1] + 20)]
    for i, a in enumerate(vis):
        for b in vis[i + 1:]:
            if a[1] == b[1] or (a[2] != "text" and b[2] != "text"):
                continue
            if grp(a[1]) == grp(b[1]) and (a[2] != "text" or b[2] != "text"):
                continue
            if b[2] == "backdrop" and a[2] == "text" and a[0] > b[0]:
                continue
            if a[2] == "backdrop" and b[2] == "text" and b[0] > a[0]:
                continue
            if not D.overlaps(D.shrink(a[3], 1), D.shrink(b[3], 1)):
                continue
            if a[2] == "text" and b[2] == "text" and a[5] and a[5] == b[5] and D.iou(a[3], b[3]) >= (
                    LOGO_XF_IOU if grp(a[1]) == grp(b[1]) == "disc" else SAME_TEXT_IOU):
                continue
            out.append({"a": [a[1], a[2], a[5], [round(v) for v in a[3]], round(a[4], 2)],
                        "b": [b[1], b[2], b[5], [round(v) for v in b[3]], round(b[4], 2)]})
    return out


# ── the animation ───────────────────────────────────────────────────────────────────────────────────────────────────


class _Animation:
    """One record's animation: the stills, the timeline (from the word times) and every prepared layer. `frame(t)`
    draws the frame at t; with `check`, each drawn text / overlay is registered (`R`) for `check_frame`."""

    def __init__(self, script: Dict[str, Any], words: Sequence[Dict[str, Any]], narration_seconds: float, *,
                 variant: "cards.MmAnimVariant", ghost: Tuple[bool, ...], badge: str, imgs: Dict[str, Any],
                 meta: Dict[str, Any], fonts: D.Fonts, entrance: bool, run_id: str) -> None:
        self.run_id = run_id
        self.script = script
        self.cast = D.Cast(script.get("series"), fonts)
        self.fonts = fonts
        self.words = [dict(w) for w in words]
        refuse_unless(all(isinstance(w.get("s"), (int, float)) and isinstance(w.get("e"), (int, float))
                          and isinstance(w.get("w"), str) and isinstance(w.get("line"), int) for w in self.words),
                      "words", "a word without its line, text, start or end")
        self.narration_seconds = float(narration_seconds)
        self.variant = variant
        self.ghost = ghost
        self.badge_text = badge
        self.entrance = entrance
        self.layouts = {n: v[1] for n, v in imgs.items()}
        self.im = {n: v[0] for n, v in imgs.items()}
        self.page = imgs["frame1"][2]
        self.cpage = imgs["cover"][2]
        self.meta = {"cards": meta}
        self.spec = script["image_spec"]
        fig = (script.get("opening_card") or {}).get("figure")
        refuse_unless(isinstance(fig, str) and fig, "figure", "the opening card has no figure")
        self.figure = fig
        self.loss = self.spec.get("costs") is not None
        self.nseg = len(self.spec["segments"])
        self.declared: Tuple[str, ...] = ()
        self.scene = ""
        self.state: Dict[str, Any] = {}
        self.R: Optional[List[Tuple[Any, ...]]] = None
        self._no_phone = False
        self.roles = self._roles()
        self._timeline()
        P = self.payoff_times()
        refuse_unless(P["fly"] >= P["land"] + PAYOFF_MIN_HOLD, "timeline",
                      f"the payoff has {P['fly'] - P['land']:.2f}s to hold before the next line, under "
                      f"{PAYOFF_MIN_HOLD}s")
        self.n_frames = int(round(self.T["total"] * FPS))
        self._prepare()

    def font(self, px: float) -> Any:
        return self.fonts.font(px)

    def text_box(self, x: float, y: float, s: str, px: float, anchor: str) -> Tuple[int, int, int, int]:
        return self.fonts.text_box(x, y, s, px, anchor)

    # ── roles and word anchors ──
    def _roles(self) -> Dict[str, Optional[int]]:
        r: Dict[str, Optional[int]] = {"hook": 0, "rev": 1, "flow": 2, "callout": 3}
        k = 4
        r["teach"] = None
        if self.variant.teach is not None:
            r["teach"] = k
            k += 1
        r["app"], r["store"] = k, k + 1
        lines = {w["line"] for w in self.words}
        refuse_unless(lines == set(range(k + 2)), "words", f"the narration's lines are {sorted(lines)}, not 0..{k + 1}")
        return r

    def lstart(self, i: int) -> float:
        return min(w["s"] for w in self.words if w["line"] == i)

    def find(self, line: Optional[int], pred: Callable[[str], bool], after: float = -1.0,
             nth: int = 0) -> Optional[Dict[str, Any]]:
        hits = [w for w in self.words if w["line"] == line and w["s"] > after and pred(w["w"])]
        return hits[nth] if len(hits) > nth else None

    def _timeline(self) -> None:
        R: Dict[str, Any] = self.roles
        T: Dict[str, Any] = {}
        D_ = max(max(w["e"] for w in self.words), self.narration_seconds)
        T["D"] = D_
        for role, i in R.items():
            T[role] = self.lstart(i) if i is not None else None
        T["total"] = D_ + TAIL
        T["after_callout"] = T["teach"] if T["teach"] is not None else T["app"]

        def dollar(w: str) -> bool:
            return w.startswith("$")
        rv = self.find(R["rev"], lambda w: norm(w) == "revenue")
        T["rev_word"] = rv["s"] if rv else T["rev"] + 0.6
        tot = self.find(R["rev"], dollar)
        refuse_unless(tot is not None, "timeline", "L2 speaks no revenue figure")
        T["rev_val"], T["rev_val_end"] = tot["s"], tot["e"]
        bil = self.find(R["rev"], lambda w: norm(w) in _SCALE_WORDS, after=tot["s"])
        T["rev_unit_end"] = bil["e"] if bil else tot["e"]
        seg0 = self.spec["segments"][0]["label"]
        first = norm(seg0.split()[0])
        sw = self.find(R["rev"], lambda w: norm(w) == first, after=tot["s"])
        T["seg0"] = sw["s"] if sw else None
        sv = self.find(R["rev"], dollar, after=sw["s"]) if sw else None
        T["seg0_val"] = sv["s"] if sv else None
        if self.loss:
            self._timeline_costs(T)
        else:
            self._timeline_flow(T)
        fw = self.find(R["callout"], lambda w: w.rstrip(".,") == self.figure)
        T["fig"] = fw["s"] if fw else T["callout"] + 2.0
        T["fig_end"] = fw["e"] if fw else T["fig"] + 1.0
        rw = self.find(R["callout"], lambda w: norm(w) == "revenue")
        T["callout_rev"] = rw["s"] if rw else T["callout"] + 1.0
        order = [T["hook"], T["rev"], T["flow"], T["callout"], T["after_callout"], T["app"], T["store"]]
        refuse_unless(all(b >= a for a, b in zip(order, order[1:])) and T["rev"] > 0, "timeline",
                      "the narration's lines are not in order")
        self.T = T

    def _timeline_flow(self, T: Dict[str, Any]) -> None:
        """The profit flow rows' times: a SPOKEN row on its name, its value on its figure; an UNSPOKEN row (L3 as
        `mm.bu.flow.short` / `.none`, decision (e)) placed INSIDE L3's span, in order, after the row above and
        finishing before L4 − UNSPOKEN_ROW_MARGIN (fix F6: the mock's "prev + 0.9 s" had no clamp — rows out of order,
        past the frame-2 checkpoint). AnimRefused "timeline" when L3 is too short to hold them."""
        R = self.roles
        flow = self.spec["flow"]
        words: List[Optional[float]] = [None]
        vals: List[Optional[float]] = [None]
        after = T["flow"]
        for f in flow[1:]:
            key = norm(f["label"].split()[0])
            w = self.find(R["flow"], lambda x, key=key: norm(x) == key, after=after - 0.01)
            if w is None:
                words.append(None)
                vals.append(None)
                continue
            v = self.find(R["flow"], lambda x: x.startswith("$"), after=w["s"])
            words.append(w["s"])
            vals.append(v["s"] if v else None)
            after = w["s"]
        limit = T["callout"] - UNSPOKEN_ROW_MARGIN
        i = 1
        while i < len(flow):
            if words[i] is not None:
                i += 1
                continue
            j = i
            while j < len(flow) and words[j] is None:
                j += 1
            prev = words[i - 1] if words[i - 1] is not None else T["flow"] + 0.4
            m = j - i
            bound = (words[j] - 0.3) if j < len(flow) else limit - self._row_done(j - 1, spoken=False)
            step = min(UNSPOKEN_ROW_STEP, (bound - prev) / m) if m else 0.0
            refuse_unless(step > 0.05, "timeline", f"L3 is too short for {m} unspoken flow row(s)")
            for k in range(m):
                words[i + k] = prev + step * (k + 1)
            i = j
        T["flow_word"], T["flow_val"] = words, vals
        for i in range(1, len(flow)):
            done = self._row_times(i, T)[6]
            in_order = i == 1 or words[i] > words[i - 1]                       # type: ignore[operator]
            refuse_unless(done <= limit + 1e-9 and in_order, "timeline",
                          f"flow row {i} would not be home, in order, {UNSPOKEN_ROW_MARGIN}s before L4")

    def _row_done(self, i: int, *, spoken: bool, val: Optional[float] = None) -> float:
        """How long after its start word flow row i is home (`_panel2`'s own arithmetic): fill 0.09 + 0.45, then
        its label 0.2, its value (spoken: its figure − 0.1 + 0.2; else label + 0.45) and — a ghost row — the bills."""
        lab = 0.09 + 0.45
        ghost = bool(self.ghost[i]) if i < len(self.ghost) else False
        if spoken and val is not None:
            return max(lab + 0.2, 0.0) if not ghost else max(lab + 0.2, 0.0)
        tail = max(lab + 0.2, lab + 0.25 + 0.2)
        if ghost:
            tail = max(tail, lab + 0.4 + 0.4)
        return tail

    def _timeline_costs(self, T: Dict[str, Any]) -> None:
        R = self.roles

        def dollar(w: str) -> bool:
            return w.startswith("$")
        tv = self.find(R["flow"], dollar)
        T["c_total_val"] = tv["s"] if tv else T["flow"] + 1.5
        cw = self.find(R["flow"], lambda w: norm(w) == "cost", after=T["c_total_val"])
        T["c_cos"] = cw["s"] if cw else T["c_total_val"] + 1.2
        cv = self.find(R["flow"], dollar, after=T["c_cos"]) if cw else None
        T["c_cos_val"] = cv["s"] if cv else None
        ow = self.find(R["flow"], lambda w: norm(w) == "operating", after=T["c_cos"])
        T["c_opex"] = ow["s"] if ow else T["c_cos"] + 1.4
        ov = self.find(R["flow"], dollar, after=T["c_opex"]) if ow else None
        T["c_opex_val"] = ov["s"] if ov else None
        lw = self.find(R["flow"], lambda w: norm(w) == "less", after=T["c_opex"])
        T["c_note"] = lw["s"] if lw else None
        if cw is None or ow is None:
            # fix pass 2026-12-06: a part L3 does not speak (`mm.bu.cost(.after).total`: no part at all) is placed
            # INSIDE L3 — in order, home (the net loss and an unspoken note included) by L4 − UNSPOKEN_ROW_MARGIN —
            # never on a fixed "+1.2 s / +1.4 s" that ran past the frame-2 checkpoint. With no part spoken they fill
            # the bar from the revenue bar's landing on (the total line ends on its figure: no room after it); the
            # total still lands on its figure, over a bar that is already whole.
            tail = 0.5 + (COSTS_NOTE_TAIL if T["c_note"] is None else 0.3)     # (the hatch is laid out later)
            bound = T["callout"] - UNSPOKEN_ROW_MARGIN - tail
            prev = (T["flow"] + COSTS_REV_HOME + 0.2) if cw is None else T["c_cos"]
            m = int(cw is None) + int(ow is None)
            step = min(UNSPOKEN_ROW_STEP, (bound - prev) / m)
            refuse_unless(step > 0.05, "timeline", f"L3 is too short for {m} unspoken cost part(s)")
            if cw is None:
                T["c_cos"] = prev + step + SEG0_LEAD
                T["c_opex"] = T["c_cos"] - SEG0_LEAD + step if ow is None else T["c_opex"]
            else:
                T["c_opex"] = min(T["c_opex"], max(T["c_cos"] + 0.3, bound))
            refuse_unless(T["c_cos"] - SEG0_LEAD < T["c_opex"] <= bound + 1e-9, "timeline",
                          "the unspoken cost parts would not be home, in order, before L4")

    # ── layout lookups ──
    def lines(self, card: str, fld: str) -> List[Dict[str, Any]]:
        return [ln for ln in self.meta["cards"][card]["lines"] if ln["field"] == fld]

    def line(self, card: str, fld: str) -> Optional[Dict[str, Any]]:
        got = self.lines(card, fld)
        return got[0] if got else None

    def need_line(self, card: str, fld: str) -> Dict[str, Any]:
        got = self.line(card, fld)
        refuse_unless(got is not None, "layout", f"the {card} still draws no {fld}")
        return got  # type: ignore[return-value]

    def _prepare(self) -> None:
        from PIL import Image, ImageDraw

        F1, F2, F3, C, E, P = (self.im["frame1"], self.im["frame2"], self.im["frame3"], self.im["cover"],
                               self.im["end"], self.page)
        self.F1, self.F2, self.F3, self.C, self.E, self.P = F1, F2, F3, C, E, P
        M3 = self.meta["cards"]["frame3"]
        Mc = self.meta["cards"]["cover"]
        cards_ = [r["box"] for r in M3["rects"] if tuple(r["fill"]) == D.CARD]
        refuse_unless(len(cards_) >= 3, "layout", f"frame 3 draws {len(cards_)} cards, not three panels")
        self.p1, self.p2, self.p3 = (tuple(cards_[0]), tuple(cards_[1]), tuple(cards_[2]))
        refuse_unless(M3.get("series_badge_box") and Mc.get("series_badge_box"), "badge",
                      "a still carries no header badge")
        self.badge_box = tuple(M3["series_badge_box"])
        hdr = F1.copy()
        hdr.paste(P.crop(tuple(int(v) for v in D.pad(self.p1, 3))), (int(self.p1[0]) - 3, int(self.p1[1]) - 3))
        self.HDR = hdr
        # under the kicker pill: the brand row's rects (news-v30: the row moved to y 280; the content area starts
        # under it, look.VIDEO_FRAME.area — was the mock's literal 200)
        top = max(r["box"][3] for r in M3["rects"] if r["box"][1] < D.look.VIDEO_FRAME.area[1]) + 6
        self.top = top
        chrome = hdr.copy()
        chrome.paste(P.crop((0, top, W, int(self.p1[1]) - 3)), (0, top))
        self.CHROME = chrome                                   # brand row + badge + kicker + footer
        nob = chrome.copy()
        bb = tuple(int(v) for v in D.pad(self.badge_box, 3))
        nob.paste(P.crop(bb), (bb[0], bb[1]))
        self.CHROME_NOBADGE = nob
        foot = self.need_line("frame3", "footer")["ink"]
        self.foot_box = tuple(int(v) for v in D.pad(foot, 4))
        nf = chrome.copy()
        nf.paste(P.crop(self.foot_box), (self.foot_box[0], self.foot_box[1]))
        self.CHROME_NOFOOT = nf
        self.cover_cards = [tuple(r["box"]) for r in Mc["rects"] if tuple(r["fill"]) == D.CARD]
        refuse_unless(self.cover_cards, "layout", "the cover draws no figure card")
        self.cover_card = D.union(*self.cover_cards)
        self._prepare_cover(C, Mc)
        ct = [ln["ink"] for ln in self.lines("cover", "title")]
        ft = [ln["ink"] for ln in self.lines("frame3", "title")]
        refuse_unless(ct and ft, "layout", "a still draws no title")
        self.c_title_box = D.pad(D.union(*ct), 4)
        self.c_title = D.ink_layer(self.C2, self.c_title_box, self.cpage)
        self.f_title_box = D.pad(D.union(*ft), 4)
        self.f_title = D.ink_layer(F1, self.f_title_box, P)
        # the logo is ONE shared element: its gold ring redrawn at the current size (look._ring); the disc crossfades
        # from the cover's to the HEADER's on the same moving box, so the morph's last frame IS the header logo
        dcs_c, dcs_f = Mc.get("discs") or [], M3.get("discs") or []
        dc_c = dcs_c[0] if dcs_c else {}
        dc_f = dcs_f[0] if dcs_f else {}
        for dc in (dc_c, dc_f):
            refuse_unless(not dc.get("cutout") and not dc.get("solid_ring"), "logo",
                          "the morph supports the plain gold ring only")
        refuse_unless(bool(dc_c.get("ring")) == bool(dc_f.get("ring")), "logo", "the cover and header rings differ")
        self.logo_ring = bool(dc_c.get("ring"))
        src_c = dcs_c or Mc.get("tiles") or []
        src_f = dcs_f or M3.get("tiles") or []
        refuse_unless(src_c and src_f, "logo", "a still draws no logo")
        logo_c, logo_f = tuple(src_c[0]["box"]), tuple(src_f[0]["box"])
        refuse_unless(logo_c[2] - logo_c[0] == logo_c[3] - logo_c[1] and logo_f[2] - logo_f[0] == logo_f[3] - logo_f[1],
                      "logo", "a logo box is not square")
        self.logo_c, self.logo_f = logo_c, logo_f
        self.logo_key = self.c_logo_key() or "logo"
        self.logo_disc_c = self._disc_layer(C, logo_c, self.cpage)
        self.logo_disc_f = self._disc_layer(F1, logo_f, P)
        self.logo_glyph_c = self._logo_glyph(C, logo_c)
        self.logo_glyph_f = self._logo_glyph(F1, logo_f)
        crs = [r for r in Mc["rects"] if tuple(r["fill"]) == D.GOLD]
        frs = [r for r in M3["rects"] if tuple(r["fill"]) == D.GOLD]
        refuse_unless(crs and frs, "layout", "a still draws no ticker chip")
        cr, fr = crs[0], frs[0]
        cchip, fchip = tuple(cr["box"]), tuple(fr["box"])
        self.morph_chip = (self._chip_layer(C, cr, self.cpage), cchip, fchip, self._chip_layer(F1, fr, P))
        ctx = [ln for ln in Mc["lines"] if D.inside(tuple(ln["ink"]), cchip, -1)
               and not ln["field"].startswith("wordmark")]
        ftx = [ln for ln in M3["lines"] if ln["field"] == "header.chip"]
        refuse_unless(len(ctx) == 1 and len(ftx) == 1 and ctx[0]["text"] == ftx[0]["text"], "logo",
                      "the cover's and the header's ticker chips differ")
        self.chip_text = (tuple(ctx[0]["ink"]), tuple(ftx[0]["ink"]))
        self.chip_label = ftx[0]["text"]
        self.cover_card_layer = D.ink_layer(C, D.pad(self.cover_card, 3), self.cpage)
        sub = self.need_line("frame3", "subtitle")["ink"]
        self.sub_layer = (D.ink_layer(F1, D.pad(sub, 3), P), D.pad(sub, 3))
        tot_label = self.line("frame3", "flow[0].label#total") or self.need_line("frame1", "flow[0].label")
        self.tot_label_field = tot_label["field"]
        self.tot_value_field = self.tot_label_field.replace("label", "value")
        self.empty1 = self._empty(F1, self.p1, keep=[tot_label["ink"]])
        M1 = self.meta["cards"]["frame1"]
        self.stack = M1["stacks"][0] if M1["stacks"] else None
        if self.stack:
            sb = self.stack["box"]
            edges, x = [], float(sb[0])
            for w in self.stack["widths"]:
                edges.append((x, x + w))
                x += w
            self.seg_edges = edges
            # the revenue box is never empty once it lands: its neutral full-length track comes in WITH the card
            D.rrect(self.empty1, sb, self.stack.get("radius") or 0, fill=D.BAR_TRACK)
        tv = self.need_line("frame1", self.tot_value_field)["ink"]
        self.rev_total_box = tuple(int(v) for v in D.pad(tv, 3))
        self.rev_total = D.ink_layer(F1, self.rev_total_box, D.CARD)
        dots = M1["ellipses"]
        refuse_unless(len(dots) >= self.nseg, "layout", "panel 1 draws fewer legend dots than parts")
        self.legend = []
        for i in range(self.nseg):
            lab = self.need_line("frame1", f"segments[{i}].label")["ink"]
            val = self.need_line("frame1", f"segments[{i}].value")["ink"]
            dot = dots[i]["box"]
            box = (dot[0] - 3, min(lab[1], val[1], dot[1]) - 3, val[2] + 3, max(lab[3], val[3], dot[3]) + 3)
            self.legend.append((D.ink_layer(F1, box, D.CARD), box))
        if self.loss:
            self._prepare_costs(F2, M3)
        else:
            self._prepare_flow(F2, M3)
        p3b = tuple(int(v) for v in D.pad(self.p3, 3))
        self.p3_layer = D.ink_layer(F3, p3b, F2)
        self.p3_box = p3b
        ph = self.cast.phone()
        self.phone, self.app_strings, self.phone_box = ph.layer, ph.strings, ph.box
        self._pill_box, self.app_card_box = ph.pill, ph.card
        self.end_note_boxes = [ln["ink"] for ln in self.meta["cards"]["end"]["lines"] if ln["field"] in ("note", "date")]
        self._prepare_registry()
        self._prepare_payoff()
        self.teach_ring = self.teach_box() if self.variant.teach is not None else None
        self._fl = self._footer_layer()

    # ── the per-frame registry: every drawn text box / opaque overlay, with its alpha ──
    def _prepare_registry(self) -> None:
        M3 = self.meta["cards"]["frame3"]

        def region(b: Sequence[float]) -> str:
            for nm, pb in (("p1", self.p1), ("p2", self.p2), ("p3", self.p3)):
                if b[1] >= pb[1] and b[3] <= pb[3]:
                    return nm
            return "footer" if b[1] >= self.p3[3] else "hdr"
        self.items: Dict[str, List[Tuple[Any, ...]]] = {k: [] for k in ("hdr", "p1", "p2", "p3", "footer")}
        for ln in M3["lines"]:
            self.items[region(ln["ink"])].append((ln["text"], tuple(ln["ink"]), ln["field"]))
        tots = [it for it in self.items["p1"] if it[2] == self.tot_label_field]
        refuse_unless(len(tots) == 1, "layout", "panel 1's revenue label is not on panel 1")
        self.tot_item = tots[0]
        self.badge_item = (self.badge_text, tuple(self.badge_box))
        Mc = self.meta["cards"]["cover"]
        cards_c = self.cover_cards
        self.c_items: Dict[str, List[Tuple[Any, ...]]] = {"chrome": [], "title": [], "card": [], "logo": []}
        for ln in Mc["lines"]:
            b = tuple(ln["ink"])
            if ln["field"] == "title":
                k = "title"
            elif any(D.inside(b, c, -1) for c in cards_c):
                k = "card"
            elif ln["field"] in ("brand", "badge", "kicker", "footer"):
                k = "chrome"
            elif ln["field"] == "subtitle":
                k = "sub"
            else:
                k = "logo"
            self.c_items.setdefault(k, []).append((ln["text"], b, ln["field"]))
        if self.cover_sub and self.cover_sub[1]:
            self.c_items.setdefault("sub", []).append((self.cover_sub[1], tuple(self.cover_sub[0]), "subtitle"))
        Me = self.meta["cards"]["end"]
        self.e_items = [(ln["text"], tuple(ln["ink"])) for ln in Me["lines"]]
        if Me.get("series_badge_box"):
            self.e_items.append((self.badge_text, tuple(Me["series_badge_box"])))
        self.R = None

    def chrome_items(self) -> List[Tuple[Any, ...]]:
        """What CHROME / CHROME_NOFOOT draw: the brand row (+ the header badge), never the title block."""
        out = [it for it in self.items["hdr"] if it[1][3] <= self.top]
        if self.badge_box[3] <= self.top:
            out.append(self.badge_item)
        return out

    def reg(self, layer: str, kind: str, box: Optional[Sequence[float]], alpha: float = 1.0,
            text: Optional[str] = None) -> None:
        if self.R is None or box is None or alpha <= 0:
            return
        self.R.append((len(self.R), layer, kind, tuple(float(v) for v in box), float(alpha), text))

    def reg_items(self, layer: str, items: Sequence[Tuple[Any, ...]], alpha: float = 1.0, dx: float = 0.0,
                  dy: float = 0.0) -> None:
        if self.R is None:
            return
        for it in items:
            text, b = it[0], it[1]
            self.reg(layer, "text", (b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy), alpha, text)

    def _prepare_cover(self, C: Any, Mc: Dict[str, Any]) -> None:
        """The cover the video opens on: the approved cover with (a) its header badge lifted into a BIG badge in a
        platform-safe spot (it fades to the header slot in the morph), (b) on a profit cover, the year line
        (`image_spec.subtitle`) under the title from frame 0 (a loss cover already draws it)."""
        from PIL import Image, ImageDraw

        from marketing import look

        C2 = C.copy()
        bb = tuple(int(v) for v in D.pad(tuple(Mc["series_badge_box"]), 3))
        C2.paste(self.cpage.crop(bb), (bb[0], bb[1]))
        occupied = [tuple(ln["ink"]) for ln in Mc["lines"]] + [tuple(r["box"]) for r in Mc["rects"]]
        occupied += [tuple(d["box"]) for d in (Mc.get("discs") or [])] + [tuple(t["box"]) for t in (Mc.get("tiles") or [])]
        self.cover_sub: Optional[Tuple[Any, ...]] = None
        titles = self.lines("cover", "title")
        refuse_unless(titles, "layout", "the cover draws no title")
        title_bottom = max(ln["ink"][3] for ln in titles)
        if not self.lines("cover", "subtitle"):
            text = self.spec.get("subtitle")
            refuse_unless(isinstance(text, str) and text, "cover", "the picture has no year line")
            px = YEAR_LINE_PX
            tb = self.text_box(0, 0, text, px, "la")
            y = title_bottom + YEAR_LINE_GAP - tb[1]
            box = self.text_box(YEAR_LINE_X, y, text, px, "la")
            refuse_unless(box[3] <= self.cover_card[1] - 12, "cover", "the cover's year line has no room")
            refuse_unless(not any(D.overlaps(box, o, 8) for o in occupied if o[1] > title_bottom - 2), "cover",
                          "the cover's year line would touch the card")
            look.draw_text(C2, [look.DrawnLine("subtitle", text, px, YEAR_LINE_X, y, "la", D.SUB, box)],
                           self.fonts.font_path, self.fonts.engine)
            self.cover_sub = (box, text, px, y)
            occupied.append(box)
        else:
            self.cover_sub = (tuple(self.need_line("cover", "subtitle")["ink"]), None, None, None)
        text = self.badge_text
        k = BIG_BADGE_PX / HEADER_BADGE_PX
        tw = self.font(BIG_BADGE_PX).getlength(text)
        bw = int(math.ceil(tw + 2 * look.KICKER_PAD_X * k))
        bh = int(round(BIG_BADGE_PX + 2 * look.KICKER_PAD_Y * k))
        lows = [b[3] for b in occupied if b[3] < D.UNSAFE_BOTTOM - 200]
        free_lo = max(lows) if lows else self.cover_card[3]
        sb = self.cover_sub[0]
        cands = [(YEAR_LINE_X, self.cover_card[3] + 28),                      # under the figure card, left
                 (sb[2] + 28, (sb[1] + sb[3]) // 2 - bh // 2),               # right of the year line
                 (sb[2] + 28, title_bottom + 12),                            # right of the year line, under the title
                 (YEAR_LINE_X, free_lo + 24)]
        spot = None
        for (x, y) in cands:
            box = (x, y, x + bw, y + bh)
            if box[1] < D.UNSAFE_TOP or box[3] > CAP_BAND[0] - 10 or box[2] > W - 60 or D.overlaps(box, D.RAIL, 0):
                continue
            if any(D.overlaps(box, o, 12) for o in occupied):
                continue
            spot = box
            break
        refuse_unless(spot is not None, "cover", "no safe spot for the cover's big badge")
        self.big_badge_box = spot
        big = Image.new("RGBA", ((bw + 8) * D.SS, (bh + 8) * D.SS), (0, 0, 0, 0))
        ImageDraw.Draw(big).rounded_rectangle([4 * D.SS, 4 * D.SS, (4 + bw) * D.SS, (4 + bh) * D.SS],
                                              radius=int(round(look.KICKER_RADIUS * k * D.SS)), fill=D.BADGE_FILL)
        layer = big.resize((bw + 8, bh + 8), Image.LANCZOS)
        ImageDraw.Draw(layer).text((4 + look.KICKER_PAD_X * k, 4 + bh / 2), text, font=self.font(BIG_BADGE_PX),
                                   fill=D.INK, anchor="lm")
        self.big_badge = layer
        C2.paste(layer.convert("RGB"), (spot[0] - 4, spot[1] - 4), layer.getchannel("A"))
        self.C2 = C2
        # the Clerk and the bills only where the cover's lower band is free (a profit cover), and never into the
        # caption band or over a drawn element (fix F9): every pose they take, at the largest morph drop that keeps
        # them 10 px above the band, is drawn once on a scratch page and checked here
        self.cover_clerk = False
        self.clerk_x = (spot[2] + 120, spot[2] + 260)
        self.cover_drop = 0.0
        occupied.append(spot)
        if self.cover_card[3] < COVER_CLERK_MAX_CARD_BOTTOM:
            for drop in (40.0, 30.0, 20.0, 10.0, 0.0):
                boxes = self._cover_deco_boxes(drop)
                # news-v30 (owner 2026-12-10, "we should avoid these area"): never under the platforms' button rail
                if all(b[3] <= CAP_BAND[0] - 10 and b[2] <= W - 40 and b[1] > self.cover_card[3]
                       and not D.overlaps(b, D.RAIL, 0)
                       and not any(D.overlaps(b, o, 6) for o in occupied) for b in boxes):
                    self.cover_clerk, self.cover_drop = True, drop
                    break

    def _cover_deco_boxes(self, drop: float) -> List[Tuple[float, ...]]:
        """Every box the cover's Clerk and bills can reach (each pose, the morph's `drop`), drawn on a scratch page."""
        from PIL import Image

        scratch = Image.new("RGB", (W, H), D.NAVY_BOT)
        x0, x1 = self.clerk_x
        feet = self.cover_card[3] + COVER_CLERK_FEET
        out = []
        for k in range(0, 61, 3):
            t = k / 30
            x = D.lerp(x0, x1, D.c01(t / 1.6))
            out.append(self.cast.clerk(scratch, x, feet + drop, t, mode="walk" if t < 1.6 else "stand"))
        for i in range(3):
            bx, by = self._bill_spot(i)
            for ang in (-7.0, 7.0):
                for u in (0.0, 1.0):
                    out.append(self.cast.bill(scratch, (bx - 28 * u, by + 36 * u + drop), ang, 1.0))
        return [tuple(b) for b in out if b is not None]

    def _bill_spot(self, i: int) -> Tuple[float, float]:
        x1 = self.clerk_x[1]
        return ([x1 + 140, x1 + 250, x1 + 190][i], [self.cover_card[3] + 40, self.cover_card[3] + 110,
                                                    self.cover_card[3] + 175][i])

    @staticmethod
    def _empty(img: Any, card: Sequence[float], keep: Sequence[Sequence[float]] = ()) -> Any:
        from PIL import ImageDraw

        out = img.copy()
        x0, y0, x1, y1 = card
        r = 26
        d = ImageDraw.Draw(out)
        d.rectangle([x0 + 6, y0 + r, x1 - 6, y1 - r], fill=D.CARD)
        d.rectangle([x0 + r, y0 + 6, x1 - r, y1 - 6], fill=D.CARD)
        for b in keep:
            bb = tuple(int(v) for v in D.pad(b, 2))
            out.paste(img.crop(bb), (bb[0], bb[1]))
        return out

    def c_logo_key(self) -> Optional[str]:
        refs = self.script.get("logos") or []
        return refs[0].get("key") if refs and isinstance(refs[0], dict) else None

    @staticmethod
    def _disc_layer(img: Any, box: Sequence[float], ref: Any) -> Tuple[Any, Any]:
        """(crop, mask) of the logo disc alone over pad(box, 2): inside an ellipse 1 px past the disc (its
        anti-aliased edge kept, the page around it — and the ring — left out)."""
        from PIL import Image, ImageChops, ImageDraw

        crop, mask = D.ink_layer(img, D.pad(box, 2), ref)
        e = Image.new("L", crop.size, 0)
        ImageDraw.Draw(e).ellipse([1, 1, crop.width - 2, crop.height - 2], fill=255)
        return crop, ImageChops.multiply(mask, e)

    @staticmethod
    def _chip_layer(img: Any, rect: Dict[str, Any], ref: Any) -> Tuple[Any, Any]:
        """(crop, mask) of the ticker chip alone: its rounded rectangle (1 px past it for the anti-aliased edge)."""
        from PIL import Image, ImageChops, ImageDraw

        box = rect["box"]
        crop, mask = D.ink_layer(img, D.pad(box, 2), ref)
        e = Image.new("L", crop.size, 0)
        ImageDraw.Draw(e).rounded_rectangle([1, 1, crop.width - 2, crop.height - 2],
                                            radius=(rect.get("radius") or 0) + 1, fill=255)
        return crop, ImageChops.multiply(mask, e)

    @staticmethod
    def _logo_glyph(img: Any, box: Sequence[float]) -> Tuple[float, ...]:
        """The logo mark's ink box inside its disc, as fractions of the disc box (the registry checks the two
        crossfading logo layers against it: a mark at a different size or place = a doubled logo)."""
        from PIL import Image, ImageChops, ImageDraw

        from marketing import look

        x0, y0, x1, y1 = (int(v) for v in box)
        w = x1 - x0
        crop = img.crop((x0, y0, x1, y1)).convert("RGB")
        fill = crop.getpixel((w // 2, look.DISC_RIM + 3))
        diff = ImageChops.difference(crop, Image.new("RGB", crop.size, fill)).convert("L").point(
            lambda v: 255 if v > 60 else 0)
        m = Image.new("L", crop.size, 0)
        e = look.DISC_RIM + 3
        ImageDraw.Draw(m).ellipse([e, e, w - 1 - e, w - 1 - e], fill=255)
        bb = ImageChops.multiply(diff, m).getbbox()
        refuse_unless(bb is not None, "logo", "the logo disc has no mark")
        return tuple(v / w for v in bb)  # type: ignore[union-attr]

    def _prepare_flow(self, F2: Any, M3: Dict[str, Any]) -> None:
        from PIL import ImageDraw

        spine = [r["box"] for r in M3["rects"] if tuple(r["fill"]) == D.BAR_TRACK and r["box"][2] - r["box"][0] <= 6]
        self.spine = spine[0] if spine else None
        self.empty2 = self._empty(F2, self.p2)
        if self.spine:
            ImageDraw.Draw(self.empty2).rectangle([self.spine[0], self.spine[1], self.spine[2] - 1, self.spine[3] - 1],
                                                  fill=D.BAR_TRACK)
        rects = M3["rects"]
        tracks, fills = [], []
        for i, r in enumerate(rects):
            b = r["box"]
            if tuple(r["fill"]) == D.BAR_TRACK and b[2] - b[0] > 6 and self.p2[1] <= b[1] <= self.p2[3]:
                refuse_unless(i + 1 < len(rects), "layout", "a flow track has no fill after it")
                tracks.append(b)
                fills.append(rects[i + 1]["box"])
        dots = [e["box"] for e in M3["ellipses"] if self.p2[1] <= e["box"][1] <= self.p2[3]]
        flow = self.spec["flow"]
        refuse_unless(len(tracks) == len(flow) and dots, "layout",
                      f"panel 2 draws {len(tracks)} tracks for {len(flow)} flow rows")
        refuse_unless(len(self.ghost) == len(flow), "ghost", "ghost is not one flag per flow row")
        self.rows: List[Dict[str, Any]] = []
        for i in range(len(flow)):
            lab_ln = self.need_line("frame3", f"flow[{i}].label")
            lab = lab_ln["ink"]
            val = self.need_line("frame3", f"flow[{i}].value")["ink"]
            dot = min(dots, key=lambda d: abs((d[1] + d[3]) / 2 - (lab[1] + lab[3]) / 2))
            lbox = (dot[0] - 3, min(lab[1], dot[1]) - 3, lab[2] + 3, max(lab[3], dot[3]) + 3)
            vbox = D.pad(val, 3)
            tr = tracks[i]
            # the ghost + leaving bills play ONLY where a cost really came off the row above — the server's flag
            # (money_map_anim.ghost_rows, sign-aware: never loss -> profit), never re-decided here
            self.rows.append(dict(track=tr, fill=fills[i], lab=(D.ink_layer(F2, lbox, D.CARD), lbox),
                                  val=(D.ink_layer(F2, vbox, D.CARD), vbox), below=bool(self.ghost[i]),
                                  bar=F2.crop((tr[0] - 1, tr[1] - 1, tr[2] + 1, tr[3] + 1)),
                                  focus=D.pad(D.union(lbox, vbox, tr), 10), label=lab_ln["text"]))

    def _prepare_costs(self, F2: Any, M3: Dict[str, Any]) -> None:
        """The loss year's COSTS card, as crops of the frame-2 still (positions from the layout, never hard-coded)."""
        p2 = self.p2
        self.empty2 = self._empty(F2, self.p2)

        def L(f: str) -> Sequence[float]:
            return self.need_line("frame3", f)["ink"]
        st = [s for s in M3["stacks"] if s["box"][1] >= p2[1] and s["box"][3] <= p2[3]]
        refuse_unless(st, "layout", "the costs card draws no costs bar")
        costs_bar = max(st, key=lambda s: s["box"][2] - s["box"][0])
        marker = [s for s in st if s["box"][2] - s["box"][0] <= 4]
        swatch = [s for s in st if s is not costs_bar and s not in marker]
        rects = [r for r in M3["rects"] if p2[1] < r["box"][1] < p2[3] and tuple(r["fill"]) != D.CARD]
        revs = [r["box"] for r in rects if tuple(r["fill"]) == D.BAR_FILL]
        refuse_unless(revs, "layout", "the costs card draws no revenue bar")
        overflow = [r["box"] for r in rects if tuple(r["fill"]) != D.BAR_FILL]
        self.c_rev_bar = revs[0]
        self.c_over = D.union(*overflow) if overflow else None
        self.c_marker = marker[0]["box"] if marker else None
        cb = costs_bar["box"]
        self.c_bar = cb
        edges, x = [], float(cb[0])
        for w in costs_bar["widths"]:
            edges.append((x, x + w))
            x += w
        self.c_edges = edges
        hatch = costs_bar.get("hatch")
        self.c_hatch = (cb[0] + hatch[0], cb[0] + hatch[1]) if hatch else None
        dots = [e["box"] for e in M3["ellipses"] if p2[1] <= e["box"][1] <= p2[3]]
        els = {}
        for f in ("costs.revenue", "costs.net", "costs.total"):
            els[f] = D.pad(D.union(L(f + ".label"), L(f + ".value")), 3)
        self.c_parts = []
        for i in range(len(self.spec["costs"]["parts"])):
            lab, val = L(f"costs.parts[{i}].label"), L(f"costs.parts[{i}].value")
            refuse_unless(dots, "layout", "the costs card draws no legend dots")
            dot = min(dots, key=lambda d: abs(d[0] - lab[0] + 30) + abs((d[1] + d[3]) / 2 - (lab[1] + lab[3]) / 2))
            self.c_parts.append(D.pad(D.union(lab, val, dot), 3))
        note = self.line("frame3", "costs.note")
        self.c_note = D.pad(D.union(note["ink"], *(s["box"] for s in swatch)), 3) if note else None
        self.c_els = els
        self.c_layer = {k: D.ink_layer(F2, b, D.CARD) for k, b in list(els.items())}
        self.c_layer.update({f"part{i}": D.ink_layer(F2, b, D.CARD) for i, b in enumerate(self.c_parts)})
        if self.c_note:
            self.c_layer["note"] = D.ink_layer(F2, self.c_note, D.CARD)
        self.rows = []

    def _prepare_payoff(self) -> None:
        """The payoff: plate (profit — the cover's own figure card; loss — BOTH callout lines on a card plate: the
        per-$100 qualifier always travels with the figure), hold in CLEAR space (every row it would touch fades out
        whole first), exit (the label and plate fade; then ONLY the figure flies onto panel 3's figure)."""
        from PIL import Image, ImageDraw

        C, Mc = self.C, self.meta["cards"]["cover"]
        fig = self.figure
        if not self.loss:
            pb0 = D.pad(self.cover_card, 3)
            fig_c = tuple(self.need_line("cover", "figure")["ink"])
            texts = [(tx, bx) for tx, bx, *_r in self.c_items["card"]]
            full = D.ink_layer(C, pb0, self.cpage)
            nof = C.copy()
            ImageDraw.Draw(nof).rectangle(list(D.pad(fig_c, 3)), fill=D.CARD)
            nofig = D.ink_layer(nof, pb0, self.cpage)
            figl = D.ink_layer(C, D.pad(fig_c, 3), D.CARD)
            self.plate_scale = 1.0
        else:
            l0, l1 = self.need_line("cover", "costs.callout[0]"), self.need_line("cover", "costs.callout[1]")
            refuse_unless(l1["text"].endswith(fig), "payoff", "the cover's callout does not end on the figure")
            prefix = l1["text"][: -len(fig)]
            fx = l1["x"] + self.font(l1["size"]).getlength(prefix)
            fig_c = self.text_box(fx, l1["y"], fig, l1["size"], l1["anchor"])
            pre_c = self.text_box(l1["x"], l1["y"], prefix.rstrip(), l1["size"], l1["anchor"])
            pb0 = tuple(int(v) for v in D.pad(D.union(l0["ink"], l1["ink"]), 30))
            texts = [(l0["text"], tuple(l0["ink"])), (prefix.rstrip(), pre_c), (fig, fig_c)]
            w, h = pb0[2] - pb0[0], pb0[3] - pb0[1]
            plate = Image.new("RGB", (w, h), D.CARD)
            for ln in (l0, l1):
                crop, mask = D.ink_layer(C, D.pad(ln["ink"], 3), D.CARD)
                plate.paste(crop, (ln["ink"][0] - 3 - pb0[0], ln["ink"][1] - 3 - pb0[1]), mask)
            m = Image.new("L", (w, h), 0)
            ImageDraw.Draw(m).rounded_rectangle([0, 0, w - 1, h - 1], radius=24, fill=255)
            full = (plate, m)
            p2_ = plate.copy()
            fb = D.pad(fig_c, 3)
            ImageDraw.Draw(p2_).rectangle([fb[0] - pb0[0], fb[1] - pb0[1], fb[2] - pb0[0], fb[3] - pb0[1]], fill=D.CARD)
            nofig = (p2_, m)
            figl = D.ink_layer(C, D.pad(fig_c, 3), D.CARD)
            # news-v30 (review 2026-12-10): the scaled plate stays inside the content column (x 80-880, left of the
            # platforms' button rail) — at most LOSS_PLATE_SCALE, less for a wide callout
            self.plate_scale = min(LOSS_PLATE_SCALE, (cards.SAFE_X[1] - cards.SAFE_X[0]) / w)
        # the per-$100 qualifier ALWAYS travels on the plate (never the figure line alone)
        refuse_unless(any("$100" in tx for tx, _b in texts) and any(fig in tx for tx, _b in texts), "payoff",
                      "the plate would not carry both the figure and its $100 qualifier")
        self.plate_texts = texts
        # no plate LABEL is ever drawn below 18 px (its smallest moment is the scale-in start: 0.7 x the plate scale)
        if self.loss:
            lab_px = [l0["size"], l1["size"]]
        else:
            lab_px = [ln["size"] for ln in Mc["lines"] if ln["text"] != fig and fig not in ln["text"][-len(fig):]
                      and D.overlaps(tuple(ln["ink"]), pb0)]
        refuse_unless(lab_px, "payoff", "the plate carries no label")
        self.min_label_px = round(min(lab_px) * 0.7 * self.plate_scale, 1)
        refuse_unless(self.min_label_px >= 18, "payoff", f"a plate label would be drawn at {self.min_label_px}px")
        self.plate_full, self.plate_nofig, self.plate_fig_layer = full, nofig, figl
        self.pb0, self.fig_c = pb0, fig_c
        # panel 3's callout: line 1, and line 2 split into its figure and the rest
        if not self.loss:
            cls = self.lines("frame3", "callout")
        else:
            cls = [self.need_line("frame3", "costs.callout[0]"), self.need_line("frame3", "costs.callout[1]")]
        refuse_unless(len(cls) >= 2, "payoff", "panel 3's callout is not two lines")
        L1, L2 = cls[0], cls[-1]
        if L2["text"].startswith(fig):
            tf = self.text_box(L2["x"], L2["y"], fig, L2["size"], L2["anchor"])
            rest_txt = L2["text"][len(fig):].strip()
            rest = (tf[2] + 3, L2["ink"][1], L2["ink"][2], L2["ink"][3])
        else:
            refuse_unless(L2["text"].endswith(fig), "payoff", "panel 3's callout does not hold the figure")
            fx = L2["x"] + self.font(L2["size"]).getlength(L2["text"][: -len(fig)])
            tf = self.text_box(fx, L2["y"], fig, L2["size"], L2["anchor"])
            rest_txt = L2["text"][: -len(fig)].strip()
            rest = (L2["ink"][0], L2["ink"][1], tf[0] - 3, L2["ink"][3])
        refuse_unless(abs(self.text_box(L2["x"], L2["y"], L2["text"], L2["size"], L2["anchor"])[0] - L2["ink"][0]) <= 2,
                      "payoff", "panel 3's callout ink does not match its text")
        self.target_fig = tf
        self.p3_parts = {"l1": (L1["text"], D.pad(tuple(L1["ink"]), 2)), "fig": (fig, D.pad(tf, 2)),
                         "rest": (rest_txt, D.pad(rest, 2))}
        self.p3_part_layers = {k: D.ink_layer(self.F3, b, D.CARD) for k, (_tx, b) in self.p3_parts.items()}
        self.fly_lane: Optional[float] = None
        self.callout_line = L2
        self.c100_pulse = None
        if self.loss:
            found = _FIGURE_IN_TEXT.findall(L1["text"])
            refuse_unless(found, "payoff", "the loss callout's first line holds no figure")
            c100 = found[-1]
            i0 = L1["text"].rindex(c100)
            fx = L1["x"] + self.font(L1["size"]).getlength(L1["text"][:i0])
            tail = L1["text"][i0:]                       # the figure to the END of the line: grow rightward only
            refuse_unless(len(tail) - len(c100) <= 1, "payoff", "the loss callout's figure is not at its line's end")
            cb_ = D.pad(self.text_box(fx, L1["y"], tail, L1["size"], L1["anchor"]), 3)
            w_ = self.find(self.roles["callout"], lambda w: w.rstrip(".,") == c100)
            if w_ is not None:
                self.c100_pulse = (w_["s"], cb_, D.ink_layer(self.F3, cb_, D.CARD))
        # hold: clear space
        sw, sh = (pb0[2] - pb0[0]) * self.plate_scale, (pb0[3] - pb0[1]) * self.plate_scale
        net_focus = self.rows[-1]["focus"] if not self.loss else D.pad(self.c_els["costs.net"], 8)
        if not self.loss:                              # above the net row, never higher than the cover's own spot
            y0 = min(pb0[1], net_focus[1] - 14 - sh)
        else:                                          # below the net-loss row
            y0 = net_focus[3] + 14
        # news-v30: a loss plate is centred on the CONTENT column (x 80-880), never the canvas — its right edge would
        # land on the platforms' button rail
        x0 = (cards.SAFE_X[0] + cards.SAFE_X[1] - sw) / 2 if self.loss else pb0[0]
        self.hold = (x0, y0, x0 + sw, y0 + sh)
        refuse_unless(not D.overlaps(self.hold, D.RAIL, 0) and (not self.loss or (
            cards.SAFE_X[0] - 0.5 <= self.hold[0] and self.hold[2] <= cards.SAFE_X[1] + 0.5)), "payoff",
                      "the payoff plate would reach the platforms' button rail")
        refuse_unless(self.hold[1] >= self.p1[1] - 10, "payoff", "the payoff plate would cover the header")
        refuse_unless(self.hold[3] <= CAP_BAND[0] - 20, "payoff", "the payoff plate reaches the caption band")
        refuse_unless(not D.overlaps(D.pad(self.hold, 12), net_focus), "payoff", "the plate touches the focus row")
        # what fades under it: every text row within ROW_FADE_PAD px fades out whole; the panel area between the
        # still-visible rows above and below it is cleared (no bar or glyph is ever cut by the plate's edge)
        self.fade_rows: List[Tuple[Tuple[int, int, int, int], List[Tuple[Any, ...]]]] = []
        self.fade_region: List[Tuple[int, int, int, int]] = []
        for reg_, pb_ in (("p1", self.p1), ("p2", self.p2)):
            groups = self._row_groups(self.items[reg_])
            vis = []
            for grp in groups:
                gb = D.union(*(b for _t, b, *_r in grp))
                if D.overlaps(gb, D.pad(self.hold, ROW_FADE_PAD)):
                    self.fade_rows.append((tuple(int(round(v)) for v in D.pad(gb, 4)), grp))  # type: ignore[misc]
                else:
                    vis.append(gb)
            if not D.overlaps(pb_, D.pad(self.hold, 8)):
                continue
            above = max([g[3] for g in vis if g[3] <= self.hold[1]] or [pb_[1] + 2])
            below = min([g[1] for g in vis if g[1] >= self.hold[3]] or [pb_[3] - 2])
            r = (pb_[0] + 6, max(pb_[1] + 6, above + 4), pb_[2] - 6, min(pb_[3] - 6, below - 4))
            if r[3] > r[1]:
                self.fade_region.append(tuple(int(round(v)) for v in r))  # type: ignore[arg-type]
        e = self._empty(self.F3, self.p1)
        if not self.loss:
            b = tuple(int(v) for v in D.pad(self.p2, 3))
            e.paste(self.empty2.crop(b), (b[0], b[1]))
        else:
            e = self._empty(e, self.p2)
        self.P_EMPTY = e
        self.fly_lane = self._solve_lane()

    @staticmethod
    def _row_groups(items: Sequence[Tuple[Any, ...]]) -> List[List[Tuple[Any, ...]]]:
        """Text items grouped into rows (vertical overlap)."""
        groups: List[List[Tuple[Any, ...]]] = []
        for it in sorted(items, key=lambda x: x[1][1]):
            for g in groups:
                gb = D.union(*(b for _t, b, *_r in g))
                if it[1][1] < gb[3] and it[1][3] > gb[1]:
                    g.append(it)
                    break
            else:
                groups.append([it])
        return groups

    # ── one frame ──
    def frame(self, t: float, check: bool = False) -> Any:
        T = self.T
        T2, T3, T4, T5, T6, TE = T["rev"], T["flow"], T["callout"], T["after_callout"], T["app"], T["store"]
        self.state = {}
        self.R = [] if check else None
        if t < T2:
            self.scene = "cover"
            img = self._cover(t)
            self._cover_deco(img, t, 1.0)
        elif t < T2 + MORPH:
            self.scene = "morph"
            img = self._morph(t - T2)
            if t < T2 + 0.3:
                self._cover_deco(img, t, 1 - D.ocubic((t - T2) / 0.3), dropping=D.ocubic((t - T2) / 0.3))
        elif t < T3:
            self.scene = "p1"
            img = self._panel1(t)
        elif t < T4:
            self.scene = "p2"
            img = self._panel2(t)
        elif t < T5:
            self.scene = "p3"
            img = self._panel3(t)
        elif T["teach"] is not None and t < T6:
            self.scene = "teach"
            img = self._teach(t)
        elif t < TE:
            self.scene = "app"
            img = self._appbeat(t)
        else:
            self.scene = "end"
            img = self._end(t)
        return img

    def check_frame(self, k: int) -> None:
        """The runtime guards over the registry of the frame just drawn (`frame(t, check=True)`): AnimRefused on an
        overlap, a figure without its qualifier, an undeclared string, a sample figure off the phone / out of the app
        scene / more visible than its "Sample data" pill, or an ASCII "-" before a figure."""
        R = self.R or []
        bad = overlap_violations(R)
        refuse_unless(not bad, "overlap", f"frame {k}: {bad[0] if bad else ''}")
        bad = qualifier_violations(R, self.figure, self.badge_text)
        refuse_unless(not bad, "qualifier", f"frame {k}: {bad[0] if bad else ''}")
        samples = set(cards.APP_SAMPLE_VALUES)
        pill_alpha = 0.0
        sample_alpha = 0.0
        for r in R:
            text = r[5]
            if r[2] != "text" or not text or r[4] <= 0:
                continue
            if text.startswith("logo:"):
                continue
            folded = _fold(text)
            refuse_unless(any(folded in s for s in self.declared), "undeclared",
                          f"frame {k}: {text[:40]!r} is not a declared string")
            refuse_unless(not _ASCII_MINUS.search(text), "ascii_minus", f"frame {k}: {text[:40]!r}")
            if r[1] != "phone":
                continue
            refuse_unless(self.scene == "app", "sample_outside_app",
                          f"frame {k}: the phone's {text[:40]!r} in the {self.scene} scene")
            if text in samples:
                sample_alpha = max(sample_alpha, r[4])
            if text == "Sample data":
                pill_alpha = max(pill_alpha, r[4])
        refuse_unless(sample_alpha <= pill_alpha + 1e-9, "sample_pill",
                      f"frame {k}: a sample figure at {sample_alpha:.2f}, its pill at {pill_alpha:.2f}")

    def _cover(self, t: float) -> Any:
        from marketing import motion

        k = frame_index(t)
        if self.R is not None:
            for _key, items in self.c_items.items():
                self.reg_items("cover", items)
            self.reg("cover", "text", self.big_badge_box, 1.0, self.badge_text)
        if self.entrance and k < motion.ENTRANCE_FRAMES:
            if not hasattr(self, "_entr"):
                boxes = motion.bands(self.layouts["cover"], (W, H))
                self._entr = list(motion.frames(self.C2, self.cpage, boxes, motion.ENTRANCE_FRAMES))
            return self._entr[k].copy()
        return self.C2.copy()

    def _cover_deco(self, img: Any, t: float, op: float, dropping: float = 0.0) -> None:
        from PIL import Image

        if not self.cover_clerk:
            if dropping == 0.0:              # a loss cover (no room for the Clerk): a light sweep over its bars, then
                tc = t % LOSS_COVER_CYCLE    # one badge pulse — again every LOSS_COVER_CYCLE s while the hook is spoken
                for st in self.meta["cards"]["cover"].get("stacks") or []:
                    b = st["box"]
                    if b[2] - b[0] > 40:
                        D.sheen(img, b, (tc - 0.55) / 0.8)
                q = (tc - 1.35) / 0.5
                if 0 <= q < 1:
                    sc = 1 + 0.06 * math.sin(math.pi * q)
                    bl = self.big_badge
                    bl2 = bl.resize((int(bl.width * sc), int(bl.height * sc)), Image.LANCZOS)
                    bb = self.big_badge_box
                    cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
                    img.paste(bl2.convert("RGB"), (int(round(cx - bl2.width / 2)), int(round(cy - bl2.height / 2))),
                              bl2.getchannel("A"))
            return
        if op <= 0:
            return
        x0, x1 = self.clerk_x  # type: ignore[misc]
        feet = self.cover_card[3] + COVER_CLERK_FEET
        x = D.lerp(x0, x1, D.c01(t / 1.6))
        mode = "walk" if t < 1.6 else "stand"
        drop = self.cover_drop * dropping
        self.reg("clerk", "opaque", self.cast.clerk(img, x, feet + drop, t, mode=mode, opacity=op), op)
        rng = random.Random(BILLS_SEED)
        for i in range(3):
            bx, by = self._bill_spot(i)
            ph = rng.uniform(0, math.tau)
            u = D.c01(t / 1.8)
            bb = self.cast.bill(img, (bx - 28 * u, by + 36 * u + drop),
                                7 * math.sin(2 * math.pi * t / 1.1 + ph), op)
            self.reg("bills", "opaque", bb, op)

    def _morph(self, u_s: float) -> Any:
        """MORPH s: the figure card fades out IN PLACE; the year line out first; the big badge out in place, in at the
        header slot; ONE uniform transform for the title block with a SEQUENTIAL crossfade; the logo + chip one shared
        element; the subtitle in; a settle onto the exact frame-1 header; panel 1's empty card slides in from
        P1_IN (never an empty body)."""
        from PIL import Image

        from marketing import look

        t = self.T["rev"] + u_s
        img = self.CHROME_NOBADGE.copy()
        if self.R is not None:
            self.reg_items("chrome", [it for it in self.items["hdr"] if it[1][3] <= self.top] + self.items["footer"])
        # 1. the figure card: fades out in place
        ca = 1 - D.prog(u_s, 0.0, 0.21)
        if ca > 0:
            b = D.pad(self.cover_card, 3)
            sc = D.lerp(1.0, 0.97, D.prog(u_s, 0.0, 0.21))
            sl = D.scaled(self.cover_card_layer, sc)
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            xy = (cx - sl[0].width / 2, cy - sl[0].height / 2)
            D.paste(img, sl, xy, ca)
            if self.R is not None:
                for cbx in self.cover_cards:
                    self.reg("ccard", "opaque", D.xform(cbx, b, xy, sc), ca)
                self.reg_items("ccard", [(tx, D.xform(bx, b, xy, sc)) for tx, bx, *_r in self.c_items["card"]], ca)
        # 2. the cover's own year line fades out first
        sa = 1 - D.prog(u_s, 0.0, 0.12)
        if sa > 0 and self.cover_sub:
            sb = D.pad(self.cover_sub[0], 3)
            D.paste(img, D.ink_layer(self.C2, sb, self.cpage), (sb[0], sb[1]), sa)
            self.reg_items("csub", [(tx, bx) for tx, bx, *_r in self.c_items.get("sub", [])], sa)
        # 3. the badge: out in place, in at the header slot (fade, never a flight)
        bl = self.big_badge
        ba = 1 - D.prog(u_s, 0.0, BADGE_OUT)
        if ba > 0:
            s = D.lerp(1.0, 0.92, D.prog(u_s, 0.0, BADGE_OUT))
            bb = self.big_badge_box
            bl2 = bl.resize((max(1, int(bl.width * s)), max(1, int(bl.height * s))), Image.LANCZOS)
            cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
            img.paste(bl2.convert("RGB"), (int(round(cx - bl2.width / 2)), int(round(cy - bl2.height / 2))),
                      D.alpha_mask(bl2.getchannel("A"), ba))
            self.reg("badge", "text", (cx - (bb[2] - bb[0]) * s / 2, cy - (bb[3] - bb[1]) * s / 2,
                                       cx + (bb[2] - bb[0]) * s / 2, cy + (bb[3] - bb[1]) * s / 2), ba, self.badge_text)
        bi = D.prog(u_s, BADGE_IN[0], BADGE_IN[1] - BADGE_IN[0])
        if bi > 0:
            hb = self.badge_box
            s = D.lerp(1.12, 1.0, D.ocubic(bi))
            lay = D.ink_layer(self.F1, D.pad(hb, 3), self.P)
            sl = D.scaled(lay, s)
            cx, cy = (hb[0] + hb[2]) / 2, (hb[1] + hb[3]) / 2
            D.paste(img, sl, (cx - sl[0].width / 2, cy - sl[0].height / 2), bi)
            self.reg("badge", "text", (cx - (hb[2] - hb[0]) * s / 2, cy - (hb[3] - hb[1]) * s / 2,
                                       cx + (hb[2] - hb[0]) * s / 2, cy + (hb[3] - hb[1]) * s / 2), bi, self.badge_text)
        # 4. the title block: one uniform scale about its top-left; sequential crossfade into the header title
        u = D.iocubic(u_s / 0.36)
        sc_end = min(1.0, (self.lines("frame3", "title")[0]["size"]) / self.lines("cover", "title")[0]["size"])
        s = D.lerp(1.0, sc_end, u)
        cb, fb = self.c_title_box, self.f_title_box
        x, y = D.lerp(cb[0], fb[0], u), D.lerp(cb[1], fb[1], u)
        a_out = 1 - D.prog(u, 0.30, 0.22)
        a_in = D.prog(u, 0.55, 0.30)
        if a_out > 0:
            D.paste(img, D.scaled(self.c_title, s), (x, y), a_out)
            self.reg_items("ctitle", [(tx, D.xform(bx, cb, (x, y), s)) for tx, bx, *_r in self.c_items["title"]],
                           a_out)
        if a_in > 0:
            D.paste(img, self.f_title, (fb[0], fb[1]), a_in)
            self.reg_items("ftitle", [it for it in self.items["hdr"] if it[1][1] >= fb[1] - 1
                                      and it[1][3] <= fb[3] + 1 and it[1][0] < fb[2]], a_in)
        # 5. the logo (anchored top-right) and the ticker chip: ONE shared element
        uu = D.iocubic(u_s / 0.42)
        xf = D.prog(uu, LOGO_XF[0], LOGO_XF[1] - LOGO_XF[0])
        a, b = self.logo_c, self.logo_f
        side = D.lerp(a[2] - a[0], b[2] - b[0], uu)
        ix1, iy0, iside = int(round(D.lerp(a[2], b[2], uu))), int(round(D.lerp(a[1], b[1], uu))), int(round(side))
        box = (ix1 - iside, iy0, ix1, iy0 + iside)
        if self.logo_ring:
            g = look.GOLD_RING_GAP
            look._ring(img, (box[0] - g, box[1] - g, box[2] + g, box[3] + g), look.GOLD, look.GOLD_RING_W)
        ring_box = D.pad(box, look.GOLD_RING_GAP + 1) if self.logo_ring else box
        self.reg("disc", "opaque", ring_box)
        for lay, src, gl, al, name in ((self.logo_disc_c, a, self.logo_glyph_c, 1 - xf, "disc/c"),
                                       (self.logo_disc_f, b, self.logo_glyph_f, xf, "disc/h")):
            if al <= 0:
                continue
            s = iside / (src[2] - src[0])
            # the cover disc stays opaque under the header disc while that fades in: a true crossfade
            D.paste(img, D.scaled(lay, s), (box[0] - 2 * s, box[1] - 2 * s), 1.0 if name == "disc/c" else al)
            self.reg(name, "text", (box[0] + gl[0] * iside, box[1] + gl[1] * iside, box[0] + gl[2] * iside,
                                    box[1] + gl[3] * iside), al, "logo:" + str(self.logo_key))
        # the chip: both layers placed by their TEXT, so the two tickers sit on each other all the way
        layer, a, b, layer_f = self.morph_chip
        tc, tf_ = self.chip_text
        tw = D.lerp(tc[2] - tc[0], tf_[2] - tf_[0], uu)
        tcx = D.lerp((tc[0] + tc[2]) / 2, (tf_[0] + tf_[2]) / 2, uu)
        tcy = D.lerp((tc[1] + tc[3]) / 2, (tf_[1] + tf_[3]) / 2, uu)
        for lay, src, tb, al, name in ((layer, a, tc, 1 - xf, "disc/c"), (layer_f, b, tf_, xf, "disc/h")):
            if al <= 0:
                continue
            s = tw / (tb[2] - tb[0])
            org = (tcx - ((tb[0] + tb[2]) / 2 - src[0]) * s, tcy - ((tb[1] + tb[3]) / 2 - src[1]) * s)
            D.paste(img, D.scaled(lay, s), (org[0] - 2 * s, org[1] - 2 * s), 1.0 if name == "disc/c" else al)
            self.reg(name, "text", D.xform(tb, src, org, s), al, self.chip_label)
        sa = D.prog(u_s, 0.36, 0.1)
        if sa > 0:
            (lay, box_) = self.sub_layer
            D.paste(img, lay, (box_[0], box_[1]), sa)
            self.reg_items("fsub", [it for it in self.items["hdr"] if it[0] == self.spec.get("subtitle")], sa)
        w = D.prog(u_s, 0.44, 0.06)          # settle onto the exact frame-1 header (header only)
        if w > 0:
            img = Image.blend(img, self.HDR, w)
        # 6. panel 1's empty card slides in during the morph's last 0.3 s (never an empty body)
        self._card_enter(img, self.empty1, self.p1, self.T["rev"] + P1_IN, t)
        return img

    def _card_enter(self, img: Any, empty: Any, card: Sequence[float], t0: float, t: float, dx: float = 96,
                    layer: Optional[str] = None, keep: Optional[List[Tuple[Any, ...]]] = None) -> bool:
        p = D.ocubic((t - t0) / 0.3)
        if p <= 0:
            return False
        b = tuple(int(v) for v in D.pad(card, 3))
        lay = layer or ("p1" if card == self.p1 else "p2")
        off = dx * (1 - p) if p < 1 else 0.0
        self.reg(lay, "backdrop", (card[0] + off, card[1], card[2] + off, card[3]), p)
        if keep is None:
            keep = [self.tot_item] if card == self.p1 else []
        self.reg_items(lay, keep, p, dx=off)
        if p >= 1:
            img.paste(empty.crop(b), (b[0], b[1]))
            return True
        D.paste(img, D.ink_layer(empty, b, self.page), (b[0] + off, b[1]), p)
        return False

    def _slide(self, img: Any, el: Tuple[Any, Sequence[float]], t0: Optional[float], t: float, dur: float = 0.2,
               layer: Optional[str] = None) -> None:
        if t0 is None:
            return
        p = D.ocubic((t - t0) / dur)
        if p <= 0:
            return
        layer_, box = el
        if layer is not None:
            self.reg_items(layer, self.items_in(box), p, dx=24 * (1 - p) if p < 1 else 0.0)
        if p >= 1:
            img.paste(layer_[0], (int(box[0]), int(box[1])), layer_[1])
            return
        D.paste(img, layer_, (box[0] + 24 * (1 - p), box[1]), p)

    def items_in(self, box: Sequence[float], regions: Sequence[str] = ("p1", "p2", "p3")) -> List[Tuple[Any, ...]]:
        out: List[Tuple[Any, ...]] = []
        for r in regions:
            out += [it for it in self.items[r] if D.inside(it[1], box, -1)]
        return out

    # ── a small value pulse on each spoken row (on the scale word that ends its figure) ──
    def pulse_schedule(self) -> List[Tuple[float, Tuple[Any, Sequence[float]], str]]:
        """[(t0, (layer, value box), anchor)] — one x(1 + PULSE_K) pulse per spoken value of panel 2, on the scale
        word right after the figure, only when the value has already landed and the pulse ends before the next step's
        word and the frame-2 checkpoint. Draws no new string: the value's own pixels."""
        if hasattr(self, "_pulses"):
            return self._pulses
        T, R = self.T, self.roles

        def unit(w: str) -> bool:
            return norm(w) in _SCALE_WORDS
        if not self.loss:
            cands = [(T["flow_val"][i], self.rows[i]["val"], "r",
                      T["flow_word"][i + 1] if i + 1 < len(self.rows) else T["callout"])
                     for i in range(1, len(self.rows)) if T["flow_val"][i]]
        else:
            cands = []
            for key, fld, nxt in (("c_total_val", "costs.total.value", T["c_cos"]),
                                  ("c_cos_val", "costs.parts[0].value", T["c_opex"]),
                                  ("c_opex_val", "costs.parts[1].value", T["c_note"] or T["callout"])):
                ln = self.line("frame3", fld)
                if T.get(key) and ln:
                    b = D.pad(tuple(ln["ink"]), 3)
                    cands.append((T[key], (D.ink_layer(self.F2, b, D.CARD), b),
                                  "r" if ln["anchor"].startswith("r") else "l", nxt))
        out = []
        for v0, el, anchor, nxt in cands:
            uw = self.find(R["flow"], unit, after=v0)
            if uw is None or uw["s"] - v0 > 1.6:
                continue
            t0 = uw["s"]
            if t0 < v0 + 0.35 or t0 + PULSE_S > min(nxt, T["callout"]) - 0.1:
                continue
            out.append((t0, el, anchor))
        self._pulses = out
        return out

    def _pulses_draw(self, img: Any, t: float) -> None:
        from PIL import ImageDraw

        for t0, (lay, box), anchor in self.pulse_schedule():
            q = (t - t0) / PULSE_S
            if not 0 <= q < 1:
                continue
            sc = 1 + PULSE_K * math.sin(math.pi * q)
            sl = D.scaled(lay, sc)
            cy = (box[1] + box[3]) / 2
            x = box[2] - sl[0].width if anchor == "r" else box[0]       # the anchored edge is pinned
            ImageDraw.Draw(img).rectangle(list(box), fill=D.CARD)
            D.paste(img, sl, (x, cy - sl[0].height / 2))
            for tx, bx, *_r in self.items_in(box, ("p2",)):
                w_, h_ = (bx[2] - bx[0]) * sc, (bx[3] - bx[1]) * sc
                x0 = (box[2] - 3 * sc - w_) if anchor == "r" else (box[0] + 3 * sc)
                self.reg("pulse", "text", (x0, cy - h_ / 2, x0 + w_, cy + h_ / 2), 1.0, tx)
            self.state["pulse"] = (t0, round(sc, 3))

    # ── panel 1 ──
    def p1_schedule(self) -> List[Tuple[float, float, float]]:
        """[(segment wipe start, dur, legend slide start)] per part: the bar grows whole on "revenue" and splits into
        its first part on that part's spoken name; the unspoken parts' wipes follow one at a time (≥ MIN_GAP apart);
        the legend rows land IN ORDER, all home before the frame-1 checkpoint."""
        if hasattr(self, "_p1s"):
            return self._p1s
        T = self.T
        MIN_GAP, PREF_GAP, SEG_D, LEG_GAP = 0.4, 0.55, 0.35, 0.4
        deadline = T["flow"] - 0.2 - 0.25            # last legend row home 0.25 s before the checkpoint frame
        if T["seg0"] is not None:
            wipes = [(T["seg0"] - SEG0_LEAD, 0.45)]
            legs = [(T["seg0_val"] - 0.1) if T["seg0_val"] else T["seg0"] + 0.5]
            t0 = T["seg0"] + 0.45 + 0.15
            rest = list(range(1, self.nseg))
        else:
            wipes, legs = [], []
            t0 = T["rev_unit_end"] + 0.2
            rest = list(range(0, self.nseg))
        n = len(rest)
        if n:
            gap = PREF_GAP
            if t0 + (n - 1) * gap + SEG_D > deadline:
                gap = max(MIN_GAP, (deadline - SEG_D - t0) / max(1, n - 1))
            if t0 + (n - 1) * gap + SEG_D > deadline:
                t0 = deadline - SEG_D - (n - 1) * gap        # start earlier, never closer than MIN_GAP
            for k in range(n):
                wipes.append((t0 + k * gap, SEG_D))
        prev = None
        for i, (s0, d0) in enumerate(wipes):
            lt = legs[i] if i < len(legs) else s0 + d0 - 0.15
            if prev is not None:
                lt = max(lt, prev + LEG_GAP)
            prev = lt
            if i >= len(legs):
                legs.append(lt)
            else:
                legs[i] = lt
        over = legs[-1] + 0.2 - deadline if legs else 0
        if over > 0:                                 # squeeze the later rows (never below 0.25 s apart)
            first = legs[0] if T["seg0"] is not None else legs[0] - over
            step = max(0.25, (deadline - 0.2 - first) / max(1, len(legs) - 1))
            legs = [first + k * step for k in range(len(legs))]
        self._p1s = [(w[0], w[1], lg) for w, lg in zip(wipes, legs)]
        return self._p1s

    @staticmethod
    def gap_sweeps(home: float, until: float) -> List[float]:
        """The start times of the light sweeps (NAME_SWEEP_GAP) a hold from `home` to `until` gets: one per
        NAME_SWEEP_GAP s of it (at most NAME_SWEEPS_MAX), each NAME_SWEEP_S long, evenly spaced — none under
        NAME_SWEEP_GAP."""
        gap = until - home
        n = min(NAME_SWEEPS_MAX, int(gap // NAME_SWEEP_GAP)) if gap > 0 else 0
        return [home + gap * (i + 1) / (n + 1) - NAME_SWEEP_S / 2 for i in range(n)]

    def name_sweeps(self) -> List[float]:
        """Panel 1's NAME sweeps: only when the first part's name is spoken and the stack is drawn — inside (its
        colour home, its legend row's slide)."""
        if hasattr(self, "_name_sweeps"):
            return self._name_sweeps
        out: List[float] = []
        if self.T["seg0"] is not None and self.stack:
            sch = self.p1_schedule()
            out = self.gap_sweeps(sch[0][0] + sch[0][1], sch[0][2])
        self._name_sweeps = out
        return out

    def _panel1(self, t: float) -> Any:
        T = self.T
        T2 = T["rev"]
        img = self.HDR.copy()
        if self.R is not None:
            self.reg_items("hdr", self.items["hdr"] + [self.badge_item] + self.items["footer"])
        home = self._card_enter(img, self.empty1, self.p1, T2 + P1_IN, t)
        if not home:
            return img
        sch = self.p1_schedule()
        if self.stack:
            sb = self.stack["box"]
            rad = self.stack.get("radius") or 0
            g = D.ocubic((t - T["rev_word"]) / 0.7)
            if g > 0:
                x1 = D.lerp(sb[0] + 2 * rad, sb[2], g)
                D.rrect(img, (sb[0], sb[1], x1, sb[3]), rad, fill=D.BAR_FILL)
            first = sch[0][0]
            q = t - (T["rev_val"] + 0.35)
            if g >= 1 and first - (T["rev_val"] + 0.35) > 1.2 and 0 <= q < 0.8:
                D.sheen(img, sb, q / 0.8)
            done = True
            for i, (a, b) in enumerate(self.seg_edges):
                s0, d0, _l = sch[i]
                p = D.ocubic((t - s0) / d0)
                if p < 1:
                    done = False
                if p <= 0:
                    continue
                x1 = a + (b - a) * p
                if i + 1 == len(self.seg_edges) and p >= 1:
                    x1 = sb[2] + 1
                box = (int(round(a)) - (1 if i == 0 else 0), sb[1] - 1, int(round(x1)), sb[3] + 1)
                if box[2] > box[0]:
                    img.paste(self.F1.crop(box), (box[0], box[1]))
            if done:
                b = tuple(int(v) for v in D.pad(sb, 3))
                img.paste(self.F1.crop(b), (b[0], b[1]))
            for s0 in self.name_sweeps():                 # over the parts' colours, never under them
                D.sheen(img, sb, (t - s0) / NAME_SWEEP_S)
        self._slide(img, (self.rev_total, self.rev_total_box), T["rev_val"] - 0.1, t, layer="p1")
        for i, el in enumerate(self.legend):
            self._slide(img, el, sch[i][2], t, layer="p1")
        # the Clerk: walks in under the card after the total lands, idles, walks out before panel 2
        cin = T["rev_val"] + 0.2
        cout = T["flow"] - 0.75
        feet = self.p1[3] + 400
        if feet < CAP_BAND[0] - 10 and cin < cout:
            if cin <= t < cout + 0.55:
                if t < cin + 0.9:
                    bb = self.cast.clerk(img, D.lerp(-120, 300, (t - cin) / 0.9), feet, t, "walk")
                elif t < cout:
                    bb = self.cast.clerk(img, 300, feet, t, "idle")
                else:
                    bb = self.cast.clerk(img, D.lerp(300, -140, (t - cout) / 0.55), feet, t, "walk", facing=-1)
                self.reg("clerk", "opaque", bb)
        return img

    # ── panel 2: profit flow rows ──
    def _panel2(self, t: float) -> Any:
        if self.loss:
            return self._panel2_costs(t)
        T = self.T
        T3 = T["flow"]
        img = self.F1.copy()
        if self.R is not None:
            self.reg_items("f1", self.items["hdr"] + [self.badge_item] + self.items["footer"] + self.items["p1"])
        home = self._card_enter(img, self.empty2, self.p2, T3, t)
        if not home:
            return img
        prev_end = None
        for i, row in enumerate(self.rows):
            tr, fl = row["track"], row["fill"]
            g0, f0, fdur, lab_t, val_t, brk, done_t = self._row_times(i)
            if t < g0:
                prev_end = fl[2]
                continue
            if t >= done_t:
                rb = (tr[0] - 1, tr[1] - 1, tr[2] + 1, tr[3] + 1)
                img.paste(row["bar"], (rb[0], rb[1]))
                for el in (row["lab"], row["val"]):
                    img.paste(el[0][0], (int(el[1][0]), int(el[1][1])), el[0][1])
                    self.reg_items("p2", self.items_in(el[1]))
                prev_end = fl[2]
                continue
            ga = D.ocubic((t - g0) / 0.15)
            rr = (tr[3] - tr[1]) / 2
            D.rrect(img, tr, rr, fill=D.BAR_TRACK, opacity=ga)
            pf = D.ocubic((t - f0) / fdur)
            fill_x = fl[0] + (fl[2] - fl[0]) * pf
            ghost = row["below"] and prev_end is not None
            if ghost and (brk is None or t < brk):
                D.rrect(img, (tr[0], tr[1], prev_end, tr[3]), rr, fill=D.DETAIL, opacity=ga)
                self.reg("ghost", "opaque", (tr[0], tr[1], prev_end, tr[3]), ga)
            if pf > 0:
                box = (tr[0] - 1, tr[1] - 1, int(round(fill_x)), tr[3] + 1)
                if box[2] > box[0]:
                    img.paste(self.F2.crop(box), (box[0], box[1]))
            if ghost and brk is not None and t >= brk:
                pb = D.ocubic((t - brk) / 0.4)
                lo, hi = fl[2] + 6, prev_end - 6
                region = hi - lo
                if region > 8:
                    n = max(1, min(5, int(region // 46)))
                    bw = min(34.0, region / n - 8)
                    gap = (region - n * bw) / n
                    for k in range(n):
                        x0 = lo + k * (bw + gap) + gap / 2 + 36 * pb
                        drop = (5 + 3 * (k % 2)) * pb          # they fall away, never up into the label line
                        cy = (tr[1] + tr[3]) / 2 + drop
                        D.rrect(img, (x0, cy - 7, x0 + bw, cy + 7), 3, fill=D.DETAIL, opacity=1 - pb ** 2)
                        self.reg("bills", "opaque", (x0, cy - 7, x0 + bw, cy + 7), 1 - pb ** 2)
            self._slide(img, row["lab"], lab_t, t, layer="p2")
            self._slide(img, row["val"], val_t, t, layer="p2")
            prev_end = fl[2]
        self._pulses_draw(img, t)
        self._hold_sweep(img, t, self.p2_done(), [r["track"] for r in self.rows])
        return img

    def _row_times(self, i: int, T: Optional[Dict[str, Any]] = None) -> Tuple[float, ...]:
        """Flow row i's times: (grow, fill start, fill length, label in, value in, bills break or None, home)."""
        T = self.T if T is None else T
        if i == 0:
            g0 = f0 = T["flow"] + 0.1
            fdur = 0.35
            lab_t = val_t = f0 + fdur
            brk = None
        else:
            g0 = T["flow_word"][i]
            f0, fdur = g0 + 0.09, 0.45
            lab_t = f0 + fdur
            val_t = (T["flow_val"][i] - 0.1) if T["flow_val"][i] else lab_t + 0.25
            brk = (T["flow_val"][i] + 0.14) if T["flow_val"][i] else lab_t + 0.4
        ghost = i < len(self.ghost) and bool(self.ghost[i])
        done_t = max(lab_t + 0.2, val_t + 0.2, (brk + 0.4) if (brk is not None and ghost) else 0.0)
        return g0, f0, fdur, lab_t, val_t, brk, done_t

    def p2_done(self) -> float:
        """When panel 2 is home and still: every row home, every value pulse over (a loss year: the costs card)."""
        if self.loss:
            T = self.T
            net_t = max(T["c_opex"] + 0.5, (T["c_opex_val"] or 0) + 0.2)
            done = max(net_t + 0.3, (T["c_note"] or 0) + 0.6)       # `_panel2_costs` pastes the whole still then
            if self.c_hatch and not T["c_note"]:                     # ... after an UNSPOKEN note's fade, the same
                done = max(done, net_t + COSTS_NOTE_TAIL)            # tail `_panel2_costs` waits for
        else:
            done = max(self._row_times(i)[6] for i in range(len(self.rows)))
        return max([done] + [t0 + PULSE_S for t0, _el, _a in self.pulse_schedule()])

    def _hold_sweep(self, img: Any, t: float, done: float, boxes: Sequence[Sequence[float]]) -> None:
        """A panel that is home long before the next line gets ONE light sweep across its bars, centred in the hold
        and over HOLD_SWEEP_END s before the next line (so the checkpoint frame is the still): never a long still."""
        nxt = self.T["callout"]
        if nxt - done < HOLD_SWEEP_MIN:
            return
        s0 = min((done + nxt) / 2 - HOLD_SWEEP_S / 2, nxt - HOLD_SWEEP_END - HOLD_SWEEP_S)
        for b in boxes:
            D.sheen(img, b, (t - s0) / HOLD_SWEEP_S)

    # ── panel 2: a loss year's COSTS card ──
    @staticmethod
    def _wipe(img: Any, src: Any, box: Sequence[float], x_to: float) -> None:
        x_to_i = int(round(min(box[2], x_to)))
        if x_to_i > box[0]:
            img.paste(src.crop((int(box[0]), int(box[1]), x_to_i, int(box[3]))), (int(box[0]), int(box[1])))

    def _panel2_costs(self, t: float) -> Any:
        """On the spoken total a NEUTRAL full-length track grows first and the total lands with it; the coloured
        parts then fill that track on their own words — a paused frame never shows a total beside a shorter bar."""
        T = self.T
        T3 = T["flow"]
        img = self.F1.copy()
        if self.R is not None:
            self.reg_items("f1", self.items["hdr"] + [self.badge_item] + self.items["footer"] + self.items["p1"])
        home = self._card_enter(img, self.empty2, self.p2, T3, t)
        if not home:
            return img
        F2 = self.F2
        rb = D.pad(self.c_rev_bar, 2)
        # 1. revenue row + its navy bar
        self._slide(img, (self.c_layer["costs.revenue"], self.c_els["costs.revenue"]), T3 + 0.25, t, layer="p2")
        g = D.ocubic((t - (T3 + 0.3)) / 0.6)
        if g > 0:
            self._wipe(img, F2, rb, D.lerp(rb[0], rb[2], g))
        if self.c_marker and g >= 1:
            mb = D.pad(self.c_marker, 1)
            a = D.prog(t, T3 + 0.9, 0.2)
            D.paste(img, D.ink_layer(F2, mb, self.empty2), (mb[0], mb[1]), a)
        # 2. the costs total on its spoken figure, WITH a neutral full-length track
        cb = D.pad(self.c_bar, 2)
        t_tot = T["c_total_val"] - 0.1
        if g >= 1:                  # fix pass 2026-12-06: a long "Costs, after other items, came to …" never holds still
            for s0 in self.gap_sweeps(T3 + COSTS_REV_HOME, min(t_tot, T["c_cos"] - SEG0_LEAD)):
                D.sheen(img, rb, (t - s0) / NAME_SWEEP_S)
        track_end = self.c_hatch[0] if self.c_hatch else self.c_bar[2]
        gt = D.ocubic((t - t_tot) / 0.45)
        if gt > 0:
            hb = (self.c_bar[1] + self.c_bar[3]) / 2
            hh = (self.c_bar[3] - self.c_bar[1]) / 2
            D.rrect(img, (self.c_bar[0], hb - hh, D.lerp(self.c_bar[0] + 2 * hh, track_end, gt), hb + hh), 3,
                    fill=D.BAR_TRACK)
        self._slide(img, (self.c_layer["costs.total"], self.c_els["costs.total"]), t_tot + 0.45, t, layer="p2")
        # 3. the red parts fill the track part by part, each on its spoken name
        starts = [T["c_cos"] - SEG0_LEAD, T["c_opex"]] + [T["c_opex"] + 0.6] * max(0, len(self.c_edges) - 2)
        x = cb[0]
        for i, (a_, b_) in enumerate(self.c_edges):
            p = D.ocubic((t - starts[min(i, len(starts) - 1)]) / 0.45)
            if p <= 0:
                break
            bend = b_ if i + 1 < len(self.c_edges) else (self.c_hatch[0] if self.c_hatch else b_)
            x = D.lerp(a_, bend, p) if i else D.lerp(cb[0], bend, p)
            if p < 1:
                break
        if x > cb[0]:
            self._wipe(img, F2, (cb[0], cb[1], int(round(min(x, cb[2]))), cb[3]), x)
        if self.c_over:
            ob = D.pad(self.c_over, 1)
            if x > ob[0]:
                self._wipe(img, F2, ob, x + 2)
        for i, pbx in enumerate(self.c_parts):
            vt = [T["c_cos_val"], T["c_opex_val"]][i] if i < 2 else None
            st = (vt - 0.1) if vt else starts[min(i, len(starts) - 1)] + 0.5
            self._slide(img, (self.c_layer[f"part{i}"], pbx), st, t, layer="p2")
        # 4. the net loss lands whole once the bar has passed revenue
        net_t = max(T["c_opex"] + 0.5, (T["c_opex_val"] or 0) + 0.2)
        self._slide(img, (self.c_layer["costs.net"], self.c_els["costs.net"]), net_t, t, layer="p2")
        # 5. the other income: the hatched end + the note, whole
        if self.c_hatch:
            nt = T["c_note"] if T["c_note"] else net_t + 0.6
            p = D.ocubic((t - nt) / 0.4)
            if p > 0:
                self._wipe(img, F2, (int(self.c_hatch[0]) - 1, cb[1], cb[2], cb[3]), D.lerp(self.c_hatch[0], cb[2], p))
            if self.c_note:
                na = D.prog(t, nt + 0.2, 0.3)
                D.paste(img, self.c_layer["note"], (self.c_note[0], self.c_note[1]), na)
                self.reg_items("p2", self.items_in(self.c_note), na)
        # done: exactly the frame-2 still (an UNSPOKEN note's fade is home first — fix pass 2026-12-06)
        last = max(net_t + 0.3, (T["c_note"] or 0) + 0.6)
        if self.c_hatch and not T["c_note"]:
            last = max(last, net_t + COSTS_NOTE_TAIL)
        if t >= last:
            b = tuple(int(v) for v in D.pad(self.p2, 3))
            img.paste(F2.crop(b), (b[0], b[1]))
            if self.R is not None:            # the whole panel (replaces the per-element entries)
                self.R = [r for r in self.R if r[1] != "p2" or r[2] == "opaque"]
                self.reg_items("p2", self.items["p2"])
        self._pulses_draw(img, t)
        self._hold_sweep(img, t, self.p2_done(), [self.c_rev_bar, self.c_bar])
        return img

    # ── panel 3, the payoff ──
    def dim(self, img: Any, alpha: float, focus: Sequence[Sequence[float]]) -> Any:
        """Dim the panel area (not the header, not the footer) to ~50 %, except the `focus` boxes."""
        from PIL import Image, ImageDraw

        if alpha <= 0:
            return img
        area = (60, self.p1[1] - 10, W - 60, self.p3[3] + 10)
        m = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(m)
        d.rounded_rectangle(list(area), radius=30, fill=int(255 * DIM * alpha))
        for fb in focus:
            d.rounded_rectangle(list(fb), radius=16, fill=0)
        black = Image.new("RGB", (W, H), D.NAVY_BOT)
        return Image.composite(black, img, m)

    def focus_steps(self) -> List[Tuple[float, List[Sequence[float]], List[Sequence[float]]]]:
        """Where the light sits while line 4 is spoken: the revenue row on "revenue", the costs (loss year) on
        "costs", the net row when the plate comes up — each a dim crossfade that follows the words."""
        T, R = self.T, self.roles
        P = self.payoff_times()
        if self.loss:
            rev = D.pad(D.union(self.c_els["costs.revenue"], self.c_rev_bar), 8)
            steps: List[Tuple[float, List[Sequence[float]], List[Sequence[float]]]] = [(0.0, [rev], [self.c_rev_bar])]
            cw = self.find(R["callout"], lambda w: norm(w) == "costs", after=T["callout_rev"])
            if cw:
                steps.append((cw["s"], [D.pad(D.union(self.c_bar, self.c_els["costs.total"]), 8)], [self.c_bar]))
            nw = self.find(R["callout"], lambda w: norm(w) == "net", after=cw["s"] if cw else T["callout_rev"])
            steps.append((min(nw["s"], P["fade0"]) if nw else P["fade0"], [D.pad(self.c_els["costs.net"], 8)], []))
        else:
            rev = D.pad(D.union(self.need_line("frame3", self.tot_label_field)["ink"], self.rev_total_box,
                                self.stack["box"] if self.stack else self.rev_total_box), 10)
            steps = [(0.0, [rev], [self.stack["box"]] if self.stack else []),
                     (P["fade0"], [self.rows[-1]["focus"]], [])]   # the light leaves the rows as they fade
        return steps

    def payoff_times(self) -> Dict[str, float]:
        T = self.T
        land = T["fig"] + 0.05
        start = land - 0.25
        undim = 0.3
        end_by = T["after_callout"] - 0.12
        fly_at = min(land + 1.0 + PLATE_OUT, end_by - undim - FLY)
        return dict(fade0=start - 0.22, start=start, land=land, plate_out=fly_at - PLATE_OUT, fly=fly_at,
                    fly_end=fly_at + FLY, undim_end=fly_at + FLY + undim, dim_in=min(T["callout_rev"], start - 0.35))

    def fly_at(self, qr: float) -> Tuple[float, float, float, float]:
        """The flying figure at fly progress qr ∈ [0, 1]: (centre x, centre y, scale of the cover glyphs, alpha)."""
        hb, pb0, fc, tf = self.hold, self.pb0, self.fig_c, self.target_fig
        s0 = self.plate_scale
        f0 = D.xform(fc, pb0, (hb[0], hb[1]), s0)
        c0 = ((f0[0] + f0[2]) / 2, (f0[1] + f0[3]) / 2)
        c1 = ((tf[0] + tf[2]) / 2, (tf[1] + tf[3]) / 2)
        s1 = (tf[3] - tf[1]) / (fc[3] - fc[1])
        qm = D.c01(qr / FLY_MOVE)
        ss = D.ocubic(D.c01(qm / 0.75))
        a = 1 - D.prog(qr, 0.86, 0.14)
        lane = self.fly_lane
        if lane is None:
            ys = D.iocubic(qm)
            xs = D.iocubic(D.c01((qm - FLY_X_LAG) / (1 - FLY_X_LAG)))
            return D.lerp(c0[0], c1[0], xs), D.lerp(c0[1], c1[1], ys), D.lerp(s0, s1, ss), a
        # an L-shaped path that never crosses panel 3's line 1 (the qualifier stays whole on screen)
        xa = D.iocubic(D.c01(qm / 0.30))
        ys = D.iocubic(D.c01(qm / 0.62))
        xb = D.iocubic(D.c01((qm - 0.62) / 0.38))
        x = D.lerp(c0[0], lane, xa) if qm < 0.62 else D.lerp(lane, c1[0], xb)
        return x, D.lerp(c0[1], c1[1], ys), D.lerp(s0, s1, ss), a

    def _solve_lane(self) -> float:
        """The lane x for the drop: the smallest move from the plate's figure centre that keeps the flying figure
        FLY_LANE_PAD px clear of line 1 on every sampled step — and (news-v30 review 2026-12-10) off the platforms'
        button rail (`D.RAIL`) on every step. AnimRefused "payoff" when none does."""
        b_ = self.p3_parts["l1"][1]
        l1b = (b_[0] - FLY_LANE_PAD, b_[1] - 2, b_[2] + FLY_LANE_PAD, b_[3] + 2)
        hb, pb0, fc = self.hold, self.pb0, self.fig_c
        f0 = D.xform(fc, pb0, (hb[0], hb[1]), self.plate_scale)
        c0x = (f0[0] + f0[2]) / 2
        for dx in range(0, 400, 4):
            for lane in ((c0x + dx, c0x - dx) if dx else (c0x,)):
                self.fly_lane = lane
                if all(not D.overlaps(bx, l1b) and not D.overlaps(bx, D.RAIL, 0)
                       for bx in (self.fly_box(k / 200)[0] for k in range(201))):
                    return lane
        raise AnimRefused("payoff", "no flight lane clears panel 3's line 1 and the button rail")

    def fly_box(self, qr: float) -> Tuple[Tuple[float, float, float, float], float]:
        cx, cy, s, a = self.fly_at(qr)
        fw, fh = (self.fig_c[2] - self.fig_c[0]) * s, (self.fig_c[3] - self.fig_c[1]) * s
        return (cx - fw / 2, cy - fh / 2, cx + fw / 2, cy + fh / 2), a

    def _panel3(self, t: float) -> Any:
        from PIL import Image, ImageDraw

        T = self.T
        T4 = T["callout"]
        P = self.payoff_times()
        img = self.F2.copy()
        # 0. rows under the plate's hold spot fade out before it comes (and return after the figure has landed)
        f = D.prog(t, P["fade0"], 0.2) * (1 - D.prog(t, P["fly"] + ROWS_BACK, 0.3))
        if f > 0:
            for r in self.fade_region:
                img.paste(self.P_EMPTY.crop(r), (r[0], r[1]), Image.new("L", (r[2] - r[0], r[3] - r[1]),
                                                                           int(round(255 * f))))
            for b, _g in self.fade_rows:
                img.paste(self.P_EMPTY.crop(b), (b[0], b[1]), Image.new("L", (b[2] - b[0], b[3] - b[1]),
                                                                           int(round(255 * f))))
        if self.R is not None:
            self.reg_items("f2", self.items["hdr"] + [self.badge_item] + self.items["footer"])
            faded = {id(it) for _b, g in self.fade_rows for it in g}
            for reg_ in ("p1", "p2"):
                for it in self.items[reg_]:
                    self.reg("f2", "text", it[1], (1 - f) if id(it) in faded else 1.0, it[0])
        # 1. panel 3 slides in from the right and fades in (no wipe: no glyph is ever cut)
        p = D.ocubic((t - T4) / 0.35)
        crop, mask = self.p3_layer
        b = self.p3_box
        dx = 96 * (1 - p) if p < 1 else 0.0
        if p >= 1:
            img.paste(crop, (b[0], b[1]), mask)
        elif p > 0:
            D.paste(img, self.p3_layer, (b[0] + dx, b[1]), p)
        # 2. its callout text fades out over the plate's scale-in; line 2's figure crossfades in under the landing
        #    figure; the rest of line 2 and line 1 come back once it has landed
        q_out = D.prog(t, P["start"], P["land"] - P["start"])
        fq = D.c01((t - P["fly"]) / (P["fly_end"] - P["fly"]))
        al = {"l1": 1 - q_out + D.prog(t, P["plate_out"] - L1_BACK, L1_BACK),
              "rest": 1 - q_out + D.prog(t, P["fly_end"] - 0.1, 0.3),
              "fig": 1 - q_out + (D.prog(fq, 0.80, 0.20) if t >= P["fly"] else 0.0)}
        al = {k: D.c01(v) if P["start"] <= t else 1.0 for k, v in al.items()}
        if p > 0:
            for k, (tx, bx) in self.p3_parts.items():
                if al[k] < 1:
                    ImageDraw.Draw(img).rectangle([bx[0] + dx, bx[1], bx[2] + dx, bx[3]], fill=D.CARD)
                    D.paste(img, self.p3_part_layers[k], (bx[0] + dx, bx[1]), al[k] * (p if p < 1 else 1))
            self.reg("p3", "backdrop", (self.p3[0] + dx, self.p3[1], self.p3[2] + dx, self.p3[3]), p)
            for k, (tx, bx) in self.p3_parts.items():
                self.reg("p3", "text", D.shrink((bx[0] + dx, bx[1], bx[2] + dx, bx[3]), 2), al[k] * p, tx)
        # 2b. loss year: the per-$100 COST figure in line 1 gives one small pulse on its spoken word
        if self.loss and self.c100_pulse is not None and p >= 1 and t < P["start"]:
            w0, bx, lay = self.c100_pulse
            q = (t - w0) / 0.5
            if 0 <= q < 1:
                sc = 1 + 0.10 * math.sin(math.pi * q)
                sl = D.scaled(lay, sc)
                cy = (bx[1] + bx[3]) / 2                   # left edge pinned: the space before the figure never closes
                ImageDraw.Draw(img).rectangle(list(bx), fill=D.CARD)
                D.paste(img, sl, (bx[0], cy - sl[0].height / 2))
        # 3. the light follows the words (dim crossfades)
        da = D.prog(t, P["dim_in"], 0.3) * (1 - D.prog(t, P["fly_end"], P["undim_end"] - P["fly_end"]))
        steps = self.focus_steps()
        k = max(i for i, (ts, *_r) in enumerate(steps) if t >= ts or i == 0)
        cur = self.dim(img, da, steps[k][1] + [D.pad(self.p3, 4)])
        t_on = max(steps[k][0], P["dim_in"])
        t_off = steps[k + 1][0] if k + 1 < len(steps) else P["start"]
        if t_off - t_on > 1.8 and da > 0.9:              # a held focus gets one light sweep across its bar, mid-hold
            for bx in steps[k][2]:
                D.sheen(cur, bx, (t - (max(t_on + 0.7, (t_on + t_off) / 2 - 0.45))) / 0.9)
        if k > 0 and t < steps[k][0] + 0.3:              # the light moves: crossfade from the previous focus
            prev = self.dim(img, da, steps[k - 1][1] + [D.pad(self.p3, 4)])
            cur = Image.blend(prev, cur, D.ocubic((t - steps[k][0]) / 0.3))
        img = cur
        # 4. the plate: scale in (start..land), hold, label + plate out (plate_out..fly), then the figure alone flies
        hb, pb0, s0 = self.hold, self.pb0, self.plate_scale
        if P["start"] <= t < P["fly"]:
            if t < P["land"]:
                q = D.ocubic((t - P["start"]) / (P["land"] - P["start"]))
                s, a = s0 * D.lerp(0.7, 1.0, q), q
            else:
                s, a = s0, 1.0
            cx, cy = (hb[0] + hb[2]) / 2, (hb[1] + hb[3]) / 2
            w, h = (pb0[2] - pb0[0]) * s, (pb0[3] - pb0[1]) * s
            xy = (cx - w / 2, cy - h / 2)
            r = D.prog(t, P["plate_out"], P["fly"] - P["plate_out"])
            if r <= 0:
                D.paste(img, D.scaled(self.plate_full, s), xy, a)
            else:
                D.paste(img, D.scaled(self.plate_nofig, s), xy, a * (1 - r))
                fb = D.pad(self.fig_c, 3)
                D.paste(img, D.scaled(self.plate_fig_layer, s), D.xform(fb, pb0, xy, s)[:2], a)
            self.reg("plate", "opaque", (xy[0], xy[1], xy[0] + w, xy[1] + h), a * (1 - r))
            for tx, bx in self.plate_texts:
                al_ = a if tx == self.figure else a * (1 - r)
                self.reg("plate", "text", D.xform(bx, pb0, xy, s), al_, tx)
            self.state["plate"] = (s, a)
        elif P["fly"] <= t < P["fly_end"]:
            qr = D.c01((t - P["fly"]) / (P["fly_end"] - P["fly"]))
            cx, cy, s, a = self.fly_at(qr)
            sl = D.scaled(self.plate_fig_layer, s)
            fw, fh = (self.fig_c[2] - self.fig_c[0]) * s, (self.fig_c[3] - self.fig_c[1]) * s
            D.paste(img, sl, (cx - fw / 2 - 3 * s, cy - fh / 2 - 3 * s), a)
            self.reg("fly", "text", (cx - fw / 2, cy - fh / 2, cx + fw / 2, cy + fh / 2), a, self.figure)
            self.state["plate"] = (s, a)
        return img

    # ── the teaching beat ──
    def teach_box(self) -> Tuple[Tuple[float, float, float, float], Tuple[int, int, int]]:
        """(the box the teaching ring circles, the colour it sits on): chosen by the ring's DRAWN LABEL (fix F10 — the
        mock mapped "gross" / "op" to rows 1 / 2 by index, right only for a four-row flow), then FITTED (`_ring_fit`)
        so the ring and its pulse never cross a text — a tightly spaced flow puts it in the gap between two rows.
        AnimRefused "ring" when the stills do not draw the label the server named, or no ring fits."""
        ring = self.variant.ring
        refuse_unless(ring is not None, "ring", "a teaching line without its ring")
        target, label = ring  # type: ignore[misc]
        m3 = self.meta["cards"]["frame3"]["lines"]
        texts = {ln["text"] for ln in m3}
        content: Optional[Tuple[float, ...]] = None
        on = D.CARD
        if target in ("gross", "cos", "op", "opex", "net") and not self.loss:
            hits = [r for r in self.rows if r["label"] == label]
            refuse_unless(len(hits) == 1, "ring", f"panel 2 draws no single row labelled {label[:40]!r}")
            r = hits[0]
            content = D.union(r["lab"][1], r["val"][1], r["track"])
        elif target == "revenue":
            refuse_unless(self.need_line("frame3", self.tot_label_field)["text"] == label, "ring",
                          f"panel 1's revenue label is not {label[:40]!r}")
            content = D.union(self.need_line("frame3", self.tot_label_field)["ink"], self.rev_total_box,
                              self.stack["box"] if self.stack else self.rev_total_box)
        elif target == "stack":
            refuse_unless(label in texts, "ring", f"panel 1 draws no part labelled {label[:40]!r}")
            content = D.union(*(b for _l, b in self.legend), self.stack["box"] if self.stack else self.legend[0][1])
        elif target == "callout" and not self.loss:
            drawn = " ".join(ln["text"] for ln in self.lines("frame3", "callout"))
            refuse_unless(" ".join(label.split()) == " ".join(drawn.split()), "ring",
                          "panel 3's callout is not the ring's label")
            content = D.union(*(b for _t, b in self.p3_parts.values()))
        elif target == "subtitle":
            sub = self.need_line("frame3", "subtitle")
            refuse_unless(sub["text"] == label, "ring", f"the header's year line is not {label[:40]!r}")
            content, on = tuple(sub["ink"]), D.NAVY_BOT
        elif self.loss and target == "net_loss":
            refuse_unless(self.need_line("frame3", "costs.net.label")["text"] == label, "ring",
                          f"the costs card's net label is not {label[:40]!r}")
            content = self.c_els["costs.net"]
        elif self.loss and target in ("costs", "cos", "opex"):
            refuse_unless(self.need_line("frame3", "costs.total.label")["text"] == label, "ring",
                          f"the costs bar's label is not {label[:40]!r}")
            content = D.union(self.c_bar, self.c_els["costs.total"])
        if content is None:
            raise AnimRefused("ring", f"a {target} ring on a {'loss' if self.loss else 'profit'} year")
        box, amp, hole = self._ring_fit(content)
        self.ring_amp, self.ring_hole = amp, hole
        return box, on

    def ring_texts(self) -> List[Sequence[float]]:
        """Every text box of frame 3 (and the header badge) — what the ring and its undimmed area keep clear of."""
        texts = [b for k in ("hdr", "p1", "p2", "p3", "footer") for _t, b, *_r in self.items[k]]
        texts.append(self.badge_item[1])
        return texts

    @staticmethod
    def ring_stroke_clear(g: Sequence[float], texts: Sequence[Sequence[float]]) -> bool:
        """The ring drawn on box g: its stroke (RING_STROKE wide; the registry's ±RING_EDGE band is one px wider) stays
        RING_TEXT_MARGIN px clear of every text."""
        out = RING_TEXT_MARGIN - (RING_EDGE - RING_STROKE / 2)
        return not any(D.overlaps(D.pad(e, out), b) for e in _ring_edges(g) for b in texts)

    @staticmethod
    def ring_hole_clear(hole: Sequence[float], texts: Sequence[Sequence[float]]) -> bool:
        """The undimmed area `hole` cuts no text: each is wholly inside it or wholly outside it, RING_TEXT_MARGIN px
        clear of its edge."""
        m = RING_TEXT_MARGIN
        return all(D.inside(b, D.shrink(hole, m)) or not D.overlaps(D.pad(hole, m), b) for b in texts)

    def _ring_fit(self, content: Sequence[float]) -> Tuple[Tuple[float, float, float, float], int, int]:
        """(ring box, pulse amplitude px, undimmed-area pad px): the largest pad (RING_PADS) and then pulse
        (≤ RING_PULSE_MAX) whose stroke stays clear of every text of frame 3 at every point of the pulse
        (`ring_stroke_clear`), then the largest RING_HOLE_PADS whose undimmed area cuts no text (`ring_hole_clear` —
        the pad 0 always does once the stroke is clear; checked anyway)."""
        texts = self.ring_texts()
        for pd in RING_PADS:
            box = D.pad(content, pd)
            if not self.ring_stroke_clear(box, texts):
                continue
            amp = 0
            while amp < RING_PULSE_MAX and self.ring_stroke_clear(D.pad(box, amp + 1), texts):
                amp += 1
            hole = next((h for h in RING_HOLE_PADS if self.ring_hole_clear(D.pad(box, h), texts)), None)
            refuse_unless(hole is not None, "ring", "the undimmed area around the ring cuts a text at every pad")
            return tuple(box), amp, int(hole)  # type: ignore[return-value,arg-type]
        raise AnimRefused("ring", "no ring around the taught row clears the text beside it")

    def _teach(self, t: float, final: bool = False) -> Any:
        """The dim and the ring HOLD to the end of the line — the app scene fades the panels out straight from this
        dimmed state (no undim flash)."""
        T = self.T
        T5, T6 = T["teach"], T["app"]
        img = self.F3.copy()
        if self.R is not None:
            self.reg_items("f3", self.items["hdr"] + [self.badge_item] + self.items["footer"] + self.items["p1"] +
                           self.items["p2"] + self.items["p3"])
        box, on = self.teach_ring  # type: ignore[misc]
        da = 1.0 if final else D.prog(t, T5, 0.3)
        img = self.dim(img, da, [D.pad(box, self.ring_hole)])
        q = (T6 - T5) if final else t - T5
        p = D.c01((q - 0.1) / 0.45)
        if p > 0:
            col = D.GOLD_INK if on == D.CARD else D.GOLD
            pulse_t = 0.1 + 0.45 + 0.35
            pw = 0.0
            if q >= pulse_t and not final:
                # one breath every RING_PULSE_PERIOD s for as long as the line is spoken (no long still frame)
                pw = math.sin(math.pi * D.c01(((q - pulse_t) % RING_PULSE_PERIOD) / 0.9))
            g = D.pad(box, self.ring_amp * pw)
            pts = D.ring_path(g)
            n = max(2, int(round(len(pts) * p)))
            op = 1.0 - (RING_BREATH_DIM * pw if self.ring_amp < RING_BREATH_MIN_AMP else 0.0)
            D.polyline(img, pts[:n], col, RING_STROKE, opacity=op)
            for e in _ring_edges(g):
                self.reg("ring", "opaque", e, 1.0)
        return img

    # ── the app scene ──
    def app_times(self) -> Dict[str, Tuple[float, float]]:
        T = self.T
        T6, TE = T["app"], T["store"]
        return dict(panels_out=(T6, T6 + 0.2), foot_out=(T6, T6 + 0.2), foot_in=(T6 + 0.2, T6 + 0.4),
                    phone_in=(T6 + 0.22, T6 + 0.6), phone_out=(TE - 0.22, TE), clerk_in=(T6 + 0.35, T6 + 1.15))

    def _footer_layer(self) -> Tuple[Any, Any, Tuple[int, int, int, int]]:
        """The app scene's footer (cards.APP_FOOTER, "Not investment advice") at frame 3's footer size and place."""
        from PIL import Image, ImageDraw

        from marketing import look

        fl = self.need_line("frame3", "footer")
        lay = Image.new("RGB", (W, H), (0, 0, 0))
        m = Image.new("L", (W, H), 0)
        look.draw_text(lay, [look.DrawnLine("footer", cards.APP_FOOTER, fl["size"], fl["x"], fl["y"], "ma", D.GREY,
                                            None)], self.fonts.font_path, self.fonts.engine)
        ImageDraw.Draw(m).text((fl["x"], fl["y"]), cards.APP_FOOTER, font=self.font(fl["size"]), fill=255, anchor="ma")
        bb = m.getbbox()
        refuse_unless(bb is not None, "layout", "the app scene's footer draws nothing")
        return lay.crop(bb), m.crop(bb), bb

    def _appbeat(self, t: float) -> Any:
        from PIL import Image

        A = self.app_times()
        q0 = D.span(t, A["panels_out"])
        # the panels fade out from the state the previous line left them in (dimmed + ringed after a teaching line)
        if not hasattr(self, "_app_from"):
            if self.T["teach"] is not None:
                R_, self.R = self.R, None
                self._app_from = self._teach(self.T["app"], final=True)
                self.R = R_
            else:
                self._app_from = self.F3
        img = (Image.blend(self._app_from, self.CHROME_NOFOOT, D.ocubic(q0)) if q0 < 1
               else self.CHROME_NOFOOT.copy())
        if self.R is not None:
            self.reg_items("chrome", self.chrome_items())
            self.reg_items("f3", self.items["p1"] + self.items["p2"] + self.items["p3"] + self.items["footer"],
                           1 - D.ocubic(q0))
        fin = D.span(t, A["foot_in"]) * (1 - D.span(t, A["phone_out"]))
        crop, m, bb = self._fl
        if fin > 0:
            img.paste(crop, (bb[0], bb[1]), D.alpha_mask(m, fin))
            self.reg("footer2", "text", bb, fin, cards.APP_FOOTER)
        pa = D.ocubic(D.span(t, A["phone_in"])) * (1 - D.span(t, A["phone_out"]))
        if pa > 0 and not self._no_phone:
            dy = 60 * (1 - D.ocubic(D.span(t, A["phone_in"])))
            ph = self.phone
            # the pill's stamp: a scale pulse on the pill that is ALREADY on the phone, on the word "app"
            aw = self.find(self.roles["app"], lambda w: norm(w) == "app")
            a = ph.getchannel("A")
            if pa < 1:
                a = a.point(lambda v, k=pa: int(v * k))
            img.paste(ph.convert("RGB"), (0, int(round(dy))), a)
            self.reg("phone", "backdrop", (self.phone_box[0], self.phone_box[1] + dy, self.phone_box[2],
                                           self.phone_box[3] + dy), pa)
            for s_ in self.app_strings:
                bx = s_["bbox"]
                self.reg("phone", "text", (bx[0], bx[1] + dy, bx[2], bx[3] + dy), pa, s_["text"])
            if aw is not None:
                q = t - (aw["s"] - 0.1)
                if 0 <= q < 0.45:
                    s = 1 + 0.10 * math.sin(math.pi * q / 0.45)
                    pb = self._pill_box
                    crop2 = ph.crop(tuple(int(v) for v in D.pad(pb, 4)))
                    c2 = crop2.resize((int(crop2.width * s), int(crop2.height * s)), Image.LANCZOS)
                    cxp, cyp = (pb[0] + pb[2]) / 2, (pb[1] + pb[3]) / 2 + dy
                    al = c2.getchannel("A").point(lambda v, k=pa: int(v * k))
                    img.paste(c2.convert("RGB"), (int(round(cxp - c2.width / 2)), int(round(cyp - c2.height / 2))), al)
            self.state["phone_dy"] = dy
        self.state["phone_alpha"] = pa
        ca = 1 - D.span(t, A["phone_out"])
        if t >= A["clerk_in"][0] and ca > 0:
            q = t - A["clerk_in"][0]
            feet = self.phone_box[3] - 4
            if q < 0.8:
                bb_ = self.cast.clerk(img, D.lerp(-100, 130, q / 0.8), feet, t, mode="walk", opacity=ca)
            else:
                # the pointing arm keeps a slow, small sway (never a still frame for the rest of the app line)
                arm = D.ocubic((q - 0.8) / 0.3) * (APP_ARM_SWAY[0] + APP_ARM_SWAY[1] * math.cos(
                    2 * math.pi * max(0.0, q - 1.1) / APP_ARM_SWAY[2]))
                bb_ = self.cast.clerk(img, 130, feet, t, mode="stand", arm=arm, opacity=ca)
            self.reg("clerk", "opaque", bb_, ca)
        return img

    def _end(self, t: float) -> Any:
        from PIL import Image

        TE = self.T["store"]
        u = D.ocubic((t - TE) / 0.3)
        if self.R is not None:
            if u < 1:
                self.reg_items("chrome", self.chrome_items(), 1 - u)
            self.reg_items("end", self.e_items, u)
        if u >= 1:
            return self.E.copy()
        return Image.blend(self.CHROME_NOFOOT, self.E, u)

    # ── checkpoints and the bed's marks ──
    def checkpoints(self) -> Tuple[int, int, int]:
        """The last frame before L3, L4 and L5 (L6 without a teaching line) — the last k with frame_time(k) < the
        line's start: each EQUALS frames 1-3's still."""
        T = self.T
        return tuple(int(math.ceil((T[key] - CLOCK_LEAD) * FPS)) - 1          # type: ignore[return-value]
                     for key in ("flow", "callout", "after_callout"))

    def sfx_marks(self) -> List[Tuple[float, str]]:
        """The bed's marks (sfx.events_at): OPEN on the cover, SWAP on each scene change (L2, L3, L4, the payoff, L6),
        a TICK at each spoken value word (sfx fires it 50 ms before), END on the store line."""
        T = self.T
        ev: List[Tuple[float, str]] = [(0.0, "open"), (T["rev"], "swap"), (T["rev_val"], "tick")]
        if T["seg0_val"]:
            ev.append((T["seg0_val"], "tick"))
        ev.append((T["flow"], "swap"))
        if self.loss:
            for key in ("c_total_val", "c_cos_val", "c_opex_val"):
                if T.get(key):
                    ev.append((T[key], "tick"))
        else:
            for v in T["flow_val"][1:]:
                if v:
                    ev.append((v, "tick"))
        P = self.payoff_times()
        ev += [(T["callout"], "swap"), (P["start"], "swap"), (T["app"], "swap"), (T["store"], "end")]
        ev.sort()
        return ev
