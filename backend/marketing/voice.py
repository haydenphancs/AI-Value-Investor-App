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
* **The animated Money Map** (2026-12-06, `mm_animated`): when its narrations read (`_anim_candidates`), the stage
  first reuses any of them (SHAPE_TIGHT) or today's; else, unless an earlier attempt's marker
  (RUN_META_MM_ANIM_VOICE_TRY) says the ladder already started once, it PATCHes that marker and runs the speed-fit
  ladder (`synthesize_anim`) inside its own share (ANIM_VOICE_SECONDS) of the ONE synthesis budget. ANY failure there —
  the ladder used up, a child timeout or OOM, a shaping error, anything — is logged and today's build-up narration is
  made with what is left of the budget (never below STATIC_VOICE_RESERVE_SECONDS), exactly as today; the render works
  out from the words which one it got. The animation never skips a day.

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
#: store line) and the store line's cut-before-speed-up fitting. v3 (2026-12-10): a build-up narration's card lines
#: are paced to MIN_CARD_SECONDS (`pace_build_up`).
PIPELINE_VERSION = "kokoro-0.9.4+misaki-0.9.4/aac160k-48k/v3"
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
#: 2026-12-06 (owner: "Yes, as recommended") — the ANIMATED Money Map's narration (`mm_animated`: the read-back's
#: `mm_anim` variants, `cards.narration_variants` NARRATION_MM_ANIM_TEACH / NARRATION_MM_ANIM) has its own SHAPE,
#: "tight" (`shape_narration`, ported from the approved mock's r2/voice_tight.py): each line trimmed to its own sound
#: (|sample| ≥ ANIM_SILENCE_LEVEL, ~−44 dBFS), keeping ANIM_LEAD_KEEP_SECONDS before it (LEAD_KEEP_SECONDS on the first
#: line) and ANIM_TAIL_KEEP_SECONDS after it, the lines re-joined so ANIM_LINE_GAP_SECONDS separate them, each word moved
#: with its line (clamped to it), then `peak_gain`. Its pipeline version is PIPELINE_VERSION + "/tight1" (SHAPE_TOKENS),
#: so no other narration ever reuses it — `timings.LINE_PAUSE_SECONDS` (every other narration's gap) never moves.
SHAPE_TIGHT = "tight"
#: The token a shape's `pipeline_version` carries when it is not the shape's own name (bump it with the shape's audio).
SHAPE_TOKENS: Dict[str, str] = {SHAPE_TIGHT: "tight1"}
ANIM_LINE_GAP_SECONDS = 0.25
ANIM_LEAD_KEEP_SECONDS = 0.03
ANIM_TAIL_KEEP_SECONDS = 0.07
ANIM_SILENCE_LEVEL = 0.006
#: The animated narration's speed-fit (SPEC §2, measured: Kokoro's time goes as speed^−0.5): it fits when its LAST
#: word (the store line's) ends by ANIM_SPEECH_END_MAX; else ONE re-synthesis at min(MAX_SPEED, s·(end /
#: ANIM_SPEED_REF_SECONDS)²); still over → the variant without the teaching line, the same two steps; still over →
#: today's build-up narration (`synthesize_anim` → None). Never `NarrationTooLong` / a skipped day for the animation.
ANIM_SPEECH_END_MAX = 33.0
ANIM_SPEED_REF_SECONDS = 32.8
#: The voiced stage's ONE synthesis budget (VOICE_TIMEOUT_SECONDS, unchanged) split in two: the STATIC RESERVE today's
#: narration keeps whatever the animated ladder did, and the ladder's share (the rest). The reserve is MEASURED, never
#: guessed (DESIGN §3.9): max(160, 3 × the slowest prod `voiced_s`) — 56 prod runs read 2026-12-06: worst 76.5 s
#: (typical 17-34 s) → 229.5 → 230; the share 360 − 230 = 130 s. A ladder step starts only while at least
#: max(ANIM_STEP_MIN_SECONDS, ANIM_STEP_WALL_FACTOR × the previous step's wall) of the share is left, and each Kokoro
#: child gets only what is left of it: on a slow host the ladder shortens itself and today's narration keeps its reserve.
STATIC_VOICE_RESERVE_SECONDS = 230
ANIM_VOICE_SECONDS = VOICE_TIMEOUT_SECONDS - STATIC_VOICE_RESERVE_SECONDS
ANIM_STEP_MIN_SECONDS = 45.0
ANIM_STEP_WALL_FACTOR = 1.5
#: A ladder child's timeout is what is left of the share LESS this: `run_child` notices a timeout only at its next 5 s
#: poll, and the tight shaping runs after the child — both stay inside the share, so today's narration still gets
#: VOICE_TIMEOUT_SECONDS − the share and the stage never outruns VOICE_TIMEOUT_SECONDS.
ANIM_CHILD_SLACK_SECONDS = 10.0
#: Run-metadata key (mirror of app.schemas.marketing.RUN_META_MM_ANIM_VOICE_TRY, pinned equal): the claim's `attempts`,
#: PATCHed BEFORE the ladder's first Kokoro child. A re-claim that finds it (a crash, an OOM kill, a hang during the
#: ladder) skips the ladder and narrates today's build-up: a process death there costs that attempt only.
RUN_META_MM_ANIM_VOICE_TRY = "mm_anim_voice_try"
#: Mirror of app.schemas.marketing.RUN_META_MM_ANIM_VOICE_DONE (pinned equal): the same `attempts`, PATCHed (best
#: effort) once the ladder ACCEPTED a narration — a re-claim that finds both of one attempt logs "finished, then lost"
#: (an upload or a registration failed), never the crash wording. Fix pass 2026-12-06.
RUN_META_MM_ANIM_VOICE_DONE = "mm_anim_voice_done"
#: Why the ladder narrated today's narration instead (the audio asset's `narrated_mm_anim_skip`, diagnostics): its
#: share ran short, no variant ended in time, it raised, or an earlier attempt had started it.
ANIM_SKIP_REASONS = ("share_short", "no_fit", "failed", "interrupted", "lost")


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
    return f"{PIPELINE_VERSION}/{SHAPE_TOKENS.get(shape, shape)}" if shape else PIPELINE_VERSION


