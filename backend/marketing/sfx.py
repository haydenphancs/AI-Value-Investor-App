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
    raise ValueError(f"unknown effect {kind!r}")


def _peak(kind: str) -> float:
    db = OPEN_PEAK_DBFS if kind == OPEN else END_PEAK_DBFS if kind == END else SFX_PEAK_DBFS
    return 10.0 ** (db / 20.0)


def effect(kind: str, index: int) -> List[float]:
    """One effect's mono samples (floats, peak exactly its level), from noise seeded SEED + `index`. PURE.

    * OPEN — a whoosh: band-limited noise whose low-pass opens then closes (the cutoff follows the envelope), a
      fast rise and a slower fall.
    * SWAP — a swish: high-passed noise, a short rise and an exponential fall.
    * END — a thud: low-passed noise, an instant attack and a fast exponential decay."""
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


def bed(evts: Sequence[Event], total: float) -> bytes:
    """The bed's interleaved 16-bit little-endian stereo PCM, exactly round(total × SAMPLE_RATE) frames: silence with
    each effect at its time (effects that overlap add, then clamp). PURE."""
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


def write_bed(path: str, evts: Sequence[Event], total: float) -> None:
    """`bed` as a WAV file at `path` (48 kHz, stereo, 16-bit)."""
    data = bed(evts, total)
    with wave.open(path, "wb") as w:
        w.setnchannels(CHANNELS)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(data)
