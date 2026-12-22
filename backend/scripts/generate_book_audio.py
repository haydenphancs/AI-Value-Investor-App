"""
Generate ONE Achird narration (~170 WPM) per BOOK for the Book Library.

Unlike Money Moves (one clip per article) and Journey (one clip per card), a book is a SINGLE
.m4a covering all of its cores in order, with:
  - a natural, VARIED connecting sentence (bridge) leading into each core — never a fixed
    template — that nods to the previous theme and names the next core,
  - a short SILENCE break between cores,
  - each core's action plan SPOKEN at its end (`action_plan_narration`) but never timed or
    highlighted: the read-along stops at the plan's heading,
and it emits a per-book MANIFEST recording where each core STARTS (seconds) in the final
audio, so the iOS core timeline can show a timestamp under each core number ("1" -> "0:00",
"2" -> "1:34", ...) and book-level playback can seek(to:) a core's start.

Core text is read from the SAME authored source the Swift content is generated from
(documents/Books/<book>/core N.txt) via gen_books_swift.parse_core, so narration and the
on-screen cores never drift. Action-plan steps live in parse_core's `action` (spoken last, by `action_plan_narration`);
the only action artifact left in `sections` is the "The Action Plan" heading, which we drop.

Pipeline per core SEGMENT (bridge + body): chunk under the TTS input cap -> Gemini TTS PCM ->
concat -> ffmpeg atempo to TARGET_WPM. Segments are concatenated in the PCM domain with a
fixed silence between them, then encoded once to .m4a. Timestamps are measured from the
normalized PCM, so they are exact.

Output (from backend/):
  backend/data/book_audio/<order>_<slug>.m4a
  backend/data/book_audio/<order>_<slug>.manifest.json

Usage:
  ./venv/bin/python scripts/generate_book_audio.py 1        # curriculum order 1 (Rich Dad Poor Dad)
  ./venv/bin/python scripts/generate_book_audio.py 1 --force
"""
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

import httpx

# parse_core / BOOKS / BD live in the Swift content generator. Importing it is side-effect free
# since 2026-09-25 (its generation moved under `__main__`); run `scripts/gen_books_swift.py`
# yourself to regenerate BooksContent.swift. The redirect stays as harmless belt-and-braces.
sys.path.insert(0, str(Path(__file__).resolve().parent))
with contextlib.redirect_stdout(io.StringIO()):
    import gen_books_swift as g  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]                 # backend/
OUT = ROOT / "data/book_audio"
OUT.mkdir(parents=True, exist_ok=True)

# Prefer the process env (Railway injects GEMINI_API_KEY); fall back to backend/.env locally.
KEY = os.environ.get("GEMINI_API_KEY")
_env_file = ROOT / ".env"
if not KEY and _env_file.exists():
    for line in _env_file.read_text().splitlines():
        if line.startswith("GEMINI_API_KEY="):
            KEY = line.split("=", 1)[1].strip().strip('"').strip("'")
# Importable without a key for the clone path (which only uses the text helpers below).
# Only the Gemini TTS path (direct run) needs the key, so fail fast only when run as __main__.
if not KEY and __name__ == "__main__":
    raise SystemExit("GEMINI_API_KEY not found in env or backend/.env")

MODEL = "gemini-2.5-flash-preview-tts"
URL = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent?key={KEY}"
TARGET_WPM = 170                 # default pace; per-book overrides live in BOOK_VOICES
MAX_CHUNK_CHARS = 6000           # ONE TTS call per core (a core ≈ a few min = TTS's consistency sweet
                                 # spot); only an unusually long core splits. Bigger = fewer "takes"
                                 # = a core sounds uniform throughout (no mid-core voice/speed drift).
BREAK_SECONDS = 2.5              # silence between cores ("a short break for each core")
_TRUNCATION_WPM = 230            # native pace above this ⇒ the model truncated the take → split & retry

# Common narration directive appended after each book's persona style.
_NARRATOR = ("Use natural pauses at the periods, and let the transitions between chapters breathe. "
             "Read the following:\n\n")