def _reusable(listing: Dict[str, Any], sha: str, voice: str, shape: str = "") -> Optional[str]:
    for a in listing.get("assets") or []:
        md = a.get("metadata") or {}
        if (a.get("kind") == "audio" and a.get("status") == "ready" and md.get("script_sha256") == sha
                and md.get("pipeline_version") == pipeline_version_for(shape) and md.get("voice") == voice
                and (md.get("voice_shape") or "") == shape and md.get("words")):
            return a.get("id")
    return None


def voice_shape(features: Sequence[str], *, anim: bool = False) -> str:
    """The narration's shape for the run's frozen video features: "" (v2's audio), "trim", "peak" or "trim+peak".
    `anim` — the narration is an ANIMATED Money Map variant: SHAPE_TIGHT, only while `mm_animated` is frozen (it
    subsumes "trim" and "peak": the first line's lead is LEAD_KEEP_SECONDS and the whole is raised by `peak_gain`).
    Today's narration under a frozen `mm_animated` (the voice fallback) keeps today's shape."""
    if anim:
        from marketing import cards

        if cards.VIDEO_FEATURE_MM_ANIMATED in features:
            return SHAPE_TIGHT
        raise ValueError("an animated narration's shape needs a frozen mm_animated")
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


def _read_mono16(path: Path) -> Tuple[Any, int]:
    """(16-bit samples as array('h') in native order, sample rate) of a mono WAV; VoiceFailed for any other shape."""
    import array as _array

    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1:
            raise VoiceFailed(f"narration WAV is not 16-bit mono ({w.getsampwidth()} bytes, {w.getnchannels()} ch)")
        rate = w.getframerate()
        pcm = _array.array("h", w.readframes(w.getnframes()))
    if sys.byteorder != "little":
        pcm.byteswap()
    return pcm, rate


def _write_mono16(path: Path, pcm: Any, rate: int) -> None:
    import array as _array

    out = _array.array("h", pcm)
    if sys.byteorder != "little":
        out.byteswap()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(out.tobytes())


