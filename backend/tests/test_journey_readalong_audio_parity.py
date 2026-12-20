"""The Journey's highlighted word must belong to the recording the app plays.

On 2026-12-20 every one of the 207 live clips turned out to be ~10% longer than the local file of the
same name. The timings had been measured on the local files, so the highlight ran up to 1.7 s ahead of
the narrator in production. Every existing test was green: they compare the timings with the TEXT, and
the text was right. `data/journey_audio_manifest.json` records which recording each clip's timings were
measured on; these tests pin the content to it, and the seeder refuses to publish a mismatch.
"""
import copy
import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND / "scripts"))

import _journey_audio_manifest as jm  # noqa: E402

LESSONS = json.loads((BACKEND / "data/journey_lessons.json").read_text())["lessons"]
CARDS = [(c["audioClip"], c) for l in LESSONS for c in l["cards"] if c.get("audioClip")]
MANIFEST = jm.load()


def test_every_narrated_card_names_the_recording_its_timings_came_from():
    assert len(CARDS) > 200
    assert {clip for clip, _ in CARDS} == set(MANIFEST)
    for clip, m in MANIFEST.items():
        assert m["bytes"] > 0 and len(m["md5"]) == 32 and m["seconds"] > 1, clip


@pytest.mark.parametrize("clip,card", CARDS, ids=[c for c, _ in CARDS])
def test_a_narrated_sentence_still_says_what_was_recorded(clip, card):
    """Editing a narrated card needs a new recording. Forced alignment never fails on wrong words, so
    without this the old voice ships under the new sentence and every script reports success."""
    assert MANIFEST[clip]["words"] == jm.spoken_hash(card["text"]), f"re-record {clip}"


@pytest.mark.parametrize("clip,card", CARDS, ids=[c for c, _ in CARDS])
def test_the_timings_fit_the_recording(clip, card):
    words, seconds = card["readAlongWords"], MANIFEST[clip]["seconds"]
    starts = [w["start"] for w in words]
    assert starts == sorted(starts) and all(w["end"] >= w["start"] >= 0 for w in words)
    assert words[-1]["end"] <= seconds + 0.02
    # The faster recordings left 0.8-1.7 s of unhighlighted voice at the end of a card.
    assert seconds - words[-1]["end"] < 0.8, (clip, seconds, words[-1]["end"])


def _lesson(*clips):
    return [{"cards": [{"audioClip": c, "text": "Buy a **business**.",
                        "readAlongWords": [{"start": 0, "end": 1}]} for c in clips]}]


SAID = {"words": jm.spoken_hash("Buy a business.")}
A = {**jm.fingerprint(b"the slow recording"), **SAID}
B = {**jm.fingerprint(b"a faster one"), **SAID}


@pytest.mark.parametrize("manifest, live, local, force, bad", [
    ({"x": A}, {"x": A}, {"x": B}, False, False),   # local differs, but the live one stays live
    ({"x": B}, {"x": A}, {"x": B}, False, True),    # the shipped bug
    ({"x": B}, {"x": A}, {"x": B}, True, False),    # a deliberate re-recording
    ({"x": A}, {"x": A}, {"x": B}, True, True),     # re-recorded, timings not re-measured
    ({"x": A}, {}, {"x": A}, False, False),         # a new lesson
    ({"x": A}, {}, {"x": B}, False, True),
    ({}, {"x": A}, {}, False, True),                # nobody recorded where the timings came from
    ({"x": A}, {"x": A}, {}, True, False),          # --force with no local file keeps the live one
    ({}, {}, {}, False, False),                     # no audio anywhere: not a timing problem
])
def test_the_seeder_knows_which_recording_it_would_leave_live(manifest, live, local, force, bad):
    assert bool(jm.timing_problems(_lesson("x"), manifest, live, local, force=force)) is bad


def test_the_seeder_refuses_a_sentence_edited_after_it_was_recorded():
    stale = {"x": {**A, "words": jm.spoken_hash("Buy a stock.")}}
    assert "words changed" in jm.timing_problems(_lesson("x"), stale, {"x": A}, {}, force=False)[0]


