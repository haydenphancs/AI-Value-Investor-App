"""
Phase 4 — the video half of the render (worker side: marketing/video.py, SYSTEM_DESIGN_GUIDELINES
§12.8). Hermetic: the timeline, the argv and the ffprobe gate are pure; the runner is driven by a
fake process on a fake clock; ONE real smoke render runs through the local ffmpeg (skipped when
ffmpeg/ffprobe are missing, or ffmpeg lacks libass's `ass` filter) and proves the things only a real encode can: the disclaimer tail is
really in the file (never `-shortest`), the stream is CFR 30/1 with the B-frame/no-edit-list
arrangement, moov comes first, and two renders are byte-identical.
"""

from __future__ import annotations

import json
import logging
import math
import random
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from marketing import captions as cap
from marketing import motion, sfx
from marketing import video as vid

_FONT = Path(__file__).resolve().parents[1] / "marketing" / "assets" / "fonts" / "Inter-Bold.ttf"
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _ffmpeg_has_filter(name: str) -> bool:
    """True when the PATH ffmpeg lists `name` among its filters. The render burns its captions with
    the `ass` filter, which exists only in an ffmpeg built with libass: production's (bookworm's
    ffmpeg, marketing/Dockerfile) is; Homebrew's plain `ffmpeg` formula is not since its 2026-11
    9.x build (macOS: `brew install ffmpeg-full`, keg-only, and put its bin first on PATH)."""
    exe = shutil.which("ffmpeg")
    if not exe:
        return False
    try:
        out = subprocess.run([exe, "-hide_banner", "-filters"], capture_output=True, text=True,
                             timeout=30, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    # Rows look like " ..C ass               V->V       Render ASS subtitles …".
    return any(len(f) > 1 and f[1] == name for f in (line.split() for line in out.splitlines()))


HAVE_RENDER_FFMPEG = HAVE_FFMPEG and _ffmpeg_has_filter("ass")
_needs_render_ffmpeg = pytest.mark.skipif(
    not HAVE_RENDER_FFMPEG,
    reason="needs ffmpeg + ffprobe, with ffmpeg built with libass (the `ass` caption filter); "
           "macOS: brew install ffmpeg-full and put /opt/homebrew/opt/ffmpeg-full/bin first on PATH")
S = vid.Segment


def W(w: str, s: float, e: float, line: int) -> dict:
    return {"w": w, "s": s, "e": e, "line": line}


def _table(line_starts: List[float], *, word_len: float = 0.3) -> List[dict]:
    """One two-word line per start (index = line number)."""
    out = []
    for line, s in enumerate(line_starts):
        out += [W("a", s, s + word_len, line), W("b", s + word_len, s + 2 * word_len, line)]
    return out


def _assert_well_formed(segs: List[vid.Segment], n_cards: int, narration: float, tail: float) -> None:
    assert segs[0].start == 0.0
    for a, b in zip(segs, segs[1:]):
        assert a.end == b.start, (a, b)                    # exactly contiguous, not approximately
        assert a.end > a.start
    assert segs[-1] == S(n_cards - 1, narration, narration + tail)
    shown = [s.card for s in segs[:-1]]
    assert shown == list(range(len(shown)))                # brand, then text cards 1..k in order
    assert len(set(s.card for s in segs)) == len(segs)     # no card twice
    assert all(0 <= s.card < n_cards for s in segs)
    for s in segs[:-1]:
        if narration >= 2 * vid.MIN_SEGMENT_SECONDS:
            assert s.end - s.start >= vid.MIN_SEGMENT_SECONDS - 1e-9, segs


# ── timeline ─────────────────────────────────────────────────────────────────


def test_no_text_cards_brand_covers_the_narration_then_the_disclaimer():
    segs = vid.timeline(_table([0.0, 2.5, 5.0]), 2, 8.0, 4.0)
    assert segs == [S(0, 0.0, 8.0), S(1, 8.0, 12.0)]


def test_one_text_card_starts_at_the_first_script_line():
    segs = vid.timeline(_table([0.0, 2.5, 5.0, 7.0]), 3, 9.0, 4.0)
    assert segs == [S(0, 0.0, 2.5), S(1, 2.5, 9.0), S(2, 9.0, 13.0)]


def test_four_text_cards_over_eight_lines_switch_on_every_second_line():
    starts = [0.0] + [2.0 + 3.0 * i for i in range(8)]     # hook + lines 1..8
    segs = vid.timeline(_table(starts), 6, 27.0, 4.0)
    assert [s.start for s in segs[1:5]] == [2.0, 8.0, 14.0, 20.0]   # lines 1, 3, 5, 7
    _assert_well_formed(segs, 6, 27.0, 4.0)


def test_uneven_line_counts_give_the_extra_lines_to_the_first_groups():
    starts = [0.0] + [2.0 + 3.0 * i for i in range(5)]     # lines 1..5 at 2, 5, 8, 11, 14
    segs = vid.timeline(_table(starts), 6, 17.0, 4.0)
    # 5 lines / 4 cards → groups of 2,1,1,1 → lines 1, 3, 4, 5
    assert [s.start for s in segs[1:5]] == [2.0, 8.0, 11.0, 14.0]


def test_more_cards_than_lines_split_time_and_every_card_gets_the_minimum():
    segs = vid.timeline(_table([0.0, 2.0, 4.0]), 7, 20.0, 4.0)   # 5 text cards, 2 lines
    _assert_well_formed(segs, 7, 20.0, 4.0)
    assert len(segs) == 7                                   # all five text cards shown
    starts = [s.start for s in segs[1:-1]]
    assert starts[0] == 2.0 and 4.0 in starts               # every line still opens a card
    assert starts == sorted(starts)
    # the long last line (4 → 20 s) takes the extra cards, split into equal slices
    assert starts[1] == 4.0 and all(b - a == pytest.approx(4.0) for a, b in zip(starts[1:], starts[2:]))


def test_a_narration_shorter_than_two_minimum_segments_is_the_brand_card_alone():
    segs = vid.timeline(_table([0.0, 0.5]), 5, 1.0, 4.0)
    assert segs == [S(0, 0.0, 1.0), S(4, 1.0, 5.0)]          # 1.0 s < MIN: documented exception
    segs = vid.timeline(_table([0.0, 1.3]), 5, 2.0, 4.0)
    assert segs == [S(0, 0.0, 2.0), S(4, 2.0, 6.0)]          # 2 × 1.2 > 2.0: the text card drops


def test_a_short_hook_pushes_the_first_switch_to_the_minimum():
    segs = vid.timeline(_table([0.0, 0.3, 5.0]), 4, 8.0, 4.0)
    assert segs[0] == S(0, 0.0, vid.MIN_SEGMENT_SECONDS)
    assert segs[1].start == pytest.approx(1.2) and segs[2].start == 5.0


def test_a_late_last_line_is_pulled_back_instead_of_dropping_its_card():
    segs = vid.timeline(_table([0.0, 1.6, 3.0, 5.0]), 5, 6.0, 4.0)
    assert [s.card for s in segs] == [0, 1, 2, 3, 4]
    assert segs[3].start == pytest.approx(4.8)               # 5.0 would leave only 1.0 s
    _assert_well_formed(segs, 5, 6.0, 4.0)


def test_too_many_cards_for_the_time_drop_the_trailing_ones_deterministically():
    starts = [0.0] + [1.0 + 0.5 * i for i in range(10)]     # ten 0.5 s lines
    a = vid.timeline(_table(starts, word_len=0.2), 12, 6.0, 4.0)
    b = vid.timeline(_table(starts, word_len=0.2), 12, 6.0, 4.0)
    assert a == b
    # ⌊6.0 / 1.2⌋ − 1 = 4 text cards fit; cards 5..10 are never referenced
    assert [s.card for s in a] == [0, 1, 2, 3, 4, 11]
    _assert_well_formed(a, 12, 6.0, 4.0)


def test_only_lines_with_words_are_grouped():
    words = _table([0.0, 2.0]) + [W("x", 8.0, 8.4, 3)]      # line 2 has no words
    segs = vid.timeline(words, 4, 12.0, 4.0)
    assert [s.start for s in segs] == [0.0, 2.0, 8.0, 12.0]


def test_no_words_or_only_a_hook_is_the_brand_card_alone():
    assert vid.timeline([], 6, 6.0, 4.0) == [S(0, 0.0, 6.0), S(5, 6.0, 10.0)]
    assert vid.timeline(_table([0.0]), 6, 6.0, 4.0) == [S(0, 0.0, 6.0), S(5, 6.0, 10.0)]


def test_word_order_inside_a_line_and_duplicate_words_do_not_matter():
    words = _table([0.0, 2.0, 6.0])
    shuffled = list(reversed(words)) + [dict(words[2]), dict(words[3])]
    assert vid.timeline(shuffled, 4, 10.0, 4.0) == vid.timeline(words, 4, 10.0, 4.0)


def test_lines_out_of_order_are_refused():
    words = [W("a", 0.0, 0.4, 0), W("b", 5.0, 5.4, 1), W("c", 2.0, 2.4, 2)]
    with pytest.raises(ValueError, match="line order"):
        vid.timeline(words, 4, 8.0, 4.0)
    with pytest.raises(ValueError, match="line order"):         # two lines, one start
        vid.timeline([W("a", 1.0, 1.4, 1), W("b", 1.0, 1.4, 2)], 4, 8.0, 4.0)
    with pytest.raises(ValueError, match="line order"):         # hook after line 1
        vid.timeline([W("a", 3.0, 3.4, 0), W("b", 1.0, 1.4, 1)], 4, 8.0, 4.0)


@pytest.mark.parametrize("n_cards,narration,tail", [
    (1, 5.0, 4.0), (0, 5.0, 4.0), (True, 5.0, 4.0), (3.0, 5.0, 4.0),
    (3, 0.0, 4.0), (3, -1.0, 4.0), (3, float("nan"), 4.0), (3, float("inf"), 4.0),
    (3, 5.0, 0.0), (3, 5.0, -4.0), (3, 5.0, float("nan")), (3, "5", 4.0),
])
def test_bad_arguments_are_refused(n_cards, narration, tail):
    with pytest.raises(ValueError):
        vid.timeline(_table([0.0, 2.0]), n_cards, narration, tail)


@pytest.mark.parametrize("word", [
    W("late", 5.6, 5.8, 1),                  # past D + 0.5
    W("late", 4.0, 5.6, 1),                  # ends past D + 0.5
    W("neg", -0.1, 0.2, 1),
    W("rev", 2.0, 1.0, 1),
    {"w": "x", "s": 1.0, "e": 1.2},          # no line
    {"w": "x", "e": 1.2, "line": 1},         # no start
    W("x", "1.0", 1.2, 1),                   # a string time
    W("x", float("nan"), 1.2, 1),
    W("x", 1.0, 1.2, True),                  # a bool line
    W("x", 1.0, 1.2, -1),
    W("x", 1.0, 1.2, 1.0),                   # a float line
    "not a mapping",
])
def test_malformed_words_are_refused(word):
    with pytest.raises(ValueError):
        vid.timeline([W("ok", 0.0, 0.4, 0), word], 4, 5.0, 4.0)


@pytest.mark.parametrize("words", [None, "words", {"w": "a", "s": 0, "e": 1, "line": 0}])
def test_a_word_table_that_is_not_a_sequence_is_refused(words):
    with pytest.raises(ValueError, match="sequence"):
        vid.timeline(words, 4, 5.0, 4.0)


def test_a_word_just_inside_the_overrun_allowance_is_accepted():
    segs = vid.timeline([W("a", 0.0, 0.4, 0), W("b", 3.0, 5.5, 1)], 3, 5.0, 4.0)
    assert segs[-1] == S(2, 5.0, 9.0)


def test_an_exact_narration_is_kept_exact_and_internal_bounds_are_whole_milliseconds():
    d = 17.123456789
    segs = vid.timeline(_table([0.0, 2.0004, 7.3337]), 4, d, 4.0)
    assert segs[-1].start == d and segs[-1].end == d + 4.0
    for s in segs[1:-1]:
        assert s.start * 1000 == pytest.approx(round(s.start * 1000), abs=1e-6)


def test_many_cards_are_fast_and_capped_by_time():
    segs = vid.timeline(_table([0.0] + [1.0 + i for i in range(60)]), 5000, 62.0, 4.0)
    assert len(segs) - 2 == math.floor(62.0 / vid.MIN_SEGMENT_SECONDS) - 1
    _assert_well_formed(segs, 5000, 62.0, 4.0)


def test_timeline_invariants_hold_over_random_tables():
    rng = random.Random(20260929)
    for _ in range(600):
        n_lines = rng.randint(0, 14)
        t, words = 0.0, []
        for line in range(n_lines + 1):
            if line == 0 and rng.random() < 0.2:
                continue                                    # sometimes no hook
            for _w in range(rng.randint(1, 6)):
                d = rng.uniform(0.12, 0.6)
                words.append(W("w", round(t, 3), round(t + d, 3), line))
                t += d
            t += 0.28
        narration = max(t - 0.28, 0.05) + rng.uniform(0, 0.3)
        n_cards = rng.randint(2, 16)
        segs = vid.timeline(words, n_cards, narration, 4.0)
        _assert_well_formed(segs, n_cards, narration, 4.0)
        lines = {w["line"] for w in words if w["line"] >= 1}
        expected_text = (max(min(n_cards - 2, math.floor(narration * 1000) // 1200 - 1), 0)
                         if lines else 0)
        assert len(segs) - 2 == expected_text
        if narration >= 1.0 / vid.FPS:
            vid.build_argv(ffmpeg="ffmpeg", card_files=[f"c{s.card}.png" for s in segs],
                           segments=segs, audio_file="a.m4a", ass_file="c.ass", fonts_dir="fonts",
                           out_file="v.mp4", threads=2)


# ── timeline, the production opening (drop 1: hook_card=False, no brand card) ─
# Everything above pins the kept pre-drop-1 shape (`hook_card=True`, card 0 over the hook alone).
# The render now calls `timeline(..., hook_card=False)`: card 0 is the first CONTENT card and is on
# screen from frame 0, through the hook, until its group's lines end.


def T(words, n_cards, narration, tail=4.0):
    return vid.timeline(words, n_cards, narration, tail, hook_card=False)


def _lesson_specs(n_text: int = 3, *, hook: str = ""):
    """A lesson's cards as cards_for_script builds them: [hook card?] + n text cards + the disclaimer."""
    from marketing import cards

    specs = [cards.CardSpec("text", title=f"Card {i}", body="A body.") for i in range(n_text)]
    specs.append(cards.CardSpec("disclaimer", body="Educational only. Caydex"))
    return ([cards.CardSpec("hook", title=hook)] if hook else []) + specs


def _template_specs(n_text: int = 4):
    """A template's cards: [opening] + one text card per line + the disclaimer."""
    from marketing import cards

    opening = cards.CardSpec("opening", badge="FILED LAST WEEK", title="A headline",
                             logos=(cards.LogoArt("GME", "GameStop"),))
    return [opening] + _lesson_specs(n_text)


def test_the_render_asks_the_timeline_for_the_content_opening(monkeypatch, tmp_path):
    """The stage's own call (render.produce_video), not a re-statement of it: the timeline is asked
    for hook_card=False with every card the stage built (no brand card in front)."""
    from marketing import render as rd

    class Stop(Exception):
        pass

    seen = {}

    def spy(words, n_cards, narration, tail, **kw):
        seen.update(kw, n_cards=n_cards)
        raise Stop

    monkeypatch.setattr(vid, "timeline", spy)
    with pytest.raises(Stop):
        rd.produce_video(workdir=tmp_path, specs=_lesson_specs(3), words=[], narration_seconds=5.0,
                         audio_file="a.m4a", fonts_dir=str(_FONT.parent), logo_path=None, threads=2,
                         heartbeat=None, run_id="r", max_seconds=75.0, layout_engine="basic")
    assert seen == {"hook_card": False, "n_cards": 4}
    monkeypatch.undo()
    segs = T(_table([0.0, 2.5, 6.0, 9.5]), 4, 12.0)
    assert segs[0].start == 0.0 and segs[0].card == 0          # content, from the first frame


def test_the_writers_shape_switches_on_lines_3_and_5_like_the_prompt_says():
    """6 script lines and 3 cards (writer_prompts: card k is on screen while lines 1-2, 3-4 and 5-6
    are spoken): card 0 covers the hook AND lines 1-2, card 1 lines 3-4, card 2 lines 5-6. The same
    promise tests/test_marketing_length_budget.py checks on the old hook-card shape."""
    starts = [0.0] + [2.5 + 4.0 * i for i in range(6)]      # hook, then lines 1..6 at 2.5, 6.5, …, 22.5
    segs = T(_table(starts), 4, 26.0)
    assert [s.card for s in segs] == [0, 1, 2, 3]
    assert [s.start for s in segs] == [0.0, 10.5, 18.5, 26.0]   # 0 (hook), line 3, line 5, the disclaimer
    _assert_well_formed(segs, 4, 26.0, 4.0)


@pytest.mark.parametrize("line_words", [[11] * 6, [13] * 6, [11, 13, 11, 13, 11, 13], [13, 13, 11, 11, 13, 11]])
def test_any_obedient_line_mix_keeps_the_pairs(line_words):
    words, t = [], 0.0
    for line, n in enumerate([6] + line_words):
        for _ in range(n):
            words.append(W("word", round(t, 3), round(t + 0.3, 3), line))
            t += 0.37
        t += 0.28
    narration = round(t - 0.28, 3)
    first = {}
    for w in words:
        first.setdefault(w["line"], round(w["s"] * 1000))
    segs = T(words, 4, narration)
    assert [round(s.start * 1000) for s in segs[1:3]] == [first[3], first[5]]


def test_one_content_card_covers_the_whole_narration():
    assert T(_table([0.0, 2.5, 5.0]), 2, 8.0) == [S(0, 0.0, 8.0), S(1, 8.0, 12.0)]


def test_no_words_or_only_a_hook_is_card_0_alone():
    assert T([], 6, 6.0) == [S(0, 0.0, 6.0), S(5, 6.0, 10.0)]
    assert T(_table([0.0]), 6, 6.0) == [S(0, 0.0, 6.0), S(5, 6.0, 10.0)]


def test_a_narration_shorter_than_two_minimum_segments_is_card_0_alone():
    assert T(_table([0.0, 0.5]), 5, 1.0) == [S(0, 0.0, 1.0), S(4, 1.0, 5.0)]      # < MIN: documented
    assert T(_table([0.0, 1.3]), 5, 2.3) == [S(0, 0.0, 2.3), S(4, 2.3, 6.3)]      # 2 × 1.2 > 2.3


def test_two_cards_need_two_minimums_and_no_hook_minimum():
    """Without a hook card, k cards need k·MIN (not (k + 1)·MIN): 2.4 s holds two cards."""
    segs = T(_table([0.0, 0.4, 1.0]), 3, 2.4)
    assert [s.card for s in segs] == [0, 1, 2]
    assert segs[1].start == pytest.approx(1.2)                  # the minimum pushed line 2's switch
    _assert_well_formed(segs, 3, 2.4, 4.0)


def test_too_many_content_cards_drop_the_trailing_ones_deterministically():
    starts = [0.0] + [1.0 + 0.5 * i for i in range(10)]
    a = T(_table(starts, word_len=0.2), 12, 6.0)
    assert a == T(_table(starts, word_len=0.2), 12, 6.0)
    assert [s.card for s in a] == [0, 1, 2, 3, 4, 11]           # ⌊6.0 / 1.2⌋ = 5 cards fit
    _assert_well_formed(a, 12, 6.0, 4.0)


def test_more_content_cards_than_lines_split_the_time():
    segs = T(_table([0.0, 2.0, 4.0]), 6, 20.0)                  # 5 content cards, 2 lines
    _assert_well_formed(segs, 6, 20.0, 4.0)
    assert len(segs) == 6 and segs[0] == S(0, 0.0, segs[1].start)
    assert 4.0 in [s.start for s in segs]                       # line 2 still opens a card


def test_hook_card_must_be_a_bool():
    for bad in (0, 1, None, "no"):
        with pytest.raises(ValueError, match="hook_card"):
            vid.timeline(_table([0.0, 2.0]), 3, 5.0, 4.0, hook_card=bad)


def test_content_opening_invariants_hold_over_random_tables():
    rng = random.Random(20261009)
    for _ in range(600):
        n_lines = rng.randint(0, 14)
        t, words = 0.0, []
        for line in range(n_lines + 1):
            if line == 0 and rng.random() < 0.2:
                continue
            for _w in range(rng.randint(1, 6)):
                d = rng.uniform(0.12, 0.6)
                words.append(W("w", round(t, 3), round(t + d, 3), line))
                t += d
            t += 0.28
        narration = max(t - 0.28, 0.05) + rng.uniform(0, 0.3)
        n_cards = rng.randint(2, 16)
        segs = T(words, n_cards, narration)
        _assert_well_formed(segs, n_cards, narration, 4.0)
        lines = {w["line"] for w in words if w["line"] >= 1}
        expected = max(min(n_cards - 1, math.floor(narration * 1000) // 1200), 1) if lines else 1
        assert len(segs) - 1 == expected
        if narration >= 1.0 / vid.FPS:
            vid.build_argv(ffmpeg="ffmpeg", card_files=[f"c{s.card}.png" for s in segs],
                           segments=segs, audio_file="a.m4a", ass_file="c.ass", fonts_dir="fonts",
                           out_file="v.mp4", threads=2)


# ── build_argv ───────────────────────────────────────────────────────────────


SEGS = [S(0, 0.0, 2.5), S(1, 2.5, 6.25), S(2, 6.25, 9.0), S(3, 9.0, 13.0)]


def _argv(segs=SEGS, **kw) -> List[str]:
    args = dict(ffmpeg="/usr/bin/ffmpeg", card_files=[f"card{s.card:02d}.png" for s in segs],
                segments=segs, audio_file="narration.m4a", ass_file="captions.ass", fonts_dir="fonts",
                out_file="video.mp4", threads=2)
    args.update(kw)
    return vid.build_argv(**args)


def _graph(argv: List[str]) -> str:
    return argv[argv.index("-filter_complex") + 1]


def _opt(argv: List[str], name: str) -> str:
    return argv[argv.index(name) + 1]


def test_argv_never_cuts_the_disclaimer_and_never_loops_the_png_input():
    argv = _argv()
    graph = _graph(argv)
    assert "-shortest" not in argv and "shortest" not in graph
    assert "-loop" not in argv and "-stream_loop" not in argv
    assert graph.count("loop=loop=") == len(SEGS) and "size=1" in graph
    assert "[4:a]apad=whole_dur=13.000[aout]" in graph        # the audio covers the tail
    assert _opt(argv, "-t") == "13.000"                        # an OUTPUT option: after every -i
    assert argv.index("-t") > max(i for i, a in enumerate(argv) if a == "-i")


def test_each_stream_has_exact_frames_and_xfade_offsets_are_the_boundaries():
    argv = _argv()
    graph = _graph(argv)
    loops = [int(x) + 1 for x in re.findall(r"loop=loop=(\d+):", graph)]
    frames = [round(s.start * 30) for s in SEGS] + [round(SEGS[-1].end * 30)]
    own = [b - a for a, b in zip(frames, frames[1:])]
    assert loops == [o + vid.XFADE_FRAMES for o in own[:-1]] + [own[-1]]
    assert sum(own) == round(13.0 * 30)
    offsets = [float(x) for x in re.findall(r"xfade=transition=fade:duration=0\.300:offset=([0-9.]+)", graph)]
    assert len(offsets) == len(SEGS) - 1
    for off, seg in zip(offsets, SEGS[1:]):
        assert abs(off - seg.start) <= 0.5 / vid.FPS + 1e-3
    # the accumulated stream feeding each xfade lasts boundary + XFADE (the arithmetic)
    for i, seg in enumerate(SEGS[:-1]):
        assert (frames[i] + loops[i]) / 30 == pytest.approx(SEGS[i + 1].start + vid.XFADE_SECONDS, abs=1 / 60)


def test_argv_carries_the_output_profile_and_the_bitexact_flags():
    argv = _argv(threads=3)
    joined = " ".join(argv)
    for flag in ("-c:v libx264", "-profile:v high", "-preset veryfast", "-crf 20", "-bf 3",
                 "-pix_fmt yuv420p", "-r 30", "-g 60", "-sc_threshold 0", "-c:a aac", "-b:a 160k",
                 "-ar 48000", "-ac 2", "-movflags +faststart", "-use_editlist 0", "-map_metadata -1",
                 "-fflags +bitexact", "-flags:v +bitexact", "-flags:a +bitexact", "-threads 3",
                 "-filter_complex_threads 3", "-nostdin", "-f mp4", "-colorspace bt709",
                 f"comment={vid.VIDEO_RENDER_VERSION}"):
        assert flag in joined, flag
    assert argv[-1] == "video.mp4"
    assert _graph(argv).endswith("[x3]ass=filename=captions.ass:fontsdir=fonts[vout];[4:a]apad=whole_dur=13.000[aout]")
    assert argv.count("-framerate") == len(SEGS) and _opt(argv, "-framerate") == "30"


def test_argv_is_deterministic_and_prints_fixed_precision_times():
    a, b = _argv(), _argv()
    assert a == b
    odd = [S(0, 0.0, 1.2345678), S(1, 1.2345678, 7.1111111), S(2, 7.1111111, 11.1111111)]
    graph = _graph(_argv(odd))
    for number in re.findall(r"(?:offset|whole_dur|duration)=([0-9.]+)", graph):
        assert re.fullmatch(r"\d+\.\d{3}", number), number


@pytest.mark.parametrize("field", ["card", "audio_file", "ass_file", "fonts_dir", "out_file"])
@pytest.mark.parametrize("bad", ["a:b.png", "a b.png", "a,b", "a'b", "a;b", "a[b", "a]b", "a\\b",
                                 "/abs/x.png", "../x.png", "x/../y", "-x.png", ".hidden", "a%d.png",
                                 "a=b", "", "tab\there", "ünï.png", "a//b"])
def test_only_plain_relative_names_reach_ffmpeg(field, bad):
    kw = {}
    if field == "card":
        kw["card_files"] = ["card00.png", bad, "card02.png", "card03.png"]
    else:
        kw[field] = bad
    with pytest.raises(ValueError):
        _argv(**kw)


def test_nested_relative_names_are_allowed():
    argv = _argv(card_files=["cards/c0.png", "cards/c1.png", "cards/c2.png", "cards/c3.png"],
                 fonts_dir="assets/fonts")
    assert "fontsdir=assets/fonts" in _graph(argv)


@pytest.mark.parametrize("segs,match", [
    ([], "no segments"),
    ([S(0, 0.5, 2.0), S(1, 2.0, 6.0)], "starts at"),
    ([S(0, 0.0, 2.0), S(1, 2.1, 6.0)], "contiguous"),
    ([S(0, 0.0, 2.0), S(1, 2.0, 2.0)], "empty"),
    ([S(0, 0.0, 2.0), S(1, 2.0, 1.0)], "empty"),
    ([S(0, 0.0, 0.01), S(1, 0.01, 4.0)], "one frame"),
    ([S(0, 0.0, 2.0), S(1, 2.0, 2.2)], "fade-in"),        # 6 frames < the 9-frame fade
    ([S(0, 0.0, float("inf")), S(1, float("inf"), 5.0)], "finite"),
])
def test_bad_timelines_are_refused(segs, match):
    with pytest.raises(ValueError, match=match):
        _argv(segs, card_files=[f"c{i}.png" for i in range(len(segs))])


@pytest.mark.parametrize("kw", [
    {"threads": 0}, {"threads": True}, {"threads": 1.5}, {"threads": -2},
    {"card_files": ["a.png"]},                             # not parallel to the segments
    {"out_file": "narration.m4a"},                         # would clobber an input
    {"out_file": "card01.png"},
    {"ffmpeg": ""},
])
def test_bad_arguments_to_build_argv_are_refused(kw):
    with pytest.raises(ValueError):
        _argv(**kw)


def test_a_card_shown_twice_is_simply_decoded_twice():
    segs = [S(0, 0.0, 2.0), S(1, 2.0, 4.0), S(0, 4.0, 6.0), S(3, 6.0, 10.0)]
    argv = _argv(segs, card_files=["a.png", "b.png", "a.png", "d.png"])
    assert argv.count("a.png") == 2 and "[4:a]apad" in _graph(argv)


def test_threads_for_and_the_stage_worst_case():
    assert vid.threads_for(None) == vid.DEFAULT_THREADS
    assert vid.threads_for(0) == vid.DEFAULT_THREADS and vid.threads_for(-3) == vid.DEFAULT_THREADS
    assert vid.threads_for(True) == vid.DEFAULT_THREADS
    assert vid.threads_for(1) == 1 and vid.threads_for(3) == 3
    assert vid.threads_for(64) == vid.MAX_THREADS
    worst = vid.worst_case_seconds(120.0)
    assert worst == (vid.RENDER_TIMEOUT_SECONDS + 2 * vid.PROBE_TIMEOUT_SECONDS
                     + vid.DOWNLOAD_TIMEOUT_SECONDS + 120.0 + vid.CARD_RENDER_SECONDS)
    # main.STAGE_START_MARGIN_SECONDS is 12 min (pinned against this in test_marketing_worker.py)
    assert worst <= 12 * 60


# ── ffprobe parse + gate ─────────────────────────────────────────────────────


def _payload(**over) -> dict:
    video = {"codec_type": "video", "codec_name": "h264", "profile": "High", "width": 1080,
             "height": 1920, "pix_fmt": "yuv420p", "r_frame_rate": "30/1", "avg_frame_rate": "30/1",
             "duration": "13.000000"}
    audio = {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "channels": 2,
             "duration": "13.066667"}
    fmt = {"duration": "13.066667", "size": "4200000"}
    video.update(over.pop("video", {}))
    audio.update(over.pop("audio", {}))
    fmt.update(over.pop("format", {}))
    return {"streams": [video, audio], "format": fmt, **over}


GOOD = vid.parse_ffprobe(_payload())


def _gate(p: vid.ProbeResult, *, expected=13.0, max_seconds=75.0, max_bytes=250 * 1024 * 1024) -> None:
    vid.check_probe(p, expected_seconds=expected, max_seconds=max_seconds, max_bytes=max_bytes)


def test_a_good_probe_parses_and_passes():
    assert GOOD == vid.ProbeResult(1080, 1920, "yuv420p", "h264", "High", "30/1", "30/1", "aac",
                                   48000, 2, 13.066667, 4200000)
    _gate(GOOD)


def test_probe_argv_is_json_streams_and_format():
    argv = vid.probe_argv("/usr/bin/ffprobe", "video.mp4")
    assert argv[0] == "/usr/bin/ffprobe" and argv[-2:] == ["-i", "video.mp4"]
    assert "json" in argv and "-show_streams" in argv and "-show_format" in argv


@pytest.mark.parametrize("payload", [{}, None, [], "junk", {"streams": "nope"}, {"streams": [1, None]},
                                     {"format": []}, {"streams": [{}], "format": {"duration": "N/A"}}])
def test_parse_is_tolerant_of_any_shape(payload):
    p = vid.parse_ffprobe(payload)
    assert p.width is None and p.audio_codec is None and p.duration is None and p.size is None


def test_parse_skips_cover_art_and_falls_back_to_stream_durations():
    art = {"codec_type": "video", "codec_name": "png", "width": 600, "height": 600,
           "disposition": {"attached_pic": 1}}
    payload = _payload(format={"duration": "N/A"})
    payload["streams"].insert(0, art)
    p = vid.parse_ffprobe(payload)
    assert p.video_codec == "h264" and p.width == 1080
    assert p.duration == pytest.approx(13.066667)          # max of the stream durations


def test_parse_reads_odd_scalar_types_as_none_not_crashes():
    p = vid.parse_ffprobe(_payload(video={"width": "wide", "height": True},
                                   audio={"sample_rate": 48000.5, "channels": "2"},
                                   format={"size": "12.5", "duration": "inf"}))
    assert p.width is None and p.height is None and p.sample_rate is None and p.channels == 2
    assert p.size is None and p.duration == pytest.approx(13.066667)


@pytest.mark.parametrize("over,needle", [
    ({"streams": [{"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "channels": 2}]},
     "no video stream"),
    ({"video": {"avg_frame_rate": "2997/100"}}, "avg_frame_rate 2997/100"),
    ({"video": {"r_frame_rate": "30000/1001", "avg_frame_rate": "30000/1001"}}, "r_frame_rate 30000/1001"),
    ({"video": {"avg_frame_rate": "172800/5801"}}, "avg_frame_rate"),   # a stretched first frame
    ({"video": {"avg_frame_rate": "0/0"}}, "avg_frame_rate"),
    ({"video": {"pix_fmt": "yuv444p"}}, "pix_fmt yuv444p"),
    ({"video": {"width": 1920, "height": 1080}}, "size 1920x1080"),
    ({"video": {"codec_name": "hevc"}}, "video codec hevc"),
    ({"video": {"profile": "Main"}}, "profile Main"),
    ({"audio": {"sample_rate": "44100"}}, "sample rate 44100"),
    ({"audio": {"channels": 1}}, "channels 1"),
    ({"audio": {"codec_name": "mp3"}}, "audio codec mp3"),
    ({"format": {"duration": "9.0"}}, "not the expected"),              # the tail was cut
    ({"format": {"duration": "13.3"}}, "not the expected"),             # off by > tolerance
    ({"format": {"size": "0"}}, "size 0"),
])
def test_the_gate_refuses_each_outlier(over, needle):
    payload = _payload(**{k: v for k, v in over.items() if k != "streams"})
    if "streams" in over:
        payload["streams"] = over["streams"]
    with pytest.raises(vid.RenderRejected, match=re.escape(needle)):
        _gate(vid.parse_ffprobe(payload))


def test_the_gate_refuses_no_audio_over_cap_and_oversize_and_lists_every_problem():
    p = vid.parse_ffprobe(_payload())
    p.audio_codec = None
    p.pix_fmt = "yuv444p"
    p.size = 300 * 1024 * 1024
    with pytest.raises(vid.RenderRejected) as e:
        _gate(p, max_bytes=250 * 1024 * 1024)
    msg = str(e.value)
    assert "no audio stream" in msg and "yuv444p" in msg and "over the" in msg and msg.count(";") >= 2
    long = vid.parse_ffprobe(_payload(format={"duration": "80.1"}))
    with pytest.raises(vid.RenderRejected, match="over the 75.000s cap"):
        _gate(long, expected=80.0, max_seconds=75.0)
    none = vid.parse_ffprobe(_payload(format={"duration": "N/A"}, video={"duration": None},
                                      audio={"duration": None}))
    with pytest.raises(vid.RenderRejected, match="no duration"):
        _gate(none)


def test_the_cap_allows_only_container_overhead():
    # a narration exactly on the budget: 71 s + 4 s → the container runs ~2 frames past 75 s
    _gate(vid.parse_ffprobe(_payload(format={"duration": "75.083333"})), expected=75.0, max_seconds=75.0)
    with pytest.raises(vid.RenderRejected, match="cap"):
        _gate(vid.parse_ffprobe(_payload(format={"duration": "75.2"})), expected=75.0, max_seconds=75.0)


@pytest.mark.parametrize("caps", [
    {"max_seconds": float("nan")}, {"max_seconds": 0}, {"max_seconds": -5.0}, {"max_seconds": True},
    {"expected": float("inf")}, {"max_bytes": 0}, {"max_bytes": None},
])
def test_an_invalid_cap_is_itself_a_rejection_never_a_pass(caps):
    with pytest.raises(vid.RenderRejected, match="invalid"):
        _gate(GOOD, **caps)


# ── moov_before_mdat ─────────────────────────────────────────────────────────


def _box(kind: bytes, payload: bytes = b"", size: Optional[int] = None) -> bytes:
    return struct.pack(">I4s", len(payload) + 8 if size is None else size, kind) + payload


def _write(tmp_path: Path, data: bytes) -> str:
    p = tmp_path / "x.mp4"
    p.write_bytes(data)
    return str(p)


def test_moov_first_and_mdat_first(tmp_path):
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00")
    assert vid.moov_before_mdat(_write(tmp_path, ftyp + _box(b"moov", b"m" * 40) + _box(b"mdat", b"d" * 100)))
    assert not vid.moov_before_mdat(_write(tmp_path, ftyp + _box(b"mdat", b"d" * 100) + _box(b"moov", b"m" * 40)))
    assert not vid.moov_before_mdat(_write(tmp_path, ftyp + _box(b"moov", b"m" * 40)))   # no mdat at all
    assert vid.moov_before_mdat(_write(tmp_path, ftyp + _box(b"free", b"") + _box(b"moov", b"m" * 8)
                                       + _box(b"mdat", b"d" * 3)))


def test_largesize_and_to_eof_boxes(tmp_path):
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00")
    big_mdat = struct.pack(">I4sQ", 1, b"mdat", 16 + 50) + b"d" * 50
    assert vid.moov_before_mdat(_write(tmp_path, ftyp + _box(b"moov", b"m" * 8) + big_mdat))
    big_moov = struct.pack(">I4sQ", 1, b"moov", 16 + 20) + b"m" * 20
    assert vid.moov_before_mdat(_write(tmp_path, ftyp + big_moov + _box(b"mdat", b"d" * 4)))
    to_eof = struct.pack(">I4s", 0, b"mdat") + b"d" * 64
    assert vid.moov_before_mdat(_write(tmp_path, ftyp + _box(b"moov", b"m" * 8) + to_eof))
    assert not vid.moov_before_mdat(_write(tmp_path, ftyp + to_eof))


@pytest.mark.parametrize("data", [
    b"",
    b"\x00\x00",
    _box(b"ftyp", b"isom") + b"\x00\x00\x00",                              # truncated header
    _box(b"ftyp", b"isom") + struct.pack(">I4s", 4, b"moov") + b"x" * 20,  # size < 8
    _box(b"ftyp", b"isom") + struct.pack(">I4s", 500, b"moov") + b"x" * 20,  # runs past EOF
    _box(b"ftyp", b"isom") + struct.pack(">I4s", 1, b"moov") + b"\x00\x00",  # truncated largesize
    _box(b"ftyp", b"isom") + struct.pack(">I4sQ", 1, b"moov", 8) + b"x" * 8,  # largesize < 16
    _box(b"ftyp", b"isom") + _box(b"moov", b"m" * 8) + struct.pack(">I4s", 400, b"mdat") + b"d",  # truncated mdat
    b"\xff" * 64,
])
def test_malformed_files_are_false_never_an_exception(tmp_path, data):
    assert vid.moov_before_mdat(_write(tmp_path, data)) is False


def test_a_missing_file_is_false(tmp_path):
    assert vid.moov_before_mdat(str(tmp_path / "nope.mp4")) is False
    assert vid.moov_before_mdat(str(tmp_path)) is False                    # a directory


def test_a_long_chain_of_boxes_is_bounded(tmp_path):
    data = _box(b"free") * (vid._MAX_BOXES + 10) + _box(b"moov") + _box(b"mdat")
    assert vid.moov_before_mdat(_write(tmp_path, data)) is False


# ── run_ffmpeg (fake process, fake clock) ────────────────────────────────────


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Proc:
    def __init__(self, clock: _Clock, *, finish_after: float, rc: int, stderr: bytes, fh) -> None:
        self.clock, self.rc = clock, rc
        self.done_at = clock.now + finish_after
        self.returncode: Optional[int] = None
        self.killed = False
        fh.write(stderr)
        fh.flush()

    def wait(self, timeout=None):
        if self.returncode is not None:
            return self.returncode
        if timeout is None or self.clock.now + timeout >= self.done_at:
            self.clock.now = max(self.clock.now, self.done_at)
            self.returncode = self.rc
            return self.rc
        self.clock.now += timeout
        raise subprocess.TimeoutExpired("ffmpeg", timeout)

    def poll(self):
        # Like a real child: exited once its time has come, whether or not anyone waited.
        if self.returncode is None and self.clock.now >= self.done_at:
            self.returncode = self.rc
        return self.returncode

    def kill(self):
        self.killed = True
        if self.returncode is None:
            self.returncode = -9


def _fake(monkeypatch, *, finish_after=10.0, rc=0, stderr=b""):
    clock = _Clock()
    procs: List[_Proc] = []

    def popen(argv, **kw):
        assert kw["cwd"] == "/work" and kw["stdin"] == subprocess.DEVNULL
        procs.append(_Proc(clock, finish_after=finish_after, rc=rc, stderr=stderr, fh=kw["stderr"]))
        return procs[-1]

    monkeypatch.setattr(vid, "_popen", popen)
    monkeypatch.setattr(vid, "_monotonic", clock)
    return clock, procs


def test_a_clean_run_returns_and_beats_while_it_works(monkeypatch):
    _clock, procs = _fake(monkeypatch, finish_after=200.0)
    beats = []
    vid.run_ffmpeg(["ffmpeg", "-i", "x"], cwd="/work", heartbeat=lambda: beats.append(1), run_id="r1")
    assert len(beats) == 3 and not procs[0].killed          # at ~60, 120, 180 s


def test_a_render_that_finished_during_a_slow_heartbeat_is_not_a_timeout(monkeypatch):
    """ffmpeg exits 0 at 270 s while the heartbeat started at 240 s is stuck on a slow backend
    until 310 s — past the 300 s deadline. The finished render must be kept: it used to be
    reported as 'timed out and was killed' and thrown away (review 2026-09-29)."""
    clock, procs = _fake(monkeypatch, finish_after=270.0)
    beats = []

    def slow_beat():
        beats.append(clock.now)
        if len(beats) == 4:
            clock.now += 70.0                    # a backend retry chain

    vid.run_ffmpeg(["ffmpeg"], cwd="/work", timeout=300, heartbeat=slow_beat, run_id="r-9")
    assert not procs[0].killed and procs[0].returncode == 0


def test_a_hung_ffmpeg_is_killed_at_the_timeout(monkeypatch):
    clock, procs = _fake(monkeypatch, finish_after=10 ** 9, stderr=b"frame=  12 still going")
    beats = []
    start = clock.now
    with pytest.raises(vid.RenderTimeout, match="run r-7.*timed out after 300s.*still going") as e:
        vid.run_ffmpeg(["ffmpeg"], cwd="/work", timeout=300, heartbeat=lambda: beats.append(1), run_id="r-7")
    assert isinstance(e.value, vid.RenderFailed)
    assert procs[0].killed and clock.now - start == pytest.approx(300.0)
    assert len(beats) >= 4


@pytest.mark.parametrize("rc", [-9, 137])
def test_a_sigkilled_ffmpeg_is_oom(monkeypatch, rc):
    _fake(monkeypatch, rc=rc, stderr=b"Killed")
    with pytest.raises(vid.RenderOOM, match=f"run r2: ffmpeg was killed \\(exit {rc}\\)") as e:
        vid.run_ffmpeg(["ffmpeg"], cwd="/work", run_id="r2")
    assert isinstance(e.value, vid.RenderFailed)


def test_a_failed_ffmpeg_carries_the_stderr_tail_and_the_run_id(monkeypatch, caplog):
    _fake(monkeypatch, rc=1, stderr=("x" * 5000 + " Error applying option 'fontsdir' — the real cause").encode())
    with caplog.at_level(logging.ERROR, logger="marketing.video"):
        with pytest.raises(vid.RenderFailed) as e:
            vid.run_ffmpeg(["ffmpeg"], cwd="/work", run_id="run-42")
    msg = str(e.value)
    assert not isinstance(e.value, (vid.RenderOOM, vid.RenderTimeout))
    assert "run run-42" in msg and "exited 1" in msg and msg.endswith("the real cause")
    assert len(msg) < 700
    assert any("run-42" in r.getMessage() for r in caplog.records)


def test_another_signal_is_a_plain_failure(monkeypatch):
    _fake(monkeypatch, rc=-11, stderr=b"")
    with pytest.raises(vid.RenderFailed, match="exited -11") as e:
        vid.run_ffmpeg(["ffmpeg"], cwd="/work", run_id="r")
    assert not isinstance(e.value, vid.RenderOOM)


def test_undecodable_stderr_is_replaced_not_raised(monkeypatch):
    _fake(monkeypatch, rc=1, stderr=b"\xff\xfe bad bytes \x80")
    with pytest.raises(vid.RenderFailed, match="bad bytes"):
        vid.run_ffmpeg(["ffmpeg"], cwd="/work", run_id="r")


def test_a_failing_heartbeat_is_logged_and_the_render_goes_on(monkeypatch, caplog):
    _fake(monkeypatch, finish_after=130.0)

    def boom():
        raise RuntimeError("api down")

    with caplog.at_level(logging.WARNING, logger="marketing.video"):
        vid.run_ffmpeg(["ffmpeg"], cwd="/work", heartbeat=boom, run_id="r9")
    assert any("heartbeat failed run_id=r9" in r.getMessage() and "api down" in r.getMessage()
               for r in caplog.records)


def test_an_interrupt_never_leaves_ffmpeg_running(monkeypatch):
    _clock, procs = _fake(monkeypatch, finish_after=10 ** 9)

    def interrupt():
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        vid.run_ffmpeg(["ffmpeg"], cwd="/work", heartbeat=interrupt, run_id="r")
    assert procs[0].killed


def test_ffmpeg_that_cannot_start_is_a_render_failure(monkeypatch):
    def popen(argv, **kw):
        raise FileNotFoundError(2, "No such file", argv[0])

    monkeypatch.setattr(vid, "_popen", popen)
    with pytest.raises(vid.RenderFailed, match="run r: could not start ffmpeg: FileNotFoundError"):
        vid.run_ffmpeg(["/nope/ffmpeg"], cwd="/work", run_id="r")
    with pytest.raises(ValueError):
        vid.run_ffmpeg([], cwd="/work")


# ── render_video around the runner (fakes) ───────────────────────────────────


def _png(path: Path, size=(1080, 1920), colour=(23, 27, 38)) -> None:
    from PIL import Image

    Image.new("RGB", size, colour).save(path)


def _workdir(tmp_path: Path, segs=None) -> dict:
    segs = segs or [S(0, 0.0, 2.0), S(1, 2.0, 6.0)]
    for s in segs:
        _png(tmp_path / f"card{s.card:02d}.png")
    (tmp_path / "narration.m4a").write_bytes(b"not really audio")
    (tmp_path / "captions.ass").write_text("[Script Info]\n", encoding="utf-8")
    (tmp_path / "fonts").mkdir()
    (tmp_path / "fonts" / "Inter-Bold.ttf").write_bytes(b"face")
    return dict(workdir=str(tmp_path), card_files=[f"card{s.card:02d}.png" for s in segs], segments=segs,
                audio_file="narration.m4a", ass_file="captions.ass", fonts_dir="fonts", threads=2,
                ffmpeg=sys.executable, ffprobe=sys.executable, run_id="rv", max_seconds=75.0)


_MOOV_FIRST = _box(b"ftyp", b"isom\x00\x00\x02\x00") + _box(b"moov", b"m" * 16) + _box(b"mdat", b"d" * 64)
_MDAT_FIRST = _box(b"ftyp", b"isom\x00\x00\x02\x00") + _box(b"mdat", b"d" * 64) + _box(b"moov", b"m" * 16)


def _fake_render(monkeypatch, tmp_path: Path, *, out_bytes: Optional[bytes], out_probe: vid.ProbeResult,
                 narration: Optional[vid.ProbeResult] = None) -> list:
    calls = []

    def probe(ffprobe, path, *, cwd, run_id):
        calls.append(path)
        if path == "narration.m4a":
            return narration or vid.ProbeResult(audio_codec="aac", sample_rate=48000, channels=2, duration=2.0)
        return out_probe

    def run(argv, *, cwd, timeout, heartbeat, run_id):
        calls.append("ffmpeg")
        if out_bytes is not None:
            (tmp_path / argv[-1]).write_bytes(out_bytes)

    monkeypatch.setattr(vid, "_probe", probe)
    monkeypatch.setattr(vid, "run_ffmpeg", run)
    return calls


def _good_probe(duration=6.0) -> vid.ProbeResult:
    return vid.ProbeResult(1080, 1920, "yuv420p", "h264", "High", "30/1", "30/1", "aac", 48000, 2,
                           duration, None)


def test_render_video_returns_the_bytes_and_the_probe(monkeypatch, tmp_path):
    kw = _workdir(tmp_path)
    calls = _fake_render(monkeypatch, tmp_path, out_bytes=_MOOV_FIRST, out_probe=_good_probe())
    data, probe = vid.render_video(**kw)
    assert data == _MOOV_FIRST and probe.size == len(_MOOV_FIRST)       # size = the file's
    assert calls == ["narration.m4a", "ffmpeg", "video.mp4"]


def test_render_video_bounds_ffmpeg_by_its_timeout(monkeypatch, tmp_path):
    """B2-PUSHIN-NO-FALLBACK: a push-in fallback shares ONE ffmpeg budget with the failed render before it
    (render.py), so the render takes its ffmpeg timeout — RENDER_TIMEOUT_SECONDS unless told less. A timeout
    that is not a positive finite number is refused before any probe or ffmpeg run."""
    seen = []

    def probe(ffprobe, path, *, cwd, run_id):
        if path == "narration.m4a":
            return vid.ProbeResult(audio_codec="aac", sample_rate=48000, channels=2, duration=2.0)
        return _good_probe()

    def run(argv, *, cwd, timeout, heartbeat, run_id):
        seen.append(timeout)
        (tmp_path / argv[-1]).write_bytes(_MOOV_FIRST)

    monkeypatch.setattr(vid, "_probe", probe)
    monkeypatch.setattr(vid, "run_ffmpeg", run)
    kw = _workdir(tmp_path)
    vid.render_video(**kw)
    vid.render_video(**kw, timeout=42.5)
    assert seen == [vid.RENDER_TIMEOUT_SECONDS, 42.5]
    for bad in (0, -1.0, float("nan"), float("inf"), True, "60", None):
        with pytest.raises(ValueError, match="timeout"):
            vid.render_video(**kw, timeout=bad)
    assert len(seen) == 2


def test_produce_video_hands_the_fallback_budget_to_ffmpeg_and_nothing_more(monkeypatch, tmp_path):
    """render.produce_video passes `ffmpeg_timeout` as the render's `timeout` — and, without one, calls the
    render keyword for keyword as before (a stage that never falls back changes nothing)."""
    from marketing import render as rd

    seen = []

    def fake_render(**kw):
        seen.append(kw)
        return b"mp4", vid.ProbeResult(duration=kw["segments"][-1].end)

    monkeypatch.setattr(vid, "render_video", fake_render)
    words = [W("Hello", 0.2, 0.6, 0), W("there.", 0.7, 1.1, 0), W("Line", 1.4, 1.8, 1), W("one.", 1.9, 2.4, 1)]
    kw = dict(words=words, narration_seconds=3.0, audio_file="a.m4a", fonts_dir=str(_FONT.parent), logo_path=None,
              threads=2, heartbeat=None, run_id="r", max_seconds=75.0, layout_engine="basic")
    for name, extra in (("plain", {}), ("budget", {"ffmpeg_timeout": 123.0}), ("none", {"ffmpeg_timeout": None})):
        work = tmp_path / name
        work.mkdir()
        rd.produce_video(workdir=work, specs=_lesson_specs(2), **kw, **extra)
    assert "timeout" not in seen[0] and seen[1]["timeout"] == 123.0 and "timeout" not in seen[2]
    assert set(seen[0]) == set(seen[2]) == set(seen[1]) - {"timeout"}


def test_render_video_rejects_a_trailing_moov(monkeypatch, tmp_path):
    kw = _workdir(tmp_path)
    _fake_render(monkeypatch, tmp_path, out_bytes=_MDAT_FIRST, out_probe=_good_probe())
    with pytest.raises(vid.RenderRejected, match="run rv: moov is not before mdat"):
        vid.render_video(**kw)


def test_render_video_rejects_a_cut_tail_with_the_run_id(monkeypatch, tmp_path):
    kw = _workdir(tmp_path)
    _fake_render(monkeypatch, tmp_path, out_bytes=_MOOV_FIRST, out_probe=_good_probe(duration=2.0))
    with pytest.raises(vid.RenderRejected, match="run rv: duration 2.000s is not the expected 6.000s"):
        vid.render_video(**kw)


def test_render_video_refuses_a_narration_that_is_not_the_timelines(monkeypatch, tmp_path):
    kw = _workdir(tmp_path)
    calls = _fake_render(monkeypatch, tmp_path, out_bytes=_MOOV_FIRST, out_probe=_good_probe(),
                         narration=vid.ProbeResult(audio_codec="aac", duration=5.0))
    with pytest.raises(vid.RenderFailed, match="narration is 5.000s .* 2.000s"):
        vid.render_video(**kw)
    assert "ffmpeg" not in calls                                        # refused BEFORE the encode
    _fake_render(monkeypatch, tmp_path, out_bytes=_MOOV_FIRST, out_probe=_good_probe(),
                 narration=vid.ProbeResult(video_codec="h264", duration=2.0))
    with pytest.raises(vid.RenderFailed, match="no readable audio stream"):
        vid.render_video(**kw)


def test_render_video_needs_the_tools_and_every_input(monkeypatch, tmp_path):
    kw = _workdir(tmp_path)
    _fake_render(monkeypatch, tmp_path, out_bytes=_MOOV_FIRST, out_probe=_good_probe())
    with pytest.raises(vid.RenderFailed, match="ffmpeg not found"):
        vid.render_video(**{**kw, "ffmpeg": str(tmp_path / "no-ffmpeg")})
    with pytest.raises(vid.RenderFailed, match="ffprobe not found"):
        vid.render_video(**{**kw, "ffprobe": str(tmp_path / "captions.ass")})   # not executable
    (tmp_path / "card01.png").unlink()
    with pytest.raises(vid.RenderFailed, match="card01.png is missing or not a PNG"):
        vid.render_video(**kw)
    _png(tmp_path / "card01.png", size=(1080, 1080))
    with pytest.raises(vid.RenderFailed, match="card01.png is 1080x1080"):
        vid.render_video(**kw)
    _png(tmp_path / "card01.png")
    (tmp_path / "captions.ass").unlink()
    with pytest.raises(vid.RenderFailed, match="captions file captions.ass is missing"):
        vid.render_video(**kw)
    (tmp_path / "captions.ass").write_text("x", encoding="utf-8")
    (tmp_path / "fonts" / "Inter-Bold.ttf").unlink()
    with pytest.raises(vid.RenderFailed, match="holds no .ttf/.otf face"):
        vid.render_video(**kw)
    shutil.rmtree(tmp_path / "fonts")
    with pytest.raises(vid.RenderFailed, match="fonts dir fonts unreadable"):
        vid.render_video(**kw)


def test_an_output_path_that_cannot_be_cleared_is_a_failure(monkeypatch, tmp_path):
    kw = _workdir(tmp_path)
    (tmp_path / "video.mp4").mkdir()
    calls = _fake_render(monkeypatch, tmp_path, out_bytes=_MOOV_FIRST, out_probe=_good_probe())
    with pytest.raises(vid.RenderFailed, match="cannot clear video.mp4"):
        vid.render_video(**kw)
    assert "ffmpeg" not in calls


def test_render_video_with_no_output_file_is_a_failure(monkeypatch, tmp_path):
    kw = _workdir(tmp_path)
    (tmp_path / "video.mp4").write_bytes(_MOOV_FIRST)                    # stale, from an earlier try
    _fake_render(monkeypatch, tmp_path, out_bytes=None, out_probe=_good_probe())
    with pytest.raises(vid.RenderFailed, match="wrote no video.mp4"):
        vid.render_video(**kw)


def test_probe_failures_are_typed(monkeypatch):
    def run(result=None, exc=None):
        def fake(*a, **k):
            if exc:
                raise exc
            return result
        return fake

    cp = subprocess.CompletedProcess
    monkeypatch.setattr(vid.subprocess, "run", run(exc=subprocess.TimeoutExpired("ffprobe", 30)))
    with pytest.raises(vid.RenderFailed, match="ffprobe timed out"):
        vid._probe("ffprobe", "v.mp4", cwd=".", run_id="p")
    monkeypatch.setattr(vid.subprocess, "run", run(cp([], 1, "", "moov atom not found")))
    with pytest.raises(vid.RenderFailed, match="ffprobe exited 1 on v.mp4: moov atom not found"):
        vid._probe("ffprobe", "v.mp4", cwd=".", run_id="p")
    monkeypatch.setattr(vid.subprocess, "run", run(cp([], 0, "{not json", "")))
    with pytest.raises(vid.RenderFailed, match="no JSON"):
        vid._probe("ffprobe", "v.mp4", cwd=".", run_id="p")
    monkeypatch.setattr(vid.subprocess, "run", run(cp([], 0, json.dumps(_payload()), "")))
    assert vid._probe("ffprobe", "v.mp4", cwd=".", run_id="p") == GOOD


# ── ONE real render ──────────────────────────────────────────────────────────


def _pixel(path: Path, at: float) -> bytes:
    """RGB of a 2×2 corner patch of the frame at `at` seconds (away from the captions)."""
    return subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{at:.3f}", "-i", str(path), "-frames:v", "1",
                           "-vf", "crop=2:2:20:20,scale=1:1,format=rgb24", "-f", "rawvideo", "-"],
                          capture_output=True, check=True, timeout=30).stdout[:3]


@_needs_render_ffmpeg
def test_a_real_render_keeps_the_disclaimer_tail_and_is_bit_exact(tmp_path):
    """The production opening (hook_card=False, drop 1): the FIRST CONTENT card is on screen from
    frame 0 through the hook — no brand card — then the second content card, then the disclaimer
    tail after the narration."""
    colours = {0: (30, 35, 48), 1: (59, 130, 246), 2: (200, 200, 200)}    # content 1, content 2, disclaimer
    for i, c in colours.items():
        _png(tmp_path / f"card{i:02d}.png", colour=c)
    narration = 3.2
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=440:sample_rate=48000:duration={narration}", "-ac", "2", "-c:a", "aac",
                    "-b:a", "160k", "-fflags", "+bitexact", "-flags:a", "+bitexact",
                    str(tmp_path / "narration.m4a")], check=True, capture_output=True, timeout=30)
    words = [W("Money", 0.0, 0.4, 0), W("moves.", 0.4, 0.9, 0), W("Start", 1.0, 1.4, 1),
             W("small.", 1.4, 1.8, 1), W("Stay", 1.9, 2.4, 2), W("long.", 2.4, 3.0, 2)]
    (tmp_path / "captions.ass").write_text(cap.build_ass(words), encoding="utf-8")
    (tmp_path / "fonts").mkdir()
    shutil.copyfile(_FONT, tmp_path / "fonts" / "Inter-Bold.ttf")
    tail = 1.0
    segs = vid.timeline(words, 3, narration, tail, hook_card=False)
    assert segs == [S(0, 0.0, 1.9), S(1, 1.9, 3.2), S(2, 3.2, 4.2)]
    total = 4.2
    kw = dict(workdir=str(tmp_path), card_files=[f"card{s.card:02d}.png" for s in segs], segments=segs,
              audio_file="narration.m4a", ass_file="captions.ass", fonts_dir="fonts", threads=2,
              run_id="smoke", max_seconds=75.0)
    data, probe = vid.render_video(**kw)
    vid.check_probe(probe, expected_seconds=total, max_seconds=75.0, max_bytes=10 ** 9)
    assert probe.r_frame_rate == "30/1" and probe.avg_frame_rate == "30/1"   # CFR, no stretched frame
    # the tail is really there — the anti-`-shortest` assertion: 3.2 s of audio, 4.2 s of file
    assert probe.duration >= total - 1.0 / vid.FPS
    # …and the container overhead (B-frame start) fits the slack the cap allows
    assert probe.duration <= total + vid.CONTAINER_SLACK_SECONDS
    counts = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
                             "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0",
                             str(tmp_path / "video.mp4")], capture_output=True, text=True, timeout=30)
    assert int(counts.stdout.strip()) == round(total * vid.FPS)
    audio_end = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                                "stream=duration", "-of", "csv=p=0", str(tmp_path / "video.mp4")],
                               capture_output=True, text=True, timeout=30)
    assert float(audio_end.stdout.strip()) >= total - 0.05                 # padded, not cut
    assert vid.moov_before_mdat(str(tmp_path / "video.mp4"))
    # The FIRST frame is the first content card — during the hook, not a brand card (BT.709
    # round-trip, ±6 per channel); then the second card; the disclaimer card fills the tail.
    for at, colour in ((0.0, colours[0]), (0.5, colours[0]), (1.5, colours[0]), (2.6, colours[1]),
                       (4.0, colours[2])):
        got = _pixel(tmp_path / "video.mp4", at)
        assert all(abs(g - c) <= 6 for g, c in zip(got, colour)), (at, tuple(got), colour)
    again, _ = vid.render_video(**{**kw, "out_file": "video2.mp4"})
    assert again == data                                                    # bit-exact