def _shape_tight(narration: "Narration") -> "Narration":
    """SHAPE_TIGHT (the animated Money Map's narration; the approved mock's r2/voice_tight.py, sample for sample): each
    line located in the WAV from its own engine duration and the child's LINE_PAUSE_SECONDS pauses, trimmed to its sound
    (the first and last |sample| ≥ ANIM_SILENCE_LEVEL) keeping ANIM_LEAD_KEEP_SECONDS before it (LEAD_KEEP_SECONDS on
    line 0) and ANIM_TAIL_KEEP_SECONDS after it, the lines re-joined with silence so ANIM_LINE_GAP_SECONDS separate
    their sounds' kept edges, then `peak_gain`; the WAV rewritten in place. Every word moves with its line and is
    clamped to the line's kept span; the table is then rebuilt in ONE forward pass in whole milliseconds (each start at
    least the previous end, each end after its start — the server's rule). The result carries no per-line timings (the
    child's pauses are gone, so `cut_store_line` can no longer cut it). VoiceFailed when the narration has no per-line
    timings for its lines or the WAV is shorter than they say."""
    import array as _array

    lines = narration.lines
    per_line = narration.per_line
    if not lines or len(per_line) != len(lines):
        raise VoiceFailed(f"a tight narration needs every line's timing ({len(per_line)} for {len(lines)} lines)")
    pcm, rate = _read_mono16(narration.wav_path)
    pause = int(tm.LINE_PAUSE_SECONDS * rate)
    level = int(ANIM_SILENCE_LEVEL * 32767)
    tail_keep = int(ANIM_TAIL_KEEP_SECONDS * rate)
    gap = max(0, int(round(ANIM_LINE_GAP_SECONDS * rate)) - tail_keep - int(ANIM_LEAD_KEEP_SECONDS * rate))
    starts: List[int] = []
    pos = 0
    for _timed, d in per_line:
        starts.append(pos)
        pos += int(round(float(d) * rate)) + pause
    need = pos - pause
    if len(pcm) < need:
        raise VoiceFailed(f"narration WAV holds {len(pcm)} samples, its lines need {need}")
    full = _array.array("h")
    shifts: List[float] = []
    spans: List[Tuple[float, float]] = []
    t_out = 0
    for i, (st, (_timed, d)) in enumerate(zip(starts, per_line)):
        seg = pcm[st:st + int(round(float(d) * rate))]
        first = next((k for k, v in enumerate(seg) if abs(v) >= level), 0)
        last = next((k for k in range(len(seg) - 1, -1, -1) if abs(seg[k]) >= level), len(seg) - 1)
        keep_lead = int((LEAD_KEEP_SECONDS if i == 0 else ANIM_LEAD_KEEP_SECONDS) * rate)
        a = max(0, first - keep_lead)
        b = min(len(seg), last + 1 + tail_keep)
        if i > 0:
            full.extend(_array.array("h", bytes(2 * gap)))
            t_out += gap
        shifts.append((t_out - (st + a)) / float(rate))
        spans.append((t_out / float(rate), (t_out + max(0, b - a)) / float(rate)))
        full.extend(seg[a:b])
        t_out += max(0, b - a)
    gain = peak_gain(full)
    if gain != 1.0:
        full = _array.array("h", (max(-32768, min(32767, int(round(v * gain)))) for v in full))
    _write_mono16(narration.wav_path, full, rate)
    duration = len(full) / float(rate)
    words: List[dict] = []
    prev_end = 0
    for x in narration.words:
        line = int(x["line"])
        lo, hi = spans[line]
        s = min(max(float(x["s"]) + shifts[line], lo), hi)
        e = max(s, min(float(x["e"]) + shifts[line], hi))
        s_ms = max(int(round(s * 1000)), prev_end)
        e_ms = max(int(round(e * 1000)), s_ms + 1)
        words.append({**x, "s": s_ms / 1000.0, "e": e_ms / 1000.0})
        prev_end = e_ms
    logger.info("narration shaped %s: %d lines, gap %.2fs, gain %.2f dB, duration %.3fs → %.3fs", SHAPE_TIGHT,
                len(lines), ANIM_LINE_GAP_SECONDS, 20.0 * math.log10(gain), narration.duration, duration)
    return Narration(narration.wav_path, words, duration, narration.speed, narration.exact_lines, lines=lines)


