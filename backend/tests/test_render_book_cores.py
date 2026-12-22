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
    ("a $100 bill, $5,000 suits, a $5 billion company, $1.2 million, The $81 Billion Birthday, $2 million of it",
     "a one hundred dollar bill, five thousand dollar suits, a five billion dollar company, one point two "
     "million dollars, The eighty-one billion dollar Birthday, two million dollars of it"),
    ("$50.05, $0.50, $3.01 and $35.00", "fifty dollars and five cents, fifty cents, three dollars and one cent "
                                        "and thirty-five dollars"),
    ("the 1970s, the 2000s, mid-70s, '60s, your 20s and the 2020s",
     "the nineteen seventies, the two thousands, mid-seventies, sixties, your twenties and the twenty twenties"),
    ("24/7 at 6:00 AM, a 90/10 rule, 0.60% at 50x", "twenty-four seven at six A M, a ninety ten rule, "
                                                   "zero point six percent at fifty times"),
    ("~15-20% in 2021-2022, the 100-10-3-1 rule", "about fifteen to twenty percent in twenty twenty-one to "
                                                  "twenty twenty-two, the one hundred-ten-three-one rule"),
    ("R&D, B2B, 3D, 2/3rds", "R and D, B to B, three D, two thirds"),
    ("Marks’s rule — and “yours”", "Marks's rule, and \"yours\""),
])
def test_numbers_are_written_out(r, text, said):
    assert r.spoken(text) == said


@pytest.mark.parametrize("text", ["$3.757 a share", "AT&T costs", "1,000,000 people"])
def test_a_form_nobody_wrote_is_refused_not_guessed(r, text):
    with pytest.raises(ValueError):
        r.spoken(text)


def test_every_sentence_of_the_library_has_a_spoken_form(r):
    if not _SOURCES.is_dir():
        pytest.skip("documents/Books is not in this checkout")
    for order, dirname, *_ in r.g.BOOKS:
        for num in sorted(r.g.core_num(p) for p in (r.g.BD / dirname).glob("*.txt") if re.fullmatch(r"core\s+\d+", p.stem, re.I)):
            for text, _ in r.units_of(order, num)[2]:
                assert not re.search(r"[\d$%&—’]", r.spoken(text)), (order, num, text)


def _library_cores(r):
    for order, dirname, *_ in r.g.BOOKS:
        for num in sorted(r.g.core_num(p) for p in (r.g.BD / dirname).glob("*.txt")
                          if re.fullmatch(r"core\s+\d+", p.stem, re.I)):
            yield order, num


# One-word sentences recorded before the rule (learn-content.md, 2026-12-19: "no one-word sentence (the
# voice garbles "Why?")"). Each one is the owner's content call and a new recording of its core
# (documents/OWNER_TASKS.md); this list only SHRINKS. (6, 7) is the one the voice did garble: a 0.3 s
# burst after "Why?" in the shipped -r3 recording.
_ONE_WORD_KEPT_2026_12_21 = sorted([
    (1, 5, "Listen."), (2, 3, "No."), (2, 12, "No."), (3, 7, "Why?"), (4, 12, "Why?"), (4, 12, "Why?"),
    (5, 1, "Why?"), (5, 2, "Why?"), (5, 3, "Why?"), (6, 7, "Why?"),
])


def test_no_new_one_word_sentence_is_spoken(r):
    """The narration is recorded sentence by sentence, and a one-word sentence comes out garbled. Every
    sentence the voice is given counts: the core's text, its spoken action plan and the bridge before it."""
    if not _SOURCES.is_dir():
        pytest.skip("documents/Books is not in this checkout")
    found = sorted((order, num, text) for order, num in _library_cores(r)
                   for text, _ in r.units_of(order, num)[2]
                   if len(re.findall(r"[A-Za-z0-9’']+", text)) <= 1)
    assert found == _ONE_WORD_KEPT_2026_12_21, (
        "a new one-word sentence: write it as a sentence of three words or more; one rewritten from the "
        "list: take it off the list")