# ── drop 2a: a template (per-line) video — the opening card over the hook, one card per line ──


def test_a_per_line_video_switches_card_i_at_line_i():
    """A template script: [opening] + 4 text cards (one per narration line) + [disclaimer] = 6 cards,
    timed with hook_card=True — the opening card is on screen over the hook alone, and card i opens
    exactly at the first word of line i (contract D14: no new timeline function)."""
    starts = [0.0, 3.1, 8.4, 13.9, 19.2]                 # hook + lines 1..4
    narration = 24.5
    segs = vid.timeline(_table(starts), 6, narration, 4.0, hook_card=True)
    _assert_well_formed(segs, 6, narration, 4.0)
    assert segs == [S(0, 0.0, 3.1), S(1, 3.1, 8.4), S(2, 8.4, 13.9), S(3, 13.9, 19.2), S(4, 19.2, narration),
                    S(5, narration, narration + 4.0)]


def test_a_per_line_video_with_uneven_lines_still_gives_every_line_its_card():
    """Lines of very different length (a 1.3 s line, a 9 s line): one card per line regardless."""
    starts = [0.0, 2.0, 3.3, 12.3, 14.0]
    segs = vid.timeline(_table(starts), 6, 18.0, 4.0, hook_card=True)
    assert [s.start for s in segs[1:5]] == [2.0, 3.3, 12.3, 14.0]
    assert [s.card for s in segs] == [0, 1, 2, 3, 4, 5]


