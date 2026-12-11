"""
The video half of the `rendered` stage (Phase 4, SYSTEM_DESIGN_GUIDELINES §12.8): a PURE timeline
and ffmpeg argv builder, a runner with a timeout and a heartbeat, and an ffprobe gate the output
must pass before a single byte is uploaded. Stdlib only (ffmpeg/ffprobe are subprocesses); nothing
here imports app.* (tests/test_marketing_worker.py scans it).

The video: N card PNGs (1080×1920 — the content cards, the first of them on screen from frame 0
through the hook (drop 1: no brand card opens a video any more), the LAST one the disclaimer
card), the narration m4a (AAC 48 kHz stereo) of duration D, and
captions.ass timed on the narration's absolute clock. The output lasts D + tail: the disclaimer
card fills [D, D + tail] and the audio is PADDED with silence (`apad`) to the same length. news-v26: when the
narration's last line is the end card's spoken STORE line, the end card fills [E, D + tail] instead — E its first
word, the tail `end_card_tail` (≥ 4 s on screen in all, ≥ 1.5 s after the line) — and a 13F build-up's frames each
start exactly on their own line (`build_up_timeline`).

Why each piece is shaped the way it is:

* **Never `-shortest`.** The narration ends at D; `-shortest` would end the file there and cut
  the disclaimer card, which is legally required and plays AFTER the narration. `apad` pads the
  audio to the full length and `-t` bounds the output exactly (a test pins both, and the smoke
  render asserts the tail is really in the file).
* **Never `-loop 1`.** It re-decodes the PNG for every frame (measured 33 s of decoding for
  1,800 frames). Each card is decoded ONCE (`-framerate 30 -i card.png`), converted once, and
  repeated by reference with the `loop` filter to an exact frame count.
* **Exact frames, CFR 30.** Every boundary is quantised to the 30 fps grid once, here, so the
  frame counts, the xfade offsets and the total all agree; `setpts=N/(30*TB)` + `fps=30` make
  every stream constant-rate with the same time base (xfade refuses anything else).
* **The xfade arithmetic.** `xfade` passes its first input through until `offset`, blends for
  `duration`, then continues with its second input, whose LOCAL time 0 lands at `offset`; its
  output lasts offset + len(second). So with offset = the boundary b(i+1), segment i+1 appears
  exactly at its boundary on the absolute clock, and the accumulated stream feeding that xfade
  must last b(i+1) + XFADE_SECONDS (it does: every non-last stream carries its own frames plus
  XFADE_FRAMES more, which the fade consumes). The last stream carries exactly its own frames, so
  the video ends at the (frame-quantised) total. The fade therefore runs over the first
  XFADE_SECONDS of each incoming segment — including the disclaimer's first 0.3 s.
* **BT.709.** The RGB cards are converted with the BT.709 matrix (limited range) and the stream
  is tagged bt709: an untagged HD stream is decoded as BT.709 by every player, so a BT.601
  conversion would shift the brand colours. (libass blends the caption colours with BT.601
  coefficients on ffmpeg ≤ 7.0 — a small shift of the highlight blue only; white and the dark
  outline are unaffected.)
* **B-frames stay on (`-bf 3`), on purpose.** With no edit list (`-use_editlist 0`, which
  Instagram requires), the mp4 muxer starts the track with the EARLIEST timestamp at 0 and
  stretches the FIRST sample of every other track to absorb the difference. x264's B-frame delay
  (2 frames = 66.7 ms) is earlier than the AAC priming (1024 samples = 21.3 ms), so the AUDIO's
  first packet is the one stretched and the video stays exactly CFR 30/1 (measured 2026-09-29 on
  ffmpeg 7.0: with `-bf 0` the video's first frame was stretched instead, and avg_frame_rate
  became 172800/5801 — which the gate below refuses). The cost: the container runs ~2 frames
  past the total (`CONTAINER_SLACK_SECONDS`).
* **Bit-exact and deterministic ON ONE HOST**: `+bitexact` everywhere, a bit-exact swscale
  conversion, no metadata but the pipeline version, and a FIXED thread count (x264's bytes depend
  on it) — so a re-render on the same machine produces the same bytes and content address. NOT
  across hosts: the AAC decode/re-encode follows the CPU's SIMD path (measured 2026-09-29 with
  `-cpuflags 0`), so a re-claimed attempt on another machine whose first upload never completed
  mints a second object (orphaned, never posted; a Phase-7 sweep's job). A `ready` video is reused
  by `render_key` regardless of host.
* **Relative names only.** ffmpeg runs with cwd = the job's workdir and every file argument is a
  plain relative name from a small allow-listed alphabet, so no filtergraph escaping is ever
  needed (`:`, `,`, `;`, `[`, `]`, quotes and backslashes are filtergraph syntax).
* **The push-in** (Batch 2, 2026-10-19, "first seconds" — the frozen video feature `push_in`): card 0
  alone zooms from 1.00 to PUSH_IN_ZOOM over its first PUSH_IN_FRAMES frames, then holds
  (`push_in_filters`). `zoompan` crops on WHOLE pixels, which judders on a slow zoom, so it works on
  the card upscaled PUSH_IN_UPSCALE× by a bit-exact scale that also does the BT.709 conversion (to
  yuv444p: zoompan takes only planar YUV, and an auto-inserted converter would be neither BT.709
  nor bit-exact), then the frames go to yuv420p with the same BT.709 limited-range matrix stated on
  both sides (no colour shift). The last zoomed frame is held with `tpad=stop_mode=clone` — never
  `loop` with a non-zero `start`, which counts frames one off (measured on ffmpeg 7.0: `start=44`
  repeated frame 43). The zoom's fixed point is the centre of the cards' text zone
  (PUSH_IN_ANCHOR), so a card's text grows about its own middle and every drawn pixel stays above
  the caption band (tests/test_marketing_video.py pins it against cards.TEXT_ZONE_Y / CAPTION_BAND_Y).
  It draws no string (the server's allow-list does not change). zoompan's own scaler is not the
  bit-exact one, so — like the AAC — its bytes are reproducible on ONE host, not across hosts. A
  count-up of a figure was REJECTED: it would draw intermediate figures nobody declared (and that
  are false).
* **The gate** (`check_probe` + `moov_before_mdat`): 1080×1920, yuv420p, h264 High, CFR 30/1
  (r AND avg frame rate), AAC 48 kHz stereo, the expected duration, under the caps, moov before
  mdat (faststart — the platforms fetch by URL and Instagram refuses a trailing moov). A file that
  fails it is never returned.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger("marketing.video")

FPS = 30
SIZE = (1080, 1920)
XFADE_SECONDS = 0.3
#: Frames of one crossfade on the 30 fps grid (9).
XFADE_FRAMES = int(round(XFADE_SECONDS * FPS))
#: The shortest a card stays on screen (except when the whole narration is shorter — see
#: `timeline`): long enough to be read as a card, not a flash.
MIN_SEGMENT_SECONDS = 1.2
#: How far past the narration a word's time may run before the table is refused as not being
#: this narration's (voice.clamp_to_duration keeps a real table inside it).
WORD_OVERRUN_SECONDS = 0.5
RENDER_TIMEOUT_SECONDS = 300
PROBE_TIMEOUT_SECONDS = 30
DOWNLOAD_TIMEOUT_SECONDS = 60
HEARTBEAT_SECONDS = 60
#: Card rendering (Pillow, ≤ ~12 cards) + the caption file, budgeted generously for a slow vCPU.
CARD_RENDER_SECONDS = 30
#: Bump on ANY argv or encoding change: part of the render's reuse key and written into the file
#: (`comment`), so a new pipeline is a new object, never a silent mismatch. v2 (Batch 2): the
#: push-in on card 0 (`push_in_filters`; its parameters are named in the string). v3 (news-v26, owner
#: decisions 2026-11-28): the timeline may start the end card at the spoken store line (`timeline(end_line=)`,
#: `end_card_tail`) and a 13F build-up maps one frame to one narration line (`build_up_timeline`).
#: v4 (2026-12-05, owner: "do first 2 second fix", "sound effects yes"): card 0 may open on the ENTRANCE (`entrance_frames`:
#: an image2 sequence of Pillow frames, motion.py — `entr15`) and the narration may be mixed with the SFX bed
#: (`sfx_file`: `amix` with normalize=0, sfx.py — `sfx1`). A video drawing neither keeps v3's argv, but every file's
#: `comment` (and so its bytes) changes with the string.
VIDEO_RENDER_VERSION = "x264-high-crf20-bf3-bt709/aac160k-48k/xfade0.3/push1.03x45up2/entr15/sfx1/walker3/v5"
#: The entrance's frames, written by the render as entrance000.png, entrance001.png, … — the ONE input name that may
#: hold an image2 sequence pattern (`build_argv`; `_check_name` refuses '%' everywhere else).
ENTRANCE_PATTERN = "entrance%03d.png"
#: news-v26: the end card stays on screen at least this long AFTER the store line's last word ("Download Caydex on the
#: App Store." is spoken OVER the end card; `end_card_tail`).
END_CARD_HOLD_SECONDS = 1.5
#: The push-in (Batch 2, the frozen video feature `push_in`): card 0 zooms from 1.00 to PUSH_IN_ZOOM
#: over its first PUSH_IN_FRAMES frames (1.5 s at 30 fps), then holds. A gentle 3 %: enough to read as
#: motion on the first frames a viewer decides on, small enough that card text never reaches the
#: caption band (see PUSH_IN_ANCHOR).
PUSH_IN_ZOOM = 1.03
PUSH_IN_FRAMES = 45
#: zoompan crops on whole input pixels: at 1× a 3 % zoom over 45 frames stalls and jumps (measured
#: per-frame scale steps of 0 to 1.8× the mean); on the 2× upscale every step moves (0.5 to 1.8×).
PUSH_IN_UPSCALE = 2
#: The zoom's fixed point in output pixels: the centre of the cards' text zone (cards.SAFE_X ×
#: cards.TEXT_ZONE_Y = 80-880 × 300-1250 → (480, 775), news-v30; was 80-1000 × 160-1120 → (540, 640)) — every
#: card centres its content there (a hook card, an opening card) or lays its panel inside the zone, so the text
#: grows about its own middle. At PUSH_IN_ZOOM the zone's bottom row lands at 775 + 475 × 1.03 ≈ 1264, above the
#: caption band's top (cards.CAPTION_BAND_Y[0] = 1290), and its right edge at 480 + 400 × 1.03 = 892, left of the
#: platforms' button rail (cards.RAIL, x 900). Mirrored here (this module imports nothing of the
#: package) and pinned against cards.py by tests/test_marketing_video.py.
PUSH_IN_ANCHOR = (480, 775)
#: |probed duration − expected| allowed: the B-frame start (2 frames), frame quantisation
#: (≤ half a frame) and the AAC tail frame, with room to spare.
DURATION_TOLERANCE_SECONDS = 0.25
#: What the container may run past `max_seconds` for the same reasons (≈ 0.083 s measured worst
#: case: 2 frames of B-frame delay + half a frame of quantisation). The narration budget
#: (voice.video_budget_seconds) is what keeps the CONTENT inside the cap; this is only container
#: overhead, so a narration that lands exactly on the budget is not refused for 67 ms of it.
CONTAINER_SLACK_SECONDS = 0.15
DEFAULT_MAX_BYTES = 250 * 1024 * 1024
DEFAULT_THREADS = 2
MAX_THREADS = 4
#: How often the runner wakes to check the clock and heartbeat.
_POLL_SECONDS = 5.0
#: Top-level boxes `moov_before_mdat` will walk before giving up (a real file has < 10).
_MAX_BOXES = 4096

_SAFE_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")

# Indirections so tests can replace the process and the clock at the binding this module uses.
_popen = subprocess.Popen
_monotonic = time.monotonic


# ── errors ────────────────────────────────────────────────────────────────────


class RenderFailed(RuntimeError):
    """ffmpeg (or ffprobe) could not produce/read the video: missing tool or input, non-zero
    exit, unreadable probe. Retryable on the next tick."""


class RenderTimeout(RenderFailed):
    """ffmpeg outran RENDER_TIMEOUT_SECONDS and was killed."""


class RenderOOM(RenderFailed):
    """ffmpeg was SIGKILLed (exit -9 / 137) — almost always the container's memory limit."""