@pytest.mark.parametrize("a, b, same", [
    ("Price is **what** you pay.", "price is what you pay", True),
    ("Don\u2019t panic!", "Don't panic.", True),
    ("holds 500 companies", "holds 50 companies", False),
    ("Buy low.", "Buy low low.", False),
    ("", None, True),
])
def test_only_the_spoken_words_count(a, b, same):
    assert (jm.spoken_hash(a) == jm.spoken_hash(b)) is same


class _Storage:
    def __init__(self, live):
        self.live = live

    def list(self, *_a, **_k):
        return [{"name": f"{c}.m4a", "metadata": {"size": len(b), "eTag": jm.fingerprint(b)["md5"]}}
                for c, b in self.live.items()]

    def download(self, path):
        return self.live[Path(path).stem]


def test_the_sync_replaces_a_different_local_clip_and_keeps_the_old_one(tmp_path):
    import sync_journey_audio as sync
    (tmp_path / "same.m4a").write_bytes(b"live")
    (tmp_path / "other.m4a").write_bytes(b"faster")
    (tmp_path / "new_lesson.m4a").write_bytes(b"not published yet")
    live = {"same": b"live", "other": b"the slow one", "missing": b"m"}
    assert sync.sync(_Storage(live), tmp_path) == (1, 2)
    assert (tmp_path / "other.m4a").read_bytes() == b"the slow one"
    kept = tmp_path / f"other.{jm.fingerprint(b'faster')['md5'][:8]}.m4a.local"
    assert kept.read_bytes() == b"faster"
    assert (tmp_path / "missing.m4a").read_bytes() == b"m"
    assert (tmp_path / "new_lesson.m4a").read_bytes() == b"not published yet"
    assert sync.sync(_Storage(live), tmp_path) == (3, 0)


def test_the_sync_never_swaps_the_old_voice_back_over_a_new_recording(tmp_path):
    """Re-record a clip, then align the usual way: the old clip used to come back and the new
    sentence was published over the old voice."""
    import sync_journey_audio as sync
    (tmp_path / "x.m4a").write_bytes(b"just re-recorded")
    with pytest.raises(SystemExit, match="new recording"):
        sync.sync(_Storage({"x": b"live"}), tmp_path, "", {"x": jm.fingerprint(b"live")})
    assert (tmp_path / "x.m4a").read_bytes() == b"just re-recorded"


def test_the_sync_never_keeps_a_truncated_download(tmp_path):
    import sync_journey_audio as sync
    storage = _Storage({"x": b"complete"})
    storage.download = lambda _p: b"comp"
    (tmp_path / "x.m4a").write_bytes(b"old")
    with pytest.raises(SystemExit):
        sync.sync(storage, tmp_path)
    assert (tmp_path / "x.m4a").read_bytes() == b"old"
    with pytest.raises(SystemExit):
        sync.sync(_Storage({}), tmp_path)


def test_a_card_without_timings_or_audio_is_not_a_problem():
    lessons = [{"cards": [{"audioClip": "x"}, {"readAlongWords": [1]}, {}]}, {"cards": None}]
    assert jm.timing_problems(lessons, {}, {"x": A}, {}, force=False) == []


@pytest.mark.parametrize("etag, same", [
    (A["md5"], True), (f'"{A["md5"]}"', True), (B["md5"], False),
    ("abc-3", True), ("", True), (None, True),     # multipart / absent: the size decides
])
def test_a_storage_row_is_compared_by_size_and_md5(etag, same):
    row = {"metadata": {"size": A["bytes"], "eTag": etag}}
    assert jm.same_recording(A, jm.object_fingerprint(row)) is same


@pytest.mark.parametrize("row", [{}, {"metadata": None}, {"metadata": {"size": None}},
                                 {"metadata": {"size": "12"}}, {"metadata": {"size": True}}])
def test_an_unreadable_storage_row_never_counts_as_the_same_recording(row):
    assert jm.object_fingerprint(row) is None
    assert jm.same_recording(A, None) is False


# ── the seeder itself: a refusal must leave production untouched ─────────────

class _Bucket:
    def __init__(self, items, log):
        self.items, self.log = items, log

    def list(self, *_a, **_k):
        if isinstance(self.items, Exception):
            raise self.items
        return self.items

    def upload(self, path, *_a, **_k):
        self.log.append(("upload", path))

    def get_public_url(self, path):
        return f"https://x/{path}"


