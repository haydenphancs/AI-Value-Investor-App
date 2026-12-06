"""
The SOUND EFFECTS bed (video feature `sfx`, owner decision 2026-12-05: "sound effects yes/no: yes").

A short WHOOSH as the video opens (under card 0's entrance), a soft SWISH as each card fades into the next, and a low
THUD when the end card lands — mixed UNDER the narration by the render's one ffmpeg call (`video.build_argv(sfx_file=)`:
`amix` with `normalize=0`, so the narration keeps its level).

What it is, and what it never is:
* CODE-GENERATED, UNPITCHED noise only: seeded white noise, one-pole low/high-pass filters and an envelope. No sample
  file, no oscillator, no melody, no music, no jingle — so there is no licence to hold (rules §5: "no music") and
  nothing a platform's music matcher can claim. tests/test_marketing_video.py pins it (no `sin`, no audio asset).
* QUIET: each effect peaks at its own fixed level, SFX_PEAK_DBFS (the open and the end a little louder). The voiced
  stage raises the mono narration to voice.PEAK_DBFS (−1) when `sfx` is frozen, and its stereo encode spreads it at
  −3 dB per channel (ffmpeg's default mono upmix), so the narration peaks near −4 dBFS in the render: a swish sits
  ~16 dB under it, the open ~13 dB and the end ~12 dB.
* DETERMINISTIC ACROSS HOSTS: pure-Python IEEE double arithmetic and `random.Random(seed)`, so the bed's bytes are the
  same on every machine (only the final AAC encode follows the CPU, as the narration's already does).

Stdlib only; nothing here imports app.* or another module of the package. PURE except `write_bed`.
"""

from __future__ import annotations

import array
import logging
import math
import random
import sys
import wave
from typing import List, Sequence, Tuple

logger = logging.getLogger("marketing.sfx")

#: The bed's format: what the render's AAC is (48 kHz stereo), 16-bit PCM.
SAMPLE_RATE = 48000
CHANNELS = 2
#: The seed of the noise (each effect adds its own index, so two effects never share their noise).
SEED = 20261205
#: Each effect's peak, dBFS — the narration peaks near −4 dBFS per channel in the render (voice.PEAK_DBFS −1, upmixed −3 dB),
#: so a swish sits ~16 dB under it.
SFX_PEAK_DBFS = -20.0
OPEN_PEAK_DBFS = -17.0
END_PEAK_DBFS = -16.0
#: How long each effect lasts, seconds.
OPEN_SECONDS = 0.40
SWAP_SECONDS = 0.24
END_SECONDS = 0.32
#: The most effects one video carries (a lesson's ~6 card switches, a build-up's 3 frames, the open and the end).
MAX_EVENTS = 16
#: The kinds of effect.
OPEN, SWAP, END = "open", "swap", "end"
KINDS = (OPEN, SWAP, END)
#: Bump with ANY change to what the bed sounds like: part of video.VIDEO_RENDER_VERSION's `sfx…` token.
SFX_VERSION = "sfx1"
#: 2026-12-06 (owner: "Yes, as recommended") — the ANIMATED Money Map's bed (`mm_animated`, anim_money_map.py) adds one
#: kind: a TICK, a 60 ms click of high-passed noise, 50 ms before each spoken value word (its figure slides in on that
#: word). It is NOT one of KINDS: `events` / `bed` (today's bed, SFX_VERSION, every other video) never carry it, so
#: today's bytes stay byte for byte; only `events_at` / `bed_anim` take ANIM_KINDS.
TICK = "tick"
ANIM_KINDS = KINDS + (TICK,)
TICK_SECONDS = 0.06
TICK_PEAK_DBFS = -18.0
#: A tick starts this long before its value word's start (seconds).
TICK_LEAD_SECONDS = 0.05
#: A tick's noise is seeded SEED + TICK_SEED_OFFSET + its index in the bed (never sharing an OPEN/SWAP/END's noise).
TICK_SEED_OFFSET = 1000
#: The animated bed's version (OPEN/SWAP/END exactly as SFX_VERSION draws them + TICK): the `sfx…` token of
#: video.ANIM_VIDEO_VERSION. Bump with ANY change to how a tick, or the animated bed, sounds; SFX_VERSION never moves
#: for it.
ANIM_SFX_VERSION = "sfx2"

Event = Tuple[float, str]