class RenderRejected(RuntimeError):
    """ffmpeg produced a file, but it failed the output gate (every problem is in the message)."""


# ── the timeline (pure) ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class Segment:
    """Card `card` is on screen over [start, end) on the output's absolute clock (seconds)."""
    card: int
    start: float
    end: float


def _finite(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number, got {type(value).__name__}")
    v = float(value)
    if not math.isfinite(v):
        raise ValueError(f"{name} must be finite, got {v}")
    return v


def _ms(seconds: float) -> int:
    return int(math.floor(seconds * 1000.0 + 0.5))


def _line_starts(words: Sequence[Mapping[str, Any]], narration: float) -> Dict[int, int]:
    """{line: first word start in ms}. Word order inside a line does not matter (the minimum
    start is taken, duplicates are harmless); the LINES must start in line order."""
    if words is None or isinstance(words, (str, bytes, Mapping)):
        raise ValueError(f"words must be a sequence of word mappings, got {type(words).__name__}")
    limit = narration + WORD_OVERRUN_SECONDS
    starts: Dict[int, int] = {}
    for i, w in enumerate(words):
        if not isinstance(w, Mapping):
            raise ValueError(f"word {i} is {type(w).__name__}, not a mapping")
        try:
            raw_s, raw_e, line = w["s"], w["e"], w["line"]
        except KeyError as e:
            raise ValueError(f"word {i} has no {e.args[0]!r}") from None
        s = _finite(f"word {i} start", raw_s)
        e = _finite(f"word {i} end", raw_e)
        if isinstance(line, bool) or not isinstance(line, int) or line < 0:
            raise ValueError(f"word {i} line must be a non-negative int, got {line!r}")
        if s < 0 or e < s:
            raise ValueError(f"word {i} has an invalid window [{s}, {e}]")
        if e > limit:
            raise ValueError(f"word {i} ends at {e:.3f}s, past the {narration:.3f}s narration "
                             f"(+{WORD_OVERRUN_SECONDS}s) — not this narration's word table")
        ms = _ms(s)
        if line not in starts or ms < starts[line]:
            starts[line] = ms
    ordered = sorted(starts)
    for a, b in zip(ordered, ordered[1:]):
        if starts[b] <= starts[a]:
            raise ValueError(f"line {b} starts at {starts[b]} ms, not after line {a} "
                             f"({starts[a]} ms) — the word table is not in line order")
    return starts


def _even_group_starts(lines: List[int], starts: Dict[int, int], k: int) -> List[int]:
    """k ≤ len(lines): contiguous groups as even as possible by line count (the first
    len % k groups carry one extra line); each group starts at its first line's first word."""
    n = len(lines)
    base, extra = divmod(n, k)
    out, idx = [], 0
    for g in range(k):
        out.append(starts[lines[idx]])
        idx += base + (1 if g < extra else 0)
    return out


def _split_line_starts(lines: List[int], starts: Dict[int, int], k: int, end_ms: int) -> List[int]:
    """k > len(lines): every line opens a card, and the k − L extra cards go to the lines in
    proportion to their spoken span (largest remainder, ties to the earlier line); a line with c
    cards is split into c equal time slices."""
    spans = []
    for j, line in enumerate(lines):
        nxt = starts[lines[j + 1]] if j + 1 < len(lines) else end_ms
        spans.append(max(nxt - starts[line], 0))
    extra = k - len(lines)
    counts = [1] * len(lines)
    total = sum(spans)
    if total <= 0:
        for j in range(extra):
            counts[j % len(lines)] += 1
    else:
        quotas = [extra * s / total for s in spans]
        floors = [int(math.floor(q)) for q in quotas]
        for j, f in enumerate(floors):
            counts[j] += f
        left = extra - sum(floors)
        order = sorted(range(len(lines)), key=lambda j: (-(quotas[j] - floors[j]), j))
        for j in order[:left]:
            counts[j] += 1
    out = []
    for j, line in enumerate(lines):
        for i in range(counts[j]):
            out.append(starts[line] + (spans[j] * i) // counts[j])
    return out


def end_card_tail(narration_seconds: float, end_start: float, *, card_seconds: float) -> float:
    """The end card's screen time AFTER the narration when the store line is spoken over it (news-v26): the end card
    starts at the store line (`end_start`, its first word, seconds) and stays at least `card_seconds` (the disclaimer
    card's screen time, voice.DISCLAIMER_CARD_SECONDS) in all, and at least END_CARD_HOLD_SECONDS after the line's last
    word: max(END_CARD_HOLD_SECONDS, card_seconds − (D − E)). PURE. ValueError for a non-finite input, a D ≤ 0, or a
    start outside (0, D)."""
    narration = _finite("narration_seconds", narration_seconds)
    start = _finite("end_start", end_start)
    card = _finite("card_seconds", card_seconds)
    if narration <= 0 or card <= 0:
        raise ValueError(f"narration_seconds and card_seconds must be > 0, got {narration}, {card}")
    if not 0 < start < narration:
        raise ValueError(f"the store line starts at {start:.3f}s, outside the {narration:.3f}s narration")
    return max(END_CARD_HOLD_SECONDS, card - (narration - start))


def _end_line_start(starts: Dict[int, int], end_line: Any) -> int:
    """The spoken store line's first word (ms) — the end card's start — when `end_line` is the narration's LAST line
    with words; ValueError otherwise."""
    if isinstance(end_line, bool) or not isinstance(end_line, int) or end_line < 1:
        raise ValueError(f"end_line must be an int >= 1 (the store line's index), got {end_line!r}")
    if end_line not in starts:
        raise ValueError(f"the store line {end_line} has no words")
    if end_line != max(starts):
        raise ValueError(f"the store line {end_line} is not the narration's last line ({max(starts)})")
    return starts[end_line]


def build_up_timeline(words: Sequence[Mapping[str, Any]], rows: Sequence[int], narration_seconds: float,
                      tail_seconds: float, *, end_line: Optional[int] = None) -> List[Segment]:
    """The 13F BUILD-UP's timeline (news-v26, DESIGN_REVIEW_1 R1-7): EXACTLY one frame per row step, never regrouped.
    PURE.

    `rows[i]` is the frame script line i + 1 is spoken over (line 0, the hook, shares rows[0]'s); the frames are
    1 … rows[-1], cards 0 … rows[-1] − 1, the end card is card rows[-1]. Card 0 opens at 0; card f − 1 (f ≥ 2) starts at
    the first word of the first line that shows frame f; the last frame ends where the end card starts — the store
    line's first word when `end_line` names it (`timeline`'s rule), else D. The end card is [that, D + tail].

    ValueError — never a boundary moved off its line — when a segment would be shorter than MIN_SEGMENT_SECONDS, when
    the script lines with words are not exactly 1 … len(rows) (then the store line), for a malformed `rows` (rows[0] != 1,
    a step other than 0 or 1), and for everything `timeline` refuses. The render then draws the plain opening card
    under every line instead (render.py: aligned by construction)."""
    narration = _finite("narration_seconds", narration_seconds)
    tail = _finite("tail_seconds", tail_seconds)
    if narration <= 0 or tail <= 0:
        raise ValueError(f"narration_seconds and tail_seconds must be > 0, got {narration}, {tail}")
    if (isinstance(rows, (str, bytes)) or not rows or not all(isinstance(r, int) and not isinstance(r, bool)
                                                                  for r in rows)):
        raise ValueError(f"rows must be a non-empty sequence of ints, got {rows!r}")
    rows = list(rows)
    if rows[0] != 1 or any(b - a not in (0, 1) for a, b in zip(rows, rows[1:])):
        raise ValueError(f"rows {rows} do not reveal one row per step from the first")
    starts = _line_starts(words, narration)
    content_end_ms = int(math.floor(narration * 1000.0 + 1e-6))
    content_end = narration
    script_lines = [ln for ln in sorted(starts) if ln >= 1]
    if end_line is not None:
        content_end_ms = _end_line_start(starts, end_line)
        content_end = content_end_ms / 1000.0
        script_lines = [ln for ln in script_lines if ln < end_line]
    if 0 not in starts or script_lines != list(range(1, len(rows) + 1)):
        raise ValueError(f"the narration's lines {sorted(starts)} are not the hook and the build-up's {len(rows)} "
                         "lines" + (" then the store line" if end_line is not None else ""))
    bounds = [0]
    for frame in range(2, rows[-1] + 1):
        first = rows.index(frame)               # script line first + 1 shows frame `frame` first
        bounds.append(starts[first + 1])
    bounds.append(content_end_ms)
    min_ms = _ms(MIN_SEGMENT_SECONDS)
    for i, (a, b) in enumerate(zip(bounds, bounds[1:])):
        if b - a < min_ms:
            raise ValueError(f"frame {i + 1} would be on screen {b - a} ms (< {min_ms} ms): the build-up cannot be "
                             "timed one row per line")
    segments = [Segment(i, bounds[i] / 1000.0, bounds[i + 1] / 1000.0) for i in range(len(bounds) - 2)]
    segments.append(Segment(len(bounds) - 2, bounds[-2] / 1000.0, content_end))
    segments.append(Segment(rows[-1], content_end, narration + tail))
    return segments


def timeline(words: Sequence[Mapping[str, Any]], n_cards: int, narration_seconds: float,
             tail_seconds: float, *, hook_card: bool = True, end_line: Optional[int] = None) -> List[Segment]:
    """Which card is on screen when. PURE.

    `n_cards` INCLUDES the disclaimer card (index n_cards − 1). `words` is the narration's word
    table (`{w, s, e, line}`, line 0 = the hook, 1 … L = the script lines). Two openings:

    * `hook_card=False` — what the render uses since drop 1 (2026-10-09: "videos open on the
      content, never on our logo"): there is NO hook card. Cards 0 … n_cards − 2 are the content
      cards; card 0 opens at 0 and stays through the hook AND its own group's lines, so the first
      frame is content. With 6 lines and 3 cards a card still switches on lines 3 and 5 (the
      prompt's "lines 1-2, 3-4 and 5-6"; tests/test_marketing_video.py pins it).
    * `hook_card=True` — card 0 is a card shown over the hook ALONE, [0, first word of the first
      script line), and the text cards are 1 … n_cards − 2 (there may be none). Its users: a
      template's opening card (drop 2a) and a lesson's HOOK card (Batch 2, the frozen video
      feature `hook_card`) — `render.produce_video` asks for it when `cards.opens_on_hook_card`;
      before drop 1 it was the brand card.

    Either way:

    * The cards after the opening one split the script lines that HAVE words into contiguous
      groups, as evenly as possible by line count (the first len % k groups carry one extra
      line); a card switches at the first word of its group's first line. With more cards than
      lines, every line opens a card and the extra cards split the lines' time (in proportion to
      each line's span). When no script line has words, card 0 covers [0, D] alone.
    * Every segment lasts at least MIN_SEGMENT_SECONDS: a boundary too close to the one before is
      pushed later, then one too close to the next (or to D) is pulled earlier — each by as
      little as needed, so a switch can land a little off its line's first word. When the cards
      cannot ALL get the minimum inside D, the TRAILING cards are dropped — at most ⌊D / MIN⌋
      cards before the disclaimer — and the lines are regrouped over the cards left.
      Deterministic; a dropped card appears in no segment; card 0 and the disclaimer card are
      never dropped. The one exception to the minimum: a narration shorter than 2·MIN shows card 0
      alone over [0, D] (shorter than MIN when D is).
    * The disclaimer segment is exactly [D, D + tail] — `tail` is the caller's (the disclaimer
      card's screen time); `build_argv` needs it ≥ XFADE_SECONDS.
    * news-v26: `end_line` (None — all of the above, byte for byte) names the spoken STORE line ("Download Caydex on
      the App Store."), which must be the narration's last line with words: the end card then starts at its FIRST
      word, E — [E, D + tail] (the caller's tail: `end_card_tail`) — and the content cards are grouped, clamped and
      dropped exactly as above over the lines before it, with E in place of D.

    Segments are contiguous (each end IS the next start), strictly increasing, and cover
    [0, D + tail] exactly. Internal boundaries are whole milliseconds; D is kept exact.

    ValueError: n_cards < 2, D ≤ 0, tail ≤ 0 (or non-finite), a malformed word, a word past
    D + WORD_OVERRUN_SECONDS, or lines that do not start in line order."""
    if isinstance(n_cards, bool) or not isinstance(n_cards, int) or n_cards < 2:
        raise ValueError(f"n_cards must be an int >= 2 (an opening card + the disclaimer), got {n_cards!r}")
    if not isinstance(hook_card, bool):
        raise ValueError(f"hook_card must be a bool, got {hook_card!r}")
    narration = _finite("narration_seconds", narration_seconds)
    tail = _finite("tail_seconds", tail_seconds)
    if narration <= 0:
        raise ValueError(f"narration_seconds must be > 0, got {narration}")
    if tail <= 0:
        raise ValueError(f"tail_seconds must be > 0, got {tail}")
    starts = _line_starts(words, narration)
    lines = [ln for ln in sorted(starts) if ln >= 1]
    min_ms = _ms(MIN_SEGMENT_SECONDS)
    end_ms = int(math.floor(narration * 1000.0 + 1e-6))        # never past D
    content_end = narration
    if end_line is not None:
        # news-v26: the end card starts at the spoken store line; the content cards share the time before it
        end_ms = _end_line_start(starts, end_line)
        content_end = end_ms / 1000.0
        lines = [ln for ln in lines if ln < end_line]
    # `chosen` = the switch times after card 0 (card i+1 starts at chosen[i]). Every shown card
    # needs ≥ MIN inside D — that is the ONLY reason a card is dropped; the two clamps below
    # always succeed within it.
    chosen: List[int] = []
    if hook_card:
        n_grouped = n_cards - 2               # the text cards; the hook card is card 0
        # k text cards + the hook card: (k + 1)·MIN ≤ D.
        k = max(min(n_grouped, end_ms // min_ms - 1), 0) if lines else 0
        if k:
            chosen = (_even_group_starts(lines, starts, k) if k <= len(lines)
                      else _split_line_starts(lines, starts, k, end_ms))
        shown_grouped = len(chosen)
    else:
        n_grouped = n_cards - 1               # every card before the disclaimer; card 0 opens at 0
        # k cards: k·MIN ≤ D (card 0 is always shown).
        k = max(min(n_grouped, end_ms // min_ms), 1) if lines else 1
        if k > 1:
            groups = (_even_group_starts(lines, starts, k) if k <= len(lines)
                      else _split_line_starts(lines, starts, k, end_ms))
            chosen = groups[1:]               # group 0 starts at 0: the hook is card 0's too
        shown_grouped = len(chosen) + 1
    if chosen:
        prev = 0                              # forward: each ≥ MIN after the previous (card 0 ≥ MIN)
        for i, b in enumerate(chosen):
            chosen[i] = prev = max(b, prev + min_ms)
        nxt = end_ms                          # backward: each ≥ MIN before the next (last ≤ D − MIN)
        for i in range(len(chosen) - 1, -1, -1):
            chosen[i] = nxt = min(chosen[i], nxt - min_ms)
    if n_grouped and shown_grouped < n_grouped:
        logger.info("timeline: %d of %d %s cards fit %.3fs of narration over %d timed lines "
                    "(trailing cards dropped)", shown_grouped, n_grouped,
                    "text" if hook_card else "content", narration, len(lines))
    segments: List[Segment] = []
    prev_t = 0.0
    for card, b in enumerate(chosen):
        t = b / 1000.0
        segments.append(Segment(card, prev_t, t))
        prev_t = t
    segments.append(Segment(len(chosen), prev_t, content_end))
    segments.append(Segment(n_cards - 1, content_end, narration + tail))
    return segments


# ── the ffmpeg command (pure) ─────────────────────────────────────────────────


def _check_name(label: str, name: Any) -> str:
    """A relative file name ffmpeg can take verbatim, in argv AND inside the filtergraph: path
    parts of [A-Za-z0-9_.-] (not starting with '.' or '-'), joined by '/'. That excludes every
    filtergraph metacharacter (: , ; [ ] ' \\ =), whitespace, '%' (an image2 sequence pattern),
    absolute paths and '..'."""
    if not isinstance(name, str) or not name:
        raise ValueError(f"{label} must be a non-empty relative name, got {name!r}")
    parts = name.split("/")
    if not all(_SAFE_PART.match(p) for p in parts):
        raise ValueError(f"{label} {name!r} is not a plain relative name (allowed: letters, digits, "
                         f"'_', '.', '-' in parts joined by '/'; no leading '.', '-' or '/')")
    return name


def _frame(t: float) -> int:
    return int(math.floor(t * FPS + 0.5))


def _fmt(t: float) -> str:
    return f"{t:.3f}"


def _check_segments(segments: Sequence[Segment]) -> List[int]:
    """Validate a timeline for rendering; return each segment's start frame plus the total frame
    count (len(segments) + 1 values)."""
    if not segments:
        raise ValueError("no segments")
    for i, seg in enumerate(segments):
        if not isinstance(seg, Segment):
            raise ValueError(f"segment {i} is {type(seg).__name__}, not a Segment")
        _finite(f"segment {i} start", seg.start)
        _finite(f"segment {i} end", seg.end)
        if seg.end <= seg.start:
            raise ValueError(f"segment {i} [{seg.start}, {seg.end}] is empty or reversed")
    if abs(segments[0].start) > 1e-9:
        raise ValueError(f"the timeline starts at {segments[0].start}, not 0")
    for i in range(len(segments) - 1):
        if abs(segments[i].end - segments[i + 1].start) > 1e-6:
            raise ValueError(f"segments {i} and {i + 1} are not contiguous "
                             f"({segments[i].end} vs {segments[i + 1].start})")
    frames = [_frame(s.start) for s in segments] + [_frame(segments[-1].end)]
    for i in range(len(segments)):
        own = frames[i + 1] - frames[i]
        if own < 1:
            raise ValueError(f"segment {i} ({segments[i].end - segments[i].start:.4f}s) is shorter "
                             f"than one frame at {FPS} fps")
        if i > 0 and own < XFADE_FRAMES:
            raise ValueError(f"segment {i} ({own} frames) is shorter than its {XFADE_FRAMES}-frame "
                             f"fade-in")
    return frames


#: The per-card conversion every card stream gets: RGB → BT.709 limited-range yuv420p, bit-exact.
_PREP = ("setsar=1,scale=flags=bicubic+accurate_rnd+full_chroma_int+bitexact"
         ":out_color_matrix=bt709:out_range=tv,format=yuv420p")


def push_in_filters(count: int) -> str:
    """The filters that turn card 0's single decoded PNG frame into `count` frames of the PUSH-IN
    (Batch 2): a bit-exact PUSH_IN_UPSCALE× upscale straight to BT.709 limited-range yuv444p, `zoompan`
    from 1.00 to PUSH_IN_ZOOM over PUSH_IN_FRAMES output frames about PUSH_IN_ANCHOR (frame k at
    1 + (PUSH_IN_ZOOM − 1)·k / (PUSH_IN_FRAMES − 1); `on` is the output frame number, from 0), a
    bit-exact 4:4:4 → 4:2:0 step whose matrix and range are stated on BOTH sides (no conversion), and
    `tpad` cloning the last zoomed frame for the rest. A stream shorter than PUSH_IN_FRAMES (card 0
    under MIN_SEGMENT_SECONDS, which `timeline` allows only when the whole narration is that short)
    stops part-way at the same speed. PURE and
    deterministic; no expression holds a filtergraph metacharacter (`:` `,` `;` `'` `[` `]`), so
    nothing is quoted. ValueError for a count that is not an int ≥ 1."""
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError(f"count must be an int >= 1, got {count!r}")
    zoom_frames = min(PUSH_IN_FRAMES, count)
    (w, h), (ax, ay) = SIZE, PUSH_IN_ANCHOR
    upscale = (f"setsar=1,scale=w={w * PUSH_IN_UPSCALE}:h={h * PUSH_IN_UPSCALE}"
               ":flags=bicubic+accurate_rnd+full_chroma_int+bitexact:out_color_matrix=bt709:out_range=tv"
               ",format=yuv444p")
    # x/y keep the anchor's FRACTION of the frame fixed: crop origin = fraction × (in − in/zoom).
    zoom = (f"zoompan=z=1+{PUSH_IN_ZOOM - 1.0:.4f}*on/{PUSH_IN_FRAMES - 1}"
            f":x=(iw-iw/zoom)*{ax}/{w}:y=(ih-ih/zoom)*{ay}/{h}"
            f":d={zoom_frames}:s={w}x{h}:fps={FPS}")
    to_420 = ("setsar=1,scale=flags=bicubic+accurate_rnd+full_chroma_int+bitexact"
              ":in_color_matrix=bt709:in_range=tv:out_color_matrix=bt709:out_range=tv,format=yuv420p")
    hold = f"tpad=stop_mode=clone:stop={count - zoom_frames}"
    return ",".join((upscale, zoom, to_420, hold))


def start_frames(segments: Sequence[Segment]) -> List[int]:
    """Each segment's start frame on the FPS grid, plus the total frame count (len(segments) + 1 values) — the frames
    `build_argv` starts each card's crossfade on (ValueError for a timeline it would refuse). PURE."""
    return _check_segments(segments)


def entrance_name(k: int) -> str:
    """The file name of the entrance's frame `k` (ENTRANCE_PATTERN filled in)."""
    if isinstance(k, bool) or not isinstance(k, int) or k < 0 or k > 999:
        raise ValueError(f"entrance frame index must be an int in [0, 999], got {k!r}")
    return ENTRANCE_PATTERN % k


def _walker_top(walker_top: Optional[int]) -> int:
    """The walker overlay's top y (2026-12-10, walker3: raised for the big first flight, `walker.frame_top`): None =
    the strip's own top; else an int from the content area's top (look.VIDEO_FRAME.area[1]) to the strip's top.
    ValueError otherwise (it decides where ffmpeg puts the frames: never a guess)."""
    from marketing import look, walker as walker_mod

    if walker_top is None:
        return walker_mod.STRIP[1]
    if (isinstance(walker_top, bool) or not isinstance(walker_top, int)
            or not look.VIDEO_FRAME.area[1] <= walker_top <= walker_mod.STRIP[1]):
        raise ValueError(f"walker_top must be an int from {look.VIDEO_FRAME.area[1]} to {walker_mod.STRIP[1]}, "
                         f"got {walker_top!r}")
    return walker_top


def build_argv(*, ffmpeg: str, card_files: Sequence[str], segments: Sequence[Segment],
               audio_file: str, ass_file: str, fonts_dir: str, out_file: str,
               threads: int, push_in: bool = False, entrance_frames: int = 0,
               sfx_file: Optional[str] = None, walker_frames: int = 0, walker_top: Optional[int] = None) -> List[str]:
    """The ONE ffmpeg command for the video. PURE and deterministic.

    `card_files[i]` is the PNG shown in `segments[i]` (parallel lists; one `-i` per segment, so a
    card used twice is simply decoded twice). All file arguments are names RELATIVE to the
    directory ffmpeg runs in (`run_ffmpeg(cwd=…)`). `push_in` (Batch 2) zooms the FIRST segment's
    card (`push_in_filters`) — every other stream, and the whole filtergraph without it, is the
    drop-1 one. ValueError on any contract breach: a name outside the allow-list, a
    non-contiguous timeline, a segment under one frame, a non-first segment shorter than its
    fade-in, a bad thread count, a `push_in` that is not a bool, or an output that is also an input.

    2026-12-05 (v4): `entrance_frames` > 0 — the first segment's stream is the ENTRANCE: ENTRANCE_PATTERN's frames
    0 … entrance_frames − 1 (motion.py; they carry the push-in themselves, so `push_in` must be False), then the last
    one held (`tpad=stop_mode=clone`) for the rest of the segment; card_files[0] is not an input then. `sfx_file` — the
    SFX bed (sfx.py, a WAV) mixed under the narration (`amix`, normalize=0: the narration keeps its level; duration
    first: the padded narration's). Neither given: the v3 argv, byte for byte."""
    if not isinstance(ffmpeg, str) or not ffmpeg:
        raise ValueError("ffmpeg must be the executable's path")
    if isinstance(threads, bool) or not isinstance(threads, int) or threads < 1:
        raise ValueError(f"threads must be an int >= 1, got {threads!r}")
    if not isinstance(push_in, bool):
        raise ValueError(f"push_in must be a bool, got {push_in!r}")
    if isinstance(entrance_frames, bool) or not isinstance(entrance_frames, int) or entrance_frames < 0:
        raise ValueError(f"entrance_frames must be an int >= 0, got {entrance_frames!r}")
    if entrance_frames and push_in:
        raise ValueError("entrance_frames carry the push-in themselves: push_in must be False beside them")
    if isinstance(walker_frames, bool) or not isinstance(walker_frames, int) or walker_frames < 0:
        raise ValueError(f"walker_frames must be an int >= 0, got {walker_frames!r}")
    _walker_top(walker_top)
    if len(card_files) != len(segments):
        raise ValueError(f"{len(card_files)} card files for {len(segments)} segments "
                         f"(card_files[i] is segment i's card)")
    cards = [_check_name(f"card_files[{i}]", c) for i, c in enumerate(card_files)]
    audio = _check_name("audio_file", audio_file)
    ass = _check_name("ass_file", ass_file)
    fonts = _check_name("fonts_dir", fonts_dir)
    out = _check_name("out_file", out_file)
    sfx = None if sfx_file is None else _check_name("sfx_file", sfx_file)
    if out in set(cards) | {audio, ass} | ({sfx} if sfx else set()):
        raise ValueError(f"out_file {out!r} is also an input")
    frames = _check_segments(segments)
    n = len(segments)
    total = segments[-1].end

    chains: List[str] = []
    for i in range(n):
        own = frames[i + 1] - frames[i]
        count = own + (XFADE_FRAMES if i + 1 < n else 0)
        if i == 0 and entrance_frames:
            if entrance_frames > count:
                raise ValueError(f"{entrance_frames} entrance frames for a {count}-frame first stream")
            body = f"{_PREP},tpad=stop_mode=clone:stop={count - entrance_frames}"
        elif i == 0 and push_in:
            body = push_in_filters(count)
        else:
            body = f"{_PREP},loop=loop={count - 1}:size=1:start=0"
        chains.append(f"[{i}:v]{body},setpts=N/({FPS}*TB),fps={FPS}[v{i}]")
    acc = "v0"
    for i in range(1, n):
        chains.append(f"[{acc}][v{i}]xfade=transition=fade:duration={_fmt(XFADE_SECONDS)}"
                      f":offset={_fmt(frames[i] / FPS)}[x{i}]")
        acc = f"x{i}"
    if walker_frames:
        # 2026-12-10: the WALKER (walker.py) — its RGBA strip overlaid after the cross-fades and BEFORE the captions
        # (a caption is always on top); its last frame passes through (eof_action=pass)
        from marketing import walker as walker_mod

        wi = n + 1 + (1 if sfx is not None else 0)
        chains.append(f"[{wi}:v]format=rgba,setpts=N/({FPS}*TB)[wk]")
        chains.append(f"[{acc}][wk]overlay=x={walker_mod.STRIP[0]}:y={_walker_top(walker_top)}:eof_action=pass[wv]")
        acc = "wv"
    chains.append(f"[{acc}]ass=filename={ass}:fontsdir={fonts}[vout]")
    if sfx is None:
        chains.append(f"[{n}:a]apad=whole_dur={_fmt(total)}[aout]")
    else:
        chains.append(f"[{n}:a]apad=whole_dur={_fmt(total)}[anar]")
        chains.append(f"[anar][{n + 1}:a]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[aout]")

    argv = [ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-loglevel", "error", "-y",
            "-filter_complex_threads", str(threads)]
    for i, card in enumerate(cards):
        if i == 0 and entrance_frames:
            argv += ["-framerate", str(FPS), "-start_number", "0", "-i", ENTRANCE_PATTERN]
        else:
            argv += ["-framerate", str(FPS), "-i", card]
    argv += ["-i", audio]
    if sfx is not None:
        argv += ["-i", sfx]
    if walker_frames:
        from marketing import walker as walker_mod

        argv += ["-framerate", str(FPS), "-start_number", "0", "-i", walker_mod.PATTERN]
    argv += ["-filter_complex", ";".join(chains),
             "-map", "[vout]", "-map", "[aout]",
             "-c:v", "libx264", "-profile:v", "high", "-preset", "veryfast", "-crf", "20",
             "-bf", "3", "-pix_fmt", "yuv420p", "-r", str(FPS), "-g", str(2 * FPS),
             "-sc_threshold", "0",
             "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
             "-color_range", "tv",
             "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
             "-threads", str(threads),
             "-t", _fmt(total),
             "-map_metadata", "-1", "-metadata", f"comment={VIDEO_RENDER_VERSION}",
             "-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact",
             "-movflags", "+faststart", "-use_editlist", "0",
             "-f", "mp4", out]
    return argv


def threads_for(cpu_quota: Optional[int]) -> int:
    """x264 threads for a CPU quota (whole CPUs): the quota, capped at MAX_THREADS; DEFAULT_THREADS
    when unknown. The result is part of the reuse key — x264's bytes depend on it."""
    if isinstance(cpu_quota, bool) or not isinstance(cpu_quota, int) or cpu_quota < 1:
        return DEFAULT_THREADS
    return min(cpu_quota, MAX_THREADS)


def worst_case_seconds(upload_timeout: float) -> float:
    """The longest the rendered stage can run: the narration download, card rendering, the
    narration pre-probe, the ffmpeg run, the output probe and one signed-upload PUT (the worker's
    timeout, passed in — this module never imports main.py). tests/test_marketing_worker.py pins
    it inside STAGE_START_MARGIN_SECONDS."""
    return (RENDER_TIMEOUT_SECONDS + 2 * PROBE_TIMEOUT_SECONDS + DOWNLOAD_TIMEOUT_SECONDS
            + float(upload_timeout) + CARD_RENDER_SECONDS)


# ── ffprobe (parse + gate: pure) ──────────────────────────────────────────────


@dataclass
class ProbeResult:
    width: Optional[int] = None
    height: Optional[int] = None
    pix_fmt: Optional[str] = None
    video_codec: Optional[str] = None
    profile: Optional[str] = None
    r_frame_rate: Optional[str] = None
    avg_frame_rate: Optional[str] = None
    audio_codec: Optional[str] = None
    sample_rate: Optional[int] = None
    channels: Optional[int] = None
    duration: Optional[float] = None
    size: Optional[int] = None


def probe_argv(ffprobe: str, path: str) -> List[str]:
    return [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
            "-i", path]


def _as_int(v: Any) -> Optional[int]:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if math.isfinite(v) and v == int(v) else None
    if isinstance(v, str):
        try:
            return int(v.strip())
        except ValueError:
            return None
    return None


def _as_float(v: Any) -> Optional[float]:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _as_str(v: Any) -> Optional[str]:
    return v if isinstance(v, str) and v else None


def parse_ffprobe(payload: Any) -> ProbeResult:
    """`ffprobe -print_format json -show_format -show_streams` → ProbeResult. Tolerant: a missing
    stream, section or field is None, never a KeyError (the gate reports it). The first video
    stream that is not cover art, and the first audio stream, are read."""
    payload = payload if isinstance(payload, dict) else {}
    raw_streams = payload.get("streams")
    streams = [s for s in raw_streams if isinstance(s, dict)] if isinstance(raw_streams, list) else []
    fmt = payload.get("format") if isinstance(payload.get("format"), dict) else {}

    def first(kind: str) -> Dict[str, Any]:
        for s in streams:
            disp = s.get("disposition") if isinstance(s.get("disposition"), dict) else {}
            if s.get("codec_type") == kind and not disp.get("attached_pic"):
                return s
        return {}

    v, a = first("video"), first("audio")
    duration = _as_float(fmt.get("duration"))
    if duration is None:
        known = [d for d in (_as_float(s.get("duration")) for s in (v, a) if s) if d is not None]
        duration = max(known) if known else None
    return ProbeResult(
        width=_as_int(v.get("width")), height=_as_int(v.get("height")),
        pix_fmt=_as_str(v.get("pix_fmt")), video_codec=_as_str(v.get("codec_name")),
        profile=_as_str(v.get("profile")), r_frame_rate=_as_str(v.get("r_frame_rate")),
        avg_frame_rate=_as_str(v.get("avg_frame_rate")), audio_codec=_as_str(a.get("codec_name")),
        sample_rate=_as_int(a.get("sample_rate")), channels=_as_int(a.get("channels")),
        duration=duration, size=_as_int(fmt.get("size")),
    )


def _rate(text: Optional[str]) -> Optional[Fraction]:
    if not text:
        return None
    try:
        num, _, den = text.partition("/")
        r = Fraction(int(num), int(den or "1"))
    except (ValueError, ZeroDivisionError):
        return None
    return r


def check_probe(p: ProbeResult, *, expected_seconds: float, max_seconds: float, max_bytes: int) -> None:
    """The output gate. RenderRejected listing EVERY problem (so one log line says all of it).
    A cap that is not a positive finite number is itself a problem (a NaN cap would otherwise
    compare False and wave everything through)."""
    problems: List[str] = []
    for label, cap in (("expected_seconds", expected_seconds), ("max_seconds", max_seconds),
                       ("max_bytes", max_bytes)):
        if (isinstance(cap, bool) or not isinstance(cap, (int, float)) or not math.isfinite(cap)
                or cap <= 0):
            problems.append(f"invalid {label} {cap!r}")
    if problems:
        raise RenderRejected("; ".join(problems))
    if p.video_codec is None and p.width is None:
        problems.append("no video stream")
    else:
        if (p.width, p.height) != SIZE:
            problems.append(f"size {p.width}x{p.height} != {SIZE[0]}x{SIZE[1]}")
        if p.pix_fmt != "yuv420p":
            problems.append(f"pix_fmt {p.pix_fmt} != yuv420p")
        if p.video_codec != "h264":
            problems.append(f"video codec {p.video_codec} != h264")
        if p.profile != "High":
            problems.append(f"h264 profile {p.profile} != High")
        for label, text in (("r_frame_rate", p.r_frame_rate), ("avg_frame_rate", p.avg_frame_rate)):
            if _rate(text) != FPS:
                problems.append(f"{label} {text} != {FPS}/1 (constant frame rate required)")
    if p.audio_codec is None:
        problems.append("no audio stream")
    else:
        if p.audio_codec != "aac":
            problems.append(f"audio codec {p.audio_codec} != aac")
        if p.sample_rate != 48000:
            problems.append(f"sample rate {p.sample_rate} != 48000")
        if p.channels != 2:
            problems.append(f"channels {p.channels} != 2")
    if p.duration is None:
        problems.append("no duration")
    else:
        if abs(p.duration - expected_seconds) > DURATION_TOLERANCE_SECONDS:
            problems.append(f"duration {p.duration:.3f}s is not the expected {expected_seconds:.3f}s "
                            f"(±{DURATION_TOLERANCE_SECONDS}s) — a cut tail or a runaway stream")
        if p.duration > max_seconds + CONTAINER_SLACK_SECONDS:
            problems.append(f"duration {p.duration:.3f}s is over the {max_seconds:.3f}s cap")
    if p.size is None or p.size <= 0:
        problems.append(f"size {p.size} bytes")
    elif p.size > max_bytes:
        problems.append(f"size {p.size} bytes is over the {max_bytes}-byte cap")
    if problems:
        raise RenderRejected("; ".join(problems))


def moov_before_mdat(path: str) -> bool:
    """Walk the TOP-LEVEL MP4 boxes (header reads only — never the whole file): True iff a
    complete `moov` box comes before an `mdat` box. Any malformed or truncated structure (a box
    size < its header, a box running past EOF, an unreadable file) is False, never an exception."""
    try:
        total = os.path.getsize(path)
        with open(path, "rb") as f:
            pos, seen_moov = 0, False
            for _ in range(_MAX_BOXES):
                if pos + 8 > total:
                    return False
                f.seek(pos)
                head = f.read(8)
                if len(head) < 8:
                    return False
                size, kind = struct.unpack(">I4s", head)
                header = 8
                if size == 1:
                    ext = f.read(8)
                    if len(ext) < 8:
                        return False
                    size = struct.unpack(">Q", ext)[0]
                    header = 16
                elif size == 0:
                    size = total - pos
                if size < header or pos + size > total:
                    return False
                if kind == b"mdat":
                    return seen_moov
                if kind == b"moov":
                    seen_moov = True
                pos += size
            return False
    except OSError:
        return False


# ── running ffmpeg / ffprobe ──────────────────────────────────────────────────


def _stderr_tail(fh: Any, limit: int = 600) -> str:
    try:
        fh.flush()
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - 4096))
        text = fh.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""
    return text.strip()[-limit:]


def run_ffmpeg(argv: Sequence[str], *, cwd: str, timeout: float = RENDER_TIMEOUT_SECONDS,
               heartbeat: Optional[Callable[[], None]] = None, run_id: str = "?") -> None:
    """Run ffmpeg in `cwd`; heartbeat every HEARTBEAT_SECONDS while it works. stderr goes to a
    temporary FILE (a pipe nobody drains can deadlock a chatty child). Typed failures carry the
    run id and the stderr tail: RenderTimeout (killed at `timeout`), RenderOOM (exit -9 / 137),
    RenderFailed (could not start, or any other non-zero exit). A failing heartbeat is logged and
    the render goes on; the child never outlives this call."""
    if not argv:
        raise ValueError("empty argv")
    t0 = _monotonic()
    logger.info("render ffmpeg START run_id=%s args=%d timeout=%.0fs", run_id, len(argv), timeout)
    logger.debug("render ffmpeg argv run_id=%s: %s", run_id, list(argv))
    with tempfile.TemporaryFile() as err:
        try:
            proc = _popen(list(argv), cwd=cwd, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=err)
        except OSError as e:
            raise RenderFailed(f"run {run_id}: could not start ffmpeg: {type(e).__name__}: {e}") from e
        timed_out = False
        try:
            last_beat = t0
            while True:
                # The child's own state FIRST: a heartbeat can block (a slow backend), and a
                # render that finished during it used to be reported as a timeout and thrown
                # away (review 2026-09-29).
                if proc.poll() is not None:
                    break
                remaining = timeout - (_monotonic() - t0)
                if remaining <= 0:
                    timed_out = True
                    break
                try:
                    proc.wait(timeout=min(_POLL_SECONDS, remaining))
                    break
                except subprocess.TimeoutExpired:
                    pass
                now = _monotonic()
                if heartbeat is not None and now - last_beat >= HEARTBEAT_SECONDS:
                    last_beat = now
                    try:
                        heartbeat()
                    except Exception as e:  # noqa: BLE001 — a missed beat must not kill the render
                        logger.warning("render heartbeat failed run_id=%s: %s: %s",
                                       run_id, type(e).__name__, e)
        finally:
            if proc.poll() is None:            # timed out, or interrupted by a BaseException
                proc.kill()
                proc.wait()
        rc = proc.returncode
        tail = _stderr_tail(err)
    wall = _monotonic() - t0
    if timed_out:
        logger.error("render ffmpeg TIMEOUT run_id=%s after %.0fs: %s", run_id, wall, tail)
        raise RenderTimeout(f"run {run_id}: ffmpeg timed out after {timeout:.0f}s and was killed: {tail}")
    if rc in (-9, 137):
        logger.error("render ffmpeg KILLED run_id=%s exit=%s wall=%.1fs: %s", run_id, rc, wall, tail)
        raise RenderOOM(f"run {run_id}: ffmpeg was killed (exit {rc}) — the memory limit? {tail}")
    if rc != 0:
        logger.error("render ffmpeg FAILED run_id=%s exit=%s wall=%.1fs: %s", run_id, rc, wall, tail)
        raise RenderFailed(f"run {run_id}: ffmpeg exited {rc}: {tail}")
    logger.info("render ffmpeg DONE run_id=%s wall=%.1fs", run_id, wall)


def _probe(ffprobe: str, path: str, *, cwd: str, run_id: str,
           timeout: float = PROBE_TIMEOUT_SECONDS) -> ProbeResult:
    return parse_ffprobe(_probe_payload(ffprobe, path, cwd=cwd, run_id=run_id, timeout=timeout))


def _probe_payload(ffprobe: str, path: str, *, cwd: str, run_id: str,
                   timeout: float = PROBE_TIMEOUT_SECONDS) -> Any:
    try:
        res = subprocess.run(probe_argv(ffprobe, path), cwd=cwd, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RenderFailed(f"run {run_id}: ffprobe timed out after {timeout:.0f}s "
                           f"on {path}") from None
    except OSError as e:
        raise RenderFailed(f"run {run_id}: could not start ffprobe: {type(e).__name__}: {e}") from e
    if res.returncode != 0:
        raise RenderFailed(f"run {run_id}: ffprobe exited {res.returncode} on {path}: "
                           f"{(res.stderr or '').strip()[-300:]}")
    try:
        payload = json.loads(res.stdout or "")
    except ValueError as e:
        raise RenderFailed(f"run {run_id}: ffprobe printed no JSON for {path}: {e}") from e
    return payload


def _tool(name: str, given: Optional[str], run_id: str) -> str:
    exe = given or shutil.which(name)
    if not exe or not (os.path.isfile(exe) and os.access(exe, os.X_OK)):
        raise RenderFailed(f"run {run_id}: {name} not found ({given or 'not on PATH'})")
    return exe


def _png_size(path: str) -> Optional[Tuple[int, int]]:
    """(width, height) from a PNG's IHDR, or None when the file is not a PNG."""
    try:
        with open(path, "rb") as f:
            head = f.read(24)
    except OSError:
        return None
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", head[16:24])


def render_video(*, workdir: str, card_files: Sequence[str], segments: Sequence[Segment],
                 audio_file: str, ass_file: str, fonts_dir: str, out_file: str = "video.mp4",
                 threads: int, ffmpeg: Optional[str] = None, ffprobe: Optional[str] = None,
                 heartbeat: Optional[Callable[[], None]] = None, run_id: str = "?",
                 max_seconds: float, max_bytes: int = DEFAULT_MAX_BYTES,
                 push_in: bool = False, timeout: float = RENDER_TIMEOUT_SECONDS,
                 narration_seconds: Optional[float] = None, entrance_frames: int = 0,
                 sfx_file: Optional[str] = None, walker_frames: int = 0,
                 walker_top: Optional[int] = None) -> Tuple[bytes, ProbeResult]:
    """Render, probe, gate; return (mp4 bytes, probe). Every file name is relative to `workdir`.

    Before ffmpeg runs: the tools exist, every input is there (each card a 1080×1920 PNG, the
    fonts dir holds a font — libass would otherwise fall back to a system face without a word),
    and the narration's probed length matches the timeline (it must end where the last segment —
    the disclaimer card — begins, ± DURATION_TOLERANCE_SECONDS). After: the ffprobe gate
    (expected duration = segments[-1].end) and moov-before-mdat, else RenderRejected.
    `push_in` (Batch 2) zooms the first segment's card (`build_argv`). `timeout` bounds the ffmpeg
    run (RenderTimeout past it): RENDER_TIMEOUT_SECONDS, or less for a push-in fallback that shares
    one budget with the failed render before it (render.py). ValueError (from build_argv, or a
    `timeout` that is not a positive finite number) means the caller broke the contract.

    news-v26: `narration_seconds` — the narration's length D, given whenever the end card starts BEFORE it (the
    store line spoken over the end card, `timeline(end_line=)`): the probe is then compared with D, never with the last
    segment's start. None (every video before news-v26): the last segment starts at D, as before.

    2026-12-05: `entrance_frames` / `sfx_file` as in `build_argv`; each entrance frame must be there as a 1080×1920 PNG
    and the one after the last must NOT (image2 would read it), the SFX bed a file."""
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout)
            or timeout <= 0):
        raise ValueError(f"timeout must be a positive number of seconds, got {timeout!r}")
    t0 = _monotonic()
    ffmpeg_exe = _tool("ffmpeg", ffmpeg, run_id)
    ffprobe_exe = _tool("ffprobe", ffprobe, run_id)
    argv = build_argv(ffmpeg=ffmpeg_exe, card_files=card_files, segments=segments,
                      audio_file=audio_file, ass_file=ass_file, fonts_dir=fonts_dir,
                      out_file=out_file, threads=threads, push_in=push_in, entrance_frames=entrance_frames,
                      sfx_file=sfx_file, walker_frames=walker_frames, walker_top=walker_top)

    def at(name: str) -> str:
        return os.path.join(workdir, name)

    pictures = sorted(set(card_files[1:] if entrance_frames else card_files))
    pictures += [entrance_name(k) for k in range(entrance_frames)]
    if entrance_frames and os.path.exists(at(entrance_name(entrance_frames))):
        raise RenderFailed(f"run {run_id}: a stray {entrance_name(entrance_frames)} would join the entrance")
    for name in pictures:
        dims = _png_size(at(name))
        if dims is None:
            raise RenderFailed(f"run {run_id}: card {name} is missing or not a PNG")
        if dims != SIZE:
            raise RenderFailed(f"run {run_id}: card {name} is {dims[0]}x{dims[1]}, "
                               f"not {SIZE[0]}x{SIZE[1]}")
    if walker_frames:
        from marketing import walker as walker_mod

        wsize = (walker_mod.STRIP[2] - walker_mod.STRIP[0], walker_mod.STRIP[3] - _walker_top(walker_top))
        for k in (0, walker_frames - 1):
            dims = _png_size(at(walker_mod.PATTERN % k))
            if dims != wsize:
                raise RenderFailed(f"run {run_id}: walker frame {walker_mod.PATTERN % k} is {dims}, not {wsize}")
        if os.path.exists(at(walker_mod.PATTERN % walker_frames)):
            raise RenderFailed(f"run {run_id}: a stray {walker_mod.PATTERN % walker_frames} would join the walker")
    for label, name in (("narration", audio_file), ("captions", ass_file)) + ((("sfx", sfx_file),) if sfx_file else ()):
        if not os.path.isfile(at(name)):
            raise RenderFailed(f"run {run_id}: {label} file {name} is missing")
    try:
        faces = [f for f in os.listdir(at(fonts_dir)) if f.lower().endswith((".ttf", ".otf"))]
    except OSError as e:
        raise RenderFailed(f"run {run_id}: fonts dir {fonts_dir} unreadable: "
                           f"{type(e).__name__}: {e}") from e
    if not faces:
        raise RenderFailed(f"run {run_id}: fonts dir {fonts_dir} holds no .ttf/.otf face")

    narration = _probe(ffprobe_exe, audio_file, cwd=workdir, run_id=run_id)
    speech_end = segments[-1].start if narration_seconds is None else _finite("narration_seconds", narration_seconds)
    if narration.audio_codec is None or narration.duration is None:
        raise RenderFailed(f"run {run_id}: narration {audio_file} has no readable audio stream")
    if abs(narration.duration - speech_end) > DURATION_TOLERANCE_SECONDS:
        raise RenderFailed(f"run {run_id}: narration is {narration.duration:.3f}s but the timeline "
                           f"{'starts the closing card' if narration_seconds is None else 'was built for'} at "
                           f"{speech_end:.3f}s — not this narration's timeline")

    out_path = at(out_file)
    try:
        os.remove(out_path)                   # never probe a stale file from an earlier attempt
    except FileNotFoundError:
        pass
    except OSError as e:
        raise RenderFailed(f"run {run_id}: cannot clear {out_file}: {type(e).__name__}: {e}") from e
    run_ffmpeg(argv, cwd=workdir, timeout=timeout, heartbeat=heartbeat, run_id=run_id)
    if not os.path.isfile(out_path):
        raise RenderFailed(f"run {run_id}: ffmpeg exited 0 but wrote no {out_file}")
    probe = _probe(ffprobe_exe, out_file, cwd=workdir, run_id=run_id)
    probe.size = os.path.getsize(out_path)   # the bytes that will be uploaded are the authority
    expected = segments[-1].end
    try:
        check_probe(probe, expected_seconds=expected, max_seconds=max_seconds, max_bytes=max_bytes)
    except RenderRejected as e:
        logger.error("render REJECTED run_id=%s: %s", run_id, e)
        raise RenderRejected(f"run {run_id}: {e}") from None
    if not moov_before_mdat(out_path):
        logger.error("render REJECTED run_id=%s: moov is not before mdat", run_id)
        raise RenderRejected(f"run {run_id}: moov is not before mdat (faststart failed)")
    with open(out_path, "rb") as f:
        data = f.read()
    logger.info("render video OK run_id=%s duration=%.3fs expected=%.3fs bytes=%d segments=%d "
                "threads=%d push_in=%s entrance=%d sfx=%s wall=%.1fs", run_id, probe.duration or 0.0, expected,
                len(data), len(segments), threads, push_in, entrance_frames, sfx_file is not None,
                _monotonic() - t0)
    return data, probe


# ── the animated Money Map (`mm_animated`, 2026-12-06) ────────────────────────────────────────────────────────────
#
# A SEPARATE encode path, used only when the read-back carries an `mm_anim` block and the animation draws (render.py);
# `build_argv`, `run_ffmpeg`, `render_video` and VIDEO_RENDER_VERSION above are untouched, so every other video's argv
# and bytes are today's (tests/test_marketing_anim_video.py pins it). Ported from the approved mock (`series_a.py`
# `render_video` / `loudnorm_mix` / `measure_mp4`), with the production encode's profile:
#
# * **Frames on a pipe, never on disk**: raw RGB 1080×1920 (6.2 MB a frame, ~1,000 frames) streamed to ffmpeg's stdin
#   by a dedicated WRITER THREAD (`run_ffmpeg_rawvideo`). A blocked `write` (a 64 KB pipe; ffmpeg busy) can never stall
#   the clock: the calling thread keeps `run_ffmpeg`'s poll loop — the child's state first, then the ABSOLUTE deadline,
#   then the heartbeat. A failure is classified by the CHILD's exit, never by the writer's broken pipe: killed at the
#   deadline → RenderTimeout; exit −9/137 → RenderOOM; any other non-zero → RenderFailed; exit 0 but a frame not
#   delivered → RenderFailed. The frame generator's own exception (`AnimRefused`, a Pillow error) kills ffmpeg and is
#   re-raised with its type. Frame drawing runs in the writer, so it counts against the same deadline.
# * **Captions with libass** (`ass=`, the same filter as `build_argv`; never `subtitles=`) from `captions.build_ass_anim`.
# * **-g 300** (ANIM_GOP_FRAMES): a 10 s GOP — the mock measured a visible 2 s keyframe pulse on the panels' hard
#   edges at today's -g 60. Bit-exact flags, BT.709, `comment=ANIM_VIDEO_VERSION`, faststart, no edit list: as today.
# * **Loudness** (SPEC §10): the narration (+ the SFX bed, `amix` normalize=0, when `sfx` played) through a TWO-PASS
#   `loudnorm` at I −14 LUFS / TP −1.5 dBTP / LRA 11 (pass 1 measures, pass 2 applies linearly) into the WAV the encode
#   maps; then the TRUE PEAK is measured on the DELIVERED MP4 (`ebur128=peak=true`): above LOUDNESS_TP_LIMIT (−1.0 dBTP)
#   the audio is redone LOUDNESS_REDO_DB (0.4 dB) lower and remuxed with the video copied (`-c:v copy`), at most
#   LOUDNESS_MAX_TRIES files in all; still over → LoudnessFailed, and no file over the limit is ever returned (the mock
#   kept one). `loudnorm`'s JSON and `ebur128`'s Summary print at log level INFO, which the `-loglevel error` runner
#   cannot see: `run_ffmpeg_capture` runs those and returns the whole stderr.
# * Every subprocess gets what is left of ONE absolute deadline (render.py's animation share of the 300 s ffmpeg budget).

#: Written into an animated MP4's `comment` (and so its bytes); render.py puts the animation's own token
#: (anim_money_map.ANIM_RENDER_VERSION) into the reuse key. Bump on ANY change to the anim argv, loudness or mux.
ANIM_VIDEO_VERSION = "x264-high-crf20-bf3-g300-bt709/aac160k-48k/ln14tp15/sfx2/anim2"
#: The animated encode's keyframe interval (frames): 10 s.
ANIM_GOP_FRAMES = 300
#: The animation holds its end card at least this long after the store line's last word (today's
#: END_CARD_HOLD_SECONDS, 1.5, is untouched).
ANIM_END_HOLD_SECONDS = 1.0
#: The animated video's longest allowed length (≤ 34 s of content + container slack — SPEC §2).
ANIM_MAX_SECONDS = 34.5
#: The ffmpeg filters the anim argvs use that the static render's (main.RENDER_FILTERS) do not: the worker's preflight
#: reports a missing one separately (an ffmpeg without them can still render today's video). Pinned by the VR-1-style
#: test that parses every anim filtergraph.
ANIM_FILTERS = ("aresample", "loudnorm", "ebur128", "volume")
LOUDNESS_I = -14.0
LOUDNESS_TP = -1.5
LOUDNESS_LRA = 11
#: The delivered MP4's true peak must be at most this (dBTP).
LOUDNESS_TP_LIMIT = -1.0
#: Each redo lowers the audio this much more (dB).
LOUDNESS_REDO_DB = 0.4
#: The encode's own file plus at most two remuxes.
LOUDNESS_MAX_TRIES = 3
#: `run_ffmpeg_capture` returns at most this much of the END of stderr (the JSON / Summary come last).
CAPTURE_MAX_BYTES = 1 << 20
#: One raw RGB frame.
FRAME_BYTES = SIZE[0] * SIZE[1] * 3
#: How long the runner waits for the writer thread once ffmpeg is gone (it unblocks on the broken pipe at once; a
#: frame being DRAWN finishes first).
_WRITER_JOIN_SECONDS = 10.0
#: `loudnorm` pass 1's JSON keys that pass 2 takes back, in its option names.
_LOUDNORM_MEASURED = (("input_i", "measured_I"), ("input_tp", "measured_TP"), ("input_lra", "measured_LRA"),
                      ("input_thresh", "measured_thresh"), ("target_offset", "offset"))


class LoudnessFailed(RuntimeError):
    """The animated video's loudness could not be measured or brought under LOUDNESS_TP_LIMIT (render.py falls back to
    today's static video, reason `loudness`). NOT a RenderFailed: the fallback reason must not read `render_failed`."""


@dataclass(frozen=True)
class AnimEncodeStats:
    frames: int
    encode_s: float
    lufs: float
    true_peak: float
    tries: int
    gain_db: float
    loudnorm_type: str


def _left(deadline: float, run_id: str, what: str) -> float:
    """Seconds left before the absolute `deadline`; RenderTimeout when none are."""
    remaining = deadline - _monotonic()
    if remaining <= 0:
        logger.error("render anim TIMEOUT run_id=%s before %s (%.1fs past the deadline)", run_id, what, -remaining)
        raise RenderTimeout(f"run {run_id}: the animation's deadline passed before {what}")
    return remaining


def _check_total(total: Any) -> float:
    t = _finite("total", total)
    if t <= 0:
        raise ValueError(f"total must be > 0, got {t}")
    return t


def _anim_head(ffmpeg: str, threads: int, *, capture: bool) -> List[str]:
    if not isinstance(ffmpeg, str) or not ffmpeg:
        raise ValueError("ffmpeg must be the executable's path")
    if isinstance(threads, bool) or not isinstance(threads, int) or threads < 1:
        raise ValueError(f"threads must be an int >= 1, got {threads!r}")
    return [ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-loglevel", "info" if capture else "error", "-y",
            "-filter_complex_threads", str(threads)]


def _measured_args(measured: Mapping[str, Any]) -> str:
    """Pass 1's measurements as pass 2's options, each a finite number written with two decimals (so nothing from
    ffmpeg's output ever reaches the filtergraph as text)."""
    parts = []
    for key, option in _LOUDNORM_MEASURED:
        try:
            v = float(measured[key])
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"loudnorm measurement {key!r} unreadable: {measured.get(key)!r}") from e
        if not math.isfinite(v):
            raise ValueError(f"loudnorm measurement {key!r} is {v} (silent audio?)")
        parts.append(f"{option}={v:.2f}")
    return ":".join(parts)


def loudnorm_argv(*, ffmpeg: str, narration_file: str, total: float, threads: int,
                  bed_file: Optional[str] = None, measured: Optional[Mapping[str, Any]] = None,
                  out_file: Optional[str] = None) -> List[str]:
    """PURE. The narration (resampled to 48 kHz, padded to `total`) mixed with the SFX bed when one is given (`amix`,
    normalize=0 — `build_argv`'s mix), then `loudnorm` at LOUDNESS_I / LOUDNESS_TP / LOUDNESS_LRA with its JSON report.
    PASS 1 (`measured` None, `out_file` None): measures, writes nothing (`-f null`). PASS 2 (`measured` = pass 1's
    report, `out_file` a .wav name): applies it LINEARLY and writes 16-bit 48 kHz stereo PCM lasting `total`. Both run
    at log level INFO (the report is an INFO line) through `run_ffmpeg_capture`."""
    if (measured is None) != (out_file is None):
        raise ValueError("pass 1 takes neither measured nor out_file; pass 2 takes both")
    tot = _fmt(_check_total(total))
    narr = _check_name("narration_file", narration_file)
    bed = None if bed_file is None else _check_name("bed_file", bed_file)
    out = None if out_file is None else _check_name("out_file", out_file)
    if out is not None and out in {narr, bed}:
        raise ValueError(f"out_file {out!r} is also an input")
    ln = f"loudnorm=I={LOUDNESS_I:g}:TP={LOUDNESS_TP:g}:LRA={LOUDNESS_LRA:g}"
    if measured is not None:
        ln += ":" + _measured_args(measured) + ":linear=true"
    ln += ":print_format=json"
    chains = [f"[0:a]aresample=48000,apad=whole_dur={tot}" + ("[anar]" if bed else f",{ln}[aout]")]
    if bed:
        chains.append(f"[anar][1:a]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,{ln}[aout]")
    argv = _anim_head(ffmpeg, threads, capture=True) + ["-i", narr]
    if bed:
        argv += ["-i", bed]
    argv += ["-filter_complex", ";".join(chains), "-map", "[aout]", "-ar", "48000", "-ac", "2", "-t", tot]
    if out is None:
        return argv + ["-f", "null", "-"]
    return argv + ["-c:a", "pcm_s16le", "-fflags", "+bitexact", "-flags:a", "+bitexact", "-f", "wav", out]


def build_anim_argv(*, ffmpeg: str, audio_file: str, ass_file: str, fonts_dir: str, out_file: str,
                    threads: int, frames: int) -> List[str]:
    """PURE. The animated video's ONE encode: `frames` raw RGB 1080×1920 frames at 30 fps on stdin, converted to BT.709
    limited-range 4:2:0 by `build_argv`'s bit-exact scaler, the captions burned by libass (`ass=`), the loudness-
    normalised WAV (`loudnorm_argv` pass 2) padded to the same length; today's x264/AAC profile with a 300-frame GOP
    and the ANIM_VIDEO_VERSION comment. Separate from `build_argv`, which never changes for it."""
    if isinstance(frames, bool) or not isinstance(frames, int) or frames < 1:
        raise ValueError(f"frames must be an int >= 1, got {frames!r}")
    audio = _check_name("audio_file", audio_file)
    ass = _check_name("ass_file", ass_file)
    fonts = _check_name("fonts_dir", fonts_dir)
    out = _check_name("out_file", out_file)
    if out in {audio, ass}:
        raise ValueError(f"out_file {out!r} is also an input")
    tot = _fmt(frames / FPS)
    graph = ";".join([f"[0:v]{_PREP},ass=filename={ass}:fontsdir={fonts}[vout]",
                      f"[1:a]apad=whole_dur={tot}[aout]"])
    return _anim_head(ffmpeg, threads, capture=False) + [
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", f"{SIZE[0]}x{SIZE[1]}", "-framerate", str(FPS),
        "-i", "pipe:0", "-i", audio,
        "-filter_complex", graph, "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-profile:v", "high", "-preset", "veryfast", "-crf", "20",
        "-bf", "3", "-pix_fmt", "yuv420p", "-r", str(FPS), "-g", str(ANIM_GOP_FRAMES),
        "-sc_threshold", "0",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
        "-threads", str(threads),
        "-t", tot,
        "-map_metadata", "-1", "-metadata", f"comment={ANIM_VIDEO_VERSION}",
        "-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact",
        "-movflags", "+faststart", "-use_editlist", "0",
        "-f", "mp4", out]


def remux_argv(*, ffmpeg: str, video_file: str, audio_file: str, gain_db: float, out_file: str,
               threads: int, total: float, video_offset: float) -> List[str]:
    """PURE. A loudness redo: the encoded video COPIED from `video_file` (never re-encoded), the WAV `gain_db` (< 0)
    quieter re-encoded to AAC, the same container flags and comment as `build_anim_argv`.

    `video_offset` is the encoded video's FIRST presentation time (its B-frame delay, 2 frames): the copied stream is
    read that much EARLIER (`-itsoffset`) so its first DTS is again the earliest timestamp in the file, as in the
    encode — with no edit list the muxer then stretches the AUDIO's first sample, never the video's. Without it the
    new AAC priming (−21.3 ms) is earliest, the video's first frame is stretched, and the file is no longer CFR 30/1
    (measured 2026-12-06: avg_frame_rate 1904640/63529 — the gate refuses it)."""
    g = _finite("gain_db", gain_db)
    if not g < 0:
        raise ValueError(f"gain_db must be negative, got {g}")
    off = _finite("video_offset", video_offset)
    if not 0 <= off < 1:
        raise ValueError(f"video_offset must be in [0, 1) seconds, got {off}")
    tot = _fmt(_check_total(total))
    src = _check_name("video_file", video_file)
    audio = _check_name("audio_file", audio_file)
    out = _check_name("out_file", out_file)
    if out in {src, audio}:
        raise ValueError(f"out_file {out!r} is also an input")
    return _anim_head(ffmpeg, threads, capture=False) + [
        "-itsoffset", f"{-off:.6f}", "-i", src, "-i", audio,
        "-filter_complex", f"[1:a]volume={g:.2f}dB,apad=whole_dur={tot}[aout]",
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
        "-threads", str(threads),
        "-t", tot,
        "-map_metadata", "-1", "-metadata", f"comment={ANIM_VIDEO_VERSION}",
        "-fflags", "+bitexact", "-flags:a", "+bitexact",
        "-movflags", "+faststart", "-use_editlist", "0",
        "-f", "mp4", out]


def ebur128_argv(*, ffmpeg: str, in_file: str, threads: int) -> List[str]:
    """PURE. The delivered file's integrated loudness and TRUE PEAK (`ebur128=peak=true`; the per-100-ms lines moved to
    VERBOSE so only the Summary prints at INFO), through `run_ffmpeg_capture`."""
    src = _check_name("in_file", in_file)
    return _anim_head(ffmpeg, threads, capture=True) + [
        "-i", src, "-filter_complex", "[0:a:0]ebur128=peak=true:framelog=verbose[aout]",
        "-map", "[aout]", "-f", "null", "-"]


def parse_loudnorm(stderr: str) -> Dict[str, Any]:
    """`loudnorm`'s print_format=json report: the LAST {...} block of stderr. LoudnessFailed when there is none or it
    is not a JSON object with every key pass 2 needs."""
    text = stderr if isinstance(stderr, str) else ""
    end = text.rfind("}")
    start = text.rfind("{", 0, end + 1) if end >= 0 else -1
    if start < 0 or end < start:
        raise LoudnessFailed("loudnorm printed no JSON report")
    try:
        report = json.loads(text[start:end + 1])
    except ValueError as e:
        raise LoudnessFailed(f"loudnorm's report is not JSON: {e}") from e
    if not isinstance(report, dict) or any(k not in report for k, _o in _LOUDNORM_MEASURED):
        raise LoudnessFailed(f"loudnorm's report lacks a measurement: {sorted(report) if isinstance(report, dict) else report!r}")
    return report


_EBUR_I = re.compile(r"\bI:\s+(-?(?:[0-9]+(?:\.[0-9]+)?|inf))\s+LUFS")
_EBUR_TP = re.compile(r"True peak:\s+Peak:\s+(-?(?:[0-9]+(?:\.[0-9]+)?|inf))\s+dBFS")


def parse_ebur128(stderr: str) -> Tuple[float, float]:
    """(integrated LUFS, true peak dBTP) from `ebur128`'s LAST Summary. LoudnessFailed when either is missing or not
    finite (silence reads −inf / −70: nothing to deliver)."""
    text = stderr if isinstance(stderr, str) else ""
    at = text.rfind("Summary:")
    if at < 0:
        raise LoudnessFailed("ebur128 printed no Summary")
    tail = text[at:]
    mi, mt = _EBUR_I.search(tail), _EBUR_TP.search(tail)
    if not mi or not mt:
        raise LoudnessFailed("ebur128's Summary lacks the integrated loudness or the true peak")
    i, tp = float(mi.group(1)), float(mt.group(1))
    if not (math.isfinite(i) and math.isfinite(tp)):
        raise LoudnessFailed(f"ebur128 measured I={i} TP={tp}: no audible audio")
    return i, tp


def _supervise(proc: Any, *, deadline: float, heartbeat: Optional[Callable[[], None]], run_id: str) -> bool:
    """`run_ffmpeg`'s poll loop on an ABSOLUTE deadline: the child's state first, then the clock, then the heartbeat.
    True when the deadline passed with the child still running (the caller kills it)."""
    last_beat = _monotonic()
    while True:
        if proc.poll() is not None:
            return False
        remaining = deadline - _monotonic()
        if remaining <= 0:
            return True
        try:
            proc.wait(timeout=min(_POLL_SECONDS, remaining))
            return False
        except subprocess.TimeoutExpired:
            pass
        now = _monotonic()
        if heartbeat is not None and now - last_beat >= HEARTBEAT_SECONDS:
            last_beat = now
            try:
                heartbeat()
            except Exception as e:  # noqa: BLE001 — a missed beat must not kill the render
                logger.warning("render heartbeat failed run_id=%s: %s: %s", run_id, type(e).__name__, e)


def _read_stderr(fh: Any) -> str:
    limit = CAPTURE_MAX_BYTES
    try:
        fh.flush()
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - limit))
        return fh.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""


