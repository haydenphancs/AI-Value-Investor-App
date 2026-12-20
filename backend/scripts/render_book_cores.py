"""
Re-record SOME cores of a book and join them to the untouched ones, as a NEW audio revision.

`generate_book_audio_clone.py` renders a whole book and writes over its one file. That is wrong for a
book that is already in users' hands: an installed app has the old core start times and sentence times
compiled in, so a replaced file plays the wrong core at every later position. This script instead

  1. renders only the cores named on the command line, in the book's own cloned voice, one Chatterbox
     call per read-along sentence (the same granularity as the rest of the book);
  2. listens back: each sentence is transcribed (letters only) and re-rendered with another seed when
     the words do not match or the pace is off;
  3. writes `<order>_<slug>-r<N>.m4a` beside the old file, a manifest that names BOTH
     (`audio_file` + `revision`, and `previous_audio` for the apps already installed), and the
     read-along: new cores from the render's own clock, kept cores shifted, never re-aligned.

The backend serves a caller the newest revision its app was built for (book_audio_service.py).

Runs in the isolated venv, from backend/. Nothing is uploaded: scripts/seed_book_audio.py does that.

    ./venv_clone/bin/python scripts/render_book_cores.py 10 7 8 9            # render (resumable)
    ./venv_clone/bin/python scripts/render_book_cores.py 10 7 8 9 --assemble --revision 2

⚠️ One render at a time on a Mac, under `nice`. Each core is its own child process, and a child stops
(and is started again, resuming) when memory climbs past MAX_GPU_GB or the machine runs short.
"""
import contextlib
import difflib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
import wave
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")                      # the weights are on disk
os.environ.setdefault("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "0.5")  # a hard ceiling (of the GPU's share)
os.environ.setdefault("PYTORCH_MPS_LOW_WATERMARK_RATIO", "0.15")  # clean up early, not at the ceiling

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
with contextlib.redirect_stdout(io.StringIO()):
    import gen_books_swift as g  # noqa: E402
import gen_book_read_along as gra  # noqa: E402
import generate_book_audio as gba  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data/book_audio"
REFDIR = ROOT / "data/voice_clone/refs"
CACHE = ROOT / "data/voice_clone/_book_sentence_cache"   # gitignored with the rest of voice_clone
SR = 24000
BREAK = gba.BREAK_SECONDS
MAX_GPU_GB = 14.0
MIN_FREE_PERCENT = 20
SEEDS = (20261219, 20262219, 20263219, 20264219, 20265219)
GOOD_CER = 0.12          # letters wrong / letters said: at or under this a take is kept at once
WPS_BAND = (1.5, 4.2)    # spoken words per second of a sentence of 6+ words
EXIT_RESUME = 75

# Voice work done on a book AFTER the clone; a new core needs the same or it sounds like someone else.
# Copied from the manifest's `aging_filter` (book 9). Length-preserving.
POST_FILTER = {9: "asetrate=24000*0.95,aresample=24000,atempo=1/0.95,treble=g=-2"}


def ref_clip(order: int) -> Path:
    src = (Path(__file__).with_name("generate_book_audio_clone.py")).read_text()
    table = re.search(r"REFS = (\{.*?\})", src, re.S)[1]
    import ast
    return REFDIR / ast.literal_eval(table)[order]


# ── what the voice says ──────────────────────────────────────────────────────

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
         "sixteen seventeen eighteen nineteen").split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_ORDINAL = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
            "nine": "ninth", "twelve": "twelfth"}
_PHRASES = (("S&P 500", "S and P five hundred"), ("$12 share", "twelve dollar share"),
            ("$1.20", "a dollar twenty"),
            ("$6.42", "six dollars and forty-two cents"), ("2:15 PM", "two fifteen P M"))