def events(starts: Sequence[float], *, total: float, ends_on_end_card: bool) -> List[Event]:
    """The effects of a video whose cards start at `starts` (seconds; starts[0] = 0, ascending — the render's own
    quantised frame times, so a swish starts exactly with its crossfade) and that lasts `total` seconds: OPEN at 0, a
    SWAP at every later card's start, END instead of SWAP at the last card's when it is the end card. An effect that
    would not finish before `total` is left out (never cut off). At most MAX_EVENTS (the earliest kept; the rest are
    logged). PURE. ValueError for starts that are not ascending from 0 or a total that is not past them."""
    if not starts or abs(float(starts[0])) > 1e-9:
        raise ValueError(f"starts must begin at 0, got {list(starts)[:3]}")
    if any(not (float(b) > float(a)) for a, b in zip(starts, starts[1:])):
        raise ValueError(f"starts must ascend, got {list(starts)}")
    if not (isinstance(total, (int, float)) and math.isfinite(total) and total > float(starts[-1])):
        raise ValueError(f"total {total!r} must be past the last start {starts[-1]}")
    out: List[Event] = []
    for i, t in enumerate(starts):
        kind = OPEN if i == 0 else (END if ends_on_end_card and i == len(starts) - 1 else SWAP)
        if float(t) + duration(kind) <= total:
            out.append((float(t), kind))
    if len(out) > MAX_EVENTS:
        logger.info("sfx: %d effects — only the first %d are kept", len(out), MAX_EVENTS)
        out = out[:MAX_EVENTS]
    return out


def duration(kind: str) -> float:
    if kind == OPEN:
        return OPEN_SECONDS
    if kind == SWAP:
        return SWAP_SECONDS
    if kind == END:
        return END_SECONDS
    if kind == TICK:
        return TICK_SECONDS
    raise ValueError(f"unknown effect {kind!r}")


def _peak(kind: str) -> float:
    db = (OPEN_PEAK_DBFS if kind == OPEN else END_PEAK_DBFS if kind == END
          else TICK_PEAK_DBFS if kind == TICK else SFX_PEAK_DBFS)
    return 10.0 ** (db / 20.0)


def effect(kind: str, index: int) -> List[float]:
    """One effect's mono samples (floats, peak exactly its level), from noise seeded SEED + `index`. PURE.

    * OPEN — a whoosh: band-limited noise whose low-pass opens then closes (the cutoff follows the envelope), a
      fast rise and a slower fall.
    * SWAP — a swish: high-passed noise, a short rise and an exponential fall.
    * END — a thud: low-passed noise, an instant attack and a fast exponential decay.
    * TICK (the animated bed only) — a click: noise seeded SEED + TICK_SEED_OFFSET + `index`, the one-pole high part
      of it, decaying as exp(−40 × samples / SAMPLE_RATE) (`_tick`)."""
    if kind == TICK:
        return _tick(index)
    n = int(round(duration(kind) * SAMPLE_RATE))
    rng = random.Random(SEED + int(index))
    out: List[float] = []
    lp = 0.0
    lp2 = 0.0
    for k in range(n):
        x = rng.random() * 2.0 - 1.0
        t = k / float(n)
        if kind == OPEN:
            env = (t / 0.35) if t < 0.35 else (1.0 - (t - 0.35) / 0.65) ** 2
            a = 0.02 + 0.25 * env          # the low-pass opens with the envelope: a rising, then falling, air
            lp += a * (x - lp)
            lp2 += 0.004 * (lp - lp2)      # a slow low-pass taken off: no rumble
            y = (lp - lp2) * env
        elif kind == SWAP:
            env = (t / 0.12) if t < 0.12 else math.exp(-6.0 * (t - 0.12))
            lp += 0.18 * (x - lp)
            y = (x - lp) * env             # the high part of the noise: a light swish
        else:
            env = math.exp(-12.0 * t)
            lp += 0.03 * (x - lp)
            lp2 += 0.03 * (lp - lp2)       # two poles: a dull, low thud
            y = lp2 * env
        out.append(y)
    # never a click: the first and last 2 ms fade
    edge = max(1, int(0.002 * SAMPLE_RATE))
    for k in range(min(edge, n)):
        g = k / float(edge)
        out[k] *= g
        out[n - 1 - k] *= g
    top = max((abs(v) for v in out), default=0.0)
    if top <= 0.0:
        return [0.0] * n
    level = _peak(kind) / top
    return [v * level for v in out]


def _tick(index: int) -> List[float]:
    """A TICK's mono samples (the approved Series A mock's click, sample for sample): TICK_SECONDS of noise from
    `random.Random(SEED + TICK_SEED_OFFSET + index)`, its high part (one pole, 0.25), an exponential decay, 2 ms edge
    fades, peak exactly TICK_PEAK_DBFS. PURE."""
    n = int(round(TICK_SECONDS * SAMPLE_RATE))
    rng = random.Random(SEED + TICK_SEED_OFFSET + int(index))
    out: List[float] = []
    lp = 0.0
    for k in range(n):
        x = rng.random() * 2.0 - 1.0
        lp += 0.25 * (x - lp)
        out.append((x - lp) * math.exp(-40.0 * k / SAMPLE_RATE))
    edge = max(1, int(0.002 * SAMPLE_RATE))
    for k in range(min(edge, n)):
        g = k / float(edge)
        out[k] *= g
        out[n - 1 - k] *= g
    top = max((abs(v) for v in out), default=0.0)
    if top <= 0.0:
        return [0.0] * n
    level = _peak(TICK) / top
    return [v * level for v in out]