def speech_end(narration: "Narration") -> float:
    """When the narration's LAST word ends (seconds): the animated narration's fit is measured on it (the video holds
    the end card ANIM_END_HOLD_SECONDS after it), never on the WAV's own length. 0.0 for a table with no word."""
    return max((float(w["e"]) for w in narration.words), default=0.0)


def shape_narration(narration: "Narration", shape: str) -> "Narration":
    """`narration` reshaped for `shape` (`voice_shape`), its WAV rewritten in place: "trim" cuts the leading silence
    (`lead_cut`) and moves every word, the first line's timing and the duration back by it; "peak" scales every sample
    by `peak_gain` (rounded, clamped). "" returns it unchanged. The words keep their order and stay inside the audio."""
    if not shape:
        return narration
    if shape == SHAPE_TIGHT:
        return _shape_tight(narration)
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


#: 2026-12-10 (owner: "don't make each card showing too fast. the speed is just like the insiders disclosed buying";
#: "Floor of 3.8 s per card (Recommended)"): on a BUILD-UP narration each card line's start to the next line's start is
#: at least this long — a short card line gets a longer pause after it (`pace_build_up`). The Form 4 roster's
#: measured dwell (~3.8-3.9 s) is the reference; the animated Money Map's narration is never paced.
MIN_CARD_SECONDS = 3.8


def _first_start(timed: Any) -> float:
    try:
        return max(0.0, float(min(t[1] for t in timed)))
    except (TypeError, ValueError, IndexError):
        return 0.0


def _line_samples(narration: Narration) -> List[int]:
    return [int(round(d * tm.SAMPLE_RATE)) for _t, d in narration.per_line]


