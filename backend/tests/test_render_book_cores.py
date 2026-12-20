"""
scripts/render_book_cores.py: re-recording some cores of a book as a new revision.

The join is checked with made-up audio in which every sentence is a different constant level, so a
read-along time that points anywhere but at its own sentence is caught by the sample it lands on.
No model, no ffmpeg, no network.
"""
from __future__ import annotations

import importlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

_BACKEND = Path(__file__).resolve().parents[1]
_SOURCES = _BACKEND.parent / "documents/Books"


@pytest.fixture(scope="module")
def r():
    sys.path.insert(0, str(_BACKEND / "scripts"))
    try:
        yield importlib.import_module("render_book_cores")
    finally:
        sys.path.pop(0)


# ── what the voice is given to say ───────────────────────────────────────────

@pytest.mark.parametrize("text, said", [
    ("It ranks 90th, then 91.", "It ranks ninetieth, then ninety-one."),
    ("1st, 2nd, 3rd, 5th, 8th, 12th, 15th, 20th, 21st, 95th, 100th",
     "first, second, third, fifth, eighth, twelfth, fifteenth, twentieth, twenty-first, ninety-fifth, one hundredth"),
    ("$1 and $50 and $10,000 and $400,000",
     "one dollar and fifty dollars and ten thousand dollars and four hundred thousand dollars"),
    ("3,500 stocks returned 30.8%.", "three thousand five hundred stocks returned thirty point eight percent."),
    ("In 1988, 2000, 2004, 2020 and 1900.",
     "In nineteen eighty-eight, two thousand, two thousand four, twenty twenty and nineteen hundred."),
    ("The S&P 500 at 2:15 PM", "The S and P five hundred at two fifteen P M"),
    ("$1.20 for every $12 share", "a dollar twenty for every twelve dollar share"),
    ("Marks’s rule — and “yours”", "Marks's rule, and \"yours\""),
])
def test_numbers_are_written_out(r, text, said):
    assert r.spoken(text) == said


@pytest.mark.parametrize("text", ["$3.75 a share", "R&D costs", "1,000,000 people"])
def test_a_form_nobody_wrote_is_refused_not_guessed(r, text):
    with pytest.raises(ValueError):
        r.spoken(text)


def test_every_sentence_of_the_re_recorded_cores_has_a_spoken_form(r):
    if not _SOURCES.is_dir():
        pytest.skip("documents/Books is not in this checkout")
    for order, nums in {9: [4, 5], 10: [4, 6, 7, 8, 9, 12, 13, 14]}.items():
        for num in nums:
            for text, _ in r.units_of(order, num)[2]:
                assert not re.search(r"[\d$%&—’]", r.spoken(text)), (order, num, text)


def test_a_missing_word_costs_and_an_unheard_number_does_not(r):
    """The listening model writes no spoken number, in the old narration either."""
    want = r.wanted("It earns $200,000 a year")
    assert r.distance(want, "itearnsayear") == 0
    assert r.distance(want, "itearnsdayear") == 0      # the d of "dollars"
    assert r.distance(want, "itearnszayear") == 1
    assert r.distance(want, "ayear") == len("itearns")
    assert r.distance(r.wanted("Only one"), "") == len("only")


# ── the join ─────────────────────────────────────────────────────────────────

SR = 24000


def _level(core: int, i: int) -> float:
    return (core * 20 + i + 1) / 400


@pytest.fixture
def book(r, monkeypatch, tmp_path):
    """Three cores of three sentences (0.5 s, 0.7 s, 0.9 s), the middle one unhighlighted."""
    texts = {n: [f"Core {w} opens here.", f"Nobody lights {w} up.", f"This closes {w}."]
             for n, w in ((1, "alpha"), (2, "bravo"), (3, "charlie"))}

    def units(order, num):
        a, b, c = texts[num]
        return f"Title {num}", [(True, a), (False, c)], [(a, (0, 0)), (b, None), (c, (1, 0))]

    def piece(core, i, extra=0.0):
        return np.full(int((0.5 + 0.2 * i + extra) * SR), _level(core, i), dtype=np.float32)

    gap = np.zeros(int(2.5 * SR), dtype=np.float32)
    parts, cores, along, at = [], [], {}, 0.0
    for n in (1, 2, 3):
        marks = [at, at + 0.5, at + 1.2, at + 2.1]
        cores.append({"number": n, "title": f"Title {n}", "start_seconds": round(at, 2), "start_label": "0:00"})
        along[str(n)] = [
            {"isHeading": True, "sentences": [{"text": texts[n][0], "start": marks[0], "end": marks[1]}]},
            {"isHeading": False, "sentences": [{"text": texts[n][2], "start": marks[2], "end": marks[3]}]}]
        parts += [piece(n, i) for i in range(3)] + ([gap] if n < 3 else [])
        at += 2.1 + (2.5 if n < 3 else 0)
    audio = {"7_b.m4a": np.concatenate(parts)}
    manifest = {"curriculum_order": 7, "slug": "b", "book_title": "B", "audio_file": "7_b.m4a",
                "total_seconds": round(at, 2), "break_seconds": 2.5, "cores": cores}
    (tmp_path / "7_b.manifest.json").write_text(json.dumps(manifest))
    (tmp_path / "7_b.readalong.json").write_text(json.dumps({"cores": along}))

    def ffmpeg(cmd, **kw):
        if cmd[0] == "git":
            return subprocess.CompletedProcess(cmd, 128, "", "")
        import wave
        with wave.open(cmd[cmd.index("-i") + 1]) as w:
            audio[Path(cmd[-1]).name] = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32767
        return subprocess.CompletedProcess(cmd, 0)

    def take(core, i, extra=0.4, cer=0.0, pace=True):
        np.savez(r.take_path(7, texts[core][i]), wav=piece(core, i, extra), cer=cer, pace=pace, seed=1)

    monkeypatch.setattr(r, "OUT", tmp_path)
    monkeypatch.setattr(r, "CACHE", tmp_path)
    monkeypatch.setattr(r, "ref_clip", lambda order: Path("ref.wav"))
    monkeypatch.setattr(r, "units_of", units)
    monkeypatch.setattr(r, "read_pcm", lambda path, *f: audio[Path(path).name])
    monkeypatch.setattr(r, "lufs", lambda wav: -20.0)
    monkeypatch.setattr(r.subprocess, "run", ffmpeg)

    class Book:
        pass
    b = Book()
    b.dir, b.audio, b.take, b.texts = tmp_path, audio, take, texts
    b.manifest = lambda: json.loads((tmp_path / "7_b.manifest.json").read_text())
    b.along = lambda: json.loads((tmp_path / "7_b.readalong.json").read_text())["cores"]
    for i in range(3):
        take(2, i)
    return b


