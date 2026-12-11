"""
The ANIMATED Money Map's audio (2026-12-06, owner: "Yes, as recommended"; DESIGN §3.3, §3.6, §3.9) — worker side:

* `marketing/sfx.py` — the TICK kind and the animated bed (`events_at`, `bed_anim`, ANIM_SFX_VERSION "sfx2"), while
  today's bed (`events`, `bed`, SFX_VERSION "sfx1") stays byte for byte;
* `marketing/voice.py` — the SHAPE_TIGHT narration (the approved mock's r2/voice_tight.py), the speed-fit ladder
  (`synthesize_anim`) inside its own share of the ONE synthesis budget, the attempt marker, and the voice stage's
  fallback to today's build-up narration on ANY ladder failure (never a skipped day).

No torch here: the Kokoro child is faked at its process boundary with REAL 24 kHz mono WAVs (lead silence, sound, tail
silence per line, the child's own LINE_PAUSE_SECONDS pauses), so the tight shaping runs for real.
"""

from __future__ import annotations

import array
import hashlib
import logging
import math
import wave
from pathlib import Path
from typing import Callable, List, Optional

import pytest

from app.schemas import marketing as sch
from marketing import cards
from marketing import sfx
from marketing import timings as tm
from marketing import voice as vc

_PKG = Path(__file__).resolve().parents[1] / "marketing"
_FONTS = str(_PKG / "assets" / "fonts")
RATE = tm.SAMPLE_RATE


# ── sfx: the TICK and the animated bed ───────────────────────────────────────────────────────────────────────────


#: tests/test_marketing_video.py's own pin of today's bed (sfx.bed([open@0, swap@1, end@2], 3.0)) — repeated here so
#: adding the TICK provably moves nothing of it.
_SFX_BED_SHA = "ca65d650a48d58d7abefb7524c8a46edaacb7e15e9c179ebfee98f3669dbbe7a"
#: sfx.bed_anim(_ANIM_EVENTS, 6.0) — equal, byte for byte, to the approved mock's write_bed (series_a.py) on the same
#: events (checked 2026-12-06). A change to how the animated bed sounds is a deliberate ANIM_SFX_VERSION bump.
_ANIM_EVENTS = [(0.0, "open"), (1.2, "swap"), (1.45, "tick"), (2.0, "tick"), (3.0, "swap"), (3.3, "tick"),
                (5.0, "end")]
_ANIM_SFX_SHA = "2d9110178e76a0ce03c7bc1702d4e59f4f1dc90814a5096d56aad2f95ba9c8ec"


def test_the_tick_never_moves_todays_bed():
    assert sfx.SFX_VERSION == "sfx1" and sfx.ANIM_SFX_VERSION == "sfx2"
    assert sfx.KINDS == ("open", "swap", "end") and sfx.TICK == "tick" not in sfx.KINDS
    assert sfx.ANIM_KINDS == sfx.KINDS + (sfx.TICK,)
    assert sfx.MAX_EVENTS == 16
    data = sfx.bed([(0.0, sfx.OPEN), (1.0, sfx.SWAP), (2.0, sfx.END)], 3.0)
    assert hashlib.sha256(data).hexdigest() == _SFX_BED_SHA
    # today's bed never carries a tick, and today's events never make one
    with pytest.raises(ValueError, match="tick"):
        sfx.bed([(0.0, sfx.OPEN), (1.0, sfx.TICK)], 3.0)
    assert {k for _t, k in sfx.events([0.0, 1.0, 2.0, 3.0], total=9.0, ends_on_end_card=True)} <= set(sfx.KINDS)


def test_the_animated_bed_is_pinned_and_its_open_swap_end_are_todays():
    data = sfx.bed_anim(_ANIM_EVENTS, 6.0)
    assert len(data) == 6 * sfx.SAMPLE_RATE * sfx.CHANNELS * 2
    assert data == sfx.bed_anim(_ANIM_EVENTS, 6.0)
    assert hashlib.sha256(data).hexdigest() == _ANIM_SFX_SHA
    # without a tick the animated bed IS today's bed, byte for byte
    plain = [(0.0, sfx.OPEN), (1.0, sfx.SWAP), (2.0, sfx.END)]
    assert sfx.bed_anim(plain, 3.0) == sfx.bed(plain, 3.0)
    pcm = array.array("h", data)
    assert pcm[0::2] == pcm[1::2]
    with pytest.raises(ValueError):
        sfx.bed_anim([(0.0, "beep")], 3.0)


def test_a_tick_is_seeded_quiet_short_and_clickless():
    n = round(sfx.TICK_SECONDS * sfx.SAMPLE_RATE)
    assert sfx.duration(sfx.TICK) == sfx.TICK_SECONDS == 0.06
    assert (sfx.TICK_PEAK_DBFS, sfx.TICK_LEAD_SECONDS, sfx.TICK_SEED_OFFSET) == (-18.0, 0.05, 1000)
    for i in (0, 3, 15):
        t = sfx.effect(sfx.TICK, i)
        assert len(t) == n and t == sfx.effect(sfx.TICK, i)                       # deterministic
        assert 20 * math.log10(max(abs(v) for v in t)) == pytest.approx(sfx.TICK_PEAK_DBFS, abs=1e-6)
        assert abs(t[0]) < 1e-3 and abs(t[-1]) < 1e-3                            # no click at either edge
        # it decays: the last 10 ms are far quieter than the first 10 ms
        k = int(0.01 * sfx.SAMPLE_RATE)
        assert max(abs(v) for v in t[-k:]) < 0.2 * max(abs(v) for v in t[:k])
    assert sfx.effect(sfx.TICK, 0) != sfx.effect(sfx.TICK, 1)
    # its own noise (SEED + TICK_SEED_OFFSET + index), never a swish's of the same index
    assert sfx.effect(sfx.TICK, 2)[:50] != sfx.effect(sfx.SWAP, 2)[:50]
    # the existing kinds are untouched
    assert len(sfx.effect(sfx.SWAP, 0)) == round(sfx.SWAP_SECONDS * sfx.SAMPLE_RATE)


