"""verify_learn_voice.py — does a narration clip carry the catalog's voice?

The catalog has ONE narrator: the Chatterbox clone of caydex_voice_achird_v2.wav, shared by every
Money Moves article and all 207 Investor Journey cards. Three clips once shipped in Gemini's
`Achird` instead, and nothing noticed for a week — it is not the kind of thing a schema test or a
build can see.

tests/test_money_moves_catalog_parity.py pins this too, but only for PUBLISHED clips: it divides by
the authored `audioDurationSeconds`, which does not exist until alignment has run. This is the
STAGING gate — it decodes the audio itself, so it works on a freshly rendered clip before anything
has been written back to the JSON, and before a bad render can be moved into the live directory.

    ./venv/bin/python scripts/verify_learn_voice.py data/money_moves_audio_clone/*.m4a
    ./venv/bin/python scripts/verify_learn_voice.py --baseline      # re-measure the reference band
    ./venv/bin/python scripts/verify_learn_voice.py --journey [prefix]  # Investor Journey, per LESSON

Exit 0 = every clip is in-band. Exit 1 = at least one is not; the reason is named per clip.
Needs ffmpeg/ffprobe and numpy (a script, not a test — the suite stays hermetic).

The pace is SPOKEN words per minute (`learn_narrator.timings.spoken_word_count`: "$574.8 billion" is
eight words), the basis the narrator's tempo pass and its own copy of this gate use since 2026-11-01.
On whitespace tokens a figure-dense render sped up to "165 WPM" passed while narrating ~25% too fast
(the W44 Deep Dive). The band is unchanged: the 23 catalog clips measure 155.8-161.7 spoken WPM.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
from learn_narrator import timings as tm  # noqa: E402 — pure stdlib: the narrator's spoken form

SR = 16000

# Measured 2026-08-22 over all 13 clone clips + a 362 s Investor Journey sample. The Gemini
# renders they exclude sat at 124-126 Hz / 170 WPM / 9.7k B/s, well outside every band.
F0_HZ = (130.0, 142.0)          # clone 132.2-137, Journey 133.3; Gemini 124-128. The floor sits
                                # BETWEEN the two clusters, not on one: at 128.0 it exactly equalled
                                # nvidias-ai-dominance and let a known-bad clip through this axis.
                                # Pitch is the weakest of the four anyway — the clone reference was
                                # cut from a Gemini Achird narration, so the voices are related.
                                # Encode and pace are what separate them cleanly.
WPM = (144.0, 166.0)            # TARGET_WPM 165 -> ~158 after block pauses; one clip re-speeded to 150
BYTES_PER_SEC = (11_500, 14_000)  # -b:a 96k; ffmpeg's default (Gemini path) lands ~9.7k. The ceiling was
                                  # 12,800 (local ffmpeg 7.0 encodes, ~12.1k); the narrator image's ffmpeg 5.1
                                  # overshoots 96k (12,629 and 12,888 on Railway, 2026-10-24/30), so it is
                                  # Kokoro's 14,000: the floor separates the voices, the ceiling only
                                  # catches a stereo / 128k+ encode (16k+).
LUFS = (-17.5, -14.5)
# Journey cards are 5-20 s, too short to judge one by one (a single card's pitch runs 116-190 Hz), so
# they are judged per LESSON. Measured 2026-12-20 over the 207 live recordings, 27 lessons: median
# pitch 130.1-144.2 Hz, pace 165.1-169.6 spoken WPM (no block pauses, so above the article band).
JOURNEY_F0_HZ = (128.5, 147.0)
JOURNEY_WPM = (161.0, 173.0)


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


def duration(p: Path) -> float:
    out = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "csv=p=0", str(p)]).stdout.strip()
    return float(out) if out else 0.0


def median_f0(p: Path) -> float:
    """Median voiced pitch via frame autocorrelation. No model, no extra dependency — the point is
    to separate two narrators that differ by ~10 Hz, not to transcribe."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(p), "-ac", "1",
                          "-ar", str(SR), "-f", "s16le", "-"], capture_output=True).stdout
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    W, H = int(0.040 * SR), int(0.020 * SR)
    lo, hi = int(SR / 300), int(SR / 70)          # 70-300 Hz search window
    out = []
    for i in range(0, max(0, len(x) - W), H):
        fr = x[i:i + W]
        if np.sqrt((fr ** 2).mean()) < 0.02:       # silence
            continue
        fr = fr - fr.mean()
        ac = np.correlate(fr, fr, "full")[W - 1:]
        if ac[0] <= 0:
            continue
        seg = ac[lo:hi]
        if not len(seg):
            continue
        k = int(np.argmax(seg)) + lo
        if ac[k] / ac[0] < 0.30:                   # unvoiced / weakly periodic
            continue
        out.append(SR / k)
    return float(np.median(out)) if out else float("nan")


def lufs(p: Path) -> float:
    err = _run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(p),
                "-filter:a", "loudnorm=print_format=json", "-f", "null", "-"]).stderr
    m = re.search(r'"input_i"\s*:\s*"?(-?[\d.]+)', err)
    return float(m.group(1)) if m else float("nan")


def _catalog() -> dict[str, dict]:
    j = BACKEND.parent / "frontend/ios/ios/Resources/MoneyMoves/money_moves.json"
    if not j.exists():
        j = BACKEND / "data/money_moves.json"
    return {a["slug"]: a for a in json.loads(j.read_text(encoding="utf-8"))["articles"]}