def _classify(rc: Optional[int], *, timed_out: bool, label: str, run_id: str, wall: float, tail: str) -> None:
    if timed_out:
        logger.error("render %s TIMEOUT run_id=%s after %.0fs: %s", label, run_id, wall, tail)
        raise RenderTimeout(f"run {run_id}: {label} passed the animation's deadline and was killed: {tail}")
    if rc in (-9, 137):
        logger.error("render %s KILLED run_id=%s exit=%s wall=%.1fs: %s", label, run_id, rc, wall, tail)
        raise RenderOOM(f"run {run_id}: {label} was killed (exit {rc}) — the memory limit? {tail}")
    if rc != 0:
        logger.error("render %s FAILED run_id=%s exit=%s wall=%.1fs: %s", label, run_id, rc, wall, tail)
        raise RenderFailed(f"run {run_id}: {label} exited {rc}: {tail}")


def run_ffmpeg_capture(argv: Sequence[str], *, cwd: str, deadline: float,
                       heartbeat: Optional[Callable[[], None]] = None, run_id: str = "?") -> str:
    """Run ffmpeg like `run_ffmpeg` (typed failures, heartbeat, the child never outlives the call) up to the ABSOLUTE
    monotonic `deadline`, and return its WHOLE stderr (the last CAPTURE_MAX_BYTES of it) — for `loudnorm`'s JSON and
    `ebur128`'s Summary, which print at log level INFO (the argv says `-loglevel info -nostats`)."""
    if not argv:
        raise ValueError("empty argv")
    deadline = _finite("deadline", deadline)
    t0 = _monotonic()
    label = "ffmpeg (capture)"
    logger.info("render %s START run_id=%s args=%d left=%.0fs", label, run_id, len(argv), deadline - t0)
    with tempfile.TemporaryFile() as err:
        try:
            proc = _popen(list(argv), cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err)
        except OSError as e:
            raise RenderFailed(f"run {run_id}: could not start ffmpeg: {type(e).__name__}: {e}") from e
        try:
            timed_out = _supervise(proc, deadline=deadline, heartbeat=heartbeat, run_id=run_id)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        rc = proc.returncode
        text = _read_stderr(err)
    wall = _monotonic() - t0
    _classify(rc, timed_out=timed_out, label=label, run_id=run_id, wall=wall, tail=text.strip()[-600:])
    logger.info("render %s DONE run_id=%s wall=%.1fs stderr=%d chars", label, run_id, wall, len(text))
    return text