def pace_build_up(narration: Narration, *, content_lines: int, spoke_store_line: bool, max_seconds: float,
                  out_dir: Path, floor: float = MIN_CARD_SECONDS) -> Narration:
    """`narration` (a build-up's: the hook, then one line per card, then maybe the store line) with a longer pause
    after each CARD line (content lines 1..content_lines-1) whose start-to-next-start would run under `floor`, so no
    card is shown for less than it (the frames start on their line's first word). Pure PCM: the WAV is re-laid from
    its own line samples (the child's exact layout, as `cut_store_line` relies on) with silence inserted, and the
    word table re-assembled (`timings.assemble(pauses=)`). The added time is halved (up to 3 times) when the paced
    video would not fit `max_seconds` (with the store line: `store_line_fits`; without: the duration alone); when even
    that does not fit, or the narration carries no per-line timings, the narration is returned unchanged with a
    WARNING — never a lost day."""
    n = len(narration.lines)
    if n < 2 or len(narration.per_line) != n or content_lines < 2:
        if content_lines >= 2:
            logger.warning("build-up pacing skipped: the narration carries no per-line timings (today's pace)")
        return narration
    pause = tm.LINE_PAUSE_SECONDS
    # extras[i]: silence added after line i (i < n − 1: before line i + 1; i == n − 1: after the narration's end).
    # Each card's frame is measured the way `video.build_up_timeline` shows it: card 1 opens at 0 (beside the hook),
    # card i ≥ 2 on its line's first word; a card ends on the next line's first word, or — the LAST card when no store
    # line follows — at D, where the end card starts (review 2026-12-10: the last card is held too).
    extras = [0.0] * n
    starts = [0.0] * n                               # each line's first word, absolute, before any pacing
    at = 0.0
    for i in range(n):
        starts[i] = at + _first_start(narration.per_line[i][0])
        at += narration.per_line[i][1] + (pause if i + 1 < n else 0.0)
    for i in range(1, min(content_lines, n)):
        opens = 0.0 if i == 1 else starts[i]
        closes = starts[i + 1] if i + 1 < n else (None if spoke_store_line else at)
        if closes is None:
            break                                    # the store line's own first word ends it (always follows)
        extras[i] = max(0.0, floor + 0.01 - (closes - opens))
    if not any(extras):
        return narration
    samples = _line_samples(narration)
    try:
        with wave.open(str(narration.wav_path), "rb") as src:
            params = src.getparams()
            layout = sum(samples) + int(pause * tm.SAMPLE_RATE) * (n - 1)
            if params.nchannels != 1 or params.sampwidth != 2 or src.getnframes() < layout:
                logger.warning("build-up pacing skipped: the WAV (%d frames, %d channel(s)) is not the child's layout "
                               "of %d frames (today's pace)", src.getnframes(), params.nchannels, layout)
                return narration
            pcm = src.readframes(src.getnframes())
    except (OSError, EOFError, wave.Error) as e:
        # an effect, never a gate: an unreadable WAV keeps today's pace (the encoder reports it if it is really gone)
        logger.warning("build-up pacing skipped: the narration WAV %s cannot be read (%s: %s) — today's pace",
                       narration.wav_path, type(e).__name__, e)
        return narration
    gap = int(pause * tm.SAMPLE_RATE)
    out_dir.mkdir(parents=True, exist_ok=True)
    for attempt in range(4):
        scale = 0.5 ** attempt
        add = [int(round(x * scale * tm.SAMPLE_RATE)) for x in extras]
        chunks: List[bytes] = []
        at = 0
        for i, k in enumerate(samples):
            chunks.append(pcm[at * 2:(at + k) * 2])
            at += k
            if i + 1 < n:
                chunks.append(pcm[at * 2:(at + gap) * 2] + b"\x00\x00" * add[i])
                at += gap
            elif add[i]:
                chunks.append(b"\x00\x00" * add[i])     # the last card's hold: D moves, the end card waits
        body = b"".join(chunks)
        path = out_dir / f"paced{attempt}.wav"
        with wave.open(str(path), "wb") as dst:
            dst.setnchannels(1)
            dst.setsampwidth(2)
            dst.setframerate(params.framerate)
            dst.writeframes(body)
        pauses = [pause + a / float(tm.SAMPLE_RATE) for a in add[:-1]] + [pause]
        timed = [(list(t), d) for t, d in narration.per_line]
        words = tm.as_table(tm.assemble(list(narration.lines), timed, pauses=pauses))
        paced = Narration(path, words, len(body) // 2 / float(params.framerate), narration.speed,
                          narration.exact_lines, lines=narration.lines, per_line=narration.per_line)
        fits = (store_line_fits(paced, max_seconds) if spoke_store_line
                else paced.duration <= max_seconds - DISCLAIMER_CARD_SECONDS)
        if fits:
            logger.info("build-up paced: %d card line(s) held to >= %.1fs (+%.2fs%s)", sum(1 for a in add if a),
                        floor * scale if scale < 1 else floor, sum(add) / float(tm.SAMPLE_RATE),
                        "" if scale == 1 else f", halved {attempt}x to fit {max_seconds:.0f}s")
            return paced
    logger.warning("build-up pacing skipped: even a short pause after the card lines runs past %.1fs (today's pace)",
                   max_seconds)
    return narration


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


@dataclass(frozen=True)
class AnimNarration:
    """The animated narration `synthesize_anim` accepted: which variant (NARRATION_MM_ANIM_TEACH / NARRATION_MM_ANIM),
    its lines (the store line last), the SHAPE_TIGHT narration, and how many Kokoro children it took."""

    variant: str
    lines: Tuple[str, ...]
    narration: Narration
    tries: int


def anim_retry_speed(speed: float, end: float) -> float:
    """The ONE faster speed the animated ladder retries a variant at (SPEC §2; Kokoro's time goes as speed^−0.5):
    min(MAX_SPEED, speed × (end / ANIM_SPEED_REF_SECONDS)²), to 3 places. PURE."""
    return round(min(MAX_SPEED, float(speed) * (float(end) / ANIM_SPEED_REF_SECONDS) ** 2), 3)