# Per-book "author voice": Gemini prebuilt voice + persona narration style + pace (WPM) + optional
# pitch shift (semitones; negative = lower). Keyed by curriculum order; unlisted books fall back to
# DEFAULT_BOOK. Chosen via the voice auditions in scripts/gen_voice_samples.py.
DEFAULT_BOOK = {"voice": "Achird", "wpm": TARGET_WPM,
                "style": "You are a warm, articulate audiobook narrator guiding a curious learner "
                         "through a classic investing book. Speak in a clear, engaging, "
                         "conversational tone, never robotic. "}
BOOK_VOICES: dict[int, dict] = {
    1:  {**DEFAULT_BOOK},  # Rich Dad Poor Dad — Kiyosaki (already shipped on Achird)
    2:  {"voice": "Iapetus",       "wpm": 150, "style": "Read this as an erudite, classically-educated finance professor — articulate, precise, emotionally detached and measured, with dry wit and dignified, calm authority. "},  # matches the 1_erudite_professor_Iapetus audition (descriptor, never "narrate as <person>")
    3:  {"voice": "Puck",          "wpm": 172, "style": "Read this as a calm, thoughtful modern essayist — reflective, intimate and understated, with gentle pacing. "},  # matches the 4_modern_essayist_Puck audition (a person-name direction pulled Puck off-character)
    4:  {"voice": "Enceladus",     "wpm": 170, "style": "Read this as a seasoned, sharp stock-picker — engaging and lively, but in a mature, refined older man's voice; not folksy, not regional. "},
    5:  {"voice": "Schedar",       "wpm": 160, "style": "Read this as a meticulous, reserved, scholarly analyst — even, careful, methodical and precise, slightly formal. "},
    6:  {"voice": "Alnilam",       "wpm": 160, "style": "Read this as a principled elder statesman of investing — steady, firm, full of conviction, plain and direct. "},
    7:  {"voice": "Orus",          "wpm": 160, "style": "Read this as a witty professor emeritus and a normal older man — clear and plain-spoken, in a low, measured register, lightly amused. "},
    8:  {"voice": "Iapetus",       "wpm": 150, "style": "Read this as a warm, wise, plain-spoken older man — patient and unhurried, with gentle good humor, in a neutral American accent, not a strong regional or folksy twang. "},  # shares book 2's Iapetus voice @ 150 WPM (slower; was Zubenelgenubi @ 160 — read too fast)
    9:  {"voice": "Achird",        "wpm": 160, "pitch": -1, "style": "Read this as a friendly, patient teacher explaining a clever idea simply to a curious beginner — warm and a touch playful. "},
    10: {"voice": "Sadaltager",    "wpm": 160, "style": "Read this as a seasoned, contemplative investor weighing each idea — calm gravitas, thoughtful and measured. "},
}

# Deliberately slow and steady to stay under the free-tier rate limits. Override with TTS_THROTTLE.
THROTTLE_SECONDS = float(os.environ.get("TTS_THROTTLE", "20"))
MAX_429_WAIT = 120