def test_the_aligner_refuses_a_revised_book():
    """`align_book_audio.py` aligns the FIRST recording at the newest revision's core starts: on an
    `-rN` book it wrote wrong times over the shipped read-along, which the app then compiles in
    (2026-12-21). It must refuse before it decodes or writes anything. Source check: the script
    imports torch at load."""
    src = (_BACKEND / "scripts/align_book_audio.py").read_text()
    main = re.sub(r"^\s*#.*$", "", src[src.index("def main():"):], flags=re.M)
    refuse = main.find('if manifest.get("revision", 1) > 1:')
    assert refuse != -1, "align_book_audio.py no longer refuses a revised book"
    assert "raise SystemExit(" in main[refuse:refuse + 120]
    assert refuse < main.index("decode_to_wav(") and refuse < main.index(".write_text("), (
        "the refusal comes after the audio is decoded or the read-along written")


def test_the_opening_names_the_author_in_one_sentence(r):
    """"..., by John C. | Bogle." was recorded as two sentences (books 6 and 7): the initial's full stop
    ended the first, and "Bogle." was said alone after a pause. Every bridge sentence has three words."""
    if not _SOURCES.is_dir():
        pytest.skip("documents/Books is not in this checkout")
    short = []
    for order, num in _library_cores(r):
        units = r.units_of(order, num)[2]
        bridge = units[:next(i for i, (_, where) in enumerate(units) if where is not None)]
        short += [(order, num, text) for text, _ in bridge if len(text.split()) < 3]
    assert not short, short
    for author, said in [("John C. Bogle", "John Bogle"), ("Burton G. Malkiel", "Burton Malkiel"),
                         ("Robert T. Kiyosaki", "Robert Kiyosaki"), ("Howard Marks", "Howard Marks"),
                         ("J. K. Rowling", "J. K. Rowling")]:
        assert r.gba._spoken_name(author) == said, author
    opening = r.gba._generic_bridges("A Book", "John C. Bogle", ["The First Core"])[0]
    assert r.gra.split_sentences(opening) == ["Welcome to A Book, by John Bogle.",
                                               "Let's begin with the first core: The First Core."]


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


def test_a_sentence_not_recorded_yet_stops_the_join_in_words(r, book):
    r.take_path(7, book.texts[2][1]).unlink()
    with pytest.raises(SystemExit, match="not recorded yet: 'Nobody lights bravo up"):
        r.assemble(7, [2], 2)
    assert book.manifest()["audio_file"] == "7_b.m4a"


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


# ── the splice: only the changed sentences are new ───────────────────────────

_OLD = ["A heading", "First one stays.", "Second one changes.", "Third one stays.", "Fourth one stays."]