class _FrameWriter(threading.Thread):
    """Writes the frames to ffmpeg's stdin, then closes it. Records — never raises — what went wrong: the generator's
    own exception or a malformed frame (`frame_error`: ffmpeg is killed at once) and a failed write (`pipe_error`:
    ffmpeg is gone or stopped reading — the CHILD's exit decides what that was)."""

    def __init__(self, proc: Any, frames: Iterable[Any], run_id: str) -> None:
        super().__init__(name=f"anim-frames-{run_id}", daemon=True)
        self.proc, self.frames, self.run_id = proc, frames, run_id
        self.stop = threading.Event()
        self.written = 0
        self.frame_error: Optional[BaseException] = None
        self.pipe_error: Optional[BaseException] = None

    def _kill(self) -> None:
        try:
            if self.proc.poll() is None:
                self.proc.kill()
        except OSError as e:
            logger.warning("render anim writer could not kill ffmpeg run_id=%s: %s: %s", self.run_id,
                           type(e).__name__, e)

    def run(self) -> None:
        stdin = self.proc.stdin
        it: Any = None
        try:
            try:
                it = iter(self.frames)
            except Exception as e:  # noqa: BLE001 — not iterable: re-raised by the runner like a generator failure
                self.frame_error = e
                self._kill()
                return
            while not self.stop.is_set():
                try:
                    frame = next(it)
                except StopIteration:
                    break
                except Exception as e:  # noqa: BLE001 — the generator's failure is re-raised by the runner
                    self.frame_error = e
                    self._kill()
                    return
                if not isinstance(frame, (bytes, bytearray, memoryview)) or len(frame) != FRAME_BYTES:
                    size = len(frame) if isinstance(frame, (bytes, bytearray, memoryview)) else type(frame).__name__
                    self.frame_error = ValueError(f"frame {self.written} is {size}, not {FRAME_BYTES} bytes of RGB")
                    self._kill()
                    return
                try:
                    stdin.write(frame)
                except (OSError, ValueError) as e:     # BrokenPipeError is an OSError
                    self.pipe_error = e
                    return
                self.written += 1
        finally:
            close = getattr(it, "close", None)
            if close is not None:
                try:
                    close()
                except Exception as e:  # noqa: BLE001 — a generator's cleanup must not hide the real outcome
                    logger.warning("render anim frame generator close failed run_id=%s: %s: %s", self.run_id,
                                   type(e).__name__, e)
            try:
                stdin.close()
            except (OSError, ValueError) as e:
                if self.pipe_error is None and self.frame_error is None:
                    self.pipe_error = e


