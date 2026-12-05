"""
The `voiced` stage: narrate the accepted script with Kokoro-82M and publish it as the run's
canonical `audio` asset, its word timings in the asset's metadata (SYSTEM_DESIGN_GUIDELINES §12.7).

Why each piece is shaped the way it is:

* **Kokoro runs in a CHILD process** (`python -m marketing.voice child <job.json>`) under a
  timeout. torch holds 1.5-3.5 GB; if the container's memory limit kills it, only the child dies
  (exit -9 → `VoiceOOM`, recorded, the run retried on the next tick), and a wedged model call
  cannot hold the Railway cron slot forever (Railway skips every later tick while one lives).
  The parent sends a heartbeat PATCH while it waits, so the claim stays live.
* **Seeded synthesis** (`SEED`): Kokoro's vocoder draws random noise, so two unseeded runs of
  the same line differ (measured 2026-09-26); seeded, the same image produces the same bytes,
  and the AAC encode is `bitexact` — so a re-claimed attempt re-registers the SAME
  content-addressed object instead of minting a second public file.
* **Reuse before synthesis**: a `ready` audio asset of this run whose metadata carries the same
  `script_sha256`, `pipeline_version` and voice IS the narration; nothing is synthesised again.
* **The checkpoint carries the pointer**: `metadata.voice_asset_id` goes in the SAME PATCH as
  `stage=voiced` (`run_pipeline` merges the dict this stage returns), so a resume can never see
  the stage without the asset — the render stage reads it back (`GET /runs/{id}/assets`).
* **Duration gate**: the narration must fit MARKETING_MAX_VIDEO_SECONDS minus the disclaimer
  card. Over it, the script is re-synthesised ONCE at the speed that fits (≤ MAX_SPEED); still
  over, the day is skipped (`narration_too_long`) rather than published clipped.
* **What is narrated** (news-v26, owner decisions 2026-11-28) is planned by `cards.narration_plan` — the same
  validated readers the render draws from (DESIGN_REVIEW_1 R1-3): a 13F BUILD-UP block's hook and one line per row
  when its cover can be drawn with this stage's font and engine (decided BEFORE narrating, R1-4), else today's hook
  and lines; then the SHORT END CARD's store line ("Download Caydex on the App Store.") LAST. The store line never
  costs a day that fits without it, and never speeds a narration up more than today would
  (`synthesize_with_store_line`, DESIGN_REVIEW_2 M5): with the line → the same audio CUT before the line (exact
  sample counts, `cut_store_line`, R1-5) → a faster re-synthesis with the line at today's speed choice → its cut; the
  video's end card is then on screen at least `voice.DISCLAIMER_CARD_SECONDS` and END_CARD_HOLD_SECONDS after the
  line (`video.end_card_tail`). A plan without either feature is today's narration, byte for byte (the same lines,
  the same `script_sha256`).

Heavy imports (torch, kokoro, numpy) live inside the child functions only. Nothing here imports
app.* (tests/test_marketing_worker.py scans it).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from marketing import timings as tm

logger = logging.getLogger("marketing.voice")

#: Bump whenever synthesis, grouping or encoding changes: it is part of the reuse key and is
#: written into the m4a, so a new pipeline produces new bytes (a new object), never a silent
#: mismatch between an old file and new timings. v2 (news-v26): the planned narration (the build-up's lines, the
#: store line) and the store line's cut-before-speed-up fitting.
PIPELINE_VERSION = "kokoro-0.9.4+misaki-0.9.4/aac160k-48k/v2"
KOKORO_REPO = "hexgrad/Kokoro-82M"
DEFAULT_VOICE = "af_heart"
SEED = 20260926
MAX_SPEED = 1.15
#: The closing disclaimer card's screen time (the Phase 4 render shows it after the narration). news-v26: the short end
#: card's too, counted from the store line spoken over it (`video.end_card_tail`).
DISCLAIMER_CARD_SECONDS = 4.0
#: news-v26: the narration plan's share of the voiced stage (`cards.narration_plan` lays the 13F cover out once with
#: Pillow, ≤ ~0.5 s at the widest record on the Mac) — 10× that, for a slow vCPU; part of `worst_case_seconds`. NOT
#: more: the template day + its two kicks + this stage's worst case must leave the render able to start
#: (tests/test_marketing_template_flow.py::test_post_art_fits_the_workers_poll_and_never_defers_its_render — 955 of
#: 960 s with 5; 15 overran it).
NARRATION_PLAN_SECONDS = 5
DEFAULT_MAX_VIDEO_SECONDS = 75
#: The WHOLE synthesis budget of one stage — model load + synthesis, the first attempt and the
#: faster retry TOGETHER (each used to get 8 min, so the stage's worst case outran the worker's
#: STAGE_START_MARGIN_SECONDS). Measured 0.28× realtime on an M1 with 2 threads: a 70 s narration
#: takes ~20 s plus the model load, so even a CPU 3× slower fits both attempts with room left.
VOICE_TIMEOUT_SECONDS = 6 * 60
HEARTBEAT_SECONDS = 60
ENCODE_TIMEOUT_SECONDS = 120
PROBE_TIMEOUT_SECONDS = 30
OUTPUT_SAMPLE_RATE = 48000
#: 2026-12-05 (owner: "do first 2 second fix") — the voice's SHAPE, frozen with the run's video features and part of
#: the reuse key (`voice_shape`): with `entrance` the narration's leading silence (Kokoro's ~0.4 s before the first
#: word) is cut to LEAD_KEEP_SECONDS, so the first word is heard as the video opens; with `sfx` the whole narration is
#: scaled to peak at PEAK_DBFS (it peaked near −9 dBFS, ~−26 LUFS — quiet next to the platforms' other videos, and the
#: sound effects are levelled against it), never by more than MAX_GAIN_DB. A run with neither keeps v2's audio.
LEAD_KEEP_SECONDS = 0.05
#: |sample| at or above this (−40 dBFS) is sound: the leading silence ends at the first one.
LEAD_SILENCE_LEVEL = 0.01
PEAK_DBFS = -1.0
MAX_GAIN_DB = 12.0


class VoiceOOM(RuntimeError):
    """The synthesis child was killed (SIGKILL / exit -9): almost always the memory limit."""


class VoiceFailed(RuntimeError):
    """The synthesis child failed, timed out, or produced unusable output."""


class NarrationTooLong(Exception):
    """Even at MAX_SPEED the narration does not fit the video budget."""


@dataclass
class Narration:
    wav_path: Path
    words: List[dict]          # the metadata.words table
    duration: float            # seconds, from the WAV
    speed: float
    exact_lines: int           # lines whose engine tokens aligned exactly
    #: news-v26: the lines synthesised, and each one's engine timing ([(w, s, e)], its audio's duration) — what
    #: `cut_store_line` needs to drop the last line on exact sample counts. Empty from a runner that does not report
    #: them (the store line is then re-synthesised away instead of cut).
    lines: Tuple[str, ...] = ()
    per_line: Tuple[Tuple[Tuple[tuple, ...], float], ...] = ()


# ── configuration from the worker's environment ──────────────────────────────


def env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        logger.warning("%s=%r is not a number — using %s", name, raw, default)
        return default


def video_budget_seconds() -> float:
    """Narration budget: MARKETING_MAX_VIDEO_SECONDS (mirrors the web setting of the same name —
    tests/test_marketing_worker.py pins the defaults equal) minus the disclaimer card."""
    return env_float("MARKETING_MAX_VIDEO_SECONDS", DEFAULT_MAX_VIDEO_SECONDS) - DISCLAIMER_CARD_SECONDS


def torch_threads() -> int:
    """The container's CPU quota, not the host's core count (`os.cpu_count()` sees the host, so
    torch would oversubscribe a 2-vCPU slice). MARKETING_TTS_THREADS overrides; else cgroup v2
    `cpu.max`; else 2."""
    raw = os.environ.get("MARKETING_TTS_THREADS", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()[:2]
        if quota != "max":
            return max(1, math.ceil(int(quota) / int(period)))
    except (OSError, ValueError):
        pass
    return 2


def script_sha256(script: Dict[str, Any], lines: Optional[List[str]] = None) -> str:
    """Identity of WHAT is narrated (hook + lines), for reuse. news-v26: `lines` — the PLANNED narration
    (`cards.narration_plan`: the build-up's lines, the store line), so a build-up or store-line narration is never
    reused for today's script or the other way round (DESIGN_REVIEW_1 R1-13); None — today's hook + lines, the same
    digest as before."""
    planned = tm.narrated_lines(script) if lines is None else list(lines)
    return hashlib.sha256(json.dumps(planned, ensure_ascii=False).encode("utf-8")).hexdigest()


# ── the child: Kokoro synthesis ───────────────────────────────────────────────


def _child(job_path: str) -> int:
    """Entry point of the synthesis child. Writes narration.wav (24 kHz mono int16) and
    lines.json ([[timed words, duration, exact], …]) into the job's out_dir."""
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    import numpy as np
    import torch
    from kokoro import KPipeline

    torch.set_num_threads(int(job["threads"]))
    pipe = KPipeline(lang_code="a", repo_id=KOKORO_REPO)
    pause = np.zeros(int(tm.LINE_PAUSE_SECONDS * tm.SAMPLE_RATE), dtype=np.float32)
    chunks: List[Any] = []
    per_line: List[list] = []
    for i, line in enumerate(job["lines"]):
        torch.manual_seed(int(job["seed"]) + i)
        samples = 0
        tokens: List[tm.Token] = []
        parts: List[Any] = []
        for r in pipe(line, voice=job["voice"], speed=float(job["speed"])):
            audio = r.audio.numpy() if hasattr(r.audio, "numpy") else np.asarray(r.audio)
            audio = audio.astype(np.float32).reshape(-1)
            tokens += tm.tokens_from_engine(r.tokens, offset=samples / tm.SAMPLE_RATE)
            samples += len(audio)
            parts.append(audio)
        audio = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
        duration = len(audio) / tm.SAMPLE_RATE
        timed, exact = tm.align_line(line, tokens, duration)
        per_line.append([[list(t) for t in timed], duration, exact])
        chunks.append(audio)
        if i + 1 < len(job["lines"]):
            chunks.append(pause)
    full = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
    pcm = (np.clip(full, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    out = Path(job["out_dir"])
    with wave.open(str(out / "narration.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(tm.SAMPLE_RATE)
        w.writeframes(pcm)
    (out / "lines.json").write_text(json.dumps(per_line), encoding="utf-8")
    return 0


def run_child(lines: List[str], *, voice: str, speed: float, out_dir: Path,
              heartbeat: Optional[Callable[[], None]] = None,
              timeout: float = VOICE_TIMEOUT_SECONDS) -> Narration:
    """Synthesise `lines` in a child process; heartbeat while waiting; typed failures."""
    job = {"lines": lines, "voice": voice, "speed": speed, "seed": SEED, "threads": torch_threads(),
           "out_dir": str(out_dir)}
    job_path = out_dir / "job.json"
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    t0 = time.monotonic()
    proc = subprocess.Popen([sys.executable, "-m", "marketing.voice", "child", str(job_path)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    last_beat = t0
    while True:
        try:
            proc.wait(timeout=5)
            break
        except subprocess.TimeoutExpired:
            now = time.monotonic()
            if now - t0 > timeout:
                proc.kill()
                proc.wait()
                raise VoiceFailed(f"synthesis timed out after {timeout:.0f}s")
            if heartbeat is not None and now - last_beat >= HEARTBEAT_SECONDS:
                last_beat = now
                heartbeat()
    output = (proc.stdout.read() if proc.stdout else "")[-2000:]
    if proc.returncode in (-9, 137):
        raise VoiceOOM(f"synthesis child killed (exit {proc.returncode}) — the memory limit? {output[-300:]}")
    if proc.returncode != 0:
        raise VoiceFailed(f"synthesis child exited {proc.returncode}: {output[-600:]}")
    per_line = json.loads((out_dir / "lines.json").read_text(encoding="utf-8"))
    wav_path = out_dir / "narration.wav"
    with wave.open(str(wav_path), "rb") as w:
        duration = w.getnframes() / float(w.getframerate())
    timed_lines = tuple((tuple(tuple(t) for t in timed), float(d)) for timed, d, _e in per_line)
    words = tm.as_table(tm.assemble(lines, [(list(timed), d) for timed, d in timed_lines]))
    exact = sum(1 for _t, _d, e in per_line if e)
    logger.info("narration synthesised lines=%d exact=%d duration=%.1fs wall=%.1fs speed=%.2f",
                len(lines), exact, duration, time.monotonic() - t0, speed)
    return Narration(wav_path, words, duration, speed, exact, lines=tuple(lines), per_line=timed_lines)


# ── encoding ─────────────────────────────────────────────────────────────────


def encode_m4a(wav_path: Path, out_path: Path) -> Tuple[bytes, float]:
    """WAV → AAC 160k, 48 kHz stereo, faststart, bit-exact (same input → same bytes), with the
    pipeline version in the file. Returns (bytes, duration from ffprobe)."""
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise VoiceFailed("ffmpeg/ffprobe not found in the image")
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(wav_path),
           "-map_metadata", "-1", "-ac", "2", "-ar", str(OUTPUT_SAMPLE_RATE), "-c:a", "aac",
           "-b:a", "160k", "-threads", "2", "-fflags", "+bitexact", "-flags:a", "+bitexact",
           "-metadata", f"comment={PIPELINE_VERSION}", "-movflags", "+faststart", str(out_path)]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=ENCODE_TIMEOUT_SECONDS)
    if res.returncode != 0:
        raise VoiceFailed(f"ffmpeg encode failed ({res.returncode}): {res.stderr[-600:]}")
    probe = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of",
                            "csv=p=0", str(out_path)], capture_output=True, text=True,
                           timeout=PROBE_TIMEOUT_SECONDS)
    try:
        duration = float(probe.stdout.strip())
    except ValueError:
        raise VoiceFailed(f"ffprobe could not read {out_path.name}: {probe.stderr[-300:]}") from None
    return out_path.read_bytes(), duration


# ── the stage ────────────────────────────────────────────────────────────────


def clamp_to_duration(words: List[dict], duration: float) -> List[dict]:
    """The encoded file is the timeline's authority: a caption must not outlast the audio (the
    server tolerates a small tail past it, `validate_audio_words`, but no more). Encoder padding
    makes the m4a a little LONGER than the WAV, so this rarely changes anything; when a table
    does overrun, every time is scaled by duration / last end — order and proportions kept — and
    it is logged.

    The scaled table is rebuilt in ONE forward pass in whole milliseconds, like
    `timings.enforce_order`: each start at least the previous end, each end after its start.
    Rounding s and e separately used to collapse a 1 ms word (a squeezed "—") and then let the
    NEXT word start before its bumped end — a table the server refuses on every retry (review
    2026-09-26: 75 of 56,700 swept placements)."""
    last = max((float(w["e"]) for w in words), default=0.0)
    if last <= duration or last <= 0:
        return [dict(w) for w in words]
    k = duration / last
    logger.warning("narration timings end at %.3fs, after the %.3fs audio — scaled by %.4f", last, duration, k)
    out = []
    prev_end = 0
    for w in words:
        s_ms = max(int(round(float(w["s"]) * k * 1000)), prev_end)
        e_ms = max(int(round(float(w["e"]) * k * 1000)), s_ms + 1)   # never collapses a word
        out.append({**w, "s": s_ms / 1000.0, "e": e_ms / 1000.0})
        prev_end = e_ms
    return out


def pipeline_version_for(shape: str) -> str:
    """The `pipeline_version` a narration of `shape` is registered under: PIPELINE_VERSION itself for "" (byte for
    byte v2's), PIPELINE_VERSION + "/" + shape for a shaped one — so a worker from before 2026-12-05, whose reuse check
    compares PIPELINE_VERSION alone, never reuses a trimmed or raised narration (review 2026-12-05: a re-claim by an
    older worker renders today's video and must get today's audio)."""
    return f"{PIPELINE_VERSION}/{shape}" if shape else PIPELINE_VERSION


def _reusable(listing: Dict[str, Any], sha: str, voice: str, shape: str = "") -> Optional[str]:
    for a in listing.get("assets") or []:
        md = a.get("metadata") or {}
        if (a.get("kind") == "audio" and a.get("status") == "ready" and md.get("script_sha256") == sha
                and md.get("pipeline_version") == pipeline_version_for(shape) and md.get("voice") == voice
                and (md.get("voice_shape") or "") == shape and md.get("words")):
            return a.get("id")
    return None


def voice_shape(features: Sequence[str]) -> str:
    """The narration's shape for the run's frozen video features: "" (v2's audio), "trim", "peak" or "trim+peak"."""
    parts = [name for name, feature in (("trim", "entrance"), ("peak", "sfx")) if feature in features]
    return "+".join(parts)


def lead_cut(samples: Sequence[int], sample_rate: int, first_word_start: Optional[float]) -> int:
    """How many samples of leading silence to cut from 16-bit `samples`: up to LEAD_KEEP_SECONDS before the first one
    at or above LEAD_SILENCE_LEVEL — never past the first word's start less LEAD_KEEP_SECONDS (a soft first consonant
    under the level is never cut), never negative. PURE."""
    level = int(LEAD_SILENCE_LEVEL * 32767)
    first = next((i for i, v in enumerate(samples) if abs(v) >= level), None)
    if first is None:
        return 0
    keep = int(round(LEAD_KEEP_SECONDS * sample_rate))
    cut = max(0, first - keep)
    if first_word_start is not None:
        cut = min(cut, max(0, int(math.floor((float(first_word_start) - LEAD_KEEP_SECONDS) * sample_rate))))
    return cut


def peak_gain(samples: Sequence[int]) -> float:
    """The linear gain that brings 16-bit `samples` to PEAK_DBFS, at most MAX_GAIN_DB up (and never down: a narration
    already past it is left as it is). PURE."""
    top = max((abs(v) for v in samples), default=0)
    if top <= 0:
        return 1.0
    want = 10.0 ** (PEAK_DBFS / 20.0) * 32767.0
    return max(1.0, min(want / top, 10.0 ** (MAX_GAIN_DB / 20.0)))


def shape_narration(narration: "Narration", shape: str) -> "Narration":
    """`narration` reshaped for `shape` (`voice_shape`), its WAV rewritten in place: "trim" cuts the leading silence
    (`lead_cut`) and moves every word, the first line's timing and the duration back by it; "peak" scales every sample
    by `peak_gain` (rounded, clamped). "" returns it unchanged. The words keep their order and stay inside the audio."""
    if not shape:
        return narration
    import array as _array

    with wave.open(str(narration.wav_path), "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1:
            raise VoiceFailed(f"narration WAV is not 16-bit mono ({w.getsampwidth()} bytes, {w.getnchannels()} ch)")
        rate = w.getframerate()
        pcm = _array.array("h", w.readframes(w.getnframes()))
    if sys.byteorder != "little":
        pcm.byteswap()
    cut = 0
    if "trim" in shape.split("+"):
        first = min((float(x["s"]) for x in narration.words), default=None)
        cut = lead_cut(pcm, rate, first)
        if cut:
            del pcm[:cut]
    gain = 1.0
    if "peak" in shape.split("+"):
        gain = peak_gain(pcm)
        if gain != 1.0:
            pcm = _array.array("h", (max(-32768, min(32767, int(round(v * gain)))) for v in pcm))
    out = _array.array("h", pcm)
    if sys.byteorder != "little":
        out.byteswap()
    with wave.open(str(narration.wav_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(out.tobytes())
    shift = cut / float(rate)
    duration = len(pcm) / float(rate)
    words = [{**x, "s": round(max(0.0, float(x["s"]) - shift), 3), "e": round(max(0.0, float(x["e"]) - shift), 3)}
             for x in narration.words]
    per_line = narration.per_line
    if cut and per_line:
        timed0, d0 = per_line[0]
        per_line = ((tuple((t[0], max(0.0, t[1] - shift), max(0.0, t[2] - shift)) for t in timed0), d0 - shift),) \
            + tuple(per_line[1:])
    logger.info("narration shaped %s: lead cut %.3fs, gain %.2f dB, duration %.3fs → %.3fs", shape, shift,
                20.0 * math.log10(gain), narration.duration, duration)
    return Narration(narration.wav_path, words, duration, narration.speed, narration.exact_lines,
                     lines=narration.lines, per_line=per_line)


def worst_case_seconds(upload_timeout: float) -> float:
    """The longest the voiced stage can run: the narration plan (news-v26), the shared synthesis budget, the encode,
    the probe and one signed-upload PUT (the worker's timeout, passed in — this module never imports main.py).
    tests/test_marketing_worker.py pins it inside STAGE_START_MARGIN_SECONDS."""
    return (NARRATION_PLAN_SECONDS + VOICE_TIMEOUT_SECONDS + ENCODE_TIMEOUT_SECONDS + PROBE_TIMEOUT_SECONDS
            + upload_timeout)


def synthesize_fitting(lines: List[str], *, voice: str, speed: float, workdir: Path,
                       heartbeat: Optional[Callable[[], None]], budget: float,
                       runner: Callable[..., Narration],
                       synth_budget: float = VOICE_TIMEOUT_SECONDS) -> Narration:
    """Synthesise; if the narration overruns `budget` (seconds of audio), once more at the speed
    that fits. Both attempts share ONE wall-clock `synth_budget`: the retry gets what the first
    attempt left, and none at all is a typed failure (the next tick retries the stage)."""
    deadline = time.monotonic() + synth_budget
    first = runner(lines, voice=voice, speed=speed, out_dir=workdir, heartbeat=heartbeat,
                   timeout=synth_budget)
    if first.duration <= budget:
        return first
    faster = round(min(MAX_SPEED, speed * first.duration / budget * 1.02), 3)
    if faster <= speed:
        raise NarrationTooLong(f"{first.duration:.1f}s > {budget:.1f}s at the maximum speed")
    logger.warning("narration %.1fs > budget %.1fs at speed %.2f — re-synthesising at %.2f",
                   first.duration, budget, speed, faster)
    left = deadline - time.monotonic()
    if left < 30:
        raise VoiceFailed(f"narration needs a faster retry but only {max(left, 0):.0f}s of the "
                          f"{synth_budget:.0f}s synthesis budget is left")
    second_dir = workdir / "retry"
    second_dir.mkdir(exist_ok=True)
    second = runner(lines, voice=voice, speed=faster, out_dir=second_dir, heartbeat=heartbeat,
                    timeout=left)
    if second.duration > budget:
        raise NarrationTooLong(f"{second.duration:.1f}s > {budget:.1f}s even at speed {faster:.2f}")
    return second


def store_line_fits(narration: Narration, max_seconds: float) -> bool:
    """Does `narration` — whose LAST line is the store line, spoken over the end card — fit a video of `max_seconds`:
    D + `video.end_card_tail(D, E)` ≤ max_seconds, E the store line's first word (the render's own timeline and its
    probe gate use the same rule)? False when the table has no such line. Pure."""
    from marketing import video

    lines = [w.get("line") for w in narration.words if isinstance(w, dict)]
    if not lines:
        return False
    last = max(lines)
    starts = [float(w["s"]) for w in narration.words if w.get("line") == last]
    try:
        tail = video.end_card_tail(narration.duration, min(starts), card_seconds=DISCLAIMER_CARD_SECONDS)
    except ValueError:
        return False
    return narration.duration + tail <= max_seconds


def cut_store_line(narration: Narration, out_dir: Path) -> Optional[Narration]:
    """`narration` with its LAST line (the store line) cut away (news-v26, DESIGN_REVIEW_1 R1-5): the WAV truncated at
    the content's AUDIO end — the exact sample counts of every line before it and of the pauses between them (each
    line is synthesised on its own seed, so these samples ARE the content-only narration, byte for byte) — and the
    word table re-assembled from those lines' own timings (`timings.assemble`). Deterministic, pure PCM slicing (no
    re-encode, no word's tail clipped). None when the narration does not carry its per-line timings (a runner that
    does not report them): the caller re-synthesises the content instead."""
    n = len(narration.lines)
    if n < 2 or len(narration.per_line) != n:
        return None
    pause = int(tm.LINE_PAUSE_SECONDS * tm.SAMPLE_RATE)
    keep = sum(int(round(d * tm.SAMPLE_RATE)) for _t, d in narration.per_line[:-1]) + pause * (n - 2)
    out_dir.mkdir(parents=True, exist_ok=True)
    cut_path = out_dir / "narration.wav"
    with wave.open(str(narration.wav_path), "rb") as src:
        params = src.getparams()
        if src.getnframes() < keep or params.nchannels != 1 or params.sampwidth != 2:
            logger.error("narration cut: the WAV holds %d frames (%d channel(s), %d-byte samples), the content needs "
                         "%d mono 16-bit — not cut", src.getnframes(), params.nchannels, params.sampwidth, keep)
            return None
        frames = src.readframes(keep)
    with wave.open(str(cut_path), "wb") as dst:
        dst.setnchannels(1)
        dst.setsampwidth(2)
        dst.setframerate(params.framerate)
        dst.writeframes(frames)
    content = narration.lines[:-1]
    timed = [(list(t), d) for t, d in narration.per_line[:-1]]
    words = tm.as_table(tm.assemble(list(content), timed))
    return Narration(cut_path, words, keep / float(params.framerate), narration.speed,
                     min(narration.exact_lines, len(content)), lines=content,
                     per_line=narration.per_line[:-1])


def synthesize_with_store_line(content: List[str], store_line: str, *, voice: str, speed: float, workdir: Path,
                               heartbeat: Optional[Callable[[], None]], max_seconds: float,
                               runner: Callable[..., Narration],
                               synth_budget: float = VOICE_TIMEOUT_SECONDS) -> Tuple[Narration, bool]:
    """(the narration, whether it SPEAKS the store line) — news-v26, the end card's store line narrated LAST
    (DESIGN_REVIEW_2 M5: the store line never costs a day that fits without it, and never speeds a narration up more
    than today would). In order, inside ONE wall-clock `synth_budget` shared by every synthesis:

    1. the content + the line at `speed`; it fits when D + `video.end_card_tail` ≤ `max_seconds` (`store_line_fits`);
    2. else the SAME audio cut before the line (`cut_store_line`; a runner that reports no per-line timings: the
       content re-synthesised at `speed`) — today's narration — when it fits today's budget (`max_seconds` −
       DISCLAIMER_CARD_SECONDS); WARNING "the store line was left out";
    3. else ONE faster re-synthesis of the content + the line at TODAY's speed choice (the content's duration over
       today's budget, ≤ MAX_SPEED — `synthesize_fitting`'s rule), kept when it fits with the line;
    4. else its cut, when it fits today's budget; else NarrationTooLong — exactly when today's narration would be.

    VoiceFailed when the budget left cannot hold the next synthesis (the next tick retries the stage)."""
    deadline = time.monotonic() + synth_budget
    budget = max_seconds - DISCLAIMER_CARD_SECONDS

    def left() -> float:
        remaining = deadline - time.monotonic()
        if remaining < 30:
            raise VoiceFailed(f"the store-line narration needs another synthesis but only {max(remaining, 0):.0f}s of "
                              f"the {synth_budget:.0f}s synthesis budget is left")
        return remaining

    def cut(narration: Narration, at: float, sub: str) -> Narration:
        dest = workdir / sub
        got = cut_store_line(narration, dest)
        if got is not None:
            return got
        dest.mkdir(parents=True, exist_ok=True)
        return runner(list(content), voice=voice, speed=at, out_dir=dest, heartbeat=heartbeat, timeout=left())

    lines = [*content, store_line]
    first = runner(lines, voice=voice, speed=speed, out_dir=workdir, heartbeat=heartbeat, timeout=synth_budget)
    if store_line_fits(first, max_seconds):
        return first, True
    plain = cut(first, speed, "cut")
    if plain.duration <= budget:
        logger.warning("narration with the store line runs past %.1fs — the store line was left out (the end card "
                       "shows without it; the narration is today's at speed %.2f)", max_seconds, speed)
        return plain, False
    faster = round(min(MAX_SPEED, speed * plain.duration / budget * 1.02), 3)
    if faster <= speed:
        raise NarrationTooLong(f"{plain.duration:.1f}s > {budget:.1f}s at the maximum speed")
    logger.warning("narration %.1fs > budget %.1fs at speed %.2f — re-synthesising at %.2f (with the store line)",
                   plain.duration, budget, speed, faster)
    retry = workdir / "retry"
    retry.mkdir(exist_ok=True)
    second = runner(lines, voice=voice, speed=faster, out_dir=retry, heartbeat=heartbeat, timeout=left())
    if store_line_fits(second, max_seconds):
        return second, True
    plain2 = cut(second, faster, "retry_cut")
    if plain2.duration > budget:
        raise NarrationTooLong(f"{plain2.duration:.1f}s > {budget:.1f}s even at speed {faster:.2f}")
    logger.warning("narration at speed %.2f runs past %.1fs with the store line — the store line was left out",
                   faster, max_seconds)
    return plain2, False


def _plan(script: Dict[str, Any], ctx: Dict[str, Any], run_id: Any) -> Any:
    """The narration plan (`cards.narration_plan`) with this stage's font and layout engine (the render's own: the
    worker image's Inter Bold and Pillow's engine). A context without a fonts dir plans without a font — a frozen
    build-up is then not narrated (ERROR there)."""
    from marketing import cards

    fonts_dir = ctx.get("fonts_dir") if isinstance(ctx, dict) else None
    font = str(Path(fonts_dir) / "Inter-Bold.ttf") if fonts_dir else None
    engine = cards.resolve_layout_engine(None) if font else None
    plan = cards.narration_plan(script, font_path=font, layout_engine=engine)
    if plan.build_up or plan.end_voice is not None or plan.build_up_skipped is not None:
        logger.info("narration plan run_id=%s: build_up=%s%s store_line=%s lines=%d", run_id, plan.build_up,
                    f" (not narrated: {plan.build_up_skipped})" if plan.build_up_skipped else "",
                    plan.end_voice is not None, len(plan.lines))
    return plan


def stage_voice(api: Any, run: Dict[str, Any], ctx: Dict[str, Any], *,
                skip: Callable[[str], BaseException],
                uploader: Callable[..., None],
                hasher: Callable[[bytes], str],
                runner: Optional[Callable[..., Narration]] = None,
                encoder: Optional[Callable[[Path, Path], Tuple[bytes, float]]] = None) -> Dict[str, Any]:
    """Phase 3: narrate the accepted script; return the checkpoint metadata
    (`{"voice_asset_id": …}`) that `run_pipeline` writes in the SAME PATCH as `stage=voiced`.

    `skip`, `uploader` and `hasher` are main.py's SkipRun / upload_signed / sha256_hex, INJECTED:
    importing `marketing.main` from here would, under `python -m marketing.main`, load a second
    copy of it — whose SkipRun the pipeline's `except SkipRun` would never catch."""
    SkipRun, upload_signed, sha256_hex = skip, uploader, hasher
    # Looked up at CALL time, so tests (and a future engine switch) replace the module attribute.
    runner = runner or run_child
    encoder = encoder or encode_m4a

    script = ctx["script"]
    # A day with no video outlet needs no narration: voicing it anyway loaded Kokoro, minted an
    # unused public audio object, and — when the narration was too long or the child was killed —
    # skipped or failed a day whose text posts were fine (review 2026-09-29). An image-only day
    # (drop 1) needs none either: the post image is drawn, never narrated. Formats are the run's
    # frozen ones when the script carries them (render.outlet_formats).
    from marketing import render

    if not render.video_needed(script):
        logger.info("narration SKIPPED run_id=%s: no outlet needs the video (%s)", run["id"],
                    render.outlet_formats(script))
        return {}
    plan = _plan(script, ctx, run["id"])
    if not plan.content_lines:
        raise SkipRun("empty_narration")
    lines = list(plan.lines)
    voice = os.environ.get("MARKETING_TTS_VOICE", DEFAULT_VOICE).strip() or DEFAULT_VOICE
    speed = min(max(env_float("MARKETING_TTS_SPEED", 1.0), 0.8), MAX_SPEED)
    sha = script_sha256(script, lines)
    from marketing import cards

    shape = voice_shape(cards.video_features(script))
    reuse = _reusable(api.list_assets(run["id"]), sha, voice, shape)
    if reuse:
        logger.info("narration REUSED asset=%s (same script, pipeline and voice)", reuse)
        return {"voice_asset_id": reuse}

    def heartbeat() -> None:
        try:
            api.update_run(run["id"])          # bumps the claim's liveness, nothing else
        except Exception as e:  # noqa: BLE001 — a missed beat is logged, the synthesis goes on
            logger.warning("voice heartbeat failed run_id=%s: %s: %s", run["id"], type(e).__name__, e)

    with tempfile.TemporaryDirectory(prefix="voice-") as tmp:
        workdir = Path(tmp)
        spoke_end = False
        try:
            if plan.end_voice is None:
                narration = synthesize_fitting(lines, voice=voice, speed=speed, workdir=workdir,
                                               heartbeat=heartbeat, budget=video_budget_seconds(),
                                               runner=runner)
            else:
                narration, spoke_end = synthesize_with_store_line(
                    list(plan.content_lines), plan.end_voice, voice=voice, speed=speed, workdir=workdir,
                    heartbeat=heartbeat, max_seconds=video_budget_seconds() + DISCLAIMER_CARD_SECONDS,
                    runner=runner)
        except NarrationTooLong as e:
            logger.warning("narration too long run_id=%s: %s — skipping the day", run["id"], e)
            raise SkipRun("narration_too_long") from e
        narration = shape_narration(narration, shape)
        data, duration = encoder(narration.wav_path, workdir / "narration.m4a")
        words = clamp_to_duration(narration.words, duration)
        metadata = {"words": words, "script_sha256": sha,
                    "pipeline_version": pipeline_version_for(shape), "voice": voice,
                    "speed": narration.speed, "seed": SEED, "sample_rate": OUTPUT_SAMPLE_RATE,
                    "lines": len(lines) - (1 if plan.end_voice is not None and not spoke_end else 0),
                    "exact_lines": narration.exact_lines}
        if shape:
            metadata["voice_shape"] = shape
        if plan.build_up or plan.end_voice is not None:
            # news-v26: what this narration is (diagnostics only — the server checks its words against the accepted
            # script either way). Never the VIDEO's own declaration keys (build_up / end_line): the server refuses
            # those on any other asset kind (AssetRegisterRequest).
            metadata.update({"narrated_build_up": plan.build_up, "narrated_store_line": spoke_end})
        reg = api.register_asset(
            run["id"], kind="audio", ext="m4a", sha256=sha256_hex(data), bytes=len(data),
            duration_seconds=round(duration, 3), metadata=metadata,
        )
        asset = reg["asset"]
        if reg.get("upload"):
            upload_signed(reg["upload"], data, apikey=ctx.get("apikey"))
            api.complete_asset(asset["id"])
    logger.info("narration READY run_id=%s asset=%s duration=%.1fs words=%d", run["id"], asset["id"],
                duration, len(words))
    return {"voice_asset_id": asset["id"]}


if __name__ == "__main__":  # the synthesis child
    if len(sys.argv) == 3 and sys.argv[1] == "child":
        sys.exit(_child(sys.argv[2]))
    print("usage: python -m marketing.voice child <job.json>", file=sys.stderr)
    sys.exit(2)