# ---------------------------------------------------------------------------------------------
# Bridges (connecting sentences). Hand-authored per book for quality — index 0 is the lead-in to
# core 1 (a short book intro), index i is the lead-in to core i+1. Each bridge NAMES its core, so
# the body narration omits the title (no double-read). Keep them VARIED — never one template.
# Books without an entry fall back to _generic_bridges() so the script still works.
# ---------------------------------------------------------------------------------------------
BRIDGES: dict[int, list[str]] = {
    1: [  # Rich Dad Poor Dad — Robert T. Kiyosaki (7 cores)
        "Welcome to Rich Dad Poor Dad, by Robert Kiyosaki. Over the next seven cores, we'll "
        "rewire how you think about money, work, and wealth. Let's begin with the foundation of "
        "it all: De-Programming the Employee Mindset.",

        "So that's the first job — breaking the employee programming that keeps most people "
        "stuck. Once your mindset shifts, you need a way to keep score that actually reflects "
        "wealth. That brings us to Core 2: Mastering the Financial Scorecard.",

        "Now that you can read the real scoreboard, a new question appears — how do you keep more "
        "of what you earn instead of handing it away? That's the heart of the next core: The "
        "Corporate Shield Strategy.",

        "With your earnings protected, it's time to go on offense. The wealthy don't wait for "
        "opportunity; they train themselves to see it everywhere. Step into Core 4: The "
        "Opportunity Hunter.",

        "Spotting an opportunity is one thing — being equipped to seize it is another. Which is "
        "why this next core flips the usual advice on its head: Trading Security for Skills.",

        "But here's the twist: knowledge alone has never made anyone rich. The real battle is the "
        "one inside your own head. So next, we face Core 6: Conquering the Inner Saboteur.",

        "You've done the hard mental work — the mindset, the money skills, the courage. All "
        "that's left now is to actually begin. Let's close the book with the First 3 Steps "
        "Launchpad.",
    ],
}

_GENERIC_TEMPLATES = [
    "Now, let's move on to {title}.",
    "That leads us naturally to the next core: {title}.",
    "With that in mind, we turn to {title}.",
    "Next up: {title}.",
    "Building on that, here's {title}.",
    "Which brings us to {title}.",
]


def _spoken_name(author: str) -> str:
    """The author's name as the narrator says it: without a MIDDLE initial ("John C. Bogle" -> "John
    Bogle"), as book 1's hand-written opening already says "Robert Kiyosaki". The initial's full stop
    split the generic opening into two sentences, "..., by John C." and "Bogle.", recorded that way in
    books 6 and 7 with a pause inside the name and a one-word sentence (2026-12-21). An initial that
    opens a name ("J. K. Rowling") is kept: only one after a whole word is dropped."""
    return re.sub(r"(?<=[a-z] )[A-Z]\.\s+(?=[A-Z])", "", author).strip()


def _generic_bridges(book_title: str, author: str, titles: list[str]) -> list[str]:
    """Fallback varied bridges for a book without a hand-authored set."""
    out = [f"Welcome to {book_title}, by {_spoken_name(author)}. Let's begin with the first core: {titles[0]}."]
    for i, t in enumerate(titles[1:]):
        out.append(_GENERIC_TEMPLATES[i % len(_GENERIC_TEMPLATES)].format(title=t))
    return out


def slugify(s: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", s.lower())).strip("-")


def strip_markup(s: str) -> str:
    return re.sub(r"\*\*", "", s or "")


def fmt_ts(seconds: float) -> str:
    m, s = divmod(int(round(seconds)), 60)
    return f"{m}:{s:02d}"


def body_blocks(title: str, sections: list[tuple[str, str]]) -> list[str]:
    """Spoken blocks for a core: every section EXCEPT the action-plan heading. Title is omitted
    because the bridge already names the core."""
    blocks = []
    for kind, text in sections:
        if kind == "heading" and re.search(r"action\s+plan", text, re.I):
            continue
        blocks.append(strip_markup(text))
    return [b for b in blocks if b]


def action_recap(action: list[tuple[str, str]]) -> str:
    """A brief, naturally-phrased spoken close listing the core's action-step TITLES (not their full
    descriptions) — gives audio listeners the actionable payoff. Spoken at the end of the core but
    NOT part of the read-along (the action plan renders as on-screen checklist cards). Returns ''
    when the core has no action plan. align_book_audio feeds this same text to the aligner as
    discarded context so the body-sentence timings stay accurate."""
    titles = [strip_markup(t).strip().rstrip(".") for t, _ in action if t and t.strip()]
    if not titles:
        return ""
    if len(titles) == 1:
        return f"To put this into practice, here's your action step: {titles[0]}."
    joined = "; ".join(titles[:-1]) + f"; and {titles[-1]}"
    return f"To put this into practice, here are your action steps: {joined}."


_NUM_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six",
              7: "seven", 8: "eight", 9: "nine", 10: "ten", 11: "eleven", 12: "twelve"}