def _every_time_points_at_its_own_sentence(b):
    m = b.manifest()
    wav = b.audio[m["audio_file"]]
    assert abs(len(wav) / SR - m["total_seconds"]) < 0.02
    for core in m["cores"]:
        n = core["number"]
        start = int(core["start_seconds"] * SR)
        assert start == 0 or not wav[start - int(2.4 * SR):start - 200].any()      # silence up to it
        for block, i in zip(b.along()[str(n)], (0, 2)):
            s = block["sentences"][0]
            heard = wav[int(s["start"] * SR) + 60:int(s["end"] * SR) - 60]
            assert len(heard) and np.allclose(heard, _level(n, i), atol=1e-3), (n, i, s)
            edges = wav[max(0, int(s["start"] * SR) - 60)], wav[min(len(wav) - 1, int(s["end"] * SR) + 60)]
            for edge, outside in zip(edges, (int(s["start"] * SR) > 60, int(s["end"] * SR) + 60 < len(wav))):
                assert not outside or abs(edge - _level(n, i)) > 1e-3, (n, i, s)      # not a moment late or early


def test_the_join_keeps_every_time_on_its_sentence(r, book):
    before = book.audio["7_b.m4a"].copy()
    r.assemble(7, [2], 2)
    m = book.manifest()
    assert (m["audio_file"], m["revision"]) == ("7_b-r2.m4a", 2)
    assert m["previous_audio"] == [{"revision": 1, "audio_file": "7_b.m4a"}]
    assert np.array_equal(book.audio["7_b.m4a"], before), "the old recording must survive untouched"
    assert [c["start_seconds"] for c in m["cores"]] == [0.0, 4.6, 10.4]            # core 3 moved by 1.2 s
    _every_time_points_at_its_own_sentence(book)
    # A second re-recording on top of the first.
    for i in range(3):
        book.take(1, i, extra=0.25)
    r.assemble(7, [1], 3)
    assert [p["revision"] for p in book.manifest()["previous_audio"]] == [1, 2]
    _every_time_points_at_its_own_sentence(book)


def test_a_used_revision_is_refused(r, book, monkeypatch):
    """The app sends ONE number for the library. With book 10 at 2 in an installed app, a later
    book 9 at 2 would be served to that app against its old offsets."""
    monkeypatch.setattr(r, "committed_revision", lambda: 2)
    for revision in (1, 2):
        with pytest.raises(SystemExit, match="taken"):
            r.assemble(7, [2], revision)
    assert book.manifest()["audio_file"] == "7_b.m4a"
    r.assemble(7, [2], 3)


def test_the_committed_revision_is_the_librarys_highest(r, monkeypatch, tmp_path):
    for name in ("9_a", "10_b", "11_new"):
        (tmp_path / f"{name}.manifest.json").write_text("{}")
    shown = {"9_a": '{"revision": 4}', "10_b": "{}"}

    def git(cmd, **kw):
        name = cmd[-1].removeprefix("HEAD:./").removesuffix(".manifest.json")
        return subprocess.CompletedProcess(cmd, 0 if name in shown else 128, shown.get(name, ""), "")
    monkeypatch.setattr(r, "OUT", tmp_path)
    monkeypatch.setattr(r.subprocess, "run", git)
    assert r.committed_revision() == 4


def test_a_take_that_failed_the_listen_back_stops_the_join(r, book):
    book.take(2, 1, cer=0.4)
    with pytest.raises(SystemExit, match="Nobody lights bravo up"):
        r.assemble(7, [2], 2)
    book.take(2, 1, pace=False)
    with pytest.raises(SystemExit, match="listen-back"):
        r.assemble(7, [2], 2)
    r.assemble(7, [2], 2, accept_flagged=True)


def test_times_from_another_manifest_are_refused(r, book):
    """Restoring only the manifest after a join would shift the kept cores a second time."""
    old = (book.dir / "7_b.manifest.json").read_text()
    r.assemble(7, [2], 2)
    (book.dir / "7_b.manifest.json").write_text(old)
    with pytest.raises(SystemExit, match="not this manifest's"):
        r.assemble(7, [2], 2)


def test_new_text_cannot_keep_its_old_voice(r, book, monkeypatch):
    book.texts[3][2] = "A wholly different ending was written here."
    with pytest.raises(SystemExit, match="core 3 .* has new text"):
        r.assemble(7, [2], 2)
    with pytest.raises(SystemExit, match="no such core"):
        r.assemble(7, [2, 8], 2)