def events_at(marks: Sequence[Event], *, total: float) -> List[Event]:
    """The ANIMATED bed's effects (anim_money_map's plan): `marks` are (seconds, kind) with kind in ANIM_KINDS — an
    OPEN/SWAP/END at its own time, a TICK at its VALUE WORD's start (it fires TICK_LEAD_SECONDS before, never before
    0). Sorted by (time, kind); an effect that would not finish before `total` is left out (never cut off); over
    MAX_EVENTS the LATEST ticks are dropped first (logged) — an OPEN, SWAP or END is never dropped for a tick. PURE.
    ValueError for an unknown kind, a time that is not a finite number ≥ 0, a total that is not a positive finite
    number, or more than MAX_EVENTS effects that are not ticks."""
    if isinstance(total, bool) or not isinstance(total, (int, float)) or not math.isfinite(total) or total <= 0:
        raise ValueError(f"total {total!r} is not a positive length")
    out: List[Event] = []
    for mark in marks:
        if not (isinstance(mark, (tuple, list)) and len(mark) == 2):
            raise ValueError(f"a mark is (seconds, kind), not {mark!r}")
        t, kind = mark
        if kind not in ANIM_KINDS:
            raise ValueError(f"unknown effect {kind!r}")
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) or t < 0:
            raise ValueError(f"effect time {t!r} is not a finite number >= 0")
        at = max(0.0, float(t) - TICK_LEAD_SECONDS) if kind == TICK else float(t)
        if at + duration(kind) <= total:
            out.append((at, kind))
    out.sort()
    fixed = [e for e in out if e[1] != TICK]
    if len(fixed) > MAX_EVENTS:
        raise ValueError(f"{len(fixed)} effects that are not ticks — at most {MAX_EVENTS}")
    ticks = [e for e in out if e[1] == TICK]
    dropped = 0
    while len(out) > MAX_EVENTS and ticks:
        out.remove(ticks.pop())
        dropped += 1
    if dropped:
        logger.info("sfx: %d ticks dropped (the latest first) — %d effects kept", dropped, len(out))
    return out


def bed(evts: Sequence[Event], total: float) -> bytes:
    """The bed's interleaved 16-bit little-endian stereo PCM, exactly round(total × SAMPLE_RATE) frames: silence with
    each effect at its time (effects that overlap add, then clamp). PURE. Today's KINDS only (a TICK is the animated
    bed's, `bed_anim`): ValueError for any other kind."""
    return _mix(evts, total, KINDS)


def bed_anim(evts: Sequence[Event], total: float) -> bytes:
    """`bed` for the ANIMATED Money Map (ANIM_SFX_VERSION): the same mix with ANIM_KINDS — its OPEN/SWAP/END are
    `effect`'s exactly as today's; each TICK is `_tick` seeded by its index in `evts` (`events_at`'s order). PURE."""
    return _mix(evts, total, ANIM_KINDS)


def _mix(evts: Sequence[Event], total: float, kinds: Tuple[str, ...]) -> bytes:
    for _t, kind in evts:
        if kind not in kinds:
            raise ValueError(f"unknown effect {kind!r}")
    frames = int(round(float(total) * SAMPLE_RATE))
    if frames <= 0:
        raise ValueError(f"total {total!r} is not a positive length")
    mono = array.array("d", bytes(8 * frames))
    touched = set()
    for i, (t, kind) in enumerate(evts):
        start = int(round(float(t) * SAMPLE_RATE))
        for k, v in enumerate(effect(kind, i)):
            j = start + k
            if 0 <= j < frames:
                mono[j] += v
                touched.add(j)
    pcm = array.array("h", bytes(2 * CHANNELS * frames))
    for j in sorted(touched):
        s = int(round(max(-1.0, min(1.0, mono[j])) * 32767.0))
        pcm[2 * j] = s
        pcm[2 * j + 1] = s
    if sys.byteorder != "little":
        pcm.byteswap()
    return pcm.tobytes()


def write_bed(path: str, evts: Sequence[Event], total: float, *, anim: bool = False) -> None:
    """`bed` as a WAV file at `path` (48 kHz, stereo, 16-bit); `anim` — the animated bed (`bed_anim`)."""
    data = bed_anim(evts, total) if anim else bed(evts, total)
    with wave.open(path, "wb") as w:
        w.setnchannels(CHANNELS)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(data)