def test_the_render_passes_hook_card_only_for_a_template(monkeypatch, tmp_path):
    """render.produce_video asks the timeline for `hook_card=True` exactly when card 0 is shown alone
    over the hook — a template's opening card (drop 2a) or a lesson's hook card (Batch 2) — whether the
    caller says so or not; the drop-1 opening (False) for a lesson's text card. A caller that says
    otherwise than the cards is refused before anything is drawn (a timeline that disagrees with its
    cards would show the hook card over lines 1-2)."""
    from marketing import render as rd

    class Stop(Exception):
        pass

    seen = []

    def spy(words, n_cards, narration, tail, **kw):
        seen.append(kw)
        raise Stop

    monkeypatch.setattr(vid, "timeline", spy)
    kw = dict(workdir=tmp_path, words=[], narration_seconds=5.0, audio_file="a.m4a",
              fonts_dir=str(_FONT.parent), logo_path=None, threads=2, heartbeat=None, run_id="r",
              max_seconds=75.0, layout_engine="basic")
    for specs, extra in ((_template_specs(), {"hook_card": True}), (_template_specs(), {}),
                         (_lesson_specs(3), {}), (_lesson_specs(3), {"hook_card": False}),
                         (_lesson_specs(3, hook="Meet Mr. Market."), {}),
                         (_lesson_specs(3, hook="Meet Mr. Market."), {"hook_card": True})):
        with pytest.raises(Stop):
            rd.produce_video(specs=specs, **kw, **extra)
    assert seen == [{"hook_card": True}, {"hook_card": True}, {"hook_card": False}, {"hook_card": False},
                    {"hook_card": True}, {"hook_card": True}]
    for specs, extra in ((_template_specs(), {"hook_card": False}), (_lesson_specs(3), {"hook_card": True}),
                         (_lesson_specs(3, hook="Meet Mr. Market."), {"hook_card": False}),
                         (_lesson_specs(3), {"hook_card": 1}), (_lesson_specs(3), {"push_in": 1})):
        with pytest.raises(ValueError, match="hook_card|push_in"):
            rd.produce_video(specs=specs, **kw, **extra)
    assert len(seen) == 6                                       # refused before the timeline