def synthesize_anim(variants: Sequence[Tuple[str, Sequence[str]]], *, voice: str, speed: float, workdir: Path,
                    heartbeat: Optional[Callable[[], None]], runner: Callable[..., Narration],
                    share: float = ANIM_VOICE_SECONDS,
                    clock: Callable[[], float] = time.monotonic, run_id: Any = "?",
                    outcome: Optional[Dict[str, Any]] = None) -> Optional[AnimNarration]:
    """The ANIMATED narration's speed-fit ladder (`variants`: (name, lines), the teaching-line variant first, each
    ending on the store line), inside ONE wall-clock `share` (ANIM_VOICE_SECONDS — never today's reserve): per
    variant, synthesise at `speed`, shape it SHAPE_TIGHT, accept when `speech_end` ≤ ANIM_SPEECH_END_MAX; else ONE
    re-synthesis at `anim_retry_speed` (skipped when that is no faster); then the next variant. A step starts only
    while max(ANIM_STEP_MIN_SECONDS, ANIM_STEP_WALL_FACTOR × the previous step's wall) of the share is left, and its
    child gets what is left less ANIM_CHILD_SLACK_SECONDS. None (logged) when every step is used up or the share runs short: the caller
    narrates today's build-up. Never NarrationTooLong; a child's or the shaping's exception propagates (the caller
    catches every one). `outcome` (fix pass 2026-12-06), when given, is filled with the Kokoro children run
    (`tries`, also on a give-up) and the give-up's reason (`reason`: "share_short" / "no_fit"; None on a fit) — the
    voice stage keeps both on the audio asset; every log line carries `run_id`."""
    deadline = clock() + float(share)
    tries = 0
    prev_wall = 0.0
    out = outcome if outcome is not None else {}
    out.update(tries=0, reason=None)
    for name, lines in variants:
        at = float(speed)
        for step in (0, 1):
            left = deadline - clock()
            need = max(ANIM_STEP_MIN_SECONDS, ANIM_STEP_WALL_FACTOR * prev_wall)
            if left < need:
                out.update(tries=tries, reason="share_short")
                logger.warning("mm_anim voice run_id=%s: the ladder gave up (share_short) — %.0fs of the %.0fs "
                               "animated share left, the next step needs %.0fs; today's narration (%d synthesis(es) "
                               "tried)", run_id, max(left, 0.0), share, need, tries)
                return None
            sub = Path(workdir) / f"anim{tries}"
            sub.mkdir(parents=True, exist_ok=True)
            began = clock()
            raw = runner(list(lines), voice=voice, speed=at, out_dir=sub, heartbeat=heartbeat,
                         timeout=left - ANIM_CHILD_SLACK_SECONDS)
            tries += 1
            out["tries"] = tries
            shaped = shape_narration(raw, SHAPE_TIGHT)
            prev_wall = clock() - began
            end = speech_end(shaped)
            if end <= ANIM_SPEECH_END_MAX:
                logger.info("mm_anim voice run_id=%s: %s fits — speech ends %.2fs at speed %.3f (%d synthesis(es))",
                            run_id, name, end, at, tries)
                return AnimNarration(variant=name, lines=tuple(lines), narration=shaped, tries=tries)
            if step == 1:
                break
            faster = anim_retry_speed(at, end)
            if faster <= at:
                logger.info("mm_anim voice run_id=%s: %s ends %.2fs > %.1fs at speed %.3f, the maximum — the next "
                            "variant", run_id, name, end, ANIM_SPEECH_END_MAX, at)
                break
            logger.info("mm_anim voice run_id=%s: %s ends %.2fs > %.1fs at speed %.3f — once more at %.3f", run_id,
                        name, end, ANIM_SPEECH_END_MAX, at, faster)
            at = faster
    out.update(tries=tries, reason="no_fit")
    logger.warning("mm_anim voice run_id=%s: the ladder gave up (no_fit) — no animated variant ends by %.1fs "
                   "(%d synthesis(es)); today's narration", run_id, ANIM_SPEECH_END_MAX, tries)
    return None