class _SB:
    def __init__(self, items):
        self.log, self.items = [], items
        self.storage = self

    def from_(self, _bucket):
        return _Bucket(self.items, self.log)

    def table(self, name):
        self.log.append(("table", name))
        return self

    live_rows = ()

    def select(self, *_a):
        self.data = list(self.live_rows)
        return self

    def upsert(self, rows, **_k):
        self.log.append(("upsert", len(rows)))
        return self

    def execute(self):
        return self


def _listing(manifest):
    return [{"name": f"{c}.m4a", "metadata": {"size": m["bytes"], "eTag": f'"{m["md5"]}"'}}
            for c, m in manifest.items()]


def _seed(monkeypatch, tmp_path, items):
    import seed_journey as sj
    sb = _SB(items)
    monkeypatch.setattr(sj, "get_supabase", lambda: sb)
    monkeypatch.setattr(sj, "AUDIO_DIR", tmp_path)
    monkeypatch.setattr(sj, "_EXISTING_AUDIO", set())
    monkeypatch.setattr(sj, "_EXISTING_IMAGES", set())
    monkeypatch.setattr(sj, "_LEVEL_TOTALS", {})
    monkeypatch.setattr(sj, "upload_image", lambda *_: None)
    monkeypatch.setattr(sj, "DRY", False)
    monkeypatch.setattr(sj, "FORCE", False)
    return sj, sb


def test_the_seeder_publishes_when_the_live_audio_is_the_measured_audio(monkeypatch, tmp_path):
    sj, sb = _seed(monkeypatch, tmp_path, _listing(MANIFEST))
    sj.main()
    assert sb.log == [("table", "lessons"), ("table", "lessons"), ("upsert", len(LESSONS))]


def test_the_seeder_writes_nothing_when_one_live_clip_is_another_recording(monkeypatch, tmp_path):
    other = copy.deepcopy(MANIFEST)
    other["mr_market_01"]["bytes"] += 1
    sj, sb = _seed(monkeypatch, tmp_path, _listing(other))
    with pytest.raises(SystemExit, match="mr_market_01"):
        sj.main()
    assert sb.log == []


@pytest.mark.parametrize("items", [[], RuntimeError("storage 503")])
def test_the_seeder_writes_nothing_when_it_cannot_see_the_bucket(monkeypatch, tmp_path, items):
    """It used to carry on with an empty set and publish audioUrl=null for every clip not on disk."""
    sj, sb = _seed(monkeypatch, tmp_path, items)
    with pytest.raises((SystemExit, RuntimeError)):
        sj.main()
    assert sb.log == []


def test_a_renamed_lesson_is_refused_before_anything_is_written(monkeypatch, tmp_path):
    """Progress is stored by title: the rename un-completed the lesson for everybody, in silence."""
    sj, sb = _seed(monkeypatch, tmp_path, _listing(MANIFEST))
    lesson = LESSONS[0]
    row = {"id": str(sj.uuid.uuid5(sj.NS, sj.authored_key(lesson))), "title": "Its old name"}
    sb.live_rows = [row, {"id": "somebody-elses-row", "title": "x"}]
    with pytest.raises(SystemExit, match="Its old name"):
        sj.main()
    assert not [e for e in sb.log if e[0] in ("upload", "upsert")]
    sb.live_rows = [{**row, "title": lesson["title"]}]
    sj.main()
    assert sb.log[-1] == ("upsert", len(LESSONS))


@pytest.mark.parametrize("f0, wpm, bps, bad", [
    (136.0, 166.0, 12_600, 0), (130.1, 165.1, 12_358, 0), (144.2, 169.6, 12_850, 0),   # the live extremes
    (126.0, 170.0, 9_700, 2),                       # Gemini's voice and encode
    (136.0, 150.0, 12_600, 1),                      # the slow local set, 10% off the live pace
    (136.0, float("nan"), 12_600, 1), (float("nan"),) * 3 + (3,),
])
def test_the_voice_gate_for_lessons(f0, wpm, bps, bad):
    import verify_learn_voice as v
    assert len(v.journey_problems(f0, wpm, bps)) == bad