def words_of(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + (f"-{_ONES[n % 10]}" if n % 10 else "")
    if n < 1000:
        return f"{_ONES[n // 100]} hundred" + (f" {words_of(n % 100)}" if n % 100 else "")
    if n < 1_000_000:
        return f"{words_of(n // 1000)} thousand" + (f" {words_of(n % 1000)}" if n % 1000 else "")
    raise ValueError(f"no spoken form for {n}")


def _year(n: int) -> str:
    if 2000 <= n < 2010:
        return "two thousand" + (f" {_ONES[n - 2000]}" if n > 2000 else "")
    return f"{words_of(n // 100)} {words_of(n % 100) if n % 100 else 'hundred'}"


def _number(m: re.Match) -> str:
    money, whole, frac, tail = m[1], m[2], m[3], m[4] or ""
    n = int(whole.replace(",", ""))
    if tail in ("st", "nd", "rd", "th"):
        head, _, last = words_of(n).rpartition("-")
        last = _ORDINAL.get(last) or (last[:-1] + "ieth" if last.endswith("y") else last + "th")
        return f"{head}-{last}" if head else last
    if not money and not frac and not tail and "," not in whole and len(whole) == 4 and 1800 <= n < 2100:
        return _year(n)
    said = words_of(n) + (" point " + " ".join(_ONES[int(d)] for d in frac[1:]) if frac else "")
    if money:
        if frac:
            raise ValueError(f"write a _PHRASES entry for {m[0]!r}")
        return said + (" dollar" if n == 1 else " dollars")
    return said + (" percent" if tail == "%" else "")


def spoken(text: str) -> str:
    """The text as the voice should say it: no digits left for the model to guess at."""
    for a, b in _PHRASES:
        text = text.replace(a, b)
    text = re.sub(r"(\$)?(\d[\d,]*\d|\d)(\.\d+)?(%|st\b|nd\b|rd\b|th\b|(?=\b))", _number, text)
    text = text.replace(" & ", " and ").replace("—", ", ").replace("’", "'").replace("“", '"').replace("”", '"')
    if re.search(r"[\d$%&]", text):
        raise ValueError(f"no spoken form: {text!r}")
    return re.sub(r"\s+", " ", text.replace(" ,", ",")).strip()


def letters(text: str) -> str:
    return re.sub(r"[^a-z]", "", text.lower())


def units_of(order: int, num: int):
    """[(text, (block, sentence) | None)] in speaking order; None = heard but never highlighted."""
    _, dirname, btitle, author = next(b for b in g.BOOKS if b[0] == order)
    paths = sorted([p for p in (g.BD / dirname).glob("*.txt") if re.fullmatch(r"core\s+\d+", p.stem, re.I)],
                   key=g.core_num)
    parsed = [(g.core_num(p), *g.parse_core(p)) for p in paths]
    bridges = gba.BRIDGES.get(order) or gba._generic_bridges(btitle, author, [t for _, t, *_ in parsed])
    idx = next(i for i, p in enumerate(parsed) if p[0] == num)
    _, title, sections, action, *_ = parsed[idx]
    blocks = gra.narrated_blocks(sections)
    units = [(s, None) for s in gra.split_sentences(bridges[idx])]
    for bi, (is_heading, text) in enumerate(blocks):
        units += [(s, (bi, si)) for si, s in enumerate([text] if is_heading else gra.split_sentences(text))]
    for para in gba.action_plan_narration(action, idx):
        units += [(s, None) for s in gra.split_sentences(para)]
    return title, blocks, units


def take_path(order: int, text: str) -> Path:
    key = hashlib.sha1(f"v1|{ref_clip(order).name}|{spoken(text)}".encode()).hexdigest()[:20]
    return CACHE / f"{order}_{key}.npz"


# ── rendering (a child process per core) ─────────────────────────────────────

def free_percent() -> int:
    out = subprocess.run(["sysctl", "-n", "kern.memorystatus_level"], capture_output=True, text=True)
    return int(out.stdout.strip() or 100)


def footprint_gb() -> float:
    """What Activity Monitor calls Memory: GPU buffers included, which `ps` and torch both miss."""
    out = subprocess.run(["footprint", "-f", "bytes", "-p", str(os.getpid())], capture_output=True, text=True).stdout
    found = re.search(r"Footprint: (\d+) B", out) or re.search(r"phys_footprint: (\d+)", out)
    return int(found[1]) / 1e9 if found else 0.0


_NUMBER_WORD = re.compile(
    r"(?:%s)(?:ieth|y?th|s)?" % "|".join(
        _ONES + _TENS[2:] + list(_ORDINAL.values()) + "hundred thousand million point dollar percent ninetieth".split()))


def distance(want: list[tuple[str, bool]], heard: str) -> int:
    """Edits from `want` to `heard`. A letter marked optional may be missing for free."""
    row = list(range(len(heard) + 1))
    for x, optional in want:
        skip = 0 if optional else 1
        prev, row[0] = row[0], row[0] + skip
        for j, y in enumerate(heard, 1):
            prev, row[j] = row[j], min(row[j] + skip, row[j - 1] + 1, prev + (x != y))
    return row[-1]


def wanted(text: str) -> list[tuple[str, bool]]:
    """The letters of the sentence. The listening model writes no spoken number (it leaves the same
    holes in the narration already shipped), so a number's letters are optional; the
    pace check is what notices one that was never said."""
    out = []
    for word in re.findall(r"[a-z']+", spoken(text).lower()):
        out += [(c, bool(_NUMBER_WORD.fullmatch(word))) for c in letters(word)]
    return out


class Listener:
    """Greedy letters from the CTC model. A check on OUR render only: no timing or text of it ships."""

    def __init__(self):
        import torch
        import torchaudio
        self.torch, self.resample = torch, torchaudio.functional.resample
        bundle = torchaudio.pipelines.MMS_FA
        self.rate, self.labels = bundle.sample_rate, bundle.get_labels(star=None)
        self.model = bundle.get_model(with_star=False).eval()

    def cer(self, wav: np.ndarray, text: str) -> float:
        want = wanted(text)
        x = self.resample(self.torch.from_numpy(wav).unsqueeze(0), SR, self.rate)
        with self.torch.inference_mode():
            ids = self.torch.unique_consecutive(self.model(x)[0][0].argmax(-1)).tolist()
        heard = letters("".join(self.labels[i] for i in ids if i))
        return distance(want, heard) / max(1, sum(not optional for _, optional in want))


def pace_ok(seconds: float, text: str) -> bool:
    n = len(re.findall(r"[A-Za-z']+", spoken(text)))
    lo, hi = WPS_BAND if n >= 6 else (0.5, 5.5)
    return lo <= n / max(seconds, 0.01) <= hi


def trim(wav: np.ndarray, lead: float = 0.04, tail: float = 0.22) -> np.ndarray:
    """Keep a natural breath, drop a stall: at most 0.25 s of silence before and 0.45 s after."""
    frame = SR // 100
    level = np.sqrt(np.mean(wav[:len(wav) // frame * frame].reshape(-1, frame) ** 2, axis=1))
    loud = np.flatnonzero(level > max(0.004, level.max() * 0.02))
    if not len(loud):
        return wav
    a = max(0, int(loud[0]) * frame - int(0.25 * SR))
    b = min(len(wav), (int(loud[-1]) + 1) * frame + int(0.45 * SR))
    return wav[a:b]


def render_core(order: int, num: int) -> int:
    import torch
    from chatterbox.tts import ChatterboxTTS

    title, _, units = units_of(order, num)
    todo = list(dict.fromkeys(t for t, _ in units if not take_path(order, t).exists()))
    print(f"core {num} '{title}': {len(units)} sentences, {len(todo)} to record", flush=True)
    if not todo:
        return 0
    dev = "mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu"
    model = ChatterboxTTS.from_pretrained(device=dev)
    model.prepare_conditionals(str(ref_clip(order)), exaggeration=0.5)
    ear = Listener()
    CACHE.mkdir(parents=True, exist_ok=True)
    t0, made = time.time(), 0.0
    for i, text in enumerate(todo, 1):
        best = None
        for seed in SEEDS:
            torch.manual_seed(seed)
            with contextlib.redirect_stderr(io.StringIO()):
                wav = model.generate(spoken(text), exaggeration=0.5, cfg_weight=0.5)
            wav = trim(wav.squeeze(0).detach().float().cpu().numpy())
            cer, secs = ear.cer(wav, text), len(wav) / SR
            score = cer + (0 if pace_ok(secs, text) else 1)
            if best is None or score < best[0]:
                best = (score, cer, secs, seed, wav)
            if score <= GOOD_CER:
                break
        score, cer, secs, seed, wav = best
        np.savez(take_path(order, text), wav=wav.astype(np.float32), cer=cer, seed=seed, pace=score < 1)
        made += secs
        flag = "" if score <= GOOD_CER else f"   CHECK cer={cer:.2f} pace_ok={score < 1}: {text[:70]}"
        print(f"  {num}: {i}/{len(todo)} {secs:.1f}s seed {SEEDS.index(seed)} ({(time.time() - t0) / made:.1f}x, {footprint_gb():.0f} GB){flag}", flush=True)
        if dev == "mps":
            torch.mps.empty_cache()
            held = max(footprint_gb(), torch.mps.driver_allocated_memory() / 1e9)
            if held > MAX_GPU_GB or free_percent() < MIN_FREE_PERCENT:
                print(f"  memory: {held:.1f} GB held, "
                      f"{free_percent()}% of the Mac free — starting a fresh process", flush=True)
                return EXIT_RESUME
    return 0


def render(order: int, nums: list[int]) -> None:
    for num in nums:
        for _ in range(40):
            while free_percent() < MIN_FREE_PERCENT:
                print("  the Mac is short of memory; waiting a minute", flush=True)
                time.sleep(60)
            code = subprocess.run([sys.executable, __file__, "--core", str(order), str(num)]).returncode
            if code != EXIT_RESUME:
                break
        if code:
            raise SystemExit(f"core {num}: the render stopped with {code}")


# ── joining ──────────────────────────────────────────────────────────────────

def read_pcm(path: Path, *filters: str) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error", "-i", str(path), *(["-af", ",".join(filters)] if filters else []),
           "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    return np.frombuffer(subprocess.run(cmd, check=True, capture_output=True).stdout, dtype=np.float32)


def write_wav(path: Path, wav: np.ndarray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((np.clip(wav, -1, 1) * 32767).astype("<i2").tobytes())


def lufs(wav: np.ndarray) -> float:
    import pyloudnorm
    return pyloudnorm.Meter(SR).integrated_loudness(wav.astype(np.float64))


def new_core(order: int, num: int, target_lufs: float):
    """(audio, read-along blocks timed from the core's own start)."""
    title, blocks, units = units_of(order, num)
    bounds, pieces, at = {}, [], 0
    for text, tag in units:
        wav = np.load(take_path(order, text))["wav"]
        if tag:
            bounds[tag] = (at / SR, (at + len(wav)) / SR)
        pieces.append(wav); at += len(wav)
    audio = np.concatenate(pieces)
    if order in POST_FILTER:
        tmp = CACHE / f"_{order}_{num}.wav"
        write_wav(tmp, audio)
        filtered = read_pcm(tmp, POST_FILTER[order])
        tmp.unlink()
        if abs(len(filtered) / len(audio) - 1) > 0.003:
            raise SystemExit(f"core {num}: the voice filter changed the length: the times would drift")
        ratio = len(filtered) / len(audio)
        bounds = {k: (a * ratio, b * ratio) for k, (a, b) in bounds.items()}
        audio = filtered
    audio = audio * 10 ** ((target_lufs - lufs(audio)) / 20)
    peak = float(np.abs(audio).max())
    if peak > 0.97:
        audio = audio * (0.97 / peak)
    out = [{"isHeading": h, "sentences": [
        {"text": s, "start": bounds[bi, si][0], "end": bounds[bi, si][1]}
        for si, s in enumerate([t] if h else gra.split_sentences(t))]} for bi, (h, t) in enumerate(blocks)]
    return title, audio, out


def shift(blocks: list, by: float) -> list:
    return [{**b, "sentences": [{**s, **{k: None if s[k] is None else round(s[k] + by, 3)
                                         for k in ("start", "end")}} for s in b["sentences"]]} for b in blocks]


def committed_revision() -> int:
    """The highest revision in any committed manifest. An app sends ONE number for the whole library,
    so a number another book has already used may be in an installed app that never saw this file."""
    newest = 1
    for path in sorted(OUT.glob("*.manifest.json")):
        shown = subprocess.run(["git", "show", f"HEAD:./{path.name}"], cwd=OUT, capture_output=True, text=True)
        if shown.returncode == 0:
            newest = max(newest, int(json.loads(shown.stdout).get("revision", 1)))
    return newest


def same_words(a: str, b: str) -> bool:
    return difflib.SequenceMatcher(None, letters(a), letters(b), autojunk=False).ratio() > 0.97


def check_kept(order: int, old: dict, along: dict, kept: list[int]) -> None:
    """A kept core must still say its text, and its sentence times must belong to THIS manifest."""
    cores = sorted(old["cores"], key=lambda c: c["number"])
    ends = [c["start_seconds"] for c in cores[1:]] + [old["total_seconds"]]
    for core, end in zip(cores, ends):
        n = core["number"]
        if n not in kept:
            continue
        title, blocks, _ = units_of(order, n)
        told = " ".join(s["text"] for b in along[str(n)] for s in b["sentences"])
        if title != core["title"] or not same_words(told, " ".join(t for _, t in blocks)):
            raise SystemExit(f"core {n} '{title}' has new text: record it too, or its old voice keeps the old words")
        for b in along[str(n)]:
            for s in b["sentences"]:
                if s["start"] is not None and not core["start_seconds"] - 0.1 <= s["start"] <= s["end"] <= end + 0.1:
                    raise SystemExit(f"core {n}: the read-along is not this manifest's ({s['text'][:50]!r} at {s['start']}s)")


def flagged(order: int, nums: list[int]) -> list[str]:
    out = []
    for n in nums:
        for text in dict.fromkeys(t for t, _ in units_of(order, n)[2]):
            take = np.load(take_path(order, text))
            if float(take["cer"]) > GOOD_CER or not bool(take["pace"]):
                out.append(f"core {n}: cer {float(take['cer']):.2f}, pace ok {bool(take['pace'])}: {text}")
    return out


def assemble(order: int, nums: list[int], revision: int, accept_flagged: bool = False) -> None:
    mpath = next(OUT.glob(f"{order}_*.manifest.json"))
    old = json.loads(mpath.read_text())
    had = old.get("revision", 1)
    taken = max(had, committed_revision())
    if revision <= taken:
        raise SystemExit(f"revision {revision} is taken: the library is at {taken}. Use {taken + 1} or more.")
    unknown = sorted(set(nums) - {c["number"] for c in old["cores"]})
    if unknown:
        raise SystemExit(f"no such core in the manifest: {unknown}")
    doubts = flagged(order, nums)
    if doubts and not accept_flagged:
        raise SystemExit("These takes did not pass the listen-back; hear them, then --accept-flagged:\n  "
                         + "\n  ".join(doubts))
    rpath = mpath.with_name(mpath.name.replace(".manifest.", ".readalong."))
    along = json.loads(rpath.read_text())["cores"]
    source = read_pcm(OUT / old["audio_file"])
    if abs(len(source) / SR - old["total_seconds"]) > 0.5:
        raise SystemExit(f"{old['audio_file']} is {len(source) / SR:.1f}s, the manifest says {old['total_seconds']}")
    starts = {c["number"]: c["start_seconds"] for c in old["cores"]}
    order_of = sorted(starts)
    check_kept(order, old, along, [n for n in order_of if n not in nums])

    def old_segment(i: int) -> np.ndarray:
        a = starts[order_of[i]]
        b = starts[order_of[i + 1]] - old["break_seconds"] if i + 1 < len(order_of) else old["total_seconds"]
        return source[int(a * SR):int(b * SR)]

    kept = [i for i, n in enumerate(order_of) if n not in nums]
    target = float(np.median([lufs(old_segment(i)) for i in kept]))
    print(f"kept cores: {target:.1f} LUFS (median)")
    pieces, cores, cores_along, at = [], [], {}, 0
    for i, n in enumerate(order_of):
        here = at / SR
        if n in nums:
            title, audio, blocks = new_core(order, n, target)
            cores_along[str(n)] = shift(blocks, here)
        else:
            title, audio = units_of(order, n)[0], old_segment(i)
            cores_along[str(n)] = shift(along[str(n)], here - starts[n])
        cores.append({"number": n, "title": title, "start_seconds": round(here, 2), "start_label": gba.fmt_ts(here)})
        print(f"  core {n:2d} {'NEW ' if n in nums else 'kept'} {here:8.2f}s  {len(audio) / SR:6.1f}s  {lufs(audio):.1f} LUFS  {title}")
        pieces.append(audio); at += len(audio)
        if i + 1 < len(order_of):
            gap = np.zeros(int(SR * old["break_seconds"]), dtype=np.float32)
            pieces.append(gap); at += len(gap)
    full = np.concatenate(pieces)
    name = f"{order}_{old['slug']}-r{revision}.m4a"
    tmp = CACHE / f"_{order}_full.wav"
    write_wav(tmp, full)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(tmp), "-c:a", "aac", "-b:a", "96k", "-ar", str(SR),
                    "-ac", "1", "-movflags", "+faststart", str(OUT / name)], check=True)
    tmp.unlink()
    total = len(full) / SR
    previous = old.get("previous_audio", []) + [{"revision": had, "audio_file": old["audio_file"]}]
    mpath.write_text(json.dumps({**old, "audio_file": name, "revision": revision, "previous_audio": previous,
                                 "total_seconds": round(total, 2), "total_label": gba.fmt_ts(total),
                                 "cores": cores, "audio_url": None}, indent=2))
    rpath.write_text(json.dumps({"curriculum_order": order, "slug": old["slug"], "cores": cores_along}, indent=2))
    print(f"\n{name}: {gba.fmt_ts(total)}, revision {revision} (was {gba.fmt_ts(old['total_seconds'])})")


if __name__ == "__main__":
    from _cli_flags import check_flags

    check_flags(sys.argv, known={"--assemble", "--revision", "--core", "--accept-flagged"}, doc=__doc__)
    args = sys.argv[1:]
    if "--core" in args:                       # the child process `render` starts
        raise SystemExit(render_core(int(args[1]), int(args[2])))
    rev = 0
    if "--revision" in args:
        at = args.index("--revision")
        rev = int(args[at + 1])
        del args[at:at + 2]
    numbers = [int(a) for a in args if not a.startswith("--")]
    if len(numbers) < 2:
        raise SystemExit(__doc__)
    if "--assemble" in args:
        assemble(numbers[0], numbers[1:], rev, accept_flagged="--accept-flagged" in args)
    else:
        render(numbers[0], numbers[1:])