def run_ffmpeg_rawvideo(argv: Sequence[str], frames: Iterable[Any], *, frame_count: int, cwd: str, deadline: float,
                        heartbeat: Optional[Callable[[], None]] = None, run_id: str = "?") -> int:
    """Run the animated encode (`build_anim_argv`), streaming `frames` (each FRAME_BYTES of raw RGB; exactly
    `frame_count` of them) to its stdin from a writer thread, up to the ABSOLUTE monotonic `deadline`. Returns the frames
    written. Failures (see the section header): RenderTimeout / RenderOOM / RenderFailed by the child's exit; the
    generator's own exception re-raised with its type; exit 0 with a frame undelivered (or more frames than
    `frame_count`) → RenderFailed. The child never outlives the call; the writer is joined (bounded)."""
    if not argv:
        raise ValueError("empty argv")
    if isinstance(frame_count, bool) or not isinstance(frame_count, int) or frame_count < 1:
        raise ValueError(f"frame_count must be an int >= 1, got {frame_count!r}")
    deadline = _finite("deadline", deadline)
    t0 = _monotonic()
    label = "ffmpeg (anim encode)"
    logger.info("render %s START run_id=%s frames=%d left=%.0fs", label, run_id, frame_count, deadline - t0)
    logger.debug("render %s argv run_id=%s: %s", label, run_id, list(argv))
    with tempfile.TemporaryFile() as err:
        try:
            proc = _popen(list(argv), cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err)
        except OSError as e:
            raise RenderFailed(f"run {run_id}: could not start ffmpeg: {type(e).__name__}: {e}") from e
        writer = _FrameWriter(proc, frames, run_id)
        timed_out = False
        try:
            writer.start()
            timed_out = _supervise(proc, deadline=deadline, heartbeat=heartbeat, run_id=run_id)
        finally:
            writer.stop.set()
            if proc.poll() is None:            # timed out, or interrupted by a BaseException
                proc.kill()
                proc.wait()
            writer.join(_WRITER_JOIN_SECONDS)
            if writer.is_alive():
                logger.error("render %s run_id=%s: the frame writer is still drawing %.0fs after ffmpeg ended — "
                             "left to stop at its next frame", label, run_id, _WRITER_JOIN_SECONDS)
        rc = proc.returncode
        tail = _stderr_tail(err)
    wall = _monotonic() - t0
    if not timed_out and writer.frame_error is not None:
        logger.error("render %s ABORTED run_id=%s after %d frame(s): the frames failed: %s: %s", label, run_id,
                     writer.written, type(writer.frame_error).__name__, writer.frame_error)
        raise writer.frame_error
    _classify(rc, timed_out=timed_out, label=label, run_id=run_id, wall=wall, tail=tail)
    if writer.pipe_error is not None or writer.written != frame_count:
        why = (f"{type(writer.pipe_error).__name__}: {writer.pipe_error}" if writer.pipe_error is not None
               else "the frames ended early" if writer.written < frame_count else "too many frames")
        logger.error("render %s INCOMPLETE run_id=%s: %d of %d frame(s) delivered (%s): %s", label, run_id,
                     writer.written, frame_count, why, tail)
        raise RenderFailed(f"run {run_id}: {label} exited 0 with {writer.written} of {frame_count} frame(s) "
                           f"delivered ({why}): {tail}")
    logger.info("render %s DONE run_id=%s frames=%d wall=%.1fs", label, run_id, writer.written, wall)
    return writer.written