def _anim_candidates(script: Dict[str, Any], features: Sequence[str], plan: Any, ctx: Dict[str, Any],
                     run_id: Any) -> List[Tuple[str, Tuple[str, ...]]]:
    """The animated narrations this stage may try, the teaching-line variant first: [] — today's narration, nothing
    else tried — unless `mm_animated` is frozen AND `cards.narration_variants` yields NARRATION_MM_ANIM_TEACH /
    NARRATION_MM_ANIM (its ONE reader of the read-back's `mm_anim` block, with the store line LAST) AND today's
    build-up and store line are narrated here (`plan`: the render's static fallback draws the build-up frames, so
    their cover must be drawable with this stage's font) AND every word of the variant is a glyph the face draws."""
    from marketing import cards

    if cards.VIDEO_FEATURE_MM_ANIMATED not in features:
        return []
    names = (cards.NARRATION_MM_ANIM_TEACH, cards.NARRATION_MM_ANIM)
    found: Dict[str, Tuple[str, ...]] = {}
    for name, spoke, lines in cards.narration_variants(script, tuple(features)):
        if name in names and spoke and name not in found:
            found[name] = tuple(lines)
    variants = [(n, found[n]) for n in names if n in found]
    if not variants:
        logger.info("mm_anim voice run_id=%s: mm_animated is frozen but no animated narration reads — today's "
                    "narration", run_id)
        return []
    if not plan.build_up or plan.end_voice is None:
        logger.warning("mm_anim voice run_id=%s: today's build-up (%s) or store line (%s) is not narrated here — "
                       "today's narration", run_id, plan.build_up_skipped or plan.build_up, plan.end_voice is not None)
        return []
    fonts_dir = ctx.get("fonts_dir") if isinstance(ctx, dict) else None
    font = str(Path(fonts_dir) / "Inter-Bold.ttf") if fonts_dir else None
    out: List[Tuple[str, Tuple[str, ...]]] = []
    for name, lines in variants:
        if not lines or lines[-1] != plan.end_voice:
            logger.error("mm_anim voice run_id=%s: the %s narration does not end on the store line — not tried",
                         run_id, name)
            continue
        if font is None:
            logger.error("mm_anim voice run_id=%s: no font to check the %s narration's glyphs — not tried", run_id,
                         name)
            continue
        try:
            cards.check_glyphs([], font, extra=lines)
        except cards.MissingGlyphs as e:
            logger.warning("mm_anim voice run_id=%s: the %s narration has glyphs the face lacks (%s) — not tried",
                           run_id, name, str(e)[:200])
            continue
        out.append((name, lines))
    return out