# Rotated per core so a 12-core book doesn't open every action plan the same way.
_AP_INTROS = [
    "Now, let's turn insight into action.",
    "Knowing is only half the battle — here's the other half.",
    "Before we move on, let's make this practical.",
    "Ideas are only worth what you do with them, so let's get to work.",
    "Here's where the reading becomes doing.",
]


def action_plan_narration(action: list[tuple[str, str]], core_index: int = 0) -> list[str]:
    """FULL spoken action plan — a natural spoken intro (rotated per core for variety), then each
    action item read by its name + description. The items are NOT ordered steps, so there's no
    "first/second/step N" framing — the intro just notes how many there are. Returns spoken blocks
    (or [] if no action plan). Spoken by the voice-clone narrator at the core's end; NOT highlighted
    (the action plan renders as on-screen checklist cards)."""
    items = [(strip_markup(t).strip().rstrip(".:"), strip_markup(d).strip())
             for t, d in action if t and t.strip()]
    if not items:
        return []
    n = len(items)
    opener = _AP_INTROS[core_index % len(_AP_INTROS)]
    count = "one thing" if n == 1 else f"{_NUM_WORDS.get(n, str(n))} things"
    blocks = [f"{opener} Here's your action plan — {count} to put into practice."]
    for t, d in items:
        blocks.append(f"{t}. {d}" if d else f"{t}.")
    return blocks


def chunk_blocks(blocks: list[str], limit: int = MAX_CHUNK_CHARS) -> list[list[str]]:
    """Group blocks into chunks under `limit` chars (never splitting a single block). Returns each
    chunk as a LIST of blocks (so a chunk can be re-split if its take comes back truncated). With the
    6000-char limit this is normally ONE chunk per core."""
    chunks, cur, cur_len = [], [], 0
    for b in blocks:
        if cur and cur_len + len(b) + 1 > limit:
            chunks.append(cur)
            cur, cur_len = [], 0
        cur.append(b)
        cur_len += len(b) + 1
    if cur:
        chunks.append(cur)
    return chunks