# ── review round 2: the platforms' pinned cover frame is the opening card ─────────────────────────────


def _cover_ms() -> int:
    """`VIDEO_COVER_MS` read from the web's Upload-Post adapter SOURCE (AST — this suite never imports
    app.*): the millisecond TikTok (`cover_timestamp`) and Instagram (`thumb_offset`) take as the cover."""
    import ast

    path = Path(__file__).resolve().parents[1] / "app" / "services" / "marketing" / "outlet_upload_post.py"
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "VIDEO_COVER_MS"):
            return ast.literal_eval(node.value)
    raise AssertionError("outlet_upload_post.py defines no VIDEO_COVER_MS")


@pytest.mark.parametrize("hook_card", [True, False])
def test_the_pinned_cover_frame_is_always_the_opening_card(hook_card):
    """The publisher pins TikTok's and Instagram's cover at VIDEO_COVER_MS so a platform never picks a
    frame whose burned caption names a Form 4 filer. That only holds while the timeline keeps card 0
    alone on screen at that instant: from t = 0, at least MIN_SEGMENT_SECONDS, with card 1's crossfade
    starting only at its own boundary. Walked over random narrations (both openings: a template's
    `hook_card=True`, a lesson's `False`), including the shortest the two-card rule allows."""
    cover = _cover_ms() / 1000.0
    assert _cover_ms() == 500 and 0 < cover
    assert cover + 1.0 / vid.FPS <= vid.MIN_SEGMENT_SECONDS          # a whole frame of card 0 at the cover
    rng = random.Random(20261009)
    for _ in range(300):
        narration = rng.uniform(2 * vid.MIN_SEGMENT_SECONDS, 90.0)
        n_lines = rng.randint(1, 7)
        starts = sorted(rng.uniform(0.0, narration - 0.5) for _ in range(n_lines + 1))
        starts[0] = 0.0
        n_cards = rng.randint(2, 9)
        segs = vid.timeline(_table(starts, word_len=0.2), n_cards, narration, 4.0, hook_card=hook_card)
        first = segs[0]
        assert first.card == 0 and first.start == 0.0
        assert first.end >= cover + 1.0 / vid.FPS, segs             # the cover instant is card 0's, alone
        assert vid._frame(cover) < vid._frame(first.end)