@pytest.fixture
def spliced(r, monkeypatch, tmp_path):
    """One old core: intro 1 s, five sentences of 1 s, steps 1 s, each at its own level, 0.4 s pauses."""
    rng = np.random.default_rng(7)

    def tone(level, secs=1.0):
        return (rng.choice([-1.0, 1.0], int(secs * SR)) * level).astype(np.float32)

    pause = np.zeros(int(0.4 * SR), dtype=np.float32)
    levels = {"intro": 0.10, **{i: round(0.15 + 0.05 * i, 2) for i in range(5)}, "steps": 0.45}
    wav, times, at = [], [], 0.0
    for key in ("intro", 0, 1, 2, 3, 4, "steps"):
        if key not in ("intro", "steps"):
            times.append((at, at + 1.0))
        wav += [tone(levels[key]), pause]
        at += 1.4
    start = 50.0
    along = [{"isHeading": i == 0, "sentences": [{"text": t, "start": start + a, "end": start + b}]}
             for i, (t, (a, b)) in enumerate(zip(_OLD, times))]
    new = {"body": list(_OLD), "steps": ["Do this."]}

    def units(order, num):
        body = new["body"]
        return ("T", [(i == 0, t) for i, t in enumerate(body)],
                [("Welcome.", None)] + [(t, (i, 0)) for i, t in enumerate(body)] + [(t, None) for t in new["steps"]])

    def take(text, level=0.9):
        np.savez(r.take_path(7, text), wav=tone(level, 0.7), cer=0.0, pace=True, seed=1)

    monkeypatch.setattr(r, "CACHE", tmp_path)
    monkeypatch.setattr(r, "ref_clip", lambda order: Path("ref.wav"))
    monkeypatch.setattr(r, "units_of", units)
    monkeypatch.setattr(r, "lufs", lambda wav: -20.0)

    def cut(steps=False, again=(), **more):
        return r.spliced_core(7, 1, np.concatenate(wav), start, along, steps, list(again), **more)

    def stretch_last(by):
        along[-1]["sentences"][0]["end"] += by

    def say_between(i, level):
        """0.5 s of other words and a pause after sentence i."""
        wav[2 * (i + 1) + 1:2 * (i + 1) + 1] = [pause, tone(level, 0.5)]
        for block in along[i + 1:]:
            for s in block["sentences"]:
                s["start"] += 0.9
                s["end"] += 0.9

    def level_of(audio, sentence):
        a, b = int(sentence["start"] * SR), int(sentence["end"] * SR)
        return round(float(np.abs(audio[a + 200:b - 200]).mean()), 2), round(float(np.abs(audio[a + 200:b - 200]).min()), 2)

    class Splice:
        pass
    b = Splice()
    b.stretch_last, b.say_between = stretch_last, say_between
    b.new, b.take, b.cut, b.levels, b.level_of, b.old_seconds = new, take, cut, levels, level_of, at
    return b


