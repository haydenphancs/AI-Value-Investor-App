"""
Forced-align each Investor Journey card narration clip against its text to get accurate per-WORD
start/end times, so the lesson reading view highlights the exact word being spoken (replacing the
old character-fraction estimate). Reads audio only; never modifies it. No Gemini key needed.

For each narrated card it writes:
    card["readAlongWords"] = [ {text, start, end}, ... ]   (clip-relative seconds)
where readAlongWords[i] corresponds 1:1 to the i-th whitespace token of strip_markup(card["text"])
— the same tokenization iOS uses for its word ranges (JourneyContentStore sets the card's
audioText to text with **markup** stripped; AIVoiceManager splits that on whitespace). So iOS just
picks the active word index by time and the existing word-range highlight becomes accurate.

🔴 It measures the recording the APP PLAYS: `sync_journey_audio.py` runs first and replaces any local
clip that is not byte-identical to the live one. On 2026-12-20 all 207 local clips were ~10% faster than
the live ones, so the published highlight ran up to 1.7 s ahead of the voice. To publish a NEW recording
of an existing clip, pass `--local` here and then `seed_journey.py --force`. What was
measured is written to data/journey_audio_manifest.json, which the seeder checks.

Usage (from backend/):
    ./venv_clone/bin/python scripts/align_journey_audio.py           # all lessons
    ./venv_clone/bin/python scripts/align_journey_audio.py compound  # lesson-key / clip prefix filter
    ./venv_clone/bin/python scripts/align_journey_audio.py --local   # measure the local clips

Run this with venv_clone, NOT venv. venv_clone pins torch/torchaudio 2.6.0 via
requirements_clone.txt; the main venv's torchaudio is unpinned (2.9.1 today) and prints a stale
"forced_align will be removed in 2.9" warning — stale because upstream PRESERVED forced_align
(pytorch/audio#3902, edited 2026-01-22) and MMS_FA is still in current stable. Nothing is broken
on the main venv, but nothing records which version works there either, so a rebuild on a new
machine resolves to whatever torchaudio is current — and torchaudio is in maintenance and was
dropped from PyTorch's official install instructions at 2.10. Verified byte-identical output
between 2.6.0 and 2.9.1. Do not "fix" these commands back to ./venv/bin/python.
"""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _forced_align as fa  # noqa: E402
import _journey_audio_manifest as jm  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
BACKEND = Path(__file__).resolve().parents[1]
_FRONTEND_JSON = REPO / "frontend/ios/ios/Resources/Journey/journey_lessons.json"
JSON_PATH = _FRONTEND_JSON if _FRONTEND_JSON.exists() else BACKEND / "data/journey_lessons.json"
_VENDORED = BACKEND / "data/journey_lessons.json"
AUDIO_DIR = BACKEND / "data/journey_audio"

only = next((a for a in sys.argv[1:] if not a.startswith("-")), None)
LOCAL = "--local" in sys.argv


def make_local_match_live() -> None:
    """Run the sync in the MAIN venv: this one (torch) has no supabase package. A failure stops the
    run, because aligning against whatever happens to be on disk is how the timings went wrong."""
    cmd = [str(BACKEND / "venv/bin/python"), str(BACKEND / "scripts/sync_journey_audio.py")]
    done = subprocess.run(cmd + ([only] if only else []), cwd=BACKEND)
    if done.returncode:
        raise SystemExit("align_journey: could not make the local clips match the live ones. "
                         "Nothing was measured. --local measures the local files on purpose.")


def ensure_clip(clip: str) -> Path | None:
    local = AUDIO_DIR / f"{clip}.m4a"
    return local if local.exists() else None


def align_card(clip: str, text: str, manifest: dict) -> list | None:
    m4a = ensure_clip(clip)
    if m4a is None:
        return None
    display = fa.strip_markup(text).split()
    norm = [fa.normalize_word(w) for w in display]
    idxs = [k for k, n in enumerate(norm) if n]
    if not idxs:
        return None
    waveform, sr = fa.load_waveform(m4a)
    # Forced alignment ALWAYS returns spans, even for words the clip never says. So a card whose words
    # changed while its recording did not is refused: the old voice would be published under new text.
    blob = jm.fingerprint(m4a.read_bytes())
    spoken = jm.spoken_hash(text)
    known = manifest.get(clip)
    if known and jm.same_recording(known, blob) and known.get("words") not in (None, spoken):
        raise SystemExit(f"align_journey: the text of {clip} changed but its recording did not. Record "
                         f"it again (delete {clip}.m4a, run clone_learn_audio.py), then --local.")
    spans, total = fa.align_word_spans(waveform, sr, [norm[k] for k in idxs])
    timings = [None] * len(display)
    for p, k in enumerate(idxs):
        timings[k] = spans[p]
    filled = fa.fill_gaps(timings, total)
    manifest[clip] = {**blob, "seconds": round(total, 2), "words": spoken}
    return [{"text": display[k], "start": round(s, 2), "end": round(e, 2)}
            for k, (s, e) in enumerate(filled)]


def main():
    if not LOCAL:
        make_local_match_live()
    manifest = jm.load()
    data = json.loads(JSON_PATH.read_text())
    aligned = skipped = 0
    for lesson in data["lessons"]:
        cards = lesson["cards"]
        key = next((c.get("audioClip") for c in cards if c.get("audioClip")), "") or ""
        if only and not key.startswith(only):
            continue
        print(f"[{lesson['title']}]")
        for card in cards:
            clip = card.get("audioClip")
            text = card.get("text")
            if not clip or not text:
                continue
            words = align_card(clip, text, manifest)
            if words:
                card["readAlongWords"] = words
                aligned += 1
                print(f"  {clip:28s} {len(words):3d} words  ({words[-1]['end']:.1f}s)")
            else:
                skipped += 1
                print(f"  {clip:28s} skipped (no audio / no alignable words)")

    JSON_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    if _VENDORED != JSON_PATH and _VENDORED.exists():
        _VENDORED.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        print(f"(also updated vendored {_VENDORED.relative_to(BACKEND)})")
    jm.save(manifest)
    print(f"\nwrote readAlongWords into {JSON_PATH.name}: {aligned} cards aligned, {skipped} skipped")
    print("Next: ./venv/bin/python scripts/seed_journey.py   (re-seed lessons with timings)")


if __name__ == "__main__":
    from _cli_flags import check_flags

    check_flags(sys.argv, known={"--local"}, doc=__doc__)
    main()