# ── Batch 2 (2026-10-19, "first seconds"): the hook card's timeline, the push-in, the captions ──────


def test_a_lessons_hook_card_opens_alone_and_the_card_pairs_still_follow_the_prompt():
    """A lesson with the frozen `hook_card`: [hook card] + 3 text cards + [disclaimer], timed
    `hook_card=True` — the hook card alone over the hook, then the writer's pairs exactly where the
    prompt promises them (lines 1-2, 3-4, 5-6), the same switches as today's opening without it."""
    starts = [0.0] + [2.5 + 4.0 * i for i in range(6)]      # hook, then lines 1..6
    segs = vid.timeline(_table(starts), 5, 26.0, 4.0, hook_card=True)
    assert [s.card for s in segs] == [0, 1, 2, 3, 4]
    assert [s.start for s in segs] == [0.0, 2.5, 10.5, 18.5, 26.0]    # hook alone, lines 1, 3, 5, disclaimer
    _assert_well_formed(segs, 5, 26.0, 4.0)
    today = T(_table(starts), 4, 26.0)
    assert [s.start for s in segs[2:]] == [s.start for s in today[1:]]  # the pairs did not move


def test_the_cover_frame_is_the_hook_card_mid_push_in():
    """The platforms' pinned cover (VIDEO_COVER_MS, 500 ms) on a hook-card lesson: card 0 — the hook
    card, shown at least MIN_SEGMENT_SECONDS — alone on screen, mid-zoom (the push-in's 45 frames are
    still running), and never inside the first crossfade."""
    cover_frame = vid._frame(_cover_ms() / 1000.0)
    starts = [0.0] + [2.5 + 4.0 * i for i in range(6)]
    for hook_end in (0.3, 0.9, 2.4):                          # a hook ending before, at and after the minimum
        table = [W("Meet", 0.0, hook_end / 2, 0), W("Mr.", hook_end / 2, hook_end, 0)] + _table(starts)[2:]
        segs = vid.timeline(table, 5, 26.0, 4.0, hook_card=True)
        assert segs[0].card == 0 and segs[0].end >= vid.MIN_SEGMENT_SECONDS
        assert cover_frame < vid._frame(segs[0].end)          # the xfade starts at card 1's own boundary
        assert 0 < cover_frame < vid.PUSH_IN_FRAMES           # the zoom is under way, not finished


def test_the_push_in_filters_zoom_from_the_upscale_then_hold_the_last_frame():
    f = vid.push_in_filters(80)
    assert [part.split("=", 1)[0] for part in f.split(",")] == [
        "setsar", "scale", "format", "zoompan", "setsar", "scale", "format", "tpad"]
    up, zoom, down, hold = f.split(",format=yuv444p,")[0], f.split(",")[3], f.split(",")[5], f.split(",")[7]
    assert up == ("setsar=1,scale=w=2160:h=3840:flags=bicubic+accurate_rnd+full_chroma_int+bitexact"
                  ":out_color_matrix=bt709:out_range=tv")
    assert zoom == "zoompan=z=1+0.0300*on/44:x=(iw-iw/zoom)*480/1080:y=(ih-ih/zoom)*775/1920:d=45:s=1080x1920:fps=30"
    # 4:4:4 → 4:2:0 with the matrix and range stated on BOTH sides: a chroma step, never a colour shift.
    assert down == ("scale=flags=bicubic+accurate_rnd+full_chroma_int+bitexact:in_color_matrix=bt709:in_range=tv"
                    ":out_color_matrix=bt709:out_range=tv")
    assert f.split(",")[6] == "format=yuv420p" and hold == "tpad=stop_mode=clone:stop=35"
    # No quoting is needed: no option value holds a filtergraph metacharacter.
    assert not set("'\";[]\\") & set(f)
    for part in f.split(","):
        name, _, opts = part.partition("=")
        assert all(o.count("=") == 1 for o in opts.split(":")) or name in ("setsar", "format"), part
    # Never `loop` with a start frame: ffmpeg's loop filter counts it one off (start=44 repeats frame 43).
    assert "loop=" not in f


@pytest.mark.parametrize("count", [1, 9, 44, 45, 46, 300])
def test_the_push_in_makes_exactly_its_streams_frames(count):
    f = vid.push_in_filters(count)
    d = int(re.search(r":d=(\d+):", f).group(1))
    stop = int(re.search(r"tpad=stop_mode=clone:stop=(\d+)$", f).group(1))
    assert d == min(vid.PUSH_IN_FRAMES, count) and d + stop == count
    assert "on/44:" in f                                      # a short stream stops part-way at the same speed


@pytest.mark.parametrize("count", [0, -1, True, 2.0, "45", None])
def test_the_push_in_refuses_a_bad_frame_count(count):
    with pytest.raises(ValueError, match="count"):
        vid.push_in_filters(count)


def test_the_push_in_changes_only_the_first_stream_of_the_command():
    plain, pushed = _argv(), _argv(push_in=True)
    g_plain, g_pushed = _graph(plain).split(";"), _graph(pushed).split(";")
    assert g_pushed[1:] == g_plain[1:]                        # every other stream, the fades, captions, audio
    assert [a for a in pushed if a != _graph(pushed)] == [a for a in plain if a != _graph(plain)]
    frames = [round(s.start * 30) for s in SEGS] + [round(SEGS[-1].end * 30)]
    count = frames[1] - frames[0] + vid.XFADE_FRAMES
    assert g_pushed[0] == f"[0:v]{vid.push_in_filters(count)},setpts=N/(30*TB),fps=30[v0]"
    assert "zoompan" not in _graph(plain) and "tpad" not in _graph(plain)
    assert _graph(pushed).count("zoompan") == 1
    # one segment: the push-in on the only (disclaimer-less) stream, which carries no fade frames
    (one,) = _graph(_argv([S(0, 0.0, 2.0)], card_files=["c.png"], push_in=True)).split(";")[:1]
    assert one.startswith("[0:v]") and "tpad=stop_mode=clone:stop=15," in one


@pytest.mark.parametrize("bad", [1, 0, None, "yes"])
def test_push_in_must_be_a_bool(bad):
    with pytest.raises(ValueError, match="push_in"):
        _argv(push_in=bad)


def test_the_push_in_anchor_is_the_text_zones_centre_and_keeps_card_text_above_the_captions():
    """The zoom's fixed point is the middle of the cards' text zone (every card draws inside it), and
    at full zoom no pixel of that zone reaches the caption band or leaves the frame."""
    from marketing import cards

    assert vid.SIZE == (cards.WIDTH, cards.HEIGHT)
    assert vid.PUSH_IN_ANCHOR == ((cards.SAFE_X[0] + cards.SAFE_X[1]) // 2,
                                  (cards.TEXT_ZONE_Y[0] + cards.TEXT_ZONE_Y[1]) // 2)
    (ax, ay), z = vid.PUSH_IN_ANCHOR, vid.PUSH_IN_ZOOM

    def at(v: float, a: float) -> float:
        return a + (v - a) * z

    assert at(cards.TEXT_ZONE_Y[1], ay) < cards.CAPTION_BAND_Y[0]          # ≈ 1134 < 1170
    assert at(cards.TEXT_ZONE_Y[0], ay) >= 0
    assert at(cards.SAFE_X[0], ax) >= 0 and at(cards.SAFE_X[1], ax) <= vid.SIZE[0]
    # news-v30 (owner 2026-12-10): at full zoom the content column still ends left of the platforms' button rail, and
    # the brand row (above the zone) rises at most 3% of its distance from the anchor — 270 → ≈ 255, still ≥ 250, 30 px
    # below the measured top icons (≈ 220; cards.TOP_CLEAR keeps a 50 px margin for exactly this)
    from marketing import look
    assert at(cards.SAFE_X[1], ax) <= cards.RAIL[0]
    assert at(look.VIDEO_FRAME.brand[1], ay) >= 250 and at(cards.TEXT_ZONE_Y[0], ay) >= cards.TOP_CLEAR
    assert 1.0 < z <= 1.05 and vid.PUSH_IN_FRAMES == 45 and vid.PUSH_IN_UPSCALE >= 2
    # the pipeline version names the push-in's parameters (they change the bytes)
    assert f"push{z:g}x{vid.PUSH_IN_FRAMES}up{vid.PUSH_IN_UPSCALE}" in vid.VIDEO_RENDER_VERSION
    # v3 (news-v26): the end card may start at the spoken store line; the build-up's one-frame-per-line timeline.
    # v4 (2026-12-05): the entrance (its frame count named) and the SFX bed (its version named); v5 (news-v30,
    # 2026-12-10): the push-in's anchor moved with the content column (480, 775)
    assert vid.VIDEO_RENDER_VERSION.endswith("/v5")
    assert f"entr{motion.ENTRANCE_FRAMES}" in vid.VIDEO_RENDER_VERSION and f"/{sfx.SFX_VERSION}/" in vid.VIDEO_RENDER_VERSION


def test_the_render_leaves_the_hook_captions_out_only_under_a_hook_card(monkeypatch, tmp_path):
    """render.produce_video burns the narration's hook line under every opening EXCEPT a hook card,
    which shows those very words (Batch 2); an opening card or a lesson's first text card keeps them.
    The other lines are captioned either way, and the push-in reaches the render untouched."""
    from marketing import render as rd

    seen = {}

    def fake_render(*, workdir, card_files, segments, ass_file, push_in, **_kw):
        seen.update(ass=(Path(workdir) / ass_file).read_text(encoding="utf-8"), segments=segments,
                    push_in=push_in, card_files=list(card_files))
        return b"mp4", vid.ProbeResult(duration=segments[-1].end)

    monkeypatch.setattr(vid, "render_video", fake_render)
    hook = "Meet your moody business partner."
    lines = [hook] + [f"Line {i} keeps its own caption words." for i in range(1, 7)]
    words, t = [], 0.25
    for li, line in enumerate(lines):
        for w in line.split():
            words.append(W(w, round(t, 3), round(t + 0.3, 3), li))
            t += 0.36
        t += 0.28
    narration = round(t, 3)
    kw = dict(words=words, narration_seconds=narration, audio_file="a.m4a", fonts_dir=str(_FONT.parent),
              logo_path=None, threads=2, heartbeat=None, run_id="r", max_seconds=75.0, layout_engine="basic")

    def dialogue() -> str:
        return "\n".join(ln for ln in seen["ass"].splitlines() if ln.startswith("Dialogue:"))

    for name, specs, push, hidden in (("hook", _lesson_specs(3, hook=hook), True, True),
                                      ("lesson", _lesson_specs(3), False, False),
                                      ("template", _template_specs(6), True, False)):
        work = tmp_path / name
        work.mkdir()
        rd.produce_video(workdir=work, specs=specs, push_in=push, **kw)
        assert seen["push_in"] is push
        text = dialogue()
        assert ("moody" in text) is not hidden and ("partner." in text) is not hidden, name
        assert "Line 1" in text and "Line 6" in text and "caption" in text           # the rest stays
        if hidden:
            assert seen["segments"][0].card == 0 and seen["card_files"][0] == "card00.png"
            assert seen["segments"][0].end >= max(w["e"] for w in words if w["line"] == 0)


# ── ONE real push-in render ──────────────────────────────────────────────────


def _gray_frames(path: Path, frames: List[int]) -> List[bytes]:
    """The luma plane of each listed frame (presentation order)."""
    select = "+".join(f"eq(n,{n})" for n in frames)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"select='{select}'",
                          "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                         capture_output=True, check=True, timeout=60).stdout
    size = vid.SIZE[0] * vid.SIZE[1]
    assert len(raw) == size * len(frames), (len(raw), size)
    return [raw[i * size:(i + 1) * size] for i in range(len(frames))]


@_needs_render_ffmpeg
def test_a_real_push_in_zooms_card_0_only_stays_above_the_captions_and_is_bit_exact(tmp_path):
    """Through the local ffmpeg: card 0 grows from 1.00 to PUSH_IN_ZOOM over its first PUSH_IN_FRAMES
    frames about the text zone's middle and then holds; the text zone's bottom edge moves down but stays
    above the caption band; the opening frame is the card as drawn (no colour shift); the next card and
    the disclaimer tail are untouched; and two renders are byte-identical (this host)."""
    from PIL import Image, ImageDraw

    from marketing import cards

    page = (23, 27, 38)
    card0 = Image.new("RGB", vid.SIZE, page)
    d = ImageDraw.Draw(card0)
    d.rectangle([300, 400, 779, 799], fill=(255, 255, 255))                          # 480 × 400 px
    d.rectangle([cards.SAFE_X[0], cards.TEXT_ZONE_Y[1] - 20, cards.SAFE_X[1] - 1, cards.TEXT_ZONE_Y[1] - 1],
                fill=(255, 255, 255))                                                # the zone's bottom rows
    card0.save(tmp_path / "card00.png")
    _png(tmp_path / "card01.png", colour=(59, 130, 246))
    _png(tmp_path / "card02.png", colour=(200, 200, 200))
    narration = 3.2
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=440:sample_rate=48000:duration={narration}", "-ac", "2", "-c:a", "aac",
                    "-b:a", "160k", "-fflags", "+bitexact", "-flags:a", "+bitexact",
                    str(tmp_path / "narration.m4a")], check=True, capture_output=True, timeout=30)
    words = [W("Meet", 0.0, 0.4, 0), W("Mr.", 0.4, 0.9, 0), W("Start", 2.0, 2.4, 1), W("small.", 2.4, 3.0, 1)]
    (tmp_path / "captions.ass").write_text(cap.build_ass([]), encoding="utf-8")       # card pixels only
    (tmp_path / "fonts").mkdir()
    shutil.copyfile(_FONT, tmp_path / "fonts" / "Inter-Bold.ttf")
    segs = vid.timeline(words, 3, narration, 1.0, hook_card=True)
    assert segs == [S(0, 0.0, 2.0), S(1, 2.0, 3.2), S(2, 3.2, 4.2)]
    kw = dict(workdir=str(tmp_path), card_files=[f"card{s.card:02d}.png" for s in segs], segments=segs,
              audio_file="narration.m4a", ass_file="captions.ass", fonts_dir="fonts", threads=2,
              run_id="push", max_seconds=75.0)
    data, probe = vid.render_video(**kw, push_in=True)
    vid.check_probe(probe, expected_seconds=4.2, max_seconds=75.0, max_bytes=10 ** 9)
    assert probe.r_frame_rate == "30/1" and probe.avg_frame_rate == "30/1"
    again, _ = vid.render_video(**{**kw, "out_file": "video2.mp4"}, push_in=True)
    assert again == data                                                       # bit-exact on this host
    plain, _ = vid.render_video(**{**kw, "out_file": "plain.mp4"})
    assert plain != data
    counts = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
                             "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0",
                             str(tmp_path / "video.mp4")], capture_output=True, text=True, timeout=30)
    assert int(counts.stdout.strip()) == round(4.2 * vid.FPS)

    w = vid.SIZE[0]
    f0, f15, f44, f52 = _gray_frames(tmp_path / "video.mp4", [0, 15, 44, 52])
    (p0,) = _gray_frames(tmp_path / "plain.mp4", [0])
    bg, white = f0[20 * w + 20], f0[600 * w + 540]
    assert white - bg > 150

    def cover(f: bytes, idx) -> float:                       # sub-pixel ink length along a row/column
        return sum(min(max((f[i] - bg) / (white - bg), 0.0), 1.0) for i in idx)

    def box_w(f):
        return cover(f, range(600 * w + 150, 600 * w + 930))

    def box_h(f):
        return cover(f, range(250 * w + 540, 950 * w + 540, w))

    def bottom_ink_row(f) -> int:
        return max(y for y in range(1000, vid.SIZE[1]) if f[y * w + 540] - bg > (white - bg) / 2)

    z15, z44, z52 = (box_w(f) / box_w(f0) for f in (f15, f44, f52))
    assert z15 == pytest.approx(1 + (vid.PUSH_IN_ZOOM - 1) * 15 / 44, abs=0.004)
    assert z44 == pytest.approx(vid.PUSH_IN_ZOOM, abs=0.004) and z52 == pytest.approx(z44, abs=0.002)
    assert box_h(f44) / box_h(f0) == pytest.approx(vid.PUSH_IN_ZOOM, abs=0.004)
    # the zone's bottom edge moved down with the zoom, and stayed above the caption band
    assert bottom_ink_row(f0) == cards.TEXT_ZONE_Y[1] - 1
    assert cards.TEXT_ZONE_Y[1] + 5 < bottom_ink_row(f44) < cards.CAPTION_BAND_Y[0]
    for f in (f0, f15, f44, f52):
        band = f[cards.CAPTION_BAND_Y[0] * w:cards.CAPTION_BAND_Y[1] * w]
        assert max(band) - bg <= 2                                             # nothing drawn in the band
    # The opening frame is the card as drawn: the plain render's pixels wherever the card is flat (the
    # 2× bicubic round trip only rings by a few levels on a hard edge — measured mean |Δ| 0.09).
    def flat_at(i: int) -> bool:
        y, x = divmod(i, w)
        return 4 <= x < w - 4 and 4 <= y < vid.SIZE[1] - 4 and all(
            abs(p0[i + dy * w + dx] - p0[i]) <= 2 for dx in range(-4, 5) for dy in range(-4, 5))

    flat = [i for i in range(0, len(f0), 997) if flat_at(i)]
    assert len(flat) > 1500 and max(abs(f0[i] - p0[i]) for i in flat) <= 4     # x264 noise included
    assert sum(abs(a - b) for a, b in zip(f0[::7], p0[::7])) / len(f0[::7]) < 0.5
    # the push-in touches card 0 only: card 1 and the disclaimer tail are today's
    for at, colour in ((2.6, (59, 130, 246)), (4.0, (200, 200, 200))):
        got = _pixel(tmp_path / "video.mp4", at)
        assert all(abs(g - c) <= 6 for g, c in zip(got, colour)), (at, tuple(got), colour)