def synth_pcm(text: str, voice: str, style: str):
    body = {
        "contents": [{"parts": [{"text": style + text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
    }
    for attempt in range(8):
        r = httpx.post(URL, json=body, timeout=180)
        if r.status_code == 200:
            part = r.json()["candidates"][0]["content"]["parts"][0]
            pcm = base64.b64decode(part["inlineData"]["data"])
            mime = part["inlineData"].get("mimeType", "")
            rate = int(mime.split("rate=")[1].split(";")[0]) if "rate=" in mime else 24000
            return pcm, rate
        if r.status_code == 429:
            wait = min(MAX_429_WAIT, int(r.headers.get("retry-after", 0)) or (10 * (attempt + 1)))
            print(f"      429 rate-limited; waiting {wait}s (attempt {attempt + 1}/8)")
            time.sleep(wait)
            continue
        if r.status_code >= 500:
            time.sleep(3)
            continue
        raise RuntimeError(f"TTS request failed: HTTP {r.status_code}")  # no URL (carries key)
    raise RuntimeError("TTS request failed after repeated 429s (likely a daily quota cap)")


def _synth_take(blocks: list[str], voice: str, style: str) -> tuple[bytes, int]:
    """Synthesize `blocks` as ONE take (joined). Truncation guard: if the returned audio is far too
    short for the word count (native pace > _TRUNCATION_WPM), the model truncated — split the block
    list in half and retry each part, so no narration is silently dropped."""
    words = sum(len(b.split()) for b in blocks)
    pcm, rate = synth_pcm("\n".join(blocks), voice, style)
    secs = len(pcm) / 2 / rate
    native_wpm = (words / secs * 60) if secs else 0.0
    if native_wpm > _TRUNCATION_WPM and len(blocks) > 1:
        mid = len(blocks) // 2
        print(f"      ⚠ truncation suspected ({native_wpm:.0f} WPM over {secs:.0f}s) — "
              f"splitting {len(blocks)}→{mid}+{len(blocks) - mid} blocks and retrying")
        time.sleep(THROTTLE_SECONDS)
        a, rate = _synth_take(blocks[:mid], voice, style)
        time.sleep(THROTTLE_SECONDS)
        b, rate = _synth_take(blocks[mid:], voice, style)
        return a + b, rate
    return pcm, rate


def synth_segment(blocks: list[str], tmp: Path, name: str, voice: str, style: str, wpm: int) -> tuple[bytes, int]:
    """Synthesize one core segment (bridge + body + action recap) as a SINGLE take (one TTS call per
    core — only an unusually long core splits), then normalize its pace to `wpm`. One take per core
    means a core has no internal voice/speed/volume seams."""
    chunks = chunk_blocks(blocks)
    words = sum(len(b.split()) for b in blocks)
    pcm_all, rate = b"", 24000
    for i, blist in enumerate(chunks):
        pcm, rate = _synth_take(blist, voice, style)
        pcm_all += pcm
        if i < len(chunks) - 1:
            time.sleep(THROTTLE_SECONDS)

    native_secs = len(pcm_all) / 2 / rate
    native_wpm = (words / native_secs * 60) if native_secs else wpm
    atempo = max(0.5, min(2.0, wpm / native_wpm))

    raw = tmp / f"{name}.raw.wav"
    norm = tmp / f"{name}.norm.wav"
    with wave.open(str(raw), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(pcm_all)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw),
                    "-filter:a", f"atempo={atempo:.4f}", str(norm)], check=True)
    with wave.open(str(norm), "rb") as w:
        out_rate = w.getframerate()
        out_pcm = w.readframes(w.getnframes())
    raw.unlink(missing_ok=True); norm.unlink(missing_ok=True)
    return out_pcm, out_rate


def _segment_with_cache(cache_dir: Path, num: int, blocks: list[str], tmp: Path,
                        voice: str, style: str, wpm: int) -> tuple[bytes, int, bool]:
    """synth_segment with a per-core CHECKPOINT, so a quota-interrupted run resumes for free instead
    of re-spending TTS quota on cores it already made. Caches the normalized core PCM as a WAV keyed
    by a hash of (voice, wpm, style, text); a re-run reuses it when nothing changed and re-synthesizes
    only on a hash miss (edited text / different voice or pace). Returns (pcm, rate, from_cache)."""
    cache_dir.mkdir(exist_ok=True)
    key = hashlib.sha1("\x1f".join([voice, str(wpm), style, *blocks]).encode()).hexdigest()[:12]
    cache_file = cache_dir / f"core{num}_{key}.wav"
    for stale in cache_dir.glob(f"core{num}_*.wav"):     # drop checkpoints for older text/voice/pace
        if stale != cache_file:
            stale.unlink(missing_ok=True)
    if cache_file.exists():
        with wave.open(str(cache_file), "rb") as w:
            return w.readframes(w.getnframes()), w.getframerate(), True
    pcm, rate = synth_segment(blocks, tmp, f"core{num}", voice, style, wpm)
    with wave.open(str(cache_file), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(pcm)
    return pcm, rate, False


def render_book(order: int, force: bool) -> None:
    entry = next((b for b in g.BOOKS if b[0] == order), None)
    if entry is None:
        raise SystemExit(f"No book with curriculum order {order} in gen_books_swift.BOOKS")
    _, dirname, btitle, bauthor = entry
    slug = slugify(btitle)
    cfg = BOOK_VOICES.get(order, DEFAULT_BOOK)
    voice = cfg["voice"]
    wpm = cfg["wpm"]
    pitch = cfg.get("pitch", 0)
    style = cfg["style"] + _NARRATOR
    m4a = OUT / f"{order}_{slug}.m4a"
    manifest_path = OUT / f"{order}_{slug}.manifest.json"
    if m4a.exists() and not force:
        raise SystemExit(f"{m4a.name} exists; pass --force to regenerate.")

    d = g.BD / dirname
    cores = sorted([p for p in d.glob("*.txt") if re.fullmatch(r"core\s+\d+", p.stem, re.I)],
                   key=g.core_num)
    parsed = [(g.core_num(p), *g.parse_core(p)) for p in cores]  # (num, title, sections, action, ...)

    titles = [title for _, title, *_ in parsed]
    bridges = BRIDGES.get(order) or _generic_bridges(btitle, bauthor, titles)
    if len(bridges) != len(parsed):
        raise SystemExit(f"bridge count {len(bridges)} != core count {len(parsed)} for order {order}")

    print(f"\n[{btitle}] {len(parsed)} cores · voice={voice} @ {wpm} WPM"
          f"{f' · pitch {pitch}st' if pitch else ''} -> {m4a.name}")
    tmp = OUT / f".tmp_{order}"
    tmp.mkdir(exist_ok=True)
    cache_dir = OUT / f".cache_{order}"         # per-core checkpoints — survive a quota interruption

    final_pcm, rate = b"", 24000
    silence = b""
    cores_manifest = []
    for idx, (num, title, sections, action, *_rest) in enumerate(parsed):
        blocks = [bridges[idx]] + body_blocks(title, sections)
        recap = action_recap(action)            # brief spoken action-plan close (not highlighted)
        if recap:
            blocks.append(recap)
        words = sum(len(b.split()) for b in blocks)
        print(f"  core {num} '{title}' (~{words} words incl. bridge + action recap)")
        seg_pcm, rate, cached = _segment_with_cache(cache_dir, num, blocks, tmp, voice, style, wpm)
        if cached:
            print("    [resumed from checkpoint — no TTS call]")
        if not silence:
            silence = b"\x00\x00" * int(rate * BREAK_SECONDS)

        start_seconds = len(final_pcm) / 2 / rate
        cores_manifest.append({
            "number": num,
            "title": title,
            "start_seconds": round(start_seconds, 2),
            "start_label": fmt_ts(start_seconds),
        })
        final_pcm += seg_pcm
        if idx < len(parsed) - 1:
            final_pcm += silence            # break AFTER each core except the last
        if not cached:
            time.sleep(THROTTLE_SECONDS)     # only pace real API calls; cached cores are instant

    total_seconds = len(final_pcm) / 2 / rate
    final_wav = tmp / "book.wav"
    with wave.open(str(final_wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(final_pcm)
    enc = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(final_wav)]
    if pitch:                                   # shift the whole book's pitch (semitones), keep duration
        f = 2 ** (pitch / 12)
        enc += ["-af", f"asetrate={rate}*{f:.6f},aresample={rate},atempo={1 / f:.6f}"]
    enc += [str(m4a)]
    subprocess.run(enc, check=True)
    final_wav.unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        tmp.rmdir()

    manifest = {
        "curriculum_order": order,
        "book_title": btitle,
        "author": bauthor,
        "slug": slug,
        "audio_file": m4a.name,
        "voice": voice,
        "target_wpm": wpm,
        "pitch_semitones": pitch,
        "break_seconds": BREAK_SECONDS,
        "total_seconds": round(total_seconds, 2),
        "total_label": fmt_ts(total_seconds),
        "cores": cores_manifest,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2))
    shutil.rmtree(cache_dir, ignore_errors=True)   # full book assembled OK → drop the checkpoints
    print(f"\n  -> {m4a}  ({fmt_ts(total_seconds)})")
    print(f"  -> {manifest_path.name}")
    print("  core start times:")
    for c in cores_manifest:
        print(f"     {c['number']}: {c['start_label']}  {c['title']}")


if __name__ == "__main__":
    from _cli_flags import check_flags

    check_flags(sys.argv, known={"--force"}, doc=__doc__)
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    force = "--force" in sys.argv
    if not args:
        raise SystemExit("Usage: generate_book_audio.py <curriculum_order> [--force]")
    render_book(int(args[0]), force)