def test_events_at_leads_each_tick_and_drops_the_latest_ticks_first(caplog):
    got = sfx.events_at([(0.0, sfx.OPEN), (1.0, sfx.SWAP), (1.3, sfx.TICK), (0.02, sfx.TICK), (5.0, sfx.END)],
                        total=6.0)
    assert got == [(0.0, sfx.OPEN), (0.0, sfx.TICK), (1.0, sfx.SWAP), (pytest.approx(1.25), sfx.TICK),
                   (5.0, sfx.END)]
    # an effect that would not finish is left out (never cut off)
    assert sfx.events_at([(0.0, sfx.OPEN), (5.9, sfx.END)], total=6.0) == [(0.0, sfx.OPEN)]
    # 7 fixed effects + 12 ticks = 19 > 16: the three LATEST ticks go, every open/swap/end stays
    fixed = [(0.0, sfx.OPEN)] + [(float(s), sfx.SWAP) for s in (3, 6, 9, 12, 15)] + [(25.0, sfx.END)]
    ticks = [(1.0 + 2.0 * i, sfx.TICK) for i in range(12)]
    with caplog.at_level(logging.INFO, logger="marketing.sfx"):
        many = sfx.events_at(fixed + ticks, total=30.0)
    assert len(many) == sfx.MAX_EVENTS
    assert [e for e in many if e[1] != sfx.TICK] == sorted(fixed)
    kept = sorted(t for t, k in many if k == sfx.TICK)
    assert kept == pytest.approx([1.0 + 2.0 * i - sfx.TICK_LEAD_SECONDS for i in range(9)])
    assert "3 ticks dropped" in caplog.text
    for bad in ([(0.0, "beep")], [(-0.1, sfx.TICK)], [(float("nan"), sfx.SWAP)], [(True, sfx.SWAP)], [(1.0,)]):
        with pytest.raises(ValueError):
            sfx.events_at(bad, total=6.0)
    for total in (0, -1.0, float("inf"), True):
        with pytest.raises(ValueError):
            sfx.events_at([(0.0, sfx.OPEN)], total=total)
    with pytest.raises(ValueError, match="not ticks"):
        sfx.events_at([(float(i), sfx.SWAP) for i in range(sfx.MAX_EVENTS + 1)], total=60.0)


# ── voice: constants, shapes, the budget ─────────────────────────────────────────────────────────────────────────


def test_the_tight_shape_has_its_own_reuse_identity_and_mirrors_the_server():
    assert vc.SHAPE_TIGHT == "tight"
    assert vc.pipeline_version_for(vc.SHAPE_TIGHT) == vc.PIPELINE_VERSION + "/tight1"
    # every older identity is byte for byte
    assert vc.PIPELINE_VERSION == "kokoro-0.9.4+misaki-0.9.4/aac160k-48k/v3"
    assert vc.pipeline_version_for("") == vc.PIPELINE_VERSION
    assert vc.pipeline_version_for("trim+peak") == vc.PIPELINE_VERSION + "/trim+peak"
    assert tm.LINE_PAUSE_SECONDS == 0.28                                         # every other narration's gap
    assert vc.RUN_META_MM_ANIM_VOICE_TRY == sch.RUN_META_MM_ANIM_VOICE_TRY == "mm_anim_voice_try"
    assert vc.RUN_META_MM_ANIM_VOICE_DONE == sch.RUN_META_MM_ANIM_VOICE_DONE == "mm_anim_voice_done"
    md = {"script_sha256": "s", "voice": "v", "words": [{"w": "a"}]}
    tight = {"assets": [{"id": "t", "kind": "audio", "status": "ready",
                         "metadata": {**md, "pipeline_version": vc.pipeline_version_for("tight"),
                                      "voice_shape": "tight"}}]}
    assert vc._reusable(tight, "s", "v", "tight") == "t"
    for other in ("", "trim", "peak", "trim+peak"):
        assert vc._reusable(tight, "s", "v", other) is None


def test_the_tight_shape_only_with_mm_animated_and_only_for_an_animated_narration():
    feats = ("entrance", "mm_animated", "sfx")
    assert vc.voice_shape(feats, anim=True) == vc.SHAPE_TIGHT
    assert vc.voice_shape(feats) == "trim+peak"                                  # today's narration, today's shape
    assert vc.voice_shape(("mm_animated",)) == ""
    with pytest.raises(ValueError):
        vc.voice_shape(("entrance", "sfx"), anim=True)