@_needs_render_ffmpeg
def test_a_real_hook_card_video_shows_the_hook_once_then_captions_the_script(tmp_path):
    """The whole render path (real cards, captions and ffmpeg — render.produce_video): a lesson that opens
    on its HOOK card shows no burned caption under it (the card already says the hook) and captions the
    script lines after it; the same lesson without the hook card captions its hook over the first card.
    The caption band is read in pixels."""
    from marketing import cards
    from marketing import render as rd

    hook = "Meet your moody business partner."
    lines = [hook, "He names a price every day.", "His price follows his mood."]
    words, t = [], 0.25
    for li, line in enumerate(lines):
        for word in line.split():
            words.append(W(word, round(t, 3), round(t + 0.3, 3), li))
            t += 0.34
        t += 0.28
    narration = round(t, 3)
    line1 = next(w["s"] for w in words if w["line"] == 1)
    band = cards.CAPTION_BAND_Y
    w = vid.SIZE[0]
    for with_hook in (True, False):
        work = tmp_path / ("hook" if with_hook else "plain")
        work.mkdir()
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"sine=frequency=440:sample_rate=48000:duration={narration}", "-ac", "2", "-c:a", "aac",
                        "-b:a", "160k", str(work / "narration.m4a")], check=True, capture_output=True, timeout=30)
        specs = _lesson_specs(2, hook=hook if with_hook else "")
        data, duration, shown = rd.produce_video(
            workdir=work, specs=specs, words=words, narration_seconds=narration, audio_file="narration.m4a",
            fonts_dir=str(_FONT.parent), logo_path=None, threads=2, heartbeat=None, run_id="e2e", max_seconds=75.0,
            layout_engine=cards.resolve_layout_engine(None), push_in=with_hook)
        assert shown == list(range(len(specs))) and duration == pytest.approx(narration + 4.0, abs=0.2)
        (work / "out.mp4").write_bytes(data)
        under_hook, under_line1 = _gray_frames(work / "out.mp4", [vid._frame(1.0), vid._frame(line1 + 0.2)])
        bg = under_hook[20 * w + 20]

        def ink(f: bytes) -> int:
            return max(f[band[0] * w:band[1] * w]) - bg

        assert (ink(under_hook) < 40) is with_hook, (with_hook, ink(under_hook))     # the hook, captioned or not
        assert ink(under_line1) > 150                                                  # line 1 is captioned


@_needs_render_ffmpeg
def test_a_real_template_video_opens_on_its_art_cover(tmp_path):
    """Workstream C (2026-11-16, "Picture and video cover"): the whole render path (real cards, captions and ffmpeg —
    render.produce_video) of a template whose OPENING card draws the per-post art. Frame 0 — the platforms' cover —
    shows the art in its band (the red block the art carries, at the band's middle, ±6 per channel after BT.709), the
    plain opening card does not; the next card follows at its line; the caption band is never drawn into by a card."""
    import hashlib

    from PIL import Image, ImageDraw

    from marketing import cards
    from marketing import render as rd

    art_path = tmp_path / "art.jpg"
    im = Image.new("RGB", (1376, 774), (40, 70, 110))
    ImageDraw.Draw(im).rectangle((200, 100, 1176, 674), fill=(200, 30, 30))
    im.save(art_path, "JPEG", quality=92)
    art = cards.ArtImage(sha256=hashlib.sha256(art_path.read_bytes()).hexdigest(), path=str(art_path), width=1376,
                         height=774)
    lines = ["GameStop's chief executive disclosed buying stock.", "The filing came in last week."]
    words, t = [], 0.25
    for li, line in enumerate(lines):
        for word in line.split():
            words.append(W(word, round(t, 3), round(t + 0.3, 3), li))
            t += 0.34
        t += 0.28
    narration = round(t, 3)
    # news-v23 (2026-11-19): the band runs edge to edge across the TOP (0, 0, OPENING_ART_W, OPENING_ART_H) under a
    # navy scrim; the probe sits in the art's red block at the middle, below the scrim and above the disc and label
    band = (0, 0, cards.OPENING_ART_W, cards.OPENING_ART_H)
    probe_xy = ((band[0] + band[2]) // 2, int(band[3] * 0.72))
    frames = {}
    for name, with_art in (("art", True), ("plain", False)):
        work = tmp_path / name
        work.mkdir()
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"sine=frequency=440:sample_rate=48000:duration={narration}", "-ac", "2", "-c:a", "aac",
                        "-b:a", "160k", str(work / "narration.m4a")], check=True, capture_output=True, timeout=30)
        opening = cards.CardSpec("opening", badge="FILED LAST WEEK · FORM 4", figure="$74.4M", label="GME",
                                 title="GameStop's CEO disclosed buying stock",
                                 logos=(cards.LogoArt("GME", "GameStop"),), art=art if with_art else None)
        specs = [opening, cards.CardSpec("text", title="The filing", body="Filed last week."),
                 cards.CardSpec("disclaimer", body="Educational only. Caydex")]
        data, duration, shown = rd.produce_video(
            workdir=work, specs=specs, words=words, narration_seconds=narration, audio_file="narration.m4a",
            fonts_dir=str(_FONT.parent), logo_path=None, threads=2, heartbeat=None, run_id="art", max_seconds=75.0,
            layout_engine=cards.resolve_layout_engine(None))
        assert shown == [0, 1, 2] and duration == pytest.approx(narration + 4.0, abs=0.2)
        (work / "out.mp4").write_bytes(data)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(work / "out.mp4"), "-frames:v", "1", "-f", "rawvideo",
                              "-pix_fmt", "rgb24", "-"], capture_output=True, check=True, timeout=60).stdout
        frames[name] = raw
    w = vid.SIZE[0]

    def rgb(frame: bytes, x: int, y: int):
        i = (y * w + x) * 3
        return tuple(frame[i:i + 3])

    assert all(abs(g - c) <= 6 for g, c in zip(rgb(frames["art"], *probe_xy), (200, 30, 30))), rgb(frames["art"], *probe_xy)
    assert not all(abs(g - c) <= 6 for g, c in zip(rgb(frames["plain"], *probe_xy), (200, 30, 30)))  # no art there
    for name, frame in frames.items():          # the top corner stays dark on either cover (the scrim over the art)
        assert max(frame[(20 * w + 20) * 3:(20 * w + 20) * 3 + 3]) < 60, name


# ── news-v26 (owner decisions 2026-11-28): the end card at the spoken store line; the 13F build-up's frames ─────────
#
# "AI only read "Download Caydex on the App Store" only" — the store line is the narration's LAST line, spoken OVER the
# end card: `timeline(end_line=)` starts the end card at its first word (E) and `end_card_tail` keeps the card on screen
# ≥ DISCLAIMER_CARD_SECONDS in all and ≥ END_CARD_HOLD_SECONDS after the line. "first, it show the title and the first
# row … then add one more row": `build_up_timeline` gives each frame EXACTLY its narration line (DESIGN_REVIEW_1 R1-7),
# refusing instead of regrouping.


def test_news_v26_the_end_card_tail_rule():
    assert vid.END_CARD_HOLD_SECONDS == 1.5
    assert vid.end_card_tail(20.0, 18.0, card_seconds=4.0) == 2.0            # 2 s line → on screen 4 s in all
    assert vid.end_card_tail(20.0, 17.0, card_seconds=4.0) == 1.5            # 3 s line → 1.5 s after its last word
    assert vid.end_card_tail(20.0, 19.9, card_seconds=4.0) == pytest.approx(3.9)
    for d, e in ((20.0, 20.0), (20.0, 0.0), (20.0, 21.0), (0.0, -1.0), (float("nan"), 1.0), (20.0, True)):
        with pytest.raises(ValueError):
            vid.end_card_tail(d, e, card_seconds=4.0)
    # the end card's whole screen time is never under the disclaimer card's, nor its tail past 4 s
    for line in (0.5, 1.0, 2.0, 2.5, 3.0, 6.0):
        tail = vid.end_card_tail(30.0, 30.0 - line, card_seconds=4.0)
        assert line + tail >= 4.0 and 1.5 <= tail <= 4.0


@pytest.mark.parametrize("hook_card", [False, True])
def test_news_v26_without_an_end_line_the_timeline_is_todays(hook_card):
    rnd = random.Random(2611)
    for _ in range(200):
        lines = rnd.randint(1, 8)
        starts = sorted(round(rnd.uniform(0.05, 30.0), 3) for _ in range(lines))
        starts = [0.0] + [s for i, s in enumerate(starts) if i == 0 or s > starts[i - 1]]
        narration = starts[-1] + rnd.uniform(0.7, 4.0)
        n = rnd.randint(2, 9)
        words = _table(starts)
        assert (vid.timeline(words, n, narration, 4.0, hook_card=hook_card)
                == vid.timeline(words, n, narration, 4.0, hook_card=hook_card, end_line=None))


@pytest.mark.parametrize("hook_card, n_cards", [(False, 4), (True, 6)])
def test_news_v26_the_end_card_starts_at_the_store_line(hook_card, n_cards):
    starts = [0.0, 3.1, 8.4, 13.9, 19.2, 24.8]          # hook + lines 1..4 + the store line (5)
    narration, end_line = 27.0, 5
    words = _table(starts)
    tail = vid.end_card_tail(narration, 24.8, card_seconds=4.0)
    segs = vid.timeline(words, n_cards, narration, tail, hook_card=hook_card, end_line=end_line)
    assert segs[-1] == S(n_cards - 1, 24.8, narration + tail)               # the end card from the line's first word
    assert segs[-2].end == 24.8 and segs[0].start == 0.0
    for a, b in zip(segs, segs[1:]):
        assert a.end == b.start
    content = segs[:-1]
    assert all(s.end - s.start >= vid.MIN_SEGMENT_SECONDS for s in content)
    # the content cards share the time BEFORE the line exactly as today's timeline shares D (E in its place)
    today = vid.timeline(_table(starts[:-1]), n_cards, 24.8, tail, hook_card=hook_card)
    assert [(s.card, s.start, s.end) for s in today[:-1]] == [(s.card, s.start, s.end) for s in content]
    assert vid._check_segments(segs)                                        # renderable


def test_news_v26_a_short_content_still_keeps_the_minimum_and_drops_trailing_cards():
    starts = [0.0, 0.8, 1.6, 2.5]                        # hook, 2 lines, the store line at 2.5 s
    segs = vid.timeline(_table(starts), 4, 4.5, 2.0, hook_card=False, end_line=3)
    assert segs[-1] == S(3, 2.5, 6.5)
    assert all(s.end - s.start >= vid.MIN_SEGMENT_SECONDS for s in segs[:-1])


@pytest.mark.parametrize("end_line, match", [(2, "not the narration's last line"), (9, "has no words"),
                                             (0, "int >= 1"), (True, "int >= 1"), ("3", "int >= 1")])
def test_news_v26_the_end_line_must_be_the_last_line_with_words(end_line, match):
    with pytest.raises(ValueError, match=match):
        vid.timeline(_table([0.0, 1.5, 3.0, 4.5]), 4, 6.0, 2.0, hook_card=False, end_line=end_line)


def test_news_v26_the_build_up_gives_each_frame_exactly_its_line():
    starts = [0.0, 2.3, 5.0, 7.6, 10.1]                  # the title, three row lines, the store line
    narration = 12.0
    words = _table(starts)
    tail = vid.end_card_tail(narration, 10.1, card_seconds=4.0)
    segs = vid.build_up_timeline(words, [1, 2, 3], narration, tail, end_line=4)
    # frame 1 over the title AND row 1's line; frame 2 from row 2's line; frame 3 from row 3's; the end card from
    # the store line
    assert segs == [S(0, 0.0, 5.0), S(1, 5.0, 7.6), S(2, 7.6, 10.1), S(3, 10.1, narration + tail)]
    assert vid._check_segments(segs)
    # without the store line: the last frame to D, the end card's tail after it
    segs = vid.build_up_timeline(_table(starts[:-1]), [1, 2, 3], 10.0, 4.0)
    assert segs == [S(0, 0.0, 5.0), S(1, 5.0, 7.6), S(2, 7.6, 10.0), S(3, 10.0, 14.0)]
    # an explainer line on the full frame (a 0-step): frame 3 stays over it
    segs = vid.build_up_timeline(_table([0.0, 2.3, 5.0, 7.6, 10.1]), [1, 2, 3, 3], 13.0, 4.0)
    assert segs == [S(0, 0.0, 5.0), S(1, 5.0, 7.6), S(2, 7.6, 13.0), S(3, 13.0, 17.0)]
    # two rows
    assert vid.build_up_timeline(_table([0.0, 2.0, 4.5]), [1, 2], 7.0, 4.0) == [S(0, 0.0, 4.5), S(1, 4.5, 7.0),
                                                                                  S(2, 7.0, 11.0)]


@pytest.mark.parametrize("starts, rows, narration, end_line, match", [
    ([0.0, 2.3, 5.0, 5.7], [1, 2, 3], 10.0, None, "on screen 700 ms"),          # row 2's line is 0.7 s: refused
    ([0.0, 2.3, 5.0, 7.6, 9.0], [1, 2, 3], 10.0, None, "not the hook and the build-up's 3"),
    ([0.0, 2.3, 5.0], [1, 2, 3], 7.0, None, "not the hook and the build-up's 3"),
    ([0.0, 2.3, 5.0, 7.6], [2, 3, 3], 10.0, None, "one row per step"),
    ([0.0, 2.3, 5.0, 7.6], [1, 3, 3], 10.0, None, "one row per step"),
    ([0.0, 2.3, 5.0, 7.6], [], 10.0, None, "non-empty"),
    ([0.0, 2.3, 5.0, 7.6, 9.0], [1, 2, 3], 10.0, 3, "not the narration's last line"),
    ([0.0, 2.3, 5.0, 7.6, 8.1], [1, 2, 3], 10.0, 4, "on screen 500 ms"),        # the last frame squeezed by the line
])
def test_news_v26_the_build_up_refuses_instead_of_regrouping(starts, rows, narration, end_line, match):
    with pytest.raises(ValueError, match=match):
        vid.build_up_timeline(_table(starts), rows, narration, 4.0, end_line=end_line)


def test_news_v26_the_argv_still_pads_and_never_cuts_with_an_end_line():
    segs = vid.timeline(_table([0.0, 2.3, 5.0, 7.6, 10.1]), 4, 12.0, 2.0, hook_card=False, end_line=4)
    argv = _argv(segs)
    graph = _graph(argv)
    total = segs[-1].end
    assert "-shortest" not in argv and "shortest" not in graph and "-loop" not in argv
    assert f"apad=whole_dur={total:.3f}" in graph and _opt(argv, "-t") == f"{total:.3f}"