def spoken_words(article: dict) -> int:
    """The words the voice SAYS across generate_money_moves_audio.narration_blocks' blocks — title,
    subtitle, section titles and every spoken body block, markup stripped — in the narrator's spoken
    form (`tm.spoken_word_count`), never whitespace tokens."""
    b = [article.get("title"), article.get("subtitle")]
    for s in article.get("sections", []):
        b.append(s.get("title"))
        for blk in s.get("content", []):
            k = blk.get("type")
            if k in ("paragraph", "subheading", "quote", "callout") and blk.get("text"):
                b.append(blk["text"])
            elif k == "bulletList":
                b += (blk.get("items") or [])
    return sum(tm.spoken_word_count(re.sub(r"\*\*", "", x)) for x in b if x)


def journey_problems(f0: float, wpm: float, bps: float) -> list[str]:
    """Why a lesson does not sound like the others. A NaN fails: unmeasured is not in-band."""
    bands = (("pitch", f0, JOURNEY_F0_HZ, "Hz"), ("pace", wpm, JOURNEY_WPM, "spoken WPM"),
             ("encode", bps, BYTES_PER_SEC, "B/s"))
    return [f"{name} {value:.1f} {unit} outside {band}"
            for name, value, band, unit in bands if not band[0] <= value <= band[1]]


def journey(prefix: str) -> int:
    lessons = json.loads((BACKEND / "data/journey_lessons.json").read_text(encoding="utf-8"))["lessons"]
    checked = bad = 0
    for lesson in lessons:
        cards = [c for c in lesson["cards"] if c.get("audioClip")]
        if not cards or not cards[0]["audioClip"].startswith(prefix):
            continue
        checked += 1
        paths = [BACKEND / "data/journey_audio" / f"{c['audioClip']}.m4a" for c in cards]
        missing = [p.name for p in paths if not p.exists() or duration(p) <= 0]
        if missing:
            why = [f"missing or unreadable: {', '.join(missing)}"]
        else:
            seconds = sum(duration(p) for p in paths)
            words = sum(tm.spoken_word_count(c["text"].replace("**", "")) for c in cards)
            why = journey_problems(float(np.median([median_f0(p) for p in paths])), words / seconds * 60,
                                   sum(p.stat().st_size for p in paths) / seconds)
        bad += bool(why)
        print(f"{lesson['title']:<32}{'FAIL  ' + '; '.join(why) if why else 'OK'}")
    if not checked:
        print(f"no lesson's clips start with {prefix!r}")
        return 2
    print(f"\n{checked - bad}/{checked} lessons in-band")
    return 1 if bad else 0


def main() -> int:
    if "--journey" in sys.argv:
        rest = [a for a in sys.argv[1:] if a != "--journey"]
        return journey(rest[0] if rest else "")
    args = [a for a in sys.argv[1:] if a != "--baseline"]
    if "--baseline" in sys.argv:
        args = [str(p) for p in sorted((BACKEND / "data/money_moves_audio").glob("*.m4a"))]
    if not args:
        print(__doc__)
        return 2

    cat = _catalog()
    print(f"{'clip':<42}{'F0':>7}{'WPM':>7}{'B/s':>8}{'LUFS':>8}  verdict")
    bad = 0
    for a in args:
        p = Path(a)
        if not p.exists():
            print(f"{p.name:<42}{'':>30}  MISSING"); bad += 1; continue
        d = duration(p)
        if d <= 0:
            print(f"{p.name:<42}{'':>30}  UNREADABLE"); bad += 1; continue
        art = cat.get(p.stem)
        f0 = median_f0(p)
        w = (spoken_words(art) / d * 60) if art else float("nan")
        bps = p.stat().st_size / d
        lu = lufs(p)
        why = []
        if not F0_HZ[0] <= f0 <= F0_HZ[1]:
            why.append(f"pitch {f0:.1f}Hz outside {F0_HZ} — likely NOT the clone voice")
        if art and not WPM[0] <= w <= WPM[1]:
            why.append(f"pace {w:.1f} spoken WPM outside {WPM}")
        if not BYTES_PER_SEC[0] <= bps <= BYTES_PER_SEC[1]:
            why.append(f"encode {bps:.0f} B/s outside {BYTES_PER_SEC} — wrong bitrate flag?")
        if not LUFS[0] <= lu <= LUFS[1]:
            why.append(f"loudness {lu:.2f} LUFS outside {LUFS}")
        if art is None:
            why.append("slug not in the catalog — filename typo?")
        ok = not why
        bad += 0 if ok else 1
        print(f"{p.stem:<42}{f0:>7.1f}{w:>7.1f}{bps:>8.0f}{lu:>8.2f}  {'OK' if ok else 'FAIL'}")
        for r in why:
            print(f"    - {r}")
    print(f"\n{len(args) - bad}/{len(args)} in-band")
    if bad:
        print("Re-render the failures with CLONE_MODE=block scripts/clone_learn_audio.py "
              "(ref caydex_voice_achird_v2.wav) — do NOT move them into the live dir.")
    return 1 if bad else 0


if __name__ == "__main__":
    from _cli_flags import check_flags

    check_flags(sys.argv, known={"--baseline", "--journey"}, doc=__doc__)
    raise SystemExit(main())