def test_the_anim_ladder_leaves_the_static_reserve():
    """DESIGN §3.9 with the 2026-12-06 measurement (56 prod runs: worst voiced_s 76.5 s): reserve = max(160, 3 × 76.5)
    rounded up = 230; the ladder's share is the rest of the stage's ONE unchanged synthesis budget."""
    assert vc.VOICE_TIMEOUT_SECONDS == 360                                       # the stage's limit never moved
    assert vc.STATIC_VOICE_RESERVE_SECONDS == math.ceil(max(160, 3 * 76.5)) == 230
    assert vc.ANIM_VOICE_SECONDS == vc.VOICE_TIMEOUT_SECONDS - vc.STATIC_VOICE_RESERVE_SECONDS == 130
    assert (vc.ANIM_STEP_MIN_SECONDS, vc.ANIM_STEP_WALL_FACTOR) == (45.0, 1.5)
    # a child's timeout leaves its 5 s poll and the shaping inside the share, and a step always has time to run
    assert 5.0 < vc.ANIM_CHILD_SLACK_SECONDS < vc.ANIM_STEP_MIN_SECONDS
    assert (vc.ANIM_SPEECH_END_MAX, vc.ANIM_SPEED_REF_SECONDS, vc.MAX_SPEED) == (33.0, 32.8, 1.15)
    # the tight shape's approved numbers (SPEC §2, r2/voice_tight.py)
    assert (vc.ANIM_LINE_GAP_SECONDS, vc.ANIM_LEAD_KEEP_SECONDS, vc.ANIM_TAIL_KEEP_SECONDS, vc.ANIM_SILENCE_LEVEL,
            vc.LEAD_KEEP_SECONDS) == (0.25, 0.03, 0.07, 0.006, 0.05)
    assert vc.anim_retry_speed(1.0, 33.5) == round((33.5 / 32.8) ** 2, 3) == 1.043
    assert vc.anim_retry_speed(1.0, 40.0) == vc.MAX_SPEED
    assert vc.anim_retry_speed(1.1, 33.2) == round(1.1 * (33.2 / 32.8) ** 2, 3)


# ── voice: the tight shaping (real WAVs) ──────────────────────────────────────────────────────────────────────────

LEAD, TAIL, AMP = 0.3, 0.4, 6000