def _anim_voice_marker(run: Dict[str, Any], listing: Dict[str, Any], key: str = RUN_META_MM_ANIM_VOICE_TRY) -> Any:
    """RUN_META_MM_ANIM_VOICE_TRY (or `key`: its RUN_META_MM_ANIM_VOICE_DONE twin) as an earlier attempt left it — in
    the claimed run's metadata or the asset listing (whichever the web sends; both read) — or None."""
    md = run.get("metadata") if isinstance(run, dict) else None
    value = md.get(key) if isinstance(md, dict) else None
    if value is None and isinstance(listing, dict):
        value = listing.get(key)
    return value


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
    from marketing import anim_lesson

    if anim_lesson.scene_block(script) is not None:
        # 2026-12-12 (owner: "the video looks slow. increase speed a bit. but not ... the final message"): the animated
        # lesson's narration reads faster; its moral and comment question hold on fixed real seconds, never sped up
        speed = round(min(MAX_SPEED, speed * anim_lesson.VOICE_SPEED_UP), 3)
        logger.info("narration run_id=%s: the animated lesson reads at speed %.3f", run["id"], speed)
    sha = script_sha256(script, lines)
    from marketing import cards

    features = cards.video_features(script)
    shape = voice_shape(features)
    # 2026-12-06: the ANIMATED Money Map's narrations ([] unless `mm_animated` is frozen and its block reads — then
    # nothing below differs from today's path).
    anim = _anim_candidates(script, features, plan, ctx, run["id"])
    listing = api.list_assets(run["id"])
    for name, anim_lines in anim:
        hit = _reusable(listing, script_sha256(script, list(anim_lines)), voice, SHAPE_TIGHT)
        if hit:
            logger.info("narration REUSED asset=%s (the animated %s narration, same pipeline and voice)", hit, name)
            return {"voice_asset_id": hit}
    reuse = _reusable(listing, sha, voice, shape)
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
        got: Optional[AnimNarration] = None
        ladder_began: Optional[float] = None
        ladder: Dict[str, Any] = {"tries": None, "reason": None}
        if anim:
            marker = _anim_voice_marker(run, listing)
            if marker is not None:
                done = _anim_voice_marker(run, listing, RUN_META_MM_ANIM_VOICE_DONE)
                if done is not None and done == marker:
                    ladder["reason"] = "lost"
                    logger.warning("mm_anim voice run_id=%s: an earlier attempt (%s) FINISHED the ladder, but its "
                                   "narration never registered (an upload or a registration failed) — not run again: "
                                   "today's narration", run["id"], marker)
                else:
                    ladder["reason"] = "interrupted"
                    logger.warning("mm_anim voice run_id=%s: an earlier attempt (%s) started the ladder and never "
                                   "finished it (a crash, an OOM kill or a hang) — today's narration", run["id"],
                                   marker)
            else:
                ladder_began = time.monotonic()
                attempt = int(run.get("attempts") or 0)
                try:
                    # the attempt marker FIRST: a process death inside the ladder costs this attempt only
                    api.update_run(run["id"], metadata={RUN_META_MM_ANIM_VOICE_TRY: attempt})
                    got = synthesize_anim(anim, voice=voice, speed=speed, workdir=workdir, heartbeat=heartbeat,
                                          runner=runner, run_id=run["id"], outcome=ladder)
                except Exception as e:  # noqa: BLE001 — ANY ladder failure is today's narration, never a lost day
                    ladder["reason"] = "failed"
                    logger.error("mm_anim voice run_id=%s: the animated narration failed (%s: %s) — today's "
                                 "narration", run["id"], type(e).__name__, e, exc_info=True)
                    got = None
                if got is not None:
                    try:
                        # best effort (diagnostics): a re-claim then tells "finished, then lost" from a crash
                        api.update_run(run["id"], metadata={RUN_META_MM_ANIM_VOICE_DONE: attempt})
                    except Exception as e:  # noqa: BLE001 — the accepted narration is kept either way
                        logger.warning("mm_anim voice run_id=%s: the ladder's done marker was not written (%s: %s) "
                                       "— the narration goes on", run["id"], type(e).__name__, e)
        if got is not None:
            narration, lines, spoke_end = got.narration, list(got.lines), True
            sha, shape = script_sha256(script, lines), SHAPE_TIGHT
        else:
            # today's narration, today's shape — after a ladder, with what is left of the stage's ONE synthesis
            # budget, never less than the static reserve
            fit: Dict[str, Any] = {}
            if ladder_began is not None:
                fit["synth_budget"] = max(float(STATIC_VOICE_RESERVE_SECONDS),
                                          VOICE_TIMEOUT_SECONDS - (time.monotonic() - ladder_began))
            try:
                if plan.end_voice is None:
                    narration = synthesize_fitting(lines, voice=voice, speed=speed, workdir=workdir,
                                                   heartbeat=heartbeat, budget=video_budget_seconds(),
                                                   runner=runner, **fit)
                else:
                    narration, spoke_end = synthesize_with_store_line(
                        list(plan.content_lines), plan.end_voice, voice=voice, speed=speed, workdir=workdir,
                        heartbeat=heartbeat, max_seconds=video_budget_seconds() + DISCLAIMER_CARD_SECONDS,
                        runner=runner, **fit)
            except NarrationTooLong as e:
                logger.warning("narration too long run_id=%s: %s — skipping the day", run["id"], e)
                raise SkipRun("narration_too_long") from e
            if plan.build_up:
                # 2026-12-10 (owner: "Floor of 3.8 s per card"): no card line shorter than MIN_CARD_SECONDS
                narration = pace_build_up(narration, content_lines=len(plan.content_lines), spoke_store_line=spoke_end,
                                          max_seconds=video_budget_seconds() + DISCLAIMER_CARD_SECONDS,
                                          out_dir=workdir / "paced")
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
            metadata.update({"narrated_build_up": plan.build_up and got is None, "narrated_store_line": spoke_end})
        if anim:
            # 2026-12-06 (diagnostics only, like the two above; never a `mm_anim*` VIDEO key): which animated variant
            # this narration is (None — today's), and how many Kokoro children the ladder ran.
            # Fix pass 2026-12-06: the tries are kept on a give-up too, with why (`narrated_mm_anim_skip`, one of
            # ANIM_SKIP_REASONS; None when the animated narration was spoken).
            metadata.update({"narrated_mm_anim": got.variant if got is not None else None,
                             "narrated_mm_anim_tries": got.tries if got is not None else ladder.get("tries"),
                             "narrated_mm_anim_skip": None if got is not None else ladder.get("reason")})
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