def _video_start(payload: Any, name: str, run_id: str) -> float:
    """The first video stream's `start_time` from an ffprobe JSON payload: a finite number in [0, 1) s, else
    RenderFailed (a remux would then not know how far to move the copied video)."""
    streams = payload.get("streams") if isinstance(payload, dict) else None
    for st in streams if isinstance(streams, list) else []:
        if isinstance(st, dict) and st.get("codec_type") == "video":
            v = _as_float(st.get("start_time"))
            if v is not None and 0 <= v < 1:
                return v
            break
    raise RenderFailed(f"run {run_id}: no usable video start time in {name} for the loudness redo")


def _remove(path: str, run_id: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        raise RenderFailed(f"run {run_id}: cannot clear {os.path.basename(path)}: {type(e).__name__}: {e}") from e


def render_anim_video(*, workdir: str, frames: Iterable[Any], frame_count: int, narration_file: str,
                      ass_file: str, fonts_dir: str, threads: int, deadline: float,
                      bed_file: Optional[str] = None, out_file: str = "video.mp4",
                      ffmpeg: Optional[str] = None, ffprobe: Optional[str] = None,
                      heartbeat: Optional[Callable[[], None]] = None, run_id: str = "?",
                      max_seconds: float = ANIM_MAX_SECONDS,
                      max_bytes: int = DEFAULT_MAX_BYTES) -> Tuple[bytes, ProbeResult, AnimEncodeStats]:
    """The animated video, end to end, inside ONE absolute monotonic `deadline` (every subprocess gets what is left;
    past it → RenderTimeout): loudness pass 1 → pass 2 (the WAV) → the encode with the frames on stdin → for each try:
    the ffprobe gate (`check_probe`: 1080×1920, CFR 30, AAC 48 kHz, `frame_count / FPS` long, ≤ `max_seconds`),
    moov-before-mdat and the true peak on the MP4 → a remux LOUDNESS_REDO_DB quieter while it is over the limit.
    Returns (mp4 bytes, probe, stats). Every file name is relative to `workdir`; the intermediates (`<out>.loud.wav`,
    `<out>.t<k>.mp4`) are removed. `bed_file` None: the narration alone (no `sfx`). ValueError = a broken contract."""
    deadline = _finite("deadline", deadline)
    if isinstance(frame_count, bool) or not isinstance(frame_count, int) or frame_count < 1:
        raise ValueError(f"frame_count must be an int >= 1, got {frame_count!r}")
    total = frame_count / FPS
    cap = _finite("max_seconds", max_seconds)
    if total > cap:
        raise ValueError(f"{frame_count} frames last {total:.3f}s, over the {cap:.3f}s cap")
    out = _check_name("out_file", out_file)
    stem = out[:-4] if out.endswith(".mp4") else out
    wav, enc = _check_name("loudness wav", f"{stem}.loud.wav"), _check_name("encode", f"{stem}.t0.mp4")
    t0 = _monotonic()
    ffmpeg_exe = _tool("ffmpeg", ffmpeg, run_id)
    ffprobe_exe = _tool("ffprobe", ffprobe, run_id)

    def at(name: str) -> str:
        return os.path.join(workdir, name)

    pass1 = loudnorm_argv(ffmpeg=ffmpeg_exe, narration_file=narration_file, total=total, threads=threads,
                          bed_file=bed_file)
    encode = build_anim_argv(ffmpeg=ffmpeg_exe, audio_file=wav, ass_file=ass_file, fonts_dir=fonts_dir,
                             out_file=enc, threads=threads, frames=frame_count)
    for label, name in (("narration", narration_file), ("captions", ass_file)) + ((("sfx", bed_file),) if bed_file else ()):
        if not os.path.isfile(at(name)):
            raise RenderFailed(f"run {run_id}: {label} file {name} is missing")
    try:
        faces = [f for f in os.listdir(at(fonts_dir)) if f.lower().endswith((".ttf", ".otf"))]
    except OSError as e:
        raise RenderFailed(f"run {run_id}: fonts dir {fonts_dir} unreadable: {type(e).__name__}: {e}") from e
    if not faces:
        raise RenderFailed(f"run {run_id}: fonts dir {fonts_dir} holds no .ttf/.otf face")
    narration = _probe(ffprobe_exe, narration_file, cwd=workdir, run_id=run_id,
                       timeout=min(PROBE_TIMEOUT_SECONDS, _left(deadline, run_id, "the narration probe")))
    if narration.audio_codec is None or narration.duration is None:
        raise RenderFailed(f"run {run_id}: narration {narration_file} has no readable audio stream")
    if narration.duration > total + DURATION_TOLERANCE_SECONDS:
        raise RenderFailed(f"run {run_id}: narration is {narration.duration:.3f}s, longer than the "
                           f"{total:.3f}s animation — it would be cut")
    tries_files = [enc] + [f"{stem}.t{k}.mp4" for k in range(1, LOUDNESS_MAX_TRIES)]
    for name in [wav, out] + tries_files:
        _remove(at(name), run_id)
    try:
        _left(deadline, run_id, "loudness pass 1")
        measured = parse_loudnorm(run_ffmpeg_capture(pass1, cwd=workdir, deadline=deadline, heartbeat=heartbeat,
                                                     run_id=run_id))
        try:
            pass2 = loudnorm_argv(ffmpeg=ffmpeg_exe, narration_file=narration_file, total=total, threads=threads,
                                  bed_file=bed_file, measured=measured, out_file=wav)
        except ValueError as e:
            raise LoudnessFailed(f"run {run_id}: {e}") from e
        _left(deadline, run_id, "loudness pass 2")
        applied = parse_loudnorm(run_ffmpeg_capture(pass2, cwd=workdir, deadline=deadline, heartbeat=heartbeat,
                                                    run_id=run_id))
        if not os.path.isfile(at(wav)):
            raise RenderFailed(f"run {run_id}: loudness pass 2 exited 0 but wrote no {wav}")
        _left(deadline, run_id, "the encode")
        e0 = _monotonic()
        run_ffmpeg_rawvideo(encode, frames, frame_count=frame_count, cwd=workdir, deadline=deadline,
                            heartbeat=heartbeat, run_id=run_id)
        encode_s = _monotonic() - e0
        if not os.path.isfile(at(enc)):
            raise RenderFailed(f"run {run_id}: the encode exited 0 but wrote no {enc}")
        measured_tries: List[Tuple[float, float, float]] = []
        accepted: Optional[str] = None
        probe = ProbeResult()
        offset: Optional[float] = None
        for k, name in enumerate(tries_files):
            gain = round(-LOUDNESS_REDO_DB * k, 2) if k else 0.0
            if k:
                if offset is None:
                    offset = _video_start(_probe_payload(
                        ffprobe_exe, enc, cwd=workdir, run_id=run_id,
                        timeout=min(PROBE_TIMEOUT_SECONDS, _left(deadline, run_id, "the encode's start probe"))),
                        enc, run_id)
                _left(deadline, run_id, f"loudness redo {k}")
                run_ffmpeg_capture(remux_argv(ffmpeg=ffmpeg_exe, video_file=enc, audio_file=wav, gain_db=gain,
                                              out_file=name, threads=threads, total=total, video_offset=offset),
                                   cwd=workdir, deadline=deadline, heartbeat=heartbeat, run_id=run_id)
                if not os.path.isfile(at(name)):
                    raise RenderFailed(f"run {run_id}: loudness redo {k} exited 0 but wrote no {name}")
            probe = _probe(ffprobe_exe, name, cwd=workdir, run_id=run_id,
                           timeout=min(PROBE_TIMEOUT_SECONDS, _left(deadline, run_id, f"the probe of try {k + 1}")))
            probe.size = os.path.getsize(at(name))
            try:
                check_probe(probe, expected_seconds=total, max_seconds=cap, max_bytes=max_bytes)
            except RenderRejected as e:
                logger.error("render anim REJECTED run_id=%s try=%d: %s", run_id, k + 1, e)
                raise RenderRejected(f"run {run_id}: {e}") from None
            if not moov_before_mdat(at(name)):
                logger.error("render anim REJECTED run_id=%s try=%d: moov is not before mdat", run_id, k + 1)
                raise RenderRejected(f"run {run_id}: moov is not before mdat (faststart failed)")
            _left(deadline, run_id, f"the loudness check of try {k + 1}")
            lufs, tp = parse_ebur128(run_ffmpeg_capture(ebur128_argv(ffmpeg=ffmpeg_exe, in_file=name, threads=threads),
                                                        cwd=workdir, deadline=deadline, heartbeat=heartbeat,
                                                        run_id=run_id))
            measured_tries.append((gain, lufs, tp))
            if tp <= LOUDNESS_TP_LIMIT:
                accepted = name
                break
            logger.warning("render anim loudness run_id=%s try=%d/%d gain=%.2fdB: true peak %.2f dBTP is over %.2f%s",
                           run_id, k + 1, len(tries_files), gain, tp, LOUDNESS_TP_LIMIT,
                           f" — redoing the audio {LOUDNESS_REDO_DB} dB lower" if k + 1 < len(tries_files) else "")
        if accepted is None:
            raise LoudnessFailed(f"run {run_id}: the true peak stayed over {LOUDNESS_TP_LIMIT} dBTP after "
                                 f"{len(measured_tries)} tries (gain dB, LUFS, dBTP): {measured_tries}")
        os.replace(at(accepted), at(out))
        with open(at(out), "rb") as f:
            data = f.read()
    except BaseException:
        for name in [out] + tries_files:
            try:
                os.remove(at(name))
            except OSError:
                pass
        raise
    finally:
        for name in [wav] + tries_files:
            try:
                os.remove(at(name))
            except OSError:
                pass
    gain, lufs, tp = measured_tries[-1]
    stats = AnimEncodeStats(frames=frame_count, encode_s=round(encode_s, 2), lufs=lufs, true_peak=tp,
                            tries=len(measured_tries), gain_db=gain,
                            loudnorm_type=str(applied.get("normalization_type", "")))
    logger.info("render anim video OK run_id=%s duration=%.3fs bytes=%d frames=%d lufs=%.1f tp=%.1f tries=%d "
                "loudnorm=%s encode=%.1fs wall=%.1fs", run_id, probe.duration or 0.0, len(data), frame_count, lufs, tp,
                len(measured_tries), stats.loudnorm_type, encode_s, _monotonic() - t0)
    return data, probe, stats