def _kokoro_wav(out_dir: Path, lines: List[str], sound: List[float], *, lead: float = LEAD, tail: float = TAIL,
                speed: float = 1.0):
    """A Kokoro-like narration: per line `lead` s of silence, `sound[i]` s at AMP, `tail` s of silence; the child's
    LINE_PAUSE_SECONDS between lines; each line's words spread over its whole audio (as align_line's fallback)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pause = [0] * int(tm.LINE_PAUSE_SECONDS * RATE)
    pcm: List[int] = []
    per_line = []
    for i, (line, s) in enumerate(zip(lines, sound)):
        seg = [0] * int(round(lead * RATE)) + [AMP if k % 2 else -AMP for k in range(int(round(s * RATE)))] \
            + [0] * int(round(tail * RATE))
        pcm += seg + (pause if i + 1 < len(lines) else [])
        d = len(seg) / RATE
        per_line.append((tuple(tm.proportional(line.split(), 0.0, d)), d))
    path = out_dir / "narration.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(array.array("h", pcm).tobytes())
    words = tm.as_table(tm.assemble(list(lines), [(list(t), d) for t, d in per_line]))
    return vc.Narration(path, words, len(pcm) / RATE, speed, len(lines), lines=tuple(lines), per_line=tuple(per_line))


def _sound_for_end(end: float, n: int) -> float:
    """The per-line sound that makes a tight narration of `n` lines end at `end` (0.05 + sound + 0.07 for line 0,
    then 0.25 between each line's kept sound)."""
    return (end - vc.LEAD_KEEP_SECONDS - vc.ANIM_TAIL_KEEP_SECONDS - (n - 1) * vc.ANIM_LINE_GAP_SECONDS) / n


def _edges(pcm, level):
    """[(first, last)] sample index of each run of sound (|v| ≥ level) separated by > 1000 silent samples."""
    runs, start, last = [], None, None
    for k, v in enumerate(pcm):
        if abs(v) >= level:
            if start is None:
                start = k
            elif k - last > 1000:
                runs.append((start, last))
                start = k
            last = k
    if start is not None:
        runs.append((start, last))
    return runs


def test_the_tight_shape_rejoins_the_lines_with_quarter_second_gaps(tmp_path):
    lines = ["Out of every hundred dollars.", "Revenue came in.", "Net income was this."]
    sound = [1.0, 0.6, 0.8]
    n = _kokoro_wav(tmp_path, lines, sound)
    raw_words = [dict(w) for w in n.words]
    shaped = vc.shape_narration(n, vc.SHAPE_TIGHT)
    pcm, rate = vc._read_mono16(shaped.wav_path)
    assert rate == RATE and len(pcm) == round(shaped.duration * RATE)
    runs = _edges(pcm, int(vc.ANIM_SILENCE_LEVEL * 32767))
    assert len(runs) == 3
    assert runs[0][0] == int(vc.LEAD_KEEP_SECONDS * RATE)                       # line 0 keeps the narration's lead
    for (_a, last), (first, _b) in zip(runs, runs[1:]):
        # the sound of one line ends 0.25 s (± 1 ms) before the next line's sound starts
        assert (first - last) / RATE == pytest.approx(vc.ANIM_LINE_GAP_SECONDS, abs=0.001)
    # the tail keeps ANIM_TAIL_KEEP_SECONDS after the last sound
    assert (len(pcm) - 1 - runs[-1][1]) / RATE == pytest.approx(vc.ANIM_TAIL_KEEP_SECONDS, abs=0.001)
    assert shaped.duration == pytest.approx(_shaped_end(sound), abs=0.002)
    # raised to the peak (by at most MAX_GAIN_DB)
    assert max(abs(v) for v in pcm) == round(AMP * vc.peak_gain([AMP]))
    # every word moved with its line and stayed inside its line's kept span; the server accepts the table
    spans = [((a - int(0.03 * RATE)) / RATE, (b + 1 + int(0.07 * RATE)) / RATE) for a, b in runs]
    spans[0] = (0.0, spans[0][1])
    for w in shaped.words:
        lo, hi = spans[w["line"]]
        assert lo - 0.002 <= w["s"] < w["e"] <= hi + 0.002
    assert [w["w"] for w in shaped.words] == [w["w"] for w in raw_words]
    sch.validate_audio_words([{k: w[k] for k in ("w", "s", "e", "line")} for w in shaped.words], shaped.duration)
    assert vc.speech_end(shaped) == pytest.approx(shaped.duration, abs=0.002)
    # the result carries no per-line timing (the child's pauses are gone): it can never be cut like today's
    assert shaped.per_line == () and shaped.lines == tuple(lines)


def _shaped_end(sound: List[float]) -> float:
    return vc.LEAD_KEEP_SECONDS + sum(sound) + vc.ANIM_TAIL_KEEP_SECONDS + (len(sound) - 1) * vc.ANIM_LINE_GAP_SECONDS


def test_the_tight_shape_needs_every_lines_timing_and_the_whole_wav(tmp_path):
    n = _kokoro_wav(tmp_path, ["One two three.", "Four five."], [0.5, 0.5])
    bare = vc.Narration(n.wav_path, n.words, n.duration, 1.0, 2)                 # a runner that reports no timings
    with pytest.raises(vc.VoiceFailed, match="timing"):
        vc.shape_narration(bare, vc.SHAPE_TIGHT)
    longer = vc.Narration(n.wav_path, n.words, n.duration, 1.0, 2, lines=n.lines,
                          per_line=(n.per_line[0], (n.per_line[1][0], n.per_line[1][1] + 1.0)))
    with pytest.raises(vc.VoiceFailed, match="samples"):
        vc.shape_narration(longer, vc.SHAPE_TIGHT)


def test_a_word_clamped_to_its_line_edge_never_collapses(tmp_path):
    """A word the engine placed in the silence the shaping cut (before the first sound / after the tail) is clamped
    to its line's span — and the forward millisecond pass keeps every s < e and every start ≥ the previous end."""
    lines = ["Alpha beta.", "Gamma delta epsilon."]
    n = _kokoro_wav(tmp_path, lines, [0.3, 0.3], lead=0.6, tail=0.9)
    # line 0's first word lies wholly in the 0.6 s lead the shaping cuts; line 1's last word wholly in its cut tail
    words = [dict(w) for w in n.words]
    words[0].update(s=0.0, e=0.01)
    line1 = [w for w in words if w["line"] == 1]
    line1[-1].update(s=round(n.duration - 0.02, 3), e=round(n.duration - 0.01, 3))
    shaped = vc.shape_narration(vc.Narration(n.wav_path, words, n.duration, 1.0, 2, lines=n.lines,
                                             per_line=n.per_line), vc.SHAPE_TIGHT)
    sch.validate_audio_words([{k: w[k] for k in ("w", "s", "e", "line")} for w in shaped.words], shaped.duration)
    # each collapsed onto its line's edge and kept the 1 ms the server needs, never a zero-length word
    assert (shaped.words[0]["s"], shaped.words[0]["e"]) == (0.0, 0.001)
    assert shaped.words[-1]["e"] - shaped.words[-1]["s"] == pytest.approx(0.001)
    assert shaped.words[-1]["s"] == pytest.approx(shaped.duration, abs=0.001)


# ── voice: the speed-fit ladder ───────────────────────────────────────────────────────────────────────────────────

TEACH = cards.NARRATION_MM_ANIM_TEACH
PLAIN = cards.NARRATION_MM_ANIM
_T_LINES = ("Where does each dollar go?", "Sample Co reported revenue of ten dollars.",
            "Gross profit was four dollars.", "Out of every hundred dollars, nine is net income.",
            "Revenue is also called sales, or the top line.", "Look up how a company makes money, in the app.",
            "Download Caydex on the App Store.")
_P_LINES = _T_LINES[:4] + _T_LINES[5:]


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _ladder_runner(ends: Callable[[tuple, float], float], calls: list, clock: Optional[_Clock] = None,
                   wall: float = 0.0):
    """A runner whose TIGHT narration ends at `ends(lines, speed)`; each call costs `wall` s on `clock`."""
    def run(lines, *, voice, speed, out_dir, heartbeat=None, timeout=None):
        calls.append((tuple(lines), speed, timeout))
        if clock is not None:
            clock.now += wall
        n = len(lines)
        return _kokoro_wav(out_dir, list(lines), [_sound_for_end(ends(tuple(lines), speed), n)] * n, speed=speed)
    return run


def _ladder(tmp_path, ends, *, speed=1.0, clock=None, wall=0.0, share=vc.ANIM_VOICE_SECONDS):
    calls: list = []
    kw = {"clock": clock} if clock is not None else {}
    got = vc.synthesize_anim([(TEACH, _T_LINES), (PLAIN, _P_LINES)], voice="af_heart", speed=speed, workdir=tmp_path,
                             heartbeat=None, runner=_ladder_runner(ends, calls, clock, wall), share=share, **kw)
    return got, calls


def test_the_ladder_keeps_a_teaching_line_that_fits(tmp_path):
    got, calls = _ladder(tmp_path, lambda lines, s: 32.0)
    assert got is not None and (got.variant, got.tries, got.narration.speed) == (TEACH, 1, 1.0)
    assert got.lines == _T_LINES and len(calls) == 1
    assert vc.speech_end(got.narration) == pytest.approx(32.0, abs=0.01)


def test_the_ladder_retries_once_at_the_squared_speed(tmp_path):
    got, calls = _ladder(tmp_path, lambda lines, s: 33.5 if s == 1.0 else 32.9)
    assert [c[1] for c in calls] == [1.0, pytest.approx(vc.anim_retry_speed(1.0, 33.5), abs=0.002)]
    assert (got.variant, got.tries) == (TEACH, 2) and got.narration.speed == calls[1][1]


def test_the_ladder_drops_the_teaching_line_then_gives_up(tmp_path, caplog):
    got, calls = _ladder(tmp_path, lambda lines, s: 34.0 if len(lines) == 7 else 32.5)
    assert [(len(c[0]), c[1]) for c in calls] == [(7, 1.0), (7, pytest.approx((34.0 / 32.8) ** 2, abs=0.002)), (6, 1.0)]
    assert (got.variant, got.lines, got.tries) == (PLAIN, _P_LINES, 3)
    with caplog.at_level(logging.WARNING, logger="marketing.voice"):
        none, calls = _ladder(tmp_path / "b", lambda lines, s: 40.0)
    assert none is None and [c[1] for c in calls] == [1.0, 1.15, 1.0, 1.15]
    assert "no animated variant ends by 33.0s (4 synthesis(es))" in caplog.text


def test_the_ladder_at_the_top_speed_never_retries_at_the_same_speed(tmp_path):
    got, calls = _ladder(tmp_path, lambda lines, s: 33.4 if len(lines) == 7 else 32.0, speed=vc.MAX_SPEED)
    assert [(len(c[0]), c[1]) for c in calls] == [(7, 1.15), (6, 1.15)] and got.variant == PLAIN


def test_the_ladder_shortens_itself_on_a_slow_host(tmp_path, caplog):
    """Each step needs max(45 s, 1.5 × the previous step's wall) of the share; each child gets what is left less the
    slack — so today's narration keeps its reserve whatever the host's speed."""
    clock = _Clock()
    with caplog.at_level(logging.WARNING, logger="marketing.voice"):
        got, calls = _ladder(tmp_path, lambda lines, s: 40.0, clock=clock, wall=50.0)
    # step 1 at 130 s left; step 2 at 80 s left (≥ 1.5 × 50 = 75); step 3 would need 75 with 30 left: stop
    assert got is None and len(calls) == 2
    assert [c[2] for c in calls] == [130.0 - vc.ANIM_CHILD_SLACK_SECONDS, 80.0 - vc.ANIM_CHILD_SLACK_SECONDS]
    assert "30s of the 130s animated share left, the next step needs 75s" in caplog.text
    # a fast host runs the whole ladder
    got, calls = _ladder(tmp_path / "fast", lambda lines, s: 40.0, clock=_Clock(), wall=10.0)
    assert got is None and len(calls) == 4
    # a share under the step minimum never starts a child
    got, calls = _ladder(tmp_path / "none", lambda lines, s: 30.0, share=40.0)
    assert got is None and calls == []


# ── voice: the stage (fake api, real tight shaping) ───────────────────────────────────────────────────────────────


class _Api:
    def __init__(self, assets=None, listing_extra=None, fail_patch: Optional[BaseException] = None, log=None,
                 fail_key: Optional[str] = None):
        self.fail_key = fail_key
        self.assets = assets or []
        self.extra = listing_extra or {}
        self.fail_patch = fail_patch
        self.log = log if log is not None else []

    def list_assets(self, run_id):
        self.log.append(("list", run_id))
        return {"voice_asset_id": None, "assets": self.assets, **self.extra}

    def register_asset(self, run_id, **fields):
        self.log.append(("register", fields))
        return {"asset": {"id": "audio-1", "storage_path": "p"}, "upload": None}

    def complete_asset(self, asset_id):
        self.log.append(("complete", asset_id))

    def update_run(self, run_id, **fields):
        self.log.append(("patch", fields))
        md = fields.get("metadata")
        if self.fail_patch is not None and md and (self.fail_key is None or self.fail_key in md):
            raise self.fail_patch


class _Skip(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _mm_script(features=("build_up", "mm_animated", "short_end")):
    import test_marketing_cards as TC

    return dict(TC._mm_readback(features=features), outlets=["tiktok"])


@pytest.fixture
def anim_variants(monkeypatch):
    """`cards.narration_variants` yields the two animated narrations while `mm_animated` is frozen — the shape the
    read-back's reader yields them in (the store line LAST, the teaching-line variant first)."""
    real = cards.narration_variants

    def variants(script, features=None):
        out = real(script, features)
        feats = cards.video_features(script) if features is None else features
        end = cards.end_card(script, feats)
        if cards.VIDEO_FEATURE_MM_ANIMATED in feats and end is not None and end.voice is not None:
            out = out + [(TEACH, True, _T_LINES[:-1] + (end.voice,)), (PLAIN, True, _P_LINES[:-1] + (end.voice,))]
        return out

    monkeypatch.setattr(cards, "narration_variants", variants)
    return variants


def _stage_runner(anim_end: Callable[[tuple, float], float], calls: list, *, fail: Optional[BaseException] = None,
                  log: Optional[list] = None, static_line: float = 2.0):
    """The Kokoro child, faked: an animated narration (5+ lines ending on the app line + the store line) ends at
    `anim_end(lines, speed)` after the tight shaping (or raises `fail`); today's build-up narration is `static_line`
    seconds of sound per line."""
    def run(lines, *, voice, speed, out_dir, heartbeat=None, timeout=None):
        lines = tuple(lines)
        calls.append((lines, speed, timeout))
        if log is not None:
            log.append(("child", lines))
        if _is_anim(lines):
            if fail is not None:
                raise fail
            n = len(lines)
            return _kokoro_wav(out_dir, list(lines), [_sound_for_end(anim_end(lines, speed), n)] * n, speed=speed)
        return _kokoro_wav(out_dir, list(lines), [static_line] * len(lines), speed=speed)
    return run


def _is_anim(lines) -> bool:
    return _T_LINES[5] in lines


def _run_stage(api, script, runner, *, run=None):
    return vc.stage_voice(api, run or {"id": "run-1", "attempts": 3}, {"script": script, "fonts_dir": _FONTS},
                          skip=_Skip, uploader=lambda *a, **k: None, hasher=lambda b: "f" * 64, runner=runner,
                          encoder=lambda wav, out: (b"m4a", _wav_seconds(wav)))


def _wav_seconds(path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def _registered(api):
    (reg,) = [f for k, f in api.log if k == "register"]
    return reg


def test_the_stage_narrates_the_animation_after_patching_its_marker(tmp_path, anim_variants):
    script = _mm_script()
    log: list = []
    api, calls = _Api(log=log), []
    out = _run_stage(api, script, _stage_runner(lambda lines, s: 32.0, calls, log=log))
    assert out == {"voice_asset_id": "audio-1"}
    # the marker (the claim's attempts) is PATCHed BEFORE the first Kokoro child
    patch = [i for i, e in enumerate(log) if e[0] == "patch" and e[1].get("metadata")]
    child = [i for i, e in enumerate(log) if e[0] == "child"]
    assert len(patch) == 2 and log[patch[0]][1] == {"metadata": {"mm_anim_voice_try": 3}} and patch[0] < child[0]
    # fix pass 2026-12-06: the DONE twin (same attempt) only AFTER the ladder's last child, before the registration
    reg = [i for i, e in enumerate(log) if e[0] == "register"]
    assert log[patch[1]][1] == {"metadata": {"mm_anim_voice_done": 3}} and child[-1] < patch[1] < reg[0]
    md = _registered(api)["metadata"]
    store = script["end_card"]["voice"]
    lines = list(_T_LINES[:-1] + (store,))
    assert md["voice_shape"] == "tight" and md["pipeline_version"] == vc.PIPELINE_VERSION + "/tight1"
    assert md["script_sha256"] == vc.script_sha256(script, lines) and md["lines"] == len(lines)
    assert (md["narrated_mm_anim"], md["narrated_mm_anim_tries"]) == (TEACH, 1)
    assert md["narrated_build_up"] is False and md["narrated_store_line"] is True
    # never a VIDEO declaration key on the audio asset
    assert not {"build_up", "end_line", "mm_anim", "mm_anim_fallback", "mm_anim_teach", "mm_anim_stats"} & set(md)
    assert " ".join(w["w"] for w in md["words"]) == " ".join(lines)
    sch.AssetRegisterRequest(kind="audio", ext="m4a", sha256="f" * 64, bytes=3,
                             duration_seconds=round(md["words"][-1]["e"] + 0.1, 3), metadata=md)


@pytest.mark.parametrize("where", ["run", "listing"])
def test_a_voice_marker_skips_the_ladder(tmp_path, anim_variants, caplog, where):
    script = _mm_script()
    marker = {"mm_anim_voice_try": 2}
    api = _Api(listing_extra=marker if where == "listing" else None)
    run = {"id": "run-1", "attempts": 3, "metadata": marker if where == "run" else {}}
    calls: list = []
    with caplog.at_level(logging.WARNING, logger="marketing.voice"):
        _run_stage(api, script, _stage_runner(lambda lines, s: 32.0, calls), run=run)
    assert calls and not any(_is_anim(c[0]) for c in calls)                     # no animated child at all
    assert not [e for e in api.log if e[0] == "patch" and e[1].get("metadata")]
    assert "an earlier attempt (2) started the ladder" in caplog.text
    md = _registered(api)["metadata"]
    assert md["narrated_mm_anim"] is None and md["narrated_build_up"] is True
    assert md.get("voice_shape", "") == vc.voice_shape(cards.video_features(script))   # today's shape


@pytest.mark.parametrize("fail", [vc.VoiceFailed("synthesis timed out after 120s"), vc.VoiceOOM("killed (exit -9)"),
                                  OSError("disk full"), "shaping", "patch"])
def test_any_ladder_failure_falls_back_to_todays_narration(tmp_path, anim_variants, caplog, monkeypatch, fail):
    script = _mm_script()
    calls: list = []
    api = _Api(fail_patch=RuntimeError("409 claim lost") if fail == "patch" else None)
    if fail == "shaping":
        monkeypatch.setattr(vc, "_shape_tight", lambda n: (_ for _ in ()).throw(ValueError("odd WAV")))
        runner = _stage_runner(lambda lines, s: 32.0, calls)
    elif fail == "patch":
        runner = _stage_runner(lambda lines, s: 32.0, calls)
    else:
        runner = _stage_runner(lambda lines, s: 32.0, calls, fail=fail)
    with caplog.at_level(logging.ERROR, logger="marketing.voice"):
        out = _run_stage(api, script, runner)
    assert out == {"voice_asset_id": "audio-1"}                                  # never SkipRun
    errors = [r for r in caplog.records if r.levelno == logging.ERROR and "mm_anim voice" in r.getMessage()]
    assert len(errors) == 1 and errors[0].exc_info is not None
    assert "today's narration" in errors[0].getMessage()
    md = _registered(api)["metadata"]
    block = script["build_up"]
    static = [block["hook"], *block["video_script"], script["end_card"]["voice"]]
    assert md["script_sha256"] == vc.script_sha256(script, static) and md["narrated_mm_anim"] is None
    assert md["pipeline_version"] == vc.pipeline_version_for(vc.voice_shape(cards.video_features(script)))
    if fail == "patch":
        assert not any(_is_anim(c[0]) for c in calls)                            # no marker → no ladder at all
    # today's narration got what was left of the ONE budget, never below the reserve
    first_static = next(c for c in calls if not _is_anim(c[0]))
    assert vc.STATIC_VOICE_RESERVE_SECONDS <= first_static[2] <= vc.VOICE_TIMEOUT_SECONDS


def test_a_used_up_ladder_narrates_todays_build_up_and_never_skips(tmp_path, anim_variants, caplog):
    script = _mm_script()
    calls: list = []
    api = _Api()
    with caplog.at_level(logging.WARNING, logger="marketing.voice"):
        out = _run_stage(api, script, _stage_runner(lambda lines, s: 36.0, calls))
    assert out == {"voice_asset_id": "audio-1"}
    assert [len(c[0]) for c in calls if _is_anim(c[0])] == [7, 7, 6, 6]
    assert "today's narration" in caplog.text
    assert _registered(api)["metadata"]["narrated_mm_anim"] is None


# ── fix pass 2026-12-06 (F5/F6): a give-up says why, with its run id and its tries; a re-claim tells "finished,
# then lost" from a crash ──────────────────────────────────────────────────────────────────────────────────────────


def test_a_give_up_keeps_its_tries_and_its_reason_and_names_its_run(tmp_path, anim_variants, caplog):
    script = _mm_script()
    api = _Api()
    with caplog.at_level(logging.WARNING, logger="marketing.voice"):
        _run_stage(api, script, _stage_runner(lambda lines, s: 36.0, []), run={"id": "run-gu", "attempts": 3})
    md = _registered(api)["metadata"]
    assert (md["narrated_mm_anim"], md["narrated_mm_anim_tries"], md["narrated_mm_anim_skip"]) == (None, 4, "no_fit")
    gave_up = [r.getMessage() for r in caplog.records if "gave up" in r.getMessage()]
    assert len(gave_up) == 1 and "run_id=run-gu" in gave_up[0] and "(no_fit)" in gave_up[0]
    # never a done marker after a give-up
    assert not [e for e in api.log if e[0] == "patch" and "mm_anim_voice_done" in (e[1].get("metadata") or {})]


def test_a_spoken_animation_has_no_skip_reason(tmp_path, anim_variants):
    api = _Api()
    _run_stage(api, _mm_script(), _stage_runner(lambda lines, s: 32.0, []))
    md = _registered(api)["metadata"]
    assert (md["narrated_mm_anim"], md["narrated_mm_anim_tries"], md["narrated_mm_anim_skip"]) == (TEACH, 1, None)


def test_the_ladder_reports_a_short_share_with_its_tries(tmp_path, caplog):
    out: dict = {}
    clock = _Clock()
    with caplog.at_level(logging.WARNING, logger="marketing.voice"):
        got = vc.synthesize_anim([(TEACH, _T_LINES)], voice="af_heart", speed=1.0, workdir=tmp_path, heartbeat=None,
                                 runner=_ladder_runner(lambda lines, s: 40.0, [], clock, 50.0), share=100.0,
                                 clock=clock, run_id="run-ss", outcome=out)
    assert got is None and out == {"tries": 1, "reason": "share_short"}
    assert "run_id=run-ss" in caplog.text and "(share_short)" in caplog.text
    fit: dict = {}
    vc.synthesize_anim([(TEACH, _T_LINES)], voice="af_heart", speed=1.0, workdir=tmp_path / "f", heartbeat=None,
                       runner=_ladder_runner(lambda lines, s: 32.0, []), outcome=fit)
    assert fit == {"tries": 1, "reason": None}


def test_a_failed_ladder_says_so_on_the_asset(tmp_path, anim_variants):
    api = _Api()
    _run_stage(api, _mm_script(), _stage_runner(lambda lines, s: 32.0, [], fail=OSError("disk full")))
    md = _registered(api)["metadata"]
    assert (md["narrated_mm_anim"], md["narrated_mm_anim_tries"], md["narrated_mm_anim_skip"]) == (None, 0, "failed")


@pytest.mark.parametrize("where", ["run", "listing"])
@pytest.mark.parametrize("done, reason, wording", [
    (2, "lost", "FINISHED the ladder"),           # the same attempt finished it: its narration was lost later
    (1, "interrupted", "started the ladder"),     # an older attempt's done marker: this one crashed
    (None, "interrupted", "started the ladder"),
])
def test_a_reclaim_tells_a_finished_ladder_from_a_crash(tmp_path, anim_variants, caplog, where, done, reason,
                                                         wording):
    marker = {"mm_anim_voice_try": 2, **({"mm_anim_voice_done": done} if done is not None else {})}
    api = _Api(listing_extra=marker if where == "listing" else None)
    run = {"id": "run-rc", "attempts": 3, "metadata": marker if where == "run" else {}}
    calls: list = []
    with caplog.at_level(logging.WARNING, logger="marketing.voice"):
        _run_stage(api, _mm_script(), _stage_runner(lambda lines, s: 32.0, calls), run=run)
    assert not any(_is_anim(c[0]) for c in calls)
    md = _registered(api)["metadata"]
    assert (md["narrated_mm_anim"], md["narrated_mm_anim_skip"]) == (None, reason)
    msgs = [r.getMessage() for r in caplog.records if "earlier attempt" in r.getMessage()]
    assert len(msgs) == 1 and wording in msgs[0] and "run_id=run-rc" in msgs[0]


def test_a_refused_done_marker_keeps_the_animated_narration(tmp_path, anim_variants, caplog):
    api = _Api(fail_patch=RuntimeError("409 claim lost"), fail_key="mm_anim_voice_done")
    with caplog.at_level(logging.WARNING, logger="marketing.voice"):
        out = _run_stage(api, _mm_script(), _stage_runner(lambda lines, s: 32.0, []))
    assert out == {"voice_asset_id": "audio-1"}
    assert _registered(api)["metadata"]["narrated_mm_anim"] == TEACH
    assert "done marker was not written (RuntimeError: 409 claim lost)" in caplog.text


def test_todays_too_long_verdict_still_stands_after_the_ladder(tmp_path, anim_variants):
    """The static fallback keeps today's behaviour exactly — its own NarrationTooLong skip included."""
    script = _mm_script()
    with pytest.raises(_Skip) as e:
        _run_stage(_Api(), script, _stage_runner(lambda lines, s: 36.0, [], static_line=30.0))
    assert e.value.reason == "narration_too_long"


def test_a_ready_animated_or_static_narration_is_reused_before_any_ladder(tmp_path, anim_variants):
    script = _mm_script()
    store = script["end_card"]["voice"]
    plain = list(_P_LINES[:-1] + (store,))
    md = {"script_sha256": vc.script_sha256(script, plain), "voice": vc.DEFAULT_VOICE, "words": [{"w": "a"}],
          "pipeline_version": vc.pipeline_version_for("tight"), "voice_shape": "tight"}
    api, calls = _Api(assets=[{"id": "a-tight", "kind": "audio", "status": "ready", "metadata": md}]), []
    assert _run_stage(api, script, _stage_runner(lambda lines, s: 32.0, calls)) == {"voice_asset_id": "a-tight"}
    assert calls == [] and not [e for e in api.log if e[0] == "patch"]
    # an earlier attempt's static fallback narration is reused too (its marker is set: no second ladder)
    block = script["build_up"]
    static = [block["hook"], *block["video_script"], store]
    shape = vc.voice_shape(cards.video_features(script))
    md2 = {"script_sha256": vc.script_sha256(script, static), "voice": vc.DEFAULT_VOICE, "words": [{"w": "a"}],
           "pipeline_version": vc.pipeline_version_for(shape), **({"voice_shape": shape} if shape else {})}
    api2 = _Api(assets=[{"id": "a-static", "kind": "audio", "status": "ready", "metadata": md2}])
    assert _run_stage(api2, script, _stage_runner(lambda lines, s: 32.0, calls)) == {"voice_asset_id": "a-static"}
    assert calls == []


def test_mm_animated_without_an_animated_narration_is_todays_stage_key_for_key(tmp_path):
    """`mm_animated` frozen but no animated narration reads (no `mm_anim` block — e.g. the read-back dropped it): no
    marker, no ladder, today's narration and today's metadata, key for key, as without the feature."""
    calls_on, calls_off = [], []
    api_on, api_off = _Api(), _Api()
    _run_stage(api_on, _mm_script(), _stage_runner(lambda lines, s: 32.0, calls_on))
    _run_stage(api_off, _mm_script(("build_up", "short_end")), _stage_runner(lambda lines, s: 32.0, calls_off))
    assert calls_on == calls_off and [c[2] for c in calls_on][0] == vc.VOICE_TIMEOUT_SECONDS
    assert not [e for e in api_on.log if e[0] == "patch"]
    md_on, md_off = _registered(api_on)["metadata"], _registered(api_off)["metadata"]
    assert md_on == md_off and "narrated_mm_anim" not in md_on


def test_the_feature_off_stage_never_reads_the_animated_narrations(tmp_path, monkeypatch):
    """Without `mm_animated` frozen nothing new runs — even where a reader would (wrongly) yield animated narrations."""
    real = cards.narration_variants

    def always(script, features=None):
        voice = script["end_card"]["voice"]
        return real(script, features) + [(TEACH, True, _T_LINES[:-1] + (voice,)), (PLAIN, True, _P_LINES[:-1] + (voice,))]

    monkeypatch.setattr(cards, "narration_variants", always)
    calls: list = []
    api = _Api()
    _run_stage(api, _mm_script(("build_up", "short_end")), _stage_runner(lambda lines, s: 32.0, calls))
    assert not any(_is_anim(c[0]) for c in calls) and calls[0][2] == vc.VOICE_TIMEOUT_SECONDS
    assert "narrated_mm_anim" not in _registered(api)["metadata"]
    assert not [e for e in api.log if e[0] == "patch"]


def test_an_animated_narration_whose_build_up_cannot_be_drawn_here_is_not_tried(tmp_path, anim_variants, caplog):
    """No font: today's build-up is not narrated here (its cover cannot be checked) — so neither is the animation,
    whose fallback draws those frames."""
    script = _mm_script()
    calls: list = []
    api = _Api()
    with caplog.at_level(logging.WARNING, logger="marketing.voice"):
        vc.stage_voice(api, {"id": "run-1"}, {"script": script}, skip=_Skip, uploader=lambda *a, **k: None,
                       hasher=lambda b: "f" * 64, runner=_stage_runner(lambda lines, s: 32.0, calls),
                       encoder=lambda wav, out: (b"m4a", _wav_seconds(wav)))
    assert not any(_is_anim(c[0]) for c in calls)
    assert "is not narrated here" in caplog.text


def test_an_animated_narration_not_ending_on_the_store_line_is_not_tried(tmp_path, monkeypatch, caplog):
    real = cards.narration_variants
    monkeypatch.setattr(cards, "narration_variants",
                        lambda script, features=None: real(script, features) + [(TEACH, True, _T_LINES[:-1])])
    calls: list = []
    with caplog.at_level(logging.ERROR, logger="marketing.voice"):
        _run_stage(_Api(), _mm_script(), _stage_runner(lambda lines, s: 32.0, calls))
    assert not any(_is_anim(c[0]) for c in calls)
    assert "does not end on the store line" in caplog.text