def test_news_v26_render_video_probes_the_narration_against_its_own_length(monkeypatch, tmp_path):
    """With the end card starting at the store line, the narration (D) runs PAST the last segment's start (E): the
    probe is compared with `narration_seconds`, never with E — and without it (every video before news-v26) with the
    last segment's start, as before."""
    segs = [S(0, 0.0, 1.5), S(1, 1.5, 4.0)]                  # the end card from 1.5 s; the narration lasts 2.0 s
    kw = _workdir(tmp_path, segs)
    calls = _fake_render(monkeypatch, tmp_path, out_bytes=_MOOV_FIRST, out_probe=_good_probe(duration=4.0))
    data, _probe = vid.render_video(**kw, narration_seconds=2.0)
    assert data == _MOOV_FIRST and calls[0] == "narration.m4a"
    with pytest.raises(vid.RenderFailed, match="was built for at 1.500s|narration is 2.000s"):
        vid.render_video(**kw, narration_seconds=1.5)
    with pytest.raises(vid.RenderFailed, match="starts the closing card at 1.500s"):
        vid.render_video(**kw)                                # today's comparison: 2.0 vs the end card's 1.5 → refused


def test_news_v26_produce_video_passes_the_new_keywords_only_when_in_play(monkeypatch, tmp_path):
    """render.produce_video: no build-up rows and no store line → today's timeline call and today's render call,
    keyword for keyword; a store line → `end_line` and the narration's length to the probe; the build-up's rows →
    `build_up_timeline`."""
    from marketing import cards
    from marketing import render as rd

    seen = []

    def fake_render(**kw):
        seen.append(kw)
        return b"mp4", vid.ProbeResult(duration=kw["segments"][-1].end)

    monkeypatch.setattr(vid, "render_video", fake_render)
    words = [W("Hello", 0.2, 0.6, 0), W("there.", 0.7, 1.1, 0), W("Line", 1.4, 1.8, 1), W("one.", 1.9, 2.4, 1),
             W("Line", 3.0, 3.4, 2), W("two.", 3.5, 4.0, 2), W("Download", 4.4, 4.9, 3), W("it.", 5.0, 5.6, 3)]
    kw = dict(words=words, narration_seconds=6.0, audio_file="a.m4a", fonts_dir=str(_FONT.parent), logo_path=None,
              threads=2, heartbeat=None, run_id="r", max_seconds=75.0, layout_engine="basic")
    end = cards.CardSpec("end", cta=cards.CTA, body="Educational, impersonal information — not investment advice.",
                         label="Nov 28, 2026")
    (tmp_path / "a").mkdir()
    rd.produce_video(workdir=tmp_path / "a", specs=_lesson_specs(2)[:-1] + [end], **kw, end_line=3)
    assert seen[-1]["narration_seconds"] == 6.0 and seen[-1]["segments"][-1].start == 4.4
    assert seen[-1]["segments"][-1].end == pytest.approx(6.0 + vid.end_card_tail(6.0, 4.4, card_seconds=4.0))
    (tmp_path / "b").mkdir()
    rd.produce_video(workdir=tmp_path / "b", specs=_lesson_specs(3), words=words[:6], narration_seconds=4.2,
                     **{k: v for k, v in kw.items() if k not in ("words", "narration_seconds")})
    assert "narration_seconds" not in seen[-1] and seen[-1]["segments"][-1].start == 4.2
    frames = [cards.CardSpec("frame", badge="13F FILING", title="Trillion Club: Alphabet's portfolio",
                             logos=(cards.LogoArt("GOOGL", "Alphabet"),)) for _ in range(2)]
    (tmp_path / "c").mkdir()
    with pytest.raises(ValueError, match="build_up_rows"):        # rows that are not the frames + the end card
        rd.produce_video(workdir=tmp_path / "c", specs=frames + [end], **kw, build_up_rows=[1, 2, 3], end_line=3)
    rd.produce_video(workdir=tmp_path / "c", specs=frames + [end], **kw, build_up_rows=[1, 2], end_line=3)
    assert [(s.card, s.start) for s in seen[-1]["segments"]] == [(0, 0.0), (1, 3.0), (2, 4.4)]


@_needs_render_ffmpeg
def test_news_v26_a_real_build_up_render_reveals_one_frame_per_line_and_ends_at_the_store_line(tmp_path):
    """Through the real ffmpeg + libass (the production-like image): frame 1 over the title and row 1's line, frame 2
    from row 2's line, frame 3 from row 3's, the END card from the store line's first word — while the narration
    still runs — the audio padded to D + tail (never `-shortest`), CFR 30, and bit-exact."""
    colours = {0: (30, 35, 48), 1: (59, 130, 246), 2: (200, 200, 200), 3: (246, 196, 69)}
    for i, c in colours.items():
        _png(tmp_path / f"card{i:02d}.png", colour=c)
    narration = 8.6
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=440:sample_rate=48000:duration={narration}", "-ac", "2", "-c:a", "aac",
                    "-b:a", "160k", "-fflags", "+bitexact", "-flags:a", "+bitexact",
                    str(tmp_path / "narration.m4a")], check=True, capture_output=True, timeout=30)
    words = [W("Trillion", 0.0, 0.5, 0), W("Club.", 0.5, 1.0, 0), W("Qualcomm:", 1.3, 1.9, 1), W("new.", 1.9, 2.5, 1),
             W("Ethos:", 2.8, 3.4, 2), W("reduced.", 3.4, 4.3, 2), W("GitLab:", 4.6, 5.2, 3), W("closed.", 5.2, 6.1, 3),
             W("Download", 6.4, 7.0, 4), W("Caydex.", 7.0, 8.6, 4)]
    (tmp_path / "captions.ass").write_text(cap.build_ass(words), encoding="utf-8")
    (tmp_path / "fonts").mkdir()
    shutil.copyfile(_FONT, tmp_path / "fonts" / "Inter-Bold.ttf")
    tail = vid.end_card_tail(narration, 6.4, card_seconds=4.0)
    segs = vid.build_up_timeline(words, [1, 2, 3], narration, tail, end_line=4)
    assert segs == [S(0, 0.0, 2.8), S(1, 2.8, 4.6), S(2, 4.6, 6.4), S(3, 6.4, narration + tail)]
    total = narration + tail
    kw = dict(workdir=str(tmp_path), card_files=[f"card{s.card:02d}.png" for s in segs], segments=segs,
              audio_file="narration.m4a", ass_file="captions.ass", fonts_dir="fonts", threads=2,
              run_id="bu", max_seconds=75.0, narration_seconds=narration)
    data, probe = vid.render_video(**kw)
    vid.check_probe(probe, expected_seconds=total, max_seconds=75.0, max_bytes=10 ** 9)
    assert probe.r_frame_rate == "30/1" and probe.avg_frame_rate == "30/1"
    assert total - 1.0 / vid.FPS <= probe.duration <= total + vid.CONTAINER_SLACK_SECONDS
    for at, colour in ((0.5, colours[0]), (2.5, colours[0]), (3.5, colours[1]), (5.5, colours[2]),
                       (7.0, colours[3]), (total - 0.3, colours[3])):
        got = _pixel(tmp_path / "video.mp4", at)
        assert all(abs(g - c) <= 6 for g, c in zip(got, colour)), (at, tuple(got), colour)
    again, _ = vid.render_video(**{**kw, "out_file": "video2.mp4"})
    assert again == data


# ── news-v27 (owner 2026-12-04): the Money Map build-up — the same timeline, rows [1, 2, 3] ─────────────────────────
#
# "show step by step, top down … at the third card, users can see the whole thing": the hook + the revenue line over
# frame 1 (the revenue card), the flow (a loss year's costs) line over frame 2, the "per $100" line over frame 3, then
# the end card from the store line — `build_up_timeline` and `render.produce_video` need nothing new.


@pytest.mark.parametrize("name", ["costco_money_map", "rivian_money_map"])
def test_news_v27_a_money_map_build_up_times_one_panel_per_line(monkeypatch, tmp_path, name):
    import test_marketing_cards as TC
    from marketing import cards
    from marketing import render as rd

    seen = []

    def fake_render(**kw):
        seen.append(kw)
        return b"mp4", vid.ProbeResult(duration=kw["segments"][-1].end)

    monkeypatch.setattr(vid, "render_video", fake_render)
    script = TC._mm_readback(name)
    specs = cards.cards_for_script(script, font_path=str(_FONT), layout_engine="basic", build_up=True)
    assert [s.kind for s in specs] == ["frame", "frame", "frame", "end"]
    block = cards.build_up(script)
    assert list(block.rows) == list(cards.MONEY_MAP_BUILD_UP_ROWS)
    starts = [0.0, 2.4, 9.1, 15.0, 19.3]                 # the hook, the three panel lines, the store line
    words = [W("Word.", s, s + 0.6, i) for i, s in enumerate(starts)]
    narration = 21.0
    rd.produce_video(workdir=tmp_path, specs=specs, words=words, narration_seconds=narration, audio_file="a.m4a",
                     fonts_dir=str(_FONT.parent), logo_path=None, threads=2, heartbeat=None, run_id="mm",
                     max_seconds=75.0, layout_engine="basic", build_up_rows=list(block.rows), end_line=4)
    segs = seen[-1]["segments"]
    tail = vid.end_card_tail(narration, 19.3, card_seconds=4.0)
    # frame 1 over the hook AND the revenue line; frame 2 from the second panel's line; frame 3 from the third's
    assert segs == [S(0, 0.0, 9.1), S(1, 9.1, 15.0), S(2, 15.0, 19.3), S(3, 19.3, pytest.approx(narration + tail))]
    assert vid.build_up_timeline(_table(starts), [1, 2, 3], narration, tail, end_line=4)[:3] == segs[:3]


# ── 2026-12-05: the ENTRANCE (motion.py) and the SFX bed (sfx.py) — owner: "do first 2 second fix", "sound effects
# yes". Fixture scripts: tests/fixtures/marketing_entrance/ (fictional companies, the worker's read-back shape). ─────


#: sfx.bed([open@0, swap@1, end@2], 3.0) — pinned: a change to how the effects sound is a deliberate SFX_VERSION bump.
_SFX_BED_SHA = "ca65d650a48d58d7abefb7524c8a46edaacb7e15e9c179ebfee98f3669dbbe7a"
_ENTRANCE_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "marketing_entrance"


def _fixture_card0(series: str):
    """(the fixture's card 0 spec, its drawn image, layout, background) — the opening / build-up frame the video opens on."""
    import json

    from marketing import cards

    script = json.loads((_ENTRANCE_FIXTURES / f"{series}.json").read_text(encoding="utf-8"))
    feats = cards.video_features(script)
    bu = cards.VIDEO_FEATURE_BUILD_UP in feats and cards.build_up(script, feats) is not None
    specs = cards.cards_for_script(script, logos=cards.logo_table(script), font_path=str(_FONT),
                                   layout_engine="basic", build_up=bu, report={})
    img, layout, bg = cards.draw_card_image(specs[0], font_path=str(_FONT), layout_engine="basic",
                                            with_background=True)
    return specs[0], img, layout, bg


class _Line:
    def __init__(self, field, ink):
        self.field, self.ink = field, ink


class _Prim:
    def __init__(self, box):
        self.box = box


class _Layout:
    def __init__(self, lines=(), rects=(), pill=None, footer_top=0):
        self.lines, self.rects, self.pill, self.footer_top = tuple(lines), tuple(rects), pill, footer_top


@pytest.mark.parametrize("series, kind, n_bands", [("ceo_buys", "opening", 3), ("earnings", "opening", 3),
                                                    ("thirteen_f", "frame", 2), ("money_map", "frame", 1)])
def test_the_entrance_moves_the_body_never_the_header_or_the_footer(series, kind, n_bands):
    """Every band of a real card 0 lies strictly between its header (the brand row, the kicker, the title with the
    company's name) and its footer; no header or footer line is inside a band; a wrapped string is never split across
    two bands; and every band's TEXT, moved ENTRANCE_DX px right, still ends inside the frame."""
    spec, img, layout, bg = _fixture_card0(series)
    assert spec.kind == kind and bg is not None and bg.size == img.size == vid.SIZE
    boxes = motion.bands(layout, img.size)
    assert len(boxes) == n_bands                                                  # anti-vacuity: the body moves
    assert boxes == sorted(boxes, key=lambda b: b[1])
    assert all(a[3] <= b[1] for a, b in zip(boxes, boxes[1:]))                    # bands never overlap
    for line in layout.lines:
        inside = [b for b in boxes if b[1] <= line.ink[1] and line.ink[3] <= b[3]]
        if line.field in motion.HEADER_FIELDS or line.field in motion.FOOTER_FIELDS or line.field == "brand":
            assert not inside, (line.field, line.ink)
        else:
            touching = [b for b in boxes if not (line.ink[3] <= b[1] or line.ink[1] >= b[3])]
            assert len(touching) <= 1, (line.field, touching)
    for b in boxes:
        texts = [ln.ink[2] for ln in layout.lines if b[1] <= ln.ink[1] and ln.ink[3] <= b[3]]
        assert texts and max(texts) + motion.ENTRANCE_DX <= vid.SIZE[0] - motion.TEXT_EDGE_MARGIN


def test_the_entrance_starts_with_the_header_and_ends_on_the_still_card_exactly():
    """Frame 0: the header and the footer are the still card's own pixels and the first band is already arriving
    (the body is never empty); every band is home by frame ENTRANCE_FRAMES − 1 — that frame and every later one IS
    the still card, byte for byte (the platforms' pinned cover at 500 ms = frame 15 is always the whole card)."""
    _spec, img, layout, bg = _fixture_card0("ceo_buys")
    boxes = motion.bands(layout, img.size)
    n = motion.frame_count(n_bands=len(boxes), push_in=False, push_in_frames=vid.PUSH_IN_FRAMES, count=60)
    assert n == motion.ENTRANCE_FRAMES == 15
    frames = list(motion.frames(img, bg, boxes, n))
    assert len(frames) == n and all(f.size == img.size for f in frames)
    top = boxes[0][1]
    assert frames[0].crop((0, 0, vid.SIZE[0], top)).tobytes() == img.crop((0, 0, vid.SIZE[0], top)).tobytes()
    bottom = boxes[-1][3]
    assert frames[0].crop((0, bottom, *vid.SIZE)).tobytes() == img.crop((0, bottom, *vid.SIZE)).tobytes()
    first = frames[0].crop(boxes[0])
    assert first.tobytes() != img.crop(boxes[0]).tobytes()                        # still moving …
    assert first.tobytes() != bg.crop(boxes[0]).tobytes()                         # … but already on screen
    assert frames[1].tobytes() != frames[0].tobytes()                             # it moves from frame 0
    assert frames[n - 1].tobytes() == img.tobytes()                               # home: the still card itself
    assert max(motion.schedule(len(boxes))) <= motion.LAST_START
    for k in range(n):
        for s in motion.schedule(len(boxes)):
            alpha, dx = motion.band_state(k, s)
            assert 0.0 <= alpha <= 1.0 and 0 <= dx <= motion.ENTRANCE_DX
    assert all(motion.band_state(n - 1, s) == (1.0, 0) for s in motion.schedule(motion.MAX_BANDS))