def test_a_changed_sentence_is_new_and_its_neighbours_are_the_old_voice(r, spliced):
    spliced.new["body"][2] = "Second one says something else now."
    spliced.take("Second one says something else now.")
    _, audio, blocks = spliced.cut()
    heard = [spliced.level_of(audio, b["sentences"][0]) for b in blocks]
    old = spliced.levels
    # mean == min: each time range holds ONE sentence, none of the pause and none of its neighbour
    assert heard == [(old[0], old[0]), (old[1], old[1]), (0.9, 0.9), (old[3], old[3]), (old[4], old[4])]
    assert abs(len(audio) / SR - (spliced.old_seconds - 1.4 + 0.7)) < 0.35
    assert np.abs(audio[:SR // 2]).max() == pytest.approx(old["intro"])          # the intro is kept
    assert np.abs(audio[-int(0.9 * SR):]).max() == pytest.approx(old["steps"])   # and so are the steps


def test_added_dropped_and_garbled_sentences(r, spliced):
    spliced.new["body"] = ["A heading", "First one stays.", "Brand new here.", "Third one stays.", "Fourth one stays."]
    spliced.new["body"].insert(3, "And another.")
    spliced.new["body"].remove("Third one stays.")
    for t in ("Brand new here.", "And another.", "First one stays.", "Do this."):
        spliced.take(t, 0.8)
    _, audio, blocks = spliced.cut(steps=True, again=["First one stays."])
    heard = [spliced.level_of(audio, b["sentences"][0])[0] for b in blocks]
    assert heard == [spliced.levels[0], 0.8, 0.8, 0.8, spliced.levels[4]]
    assert not np.isclose(np.abs(audio), spliced.levels["steps"]).any(), "the old steps must be gone"
    assert not np.isclose(np.abs(audio), spliced.levels[3]).any(), "a dropped sentence must be gone"


def test_an_unchanged_core_comes_back_whole(r, spliced):
    _, audio, blocks = spliced.cut()
    assert abs(len(audio) / SR - spliced.old_seconds) < 0.01
    assert [round(b["sentences"][0]["start"], 2) for b in blocks] == [1.4, 2.8, 4.2, 5.6, 7.0]


def test_a_join_is_never_made_through_speech(r, spliced, monkeypatch):
    spliced.new["body"][2] = "Second one says something else now."
    spliced.take("Second one says something else now.")
    monkeypatch.setattr(r, "quiet_cut", lambda wav, a, b: (a, 0.3))
    with pytest.raises(SystemExit, match="no pause to cut at"):
        spliced.cut()


def test_a_sentence_to_record_again_must_exist(r, spliced):
    with pytest.raises(SystemExit, match="not a sentence of this core"):
        spliced.cut(again=["First one stays"])


def test_a_core_is_recorded_whole_or_spliced_never_both(r, book):
    with pytest.raises(SystemExit, match="named twice"):
        r.assemble(7, [2], 2, splice={"2": {}})


@pytest.mark.parametrize("text, parts", [
    ("Every day, Mr. Market knocks. He waits.", ["Every day, Mr. Market knocks.", "He waits."]),
    ('His name is "Mr. Market." He is moody.', ['His name is "Mr. Market."', "He is moody."]),
    ("Narrative vs. Numbers: look. Now.", ["Narrative vs. Numbers: look.", "Now."]),
    ("Bonds (like U.S. Treasuries) held. Good.", ["Bonds (like U.S. Treasuries) held.", "Good."]),
    ("Mr. Market, Mr. Graham and Dr. Burry. End.", ["Mr. Market, Mr. Graham and Dr. Burry.", "End."]),
    ("I like the films. Then we left.", ["I like the films.", "Then we left."]),
    ("No. Their factories ran.", ["No.", "Their factories ran."]),
    ("", []),
])
def test_a_title_is_not_the_end_of_a_sentence(r, text, parts):
    """The voice was given "Mr." alone and dropped it: "Market is obliging"."""
    assert r.gra.split_sentences(text) == parts


# ── the end of the body, and words no text holds ─────────────────────────────

def _heard(text, step=0.1):
    return [(ch, round(i * step, 3)) for i, ch in enumerate(text)]


def test_the_last_sentence_ends_where_the_voice_ends_it(r):
    """The read-along's last sentence ran on over "Before we move on, let's make this practical"."""
    heard = _heard("itisjustashinierwheelbeforewemoveonletsmakethispractical")
    assert r.said_until("It is just a shinier wheel.", heard) == pytest.approx(2.0)
    assert r.said_until("It is just a shinier wheel.", _heard("itisjustashinerweelbefore")) == pytest.approx(1.8)      # "shiner weel"
    misheard = _heard("itisabetterdi" + "nowwewillputthisintopractice" + "deal")       # "deal" again, in the lead-in
    assert r.said_until("It is a better deal.", misheard) == pytest.approx(1.1)
    assert r.said_until("It is just a shinier wheel.", _heard("itisjustash")) is None      # its ending was not heard
    assert r.said_until("It is just a shinier wheel.", []) is None


def test_a_late_ending_does_not_keep_the_old_lead_in(r, spliced):
    """The old lead-in stays out when the steps are new, though the old times put it in the last sentence."""
    class Ear:
        def timed(self, wav):
            n = len("fourthonestays")
            return [(ch, (i + 1) / n * 0.98) for i, ch in enumerate("fourthonestays")]
    spliced.take("Do this.", 0.8)
    spliced.stretch_last(1.4)                                   # over the pause and the old steps
    _, audio, blocks = spliced.cut(steps=True, ear=Ear())
    assert not np.isclose(np.abs(audio), spliced.levels["steps"]).any()
    last = blocks[-1]["sentences"][0]
    assert 1.0 <= last["end"] - last["start"] < 1.15
    assert spliced.level_of(audio, {**last, "end": last["start"] + 1.0}) == (spliced.levels[4],) * 2


def test_spoken_words_with_no_text_are_cut_out(r, spliced):
    """Book 7 core 2 said "Getty Images" between two sentences."""
    spliced.say_between(2, 0.6)
    _, audio, blocks = spliced.cut()
    assert np.isclose(np.abs(audio), 0.6).any(), "the fixture must hold the stray words"
    _, audio, blocks = spliced.cut(gap=[_OLD[3]])
    assert not np.isclose(np.abs(audio), 0.6).any()
    assert [spliced.level_of(audio, b["sentences"][0])[0] for b in blocks] == [spliced.levels[i] for i in range(5)]
    with pytest.raises(SystemExit, match="not a sentence of this core"):
        spliced.cut(gap=["No such line."])