def test_the_entrance_carries_the_push_in_eased_and_ends_at_its_zoom():
    """With the push-in, the same frames zoom 1.00 → PUSH_IN_ZOOM over PUSH_IN_FRAMES, EASED OUT (more than half of
    the zoom in the first third), about PUSH_IN_ANCHOR; frame 0 is unzoomed."""
    assert motion.zoom_at(0, vid.PUSH_IN_ZOOM, vid.PUSH_IN_FRAMES) == 1.0
    assert motion.zoom_at(vid.PUSH_IN_FRAMES - 1, vid.PUSH_IN_ZOOM, vid.PUSH_IN_FRAMES) == pytest.approx(vid.PUSH_IN_ZOOM)
    assert motion.zoom_at(99, vid.PUSH_IN_ZOOM, vid.PUSH_IN_FRAMES) == pytest.approx(vid.PUSH_IN_ZOOM)
    third = motion.zoom_at(vid.PUSH_IN_FRAMES // 3, vid.PUSH_IN_ZOOM, vid.PUSH_IN_FRAMES) - 1.0
    assert third > 0.5 * (vid.PUSH_IN_ZOOM - 1.0)
    zs = [motion.zoom_at(k, vid.PUSH_IN_ZOOM, vid.PUSH_IN_FRAMES) for k in range(vid.PUSH_IN_FRAMES)]
    assert zs == sorted(zs)
    _spec, img, layout, bg = _fixture_card0("ceo_buys")
    boxes = motion.bands(layout, img.size)
    n = motion.frame_count(n_bands=len(boxes), push_in=True, push_in_frames=vid.PUSH_IN_FRAMES, count=60)
    assert n == vid.PUSH_IN_FRAMES
    frames = list(motion.frames(img, bg, boxes, n, zoom=vid.PUSH_IN_ZOOM, zoom_frames=vid.PUSH_IN_FRAMES,
                                anchor=vid.PUSH_IN_ANCHOR))
    assert len(frames) == n and frames[-1].tobytes() != img.tobytes()            # held zoomed, as the push-in did
    assert frames[0].crop((0, 0, vid.SIZE[0], boxes[0][1])).tobytes() == img.crop(
        (0, 0, vid.SIZE[0], boxes[0][1])).tobytes()                              # frame 0: unzoomed


@pytest.mark.parametrize("n_bands, push_in, count, expected", [
    (0, False, 60, 0),                    # nothing moves: the still card, no frames
    (0, True, 60, 45),                    # the push-in alone (only when the caller asks for it)
    (3, False, 60, 15),
    (3, True, 60, 45),
    (3, True, 30, 30),                    # a short first stream: the zoom stops part-way, as zoompan's did
    (3, False, 15, 0),                    # too short to show the entrance whole: the still card
])
def test_the_entrance_frame_count(n_bands, push_in, count, expected):
    assert motion.frame_count(n_bands=n_bands, push_in=push_in, push_in_frames=45, count=count) == expected


def test_the_entrance_refuses_a_page_it_cannot_move_safely():
    """[] — no entrance, the still card — when a primitive straddles the header's edge, when nothing lies between the
    header and the footer, when a band's text would reach the frame's edge moved ENTRANCE_DX px, and when the page has
    no header at all."""
    title = _Line("title", (80, 200, 900, 280))
    row = _Line("sections[0].rows[0].name", (100, 500, 600, 540))
    footer = _Line("footer", (80, 1400, 900, 1430))
    ok = _Layout([title, row, footer], rects=[_Prim((76, 480, 1004, 560))])
    assert motion.bands(ok, vid.SIZE) == [(72, 476, 1008, 564)]
    straddle = _Layout([title, row, footer], rects=[_Prim((76, 250, 1004, 560))])
    assert motion.bands(straddle, vid.SIZE) == []          # the card joins the header: nothing is left to move
    assert motion.bands(_Layout([title, footer]), vid.SIZE) == []
    wide = _Layout([title, _Line("sections[0].rows[0].name", (100, 500, 1000, 540)), footer])
    assert motion.bands(wide, vid.SIZE) == []
    assert motion.bands(_Layout([row, footer]), vid.SIZE) == []
    # a lesson's HOOK card: only the brand row stays — its hook (field "title") is the body that enters
    brand = _Line("brand", (80, 60, 300, 100))
    hook = _Layout([brand, _Line("title", (100, 500, 900, 600)), _Line("title", (100, 610, 800, 700))])
    assert motion.bands(hook, vid.SIZE) == []                                         # title = header by default
    assert motion.bands(hook, vid.SIZE, header_fields=frozenset({"brand"})) == [(96, 496, 904, 704)]


def test_the_entrance_argv_reads_its_frames_then_holds_the_last_and_never_zoompans():
    argv = _argv(entrance_frames=15)
    assert argv[argv.index("-i") - 4:argv.index("-i") + 2] == ["-framerate", "30", "-start_number", "0", "-i",
                                                               vid.ENTRANCE_PATTERN]
    graph = _graph(argv)
    first = graph.split(";")[0]
    own = round(2.5 * vid.FPS) + vid.XFADE_FRAMES
    assert first == f"[0:v]{vid._PREP},tpad=stop_mode=clone:stop={own - 15},setpts=N/(30*TB),fps=30[v0]"
    assert "zoompan" not in graph and "card00.png" not in argv
    assert graph.split(";")[1:] == _graph(_argv()).split(";")[1:]                 # every other stream: today's
    with pytest.raises(ValueError, match="push_in must be False"):
        _argv(entrance_frames=15, push_in=True)
    with pytest.raises(ValueError, match="entrance frames"):
        _argv(entrance_frames=own + 1)
    for bad in (-1, True, 1.5):
        with pytest.raises(ValueError, match="entrance_frames"):
            _argv(entrance_frames=bad)
    assert _argv(entrance_frames=0) == _argv()                                    # off: v3's argv, byte for byte
    assert vid.entrance_name(0) == "entrance000.png" and vid.entrance_name(44) == "entrance044.png"
    with pytest.raises(ValueError):
        _argv(card_files=["card%03d.png", "card01.png", "card02.png", "card03.png"])   # '%' only as THE pattern


def test_the_sfx_argv_mixes_the_bed_under_the_narration_at_its_level():
    argv = _argv(sfx_file="sfx.wav")
    graph = _graph(argv)
    assert argv[argv.index("narration.m4a") + 1:argv.index("narration.m4a") + 3] == ["-i", "sfx.wav"]
    assert graph.endswith("[4:a]apad=whole_dur=13.000[anar];"
                          "[anar][5:a]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[aout]")
    assert "shortest" not in graph
    assert graph.split(";")[:-2] == _graph(_argv()).split(";")[:-1]               # the video graph is today's
    assert _argv(sfx_file=None) == _argv()
    for bad in ("../sfx.wav", "sfx%d.wav", "a b.wav", ""):
        with pytest.raises(ValueError):
            _argv(sfx_file=bad)
    with pytest.raises(ValueError, match="also an input"):
        _argv(sfx_file="video.mp4")


def test_the_sfx_events_follow_the_cards_and_never_run_past_the_video():
    from marketing import sfx

    ev = sfx.events([0.0, 2.5, 6.25, 9.0], total=13.0, ends_on_end_card=True)
    assert ev == [(0.0, sfx.OPEN), (2.5, sfx.SWAP), (6.25, sfx.SWAP), (9.0, sfx.END)]
    assert sfx.events([0.0, 2.5], total=2.6, ends_on_end_card=True) == [(0.0, sfx.OPEN)]   # END would not finish
    assert sfx.events([0.0, 2.5], total=9.0, ends_on_end_card=False)[-1] == (2.5, sfx.SWAP)
    many = sfx.events([float(i) for i in range(40)], total=60.0, ends_on_end_card=True)
    assert len(many) == sfx.MAX_EVENTS and many[0] == (0.0, sfx.OPEN)
    for bad in ([], [0.5, 1.0], [0.0, 2.0, 2.0], [0.0, 3.0, 2.0]):
        with pytest.raises(ValueError):
            sfx.events(bad, total=9.0, ends_on_end_card=True)
    with pytest.raises(ValueError):
        sfx.events([0.0, 2.0], total=2.0, ends_on_end_card=True)


def test_the_sfx_bed_is_quiet_exact_and_the_same_on_every_host():
    """The bed is exactly `total` long, silent between effects, each effect at its fixed peak (dBFS), and its bytes
    are pinned: pure-Python IEEE arithmetic and a seeded `random.Random` give the same bytes on any machine."""
    import hashlib
    import math as _m

    from marketing import sfx

    ev = [(0.0, sfx.OPEN), (1.0, sfx.SWAP), (2.0, sfx.END)]
    data = sfx.bed(ev, 3.0)
    assert len(data) == 3 * sfx.SAMPLE_RATE * sfx.CHANNELS * 2
    assert data == sfx.bed(ev, 3.0)
    assert hashlib.sha256(data).hexdigest() == _SFX_BED_SHA
    for kind, db in ((sfx.OPEN, sfx.OPEN_PEAK_DBFS), (sfx.SWAP, sfx.SFX_PEAK_DBFS), (sfx.END, sfx.END_PEAK_DBFS)):
        samples = sfx.effect(kind, 0)
        assert len(samples) == round(sfx.duration(kind) * sfx.SAMPLE_RATE)
        assert 20 * _m.log10(max(abs(v) for v in samples)) == pytest.approx(db, abs=1e-6)
        assert abs(samples[0]) < 1e-3 and abs(samples[-1]) < 1e-3                  # no click at either edge
    import array

    pcm = array.array("h", data)
    gap = pcm[2 * int(0.5 * sfx.SAMPLE_RATE):2 * int(0.95 * sfx.SAMPLE_RATE)]   # between the open and the swap
    assert not any(gap)
    assert max(abs(v) for v in pcm) <= round(10 ** (sfx.END_PEAK_DBFS / 20) * 32767) + 1
    assert pcm[0::2] == pcm[1::2]                                                 # the same on both channels
    with pytest.raises(ValueError):
        sfx.bed(ev, 0)


def test_the_sfx_are_noise_only_never_a_tone_a_sample_or_music():
    """rules §5 (no music; licences on the media path): the effects are seeded noise through filters — no oscillator
    (`sin`/`cos`), no audio file read, no sample shipped under marketing/assets. Comments are stripped first."""
    import io
    import tokenize

    src = (Path(vid.__file__).parent / "sfx.py").read_text(encoding="utf-8")
    code = [t.string for t in tokenize.generate_tokens(io.StringIO(src).readline)
            if t.type not in (tokenize.COMMENT, tokenize.STRING)]
    assert "random" in code and "Random" in code                                  # anti-vacuity: noise is made
    for banned in ("sin", "cos", "tan", "pi", "read", "readframes", "load", "urlopen", "subprocess", "Path"):
        assert banned not in code, banned
    assets = Path(vid.__file__).parent / "assets"
    audio = [p for p in assets.rglob("*") if p.suffix.lower() in (".wav", ".mp3", ".m4a", ".aac", ".ogg", ".flac")]
    assert audio == []


@_needs_render_ffmpeg
def test_a_real_entrance_and_sfx_render_opens_moving_ends_on_the_card_and_is_bit_exact(tmp_path):
    """Through the local ffmpeg: frame 0 differs from the still card only in its body (the header is there), the
    frame after the entrance is the still card, the video is exactly its timeline long with every gate passed, the SFX
    are heard where the narration is silent, and a second render is byte-identical (this host)."""
    from marketing import render as rd
    from marketing import sfx

    spec, img, layout, bg = _fixture_card0("ceo_buys")
    img.save(tmp_path / "card00.png")
    _png(tmp_path / "card01.png", colour=(59, 130, 246))
    narration = 2.0                                       # silent: what is heard is the bed
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "anullsrc=r=48000:cl=stereo", "-t", str(narration), "-c:a", "aac", "-b:a", "160k",
                    "-fflags", "+bitexact", "-flags:a", "+bitexact", str(tmp_path / "narration.m4a")],
                   check=True, capture_output=True, timeout=30)
    (tmp_path / "captions.ass").write_text(cap.build_ass([]), encoding="utf-8")
    (tmp_path / "fonts").mkdir()
    shutil.copyfile(_FONT, tmp_path / "fonts" / "Inter-Bold.ttf")
    segs = [S(0, 0.0, 2.0), S(1, 2.0, 3.2)]
    n = rd.write_entrance(tmp_path, spec, segs, font_path=str(_FONT), logo_path=None, layout_engine="basic",
                          push_in=False, run_id="entr")
    assert n == motion.ENTRANCE_FRAMES and (tmp_path / vid.entrance_name(n - 1)).is_file()
    assert not (tmp_path / vid.entrance_name(n)).exists()
    starts = [f / vid.FPS for f in vid.start_frames(segs)[:-1]]
    sfx.write_bed(str(tmp_path / "sfx.wav"), sfx.events(starts, total=3.2, ends_on_end_card=True), 3.2)
    kw = dict(workdir=str(tmp_path), card_files=["card00.png", "card01.png"], segments=segs,
              audio_file="narration.m4a", ass_file="captions.ass", fonts_dir="fonts", threads=2, run_id="entr",
              max_seconds=75.0, entrance_frames=n, sfx_file="sfx.wav")
    data, probe = vid.render_video(**kw)
    vid.check_probe(probe, expected_seconds=3.2, max_seconds=75.0, max_bytes=10 ** 9)
    again, _ = vid.render_video(**{**kw, "out_file": "video2.mp4"})
    assert again == data
    w = vid.SIZE[0]
    f0, f15, f30 = _gray_frames(tmp_path / "video.mp4", [0, 15, 30])
    top = motion.bands(layout, img.size)[0][1]

    def diff(a: bytes, b: bytes, y0: int, y1: int) -> float:
        return sum(abs(a[i] - b[i]) for i in range(y0 * w, y1 * w, 7)) / len(range(y0 * w, y1 * w, 7))

    # frame 15 (the pinned cover) and frame 30 are the still card as encoded; frame 0 shares its header
    assert diff(f15, f30, 0, vid.SIZE[1]) < 0.5
    assert diff(f0, f15, 0, top - 4) < 1.0                                        # the header, from frame 0
    assert diff(f0, f15, top, top + 300) > 4.0                                    # the body is moving in
    loud = subprocess.run(["ffmpeg", "-v", "info", "-nostdin", "-i", str(tmp_path / "video.mp4"), "-t", "0.4",
                           "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True, timeout=30)
    peak = float(re.search(r"max_volume: (-?[\d.]+) dB", loud.stderr).group(1))
    assert sfx.OPEN_PEAK_DBFS - 3 < peak < sfx.OPEN_PEAK_DBFS + 3                 # the whoosh, at its level


def test_produce_video_wires_the_entrance_the_push_in_and_the_sfx_into_one_render(monkeypatch, tmp_path):
    """Review 2026-12-05: the glue itself, not a rebuild of it — `render.produce_video` with entrance + push-in + SFX
    on a lesson's hook card and on a template's opening card: the entrance's frames are on disk and named to the render
    (the push-in then rides in them, so ffmpeg's zoompan is OFF), the bed is mixed, `effects` says what was drawn; an
    entrance that raises costs only the entrance; a frame left by an earlier render is never picked up."""
    from marketing import render as rd
    from marketing import sfx

    seen: Dict[str, Any] = {}

    def fake_render(*, workdir, card_files, segments, push_in, **kw):
        n = kw.get("entrance_frames", 0)
        seen.update(push_in=push_in, entrance_frames=n, sfx_file=kw.get("sfx_file"), segments=segments,
                    frames=sorted(p.name for p in Path(workdir).glob("entrance*.png")))
        return b"mp4", vid.ProbeResult(duration=segments[-1].end)

    monkeypatch.setattr(vid, "render_video", fake_render)
    hook = "Meet your moody business partner."
    lines = [hook] + [f"Line {i} keeps its own caption words." for i in range(1, 4)]
    words, t = [], 0.05
    for li, line in enumerate(lines):
        for w in line.split():
            words.append(W(w, round(t, 3), round(t + 0.3, 3), li))
            t += 0.36
        t += 0.28
    kw = dict(words=words, narration_seconds=round(t, 3), audio_file="a.m4a", fonts_dir=str(_FONT.parent),
              logo_path=None, threads=2, heartbeat=None, run_id="glue", max_seconds=75.0, layout_engine="basic")
    opening = _fixture_card0("ceo_buys")[0]                              # a real template cover: rows below its header
    for name, specs in (("hook", _lesson_specs(3, hook=hook)), ("template", [opening] + _lesson_specs(3))):
        work = tmp_path / name
        work.mkdir()
        (work / vid.entrance_name(99)).write_bytes(b"stale")            # an earlier render's frame
        effects: Dict[str, Any] = {}
        rd.produce_video(workdir=work, specs=specs, push_in=True, entrance=True, sfx=True, effects=effects, **kw)
        n = effects["entrance_frames"]
        assert n > 0 and seen["entrance_frames"] == n, name
        assert seen["push_in"] is False, name                              # the zoom rides in the entrance's frames
        assert seen["frames"] == [vid.entrance_name(k) for k in range(n)], name      # the stale frame is gone
        assert seen["sfx_file"] == "sfx.wav" and (work / "sfx.wav").is_file(), name
        starts = [f / vid.FPS for f in vid.start_frames(seen["segments"])[:-1]]
        evts = sfx.events(starts, total=seen["segments"][-1].end, ends_on_end_card=True)
        assert effects["sfx_events"] == len(evts) > 0 and evts[0][1] == sfx.OPEN and evts[-1][1] == sfx.END, name

    # an entrance that raises: logged, no entrance, no frame left — and the push-in goes back to ffmpeg
    def boom(*a, **k):
        (Path(a[0]) / vid.entrance_name(0)).write_bytes(b"half")
        raise ValueError("a band the layout did not expect")

    monkeypatch.setattr(rd, "write_entrance", boom)
    work = tmp_path / "boom"
    work.mkdir()
    effects = {}
    rd.produce_video(workdir=work, specs=[opening] + _lesson_specs(3), push_in=True, entrance=True, sfx=True,
                     effects=effects, **kw)
    assert effects["entrance_frames"] == 0 and seen["entrance_frames"] == 0 and seen["frames"] == []
    assert seen["push_in"] is True and seen["sfx_file"] == "sfx.wav" and effects["sfx_events"] > 0
