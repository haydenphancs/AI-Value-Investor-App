"""
The animated Money Map's captions and encode (`mm_animated`, DESIGN step 6; worker side: marketing/captions.py
`*_anim`, marketing/video.py "the animated Money Map" section). Hermetic: no network; the pure pieces are checked
directly, the runners against real local CHILD processes (the Python interpreter standing in for ffmpeg), and the real
encode only where the local ffmpeg can do it (libass + loudnorm + ebur128 — production's bookworm ffmpeg 5.1 can;
macOS: `brew install ffmpeg-full` first on PATH), skipped otherwise.

What it pins:
* today's captions (`build_ass`) and today's argv (`build_argv`) byte for byte — the animated path is separate;
* the anim chunks equal the approved mock's (SPEC §9) and keep its three rules: no chunk ends on as/in/net/of/the,
  no chunk wider than 760 px at its scale, fixed pairs and a figure + its scale word never split;
* the anim argv (-g 300, the anim comment, `ass=`, raw RGB on stdin), the loudness argvs and parsers, the remux's
  video offset (without it the redo file is not CFR);
* the frame runner: a blocked stdin never stalls the clock (the deadline + heartbeat still run), a mid-stream −9 is
  RenderOOM (never the writer's broken pipe), the generator's own exception kills ffmpeg and is re-raised;
* every filter the anim graphs use ⊆ main.RENDER_FILTERS ∪ video.ANIM_FILTERS (VR-1), ANIM_FILTERS minimal.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Dict, List

import pytest

from marketing import captions as cap
from marketing import sfx
from marketing import video as vid

_PKG = Path(__file__).resolve().parents[1] / "marketing"
_FONT = str(_PKG / "assets" / "fonts" / "Inter-Bold.ttf")


def _ffmpeg_filters() -> set:
    exe = shutil.which("ffmpeg")
    if not exe or not shutil.which("ffprobe"):
        return set()
    try:
        out = subprocess.run([exe, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=30,
                             check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return {f[1] for f in (line.split() for line in out.splitlines()) if len(f) > 1}


_HAVE = _ffmpeg_filters()
_needs_anim_ffmpeg = pytest.mark.skipif(
    not {"ass", "loudnorm", "ebur128", "volume", "aresample", "amix", "apad", "crop"} <= _HAVE,
    reason="needs ffmpeg + ffprobe with libass, loudnorm and ebur128 (production's bookworm ffmpeg has them; "
           "macOS: brew install ffmpeg-full and put /opt/homebrew/opt/ffmpeg-full/bin first on PATH)")


def _timed_lines(lines: List[str], step: float = 0.3) -> List[Dict]:
    out, t = [], 0.0
    for li, line in enumerate(lines):
        for w in line.split():
            out.append({"w": w, "s": round(t, 3), "e": round(t + step - 0.02, 3), "line": li})
            t += step
    return out


# The approved mock's narrations (SPEC §3/§11; r4 docker renders) and ITS chunks (`series_a.py` `Captions.chunk`,
# timing_*.json "captions") — the production chunker must reproduce them word for word.
_NIKE = ["Do you know how Nike makes money?",
         "Nike reported revenue of $46.4 billion: Footwear brought in $30.5 billion.",
         "After costs, gross profit was $19.9 billion, operating profit $3.8 billion, and net income $3.1 billion.",
         "So for every $100 of revenue, Nike kept $6.70 as net income.",
         "Net income is often called the bottom line.",
         "Look up how a company makes money, in the app.",
         "Download Caydex on the App Store."]
_NIKE_CHUNKS = [["Do", "you", "know"], ["how", "Nike"], ["makes", "money?"], ["Nike", "reported", "revenue"],
                ["of", "$46.4", "billion:"], ["Footwear"], ["brought", "in", "$30.5", "billion."], ["After", "costs,"],
                ["gross", "profit"], ["was", "$19.9", "billion,"], ["operating", "profit"], ["$3.8", "billion,"],
                ["and", "net", "income"], ["$3.1", "billion."], ["So", "for", "every", "$100"], ["of", "revenue,"],
                ["Nike", "kept", "$6.70"], ["as", "net", "income."], ["Net", "income"], ["is", "often", "called"],
                ["the", "bottom", "line."], ["Look", "up", "how", "a", "company"], ["makes", "money,"],
                ["in", "the", "app."], ["Download", "Caydex"], ["on", "the", "App", "Store."]]
_PEPSICO = ["Do you know how PepsiCo makes money?",
            "PepsiCo reported revenue of $93.9 billion: PepsiCo Beverages North America brought in $28.2 billion.",
            "After costs, gross profit was $50.9 billion, operating profit $11.5 billion, and net income $8.2 billion.",
            "So for every $100 of revenue, PepsiCo kept $8.77 as net income.",
            "Look up how a company makes money, in the app.",
            "Download Caydex on the App Store."]
_PEPSICO_CHUNKS = [["Do", "you", "know"], ["how", "PepsiCo"], ["makes", "money?"], ["PepsiCo", "reported"],
                   ["revenue", "of", "$93.9", "billion:"], ["PepsiCo", "Beverages"], ["North", "America"],
                   ["brought", "in", "$28.2", "billion."], ["After", "costs,"], ["gross", "profit"],
                   ["was", "$50.9", "billion,"], ["operating", "profit"], ["$11.5", "billion,"],
                   ["and", "net", "income"], ["$8.2", "billion."], ["So", "for", "every", "$100"], ["of", "revenue,"],
                   ["PepsiCo", "kept", "$8.77"], ["as", "net", "income."], ["Look", "up", "how", "a", "company"],
                   ["makes", "money,"], ["in", "the", "app."], ["Download", "Caydex"], ["on", "the", "App", "Store."]]
_RIVIAN = ["Do you know how Rivian Automotive makes money?",
           "Rivian Automotive reported revenue of $5.8 billion.",
           "Costs, after other items, came to $9.7 billion: cost of sales $5.9 billion and operating expenses "
           "$3.9 billion, less $110 million of other items.",
           "So for every $100 of revenue, costs were $166.38, and the net loss was $66.38.",
           "Look up how a company makes money, in the app.",
           "Download Caydex on the App Store."]
_RIVIAN_CHUNKS = [["Do", "you", "know"], ["how", "Rivian", "Automotive"], ["makes", "money?"],
                  ["Rivian", "Automotive"], ["reported", "revenue"], ["of", "$5.8", "billion."],
                  ["Costs,", "after", "other", "items,"], ["came", "to", "$9.7", "billion:"], ["cost", "of", "sales"],
                  ["$5.9", "billion"], ["and", "operating", "expenses"], ["$3.9", "billion,"],
                  ["less", "$110", "million"], ["of", "other", "items."], ["So", "for", "every", "$100"],
                  ["of", "revenue,"], ["costs", "were", "$166.38,"], ["and", "the", "net", "loss"], ["was", "$66.38."],
                  ["Look", "up", "how", "a", "company"], ["makes", "money,"], ["in", "the", "app."],
                  ["Download", "Caydex"], ["on", "the", "App", "Store."]]
_RECORDS = {"nike": (_NIKE, _NIKE_CHUNKS), "pepsico": (_PEPSICO, _PEPSICO_CHUNKS), "rivian": (_RIVIAN, _RIVIAN_CHUNKS)}
# More anim-shaped lines (the teaching lines and the shorter L3, owner approvals 2026-12-06) for the rule sweeps.
_EXTRA = ["Gross profit was $19.9 billion, operating profit $3.8 billion, and net income $3.1 billion.",
          "Revenue is often called the top line.",
          "Cost of sales is what it cost to make what was sold.",
          "Operating expenses are the costs of running the business.",
          "Net income is what is left after every cost, as a share of revenue.",
          "The fiscal year is the twelve months a company reports on.",
          "Amazon reported revenue of $638.0 billion: North America brought in $387.5 billion.",
          "Earnings per share came to $4.10 a share, up from $3.20 per share."]


def _chunks(words: List[Dict]) -> List[List[str]]:
    return [[w["w"] for w in g] for g in cap.phrases_anim(words, cap.font_measurer(_FONT))]


# ── captions: today's file is untouched ──────────────────────────────────────


_PIN_TEXTS = ["Do you know how Nike makes money?",
              "Nike reported revenue of $46.4 billion: Footwear brought in $30.5 billion.",
              "After costs, gross profit was $19.9 billion, operating profit $3.8 billion, and net income $3.1 billion.",
              "Every day he offers a price for your share of the business.",
              "Supercalifragilisticexpialidociousnesses and Mr. Market, calm, $4.10 a share.",
              "Download Caydex on the App Store."]


def _pin_words() -> List[Dict]:
    out, t = [], 0.0
    for li, line in enumerate(_PIN_TEXTS):
        for w in line.split():
            out.append({"w": w, "s": round(t, 3), "e": round(t + 0.27, 3), "line": li})
            t += 0.31 if li % 2 else 0.05 + 0.29
    return out


def test_todays_caption_file_is_byte_identical():
    """`build_ass` (every video but the animated Money Map) is untouched: the sha was taken from the module BEFORE the
    anim captions were added (2026-12-06). The heuristic measurer is pure (every host); the real font's widths depend
    on Pillow's layout engine (BASIC in the test venv, RAQM in the production image), so that sha is pinned for BASIC.
    Re-pinned for news-v30 (owner 2026-12-10): the captions moved to (480, 1360) in the 800 px column x 80-880."""
    from PIL import features

    words = _pin_words()
    assert hashlib.sha256(cap.build_ass(words).encode()).hexdigest() == \
        "b46874a8487bc07e2bc90f105e0737e2d82135d5a02605cc74d9a9a5924d02cd"
    if not features.check("raqm"):
        got = cap.build_ass(words) + cap.build_ass(words, cap.font_measurer(_FONT))
        assert hashlib.sha256(got.encode()).hexdigest() == \
            "26c8037de48f234a8df452bbb701eead32fc77cec1904382a306ce3a831a3d17"
    assert cap.SAFE_WIDTH == 800 and cap.POS == (480, 1360)


def test_the_shared_ass_writer_is_todays_header():
    words = _pin_words()
    assert cap._ass_text(cap.events(words), 80, 200) == cap.build_ass(words)


# ── captions: the animated layout ────────────────────────────────────────────


@pytest.mark.parametrize("name", sorted(_RECORDS))
def test_anim_chunks_are_the_approved_mocks(name):
    lines, chunks = _RECORDS[name]
    assert _chunks(_timed_lines(lines)) == chunks


def _all_groups():
    measure = cap.font_measurer(_FONT)
    for lines in [r[0] for r in _RECORDS.values()] + [_EXTRA]:
        words = _timed_lines(lines)
        yield words, cap.phrases_anim(words, measure), measure


def test_no_anim_chunk_ends_on_as_in_net_of_the():
    seen = 0
    for _words, groups, _m in _all_groups():
        for g, nxt in zip(groups, groups[1:]):
            if g[-1]["line"] != nxt[0]["line"]:
                continue                                   # a line's end is not a break inside a sentence
            last = g[-1]["w"]
            seen += 1
            assert re.search(r"[.,:;?!]$", last) or cap._anim_core(last) not in {"as", "in", "net", "of", "the"}, \
                [w["w"] for w in g]
    assert seen > 50                                       # not vacuous


def test_no_anim_chunk_is_wider_than_the_box_at_its_scale():
    for _words, groups, measure in _all_groups():
        for g in groups:
            width = measure(" ".join(w["w"] for w in g))
            scale = cap.anim_scale(width)
            assert width * scale / 100 <= cap.ANIM_SAFE_WIDTH + 1e-6, [w["w"] for w in g]
            if len(g) > 1:
                assert scale >= 100 * cap.ANIM_MIN_SCALE, ([w["w"] for w in g], scale)
    assert cap.ANIM_SAFE_WIDTH == 760 and cap.ANIM_CAPTION_X == (100, 860)     # news-v30: centred on x 80-880
    assert sum(cap.ANIM_CAPTION_X) / 2 == cap.POS[0]       # the narrow box is centred where the wide one is


def test_fixed_pairs_and_figures_are_never_split():
    """SPEC §9 pins it on the approved records (and the teaching lines). A pair is a PREFERENCE, the five words a hard
    rule: where only one of them can hold, the hard rule wins (next test)."""
    pairs = 0
    measure = cap.font_measurer(_FONT)
    for lines in [r[0] for r in _RECORDS.values()] + [[x for x in _EXTRA if not x.startswith("Amazon")]]:
        words = _timed_lines(lines)
        groups = cap.phrases_anim(words, measure)
        for g, nxt in zip(groups, groups[1:]):
            if g[-1]["line"] != nxt[0]["line"] or re.search(r"[.,:;?!]$", g[-1]["w"]):
                continue
            a, b = cap._anim_core(g[-1]["w"]), cap._anim_core(nxt[0]["w"])
            assert (a, b) not in cap.ANIM_PAIRS, (a, b)
            assert not cap._binds_forward(g[-1], nxt[:2]), (g[-1]["w"], nxt[0]["w"])
        for g in groups:
            for x, y in zip(g, g[1:]):
                pairs += (cap._anim_core(x["w"]), cap._anim_core(y["w"])) in cap.ANIM_PAIRS
    assert pairs >= 15                                     # the sweep really met the pairs


def test_the_never_end_rule_beats_a_fixed_pair_when_only_one_can_hold():
    """"brought in $387.5 billion." is wider than the squeezed box, and "brought in |" would end on "in": the chunker
    splits the pair instead ("North America brought | in $387.5 billion.") — the figure stays with its scale word."""
    got = _chunks(_timed_lines([_EXTRA[-2]]))
    assert got[-2:] == [["North", "America", "brought"], ["in", "$387.5", "billion."]]


def test_a_word_wider_than_the_squeezed_box_is_shown_alone_and_shrunk():
    words = _timed_lines(["a Supercalifragilisticexpialidociousnesseses b"])
    groups = cap.phrases_anim(words, cap.font_measurer(_FONT))
    assert ["Supercalifragilisticexpialidociousnesseses"] in [[w["w"] for w in g] for g in groups]
    evs = cap.events_anim(words, cap.font_measurer(_FONT))
    assert any("\\fscx" in e.text and "Supercali" in e.text for e in evs)


def test_anim_chunks_never_cross_a_line_and_keep_every_word_in_order():
    for words, groups, _m in _all_groups():
        assert [w for g in groups for w in g] == words
        assert all(len({w["line"] for w in g}) == 1 for g in groups)
        assert all(1 <= len(g) <= cap.ANIM_MAX_CHUNK_WORDS for g in groups)


def test_the_anim_ass_file_uses_the_narrow_box_and_is_deterministic():
    words = _timed_lines(_NIKE)
    text = cap.build_ass_anim(words, cap.font_measurer(_FONT))
    assert text == cap.build_ass_anim(words, cap.font_measurer(_FONT))
    assert ",5,100,220,0,1" in text and "\\pos(480,1360)" in text
    dialogue = [ln for ln in text.splitlines() if ln.startswith("Dialogue:")]
    assert len(dialogue) >= len(_NIKE_CHUNKS)
    scales = [int(m) for m in re.findall(r"\\fscx(\d+)", text)]
    assert scales and min(scales) >= 80                    # Nike squeezes, never below the floor
    assert text != cap.build_ass(words, cap.font_measurer(_FONT))


def _ink_columns(ass_text: str, tmp_path: Path, seconds: float) -> List[tuple]:
    """libass's real ink: render the .ass over black at 4 fps, the caption band only; per frame the leftmost and
    rightmost columns with a pixel brighter than 40."""
    (tmp_path / "fonts").mkdir(exist_ok=True)
    shutil.copy(_FONT, tmp_path / "fonts" / "Inter-Bold.ttf")
    (tmp_path / "c.ass").write_text(ass_text)
    top, height = 1140, 200
    raw = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", f"color=c=black:s=1080x1920:r=4:d={seconds:.2f}",
         "-vf", f"ass=filename=c.ass:fontsdir=fonts,crop=1080:{height}:0:{top},format=gray",
         "-f", "rawvideo", "-"], cwd=tmp_path, capture_output=True, timeout=120, check=True).stdout
    size = 1080 * height
    out = []
    table = bytes(1 if v > 40 else 0 for v in range(256))
    for k in range(len(raw) // size):
        frame = raw[k * size:(k + 1) * size].translate(table)
        cols = [x for x in range(1080) if any(frame[y * 1080 + x] for y in range(0, height, 2))]
        if cols:
            out.append((cols[0], cols[-1]))
    return out


@_needs_anim_ffmpeg
def test_libass_draws_every_anim_chunk_inside_the_narrow_box(tmp_path):
    """SPEC §9 measured the ink (outline included) at x 154-926 on all three records: the narrow box 160-920 plus the
    6 px outline. Drawn by the real libass here, so a wrong scale or position cannot hide behind the measurer."""
    lines = _RIVIAN + _PEPSICO
    words = _timed_lines(lines, step=0.3)
    ass = cap.build_ass_anim(words, cap.font_measurer(_FONT))
    ink = _ink_columns(ass, tmp_path, words[-1]["e"] + 0.5)
    assert len(ink) > 40
    assert min(a for a, _b in ink) >= cap.ANIM_CAPTION_X[0] - cap.OUTLINE - 2, ink
    assert max(b for _a, b in ink) <= cap.ANIM_CAPTION_X[1] + cap.OUTLINE + 2, ink
    assert max(b - a for a, b in ink) > 700                # the widest chunks really reach the box's edges


# ── video: today's argv untouched, the anim argv separate ────────────────────


def _todays_argvs():
    segs = vid.timeline([{"w": "a", "s": 0.1, "e": 0.5, "line": 0}, {"w": "b", "s": 1.6, "e": 2.0, "line": 1},
                         {"w": "c", "s": 3.2, "e": 3.6, "line": 2}], 4, 4.0, 2.0, hook_card=True)
    return [vid.build_argv(ffmpeg="ffmpeg", card_files=[f"c{s.card}.png" for s in segs], segments=segs,
                           audio_file="a.m4a", ass_file="c.ass", fonts_dir="fonts", out_file="o.mp4", threads=2, **kw)
            for kw in ({}, {"push_in": True}, {"entrance_frames": 10}, {"sfx_file": "s.wav"},
                       {"entrance_frames": 10, "sfx_file": "s.wav"})]


def test_todays_argv_and_version_are_byte_identical():
    """The sha was taken from video.py BEFORE the anim section was added (2026-12-06): every static video's argv is
    today's, flag for flag (the bit-exact renders in test_marketing_video.py prove the bytes). Re-pinned for news-v30
    (2026-12-10): the push-in's anchor moved with the content column (480, 775); then the version's `walker1` token
    (2026-12-10, review) `walker2` (the flying delivery) and `walker3` (the big first flight, 2026-12-10) — the MP4 comment is the
    only argv change (walker2: cfef8160…; walker1: fb59c682…; before it: d415796d…)."""
    assert hashlib.sha256(json.dumps(_todays_argvs()).encode()).hexdigest() == \
        "652efc85fe4305102745e0b6090fe0480a88c7ddf16a199d63f95e7f17abf54f"
    assert vid.VIDEO_RENDER_VERSION == "x264-high-crf20-bf3-bt709/aac160k-48k/xfade0.3/push1.03x45up2/entr15/sfx1/walker3/v5"
    assert vid.END_CARD_HOLD_SECONDS == 1.5 and vid.RENDER_TIMEOUT_SECONDS == 300
    assert all(vid.ANIM_VIDEO_VERSION not in " ".join(a) and "-g" in a and a[a.index("-g") + 1] == "60"
               for a in _todays_argvs())


def _anim_argv(**kw) -> List[str]:
    args = dict(ffmpeg="ffmpeg", audio_file="v.loud.wav", ass_file="c.ass", fonts_dir="fonts", out_file="v.t0.mp4",
                threads=2, frames=992)
    args.update(kw)
    return vid.build_anim_argv(**args)


def _opt(argv: List[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def test_the_anim_argv_streams_raw_rgb_and_carries_its_own_profile():
    a = _anim_argv()
    assert vid.ANIM_VIDEO_VERSION == "x264-high-crf20-bf3-g300-bt709/aac160k-48k/ln14tp15/sfx2/anim2"
    assert vid.ANIM_GOP_FRAMES == 300 and vid.ANIM_END_HOLD_SECONDS == 1.0
    assert a[a.index("-i") - 8:a.index("-i") + 2] == ["-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size",
                                                       "1080x1920", "-framerate", "30", "-i", "pipe:0"]
    assert _opt(a, "-g") == "300" and _opt(a, "-sc_threshold") == "0" and _opt(a, "-bf") == "3"
    assert _opt(a, "-metadata") == f"comment={vid.ANIM_VIDEO_VERSION}"
    assert _opt(a, "-t") == "33.067" and _opt(a, "-loglevel") == "error"
    graph = _opt(a, "-filter_complex")
    assert "ass=filename=c.ass:fontsdir=fonts" in graph and "subtitles" not in graph
    assert graph.startswith(f"[0:v]{vid._PREP},ass=")      # today's bit-exact BT.709 conversion, then libass
    for flag in ("-shortest", "-loop", "-stream_loop"):
        assert flag not in a
    for f in ("+bitexact",):
        assert a.count(f) == 3
    assert a[-3:] == ["-f", "mp4", "v.t0.mp4"] and "+faststart" in a and _opt(a, "-use_editlist") == "0"
    shared = ["-c:v", "libx264", "-profile:v", "high", "-preset", "veryfast", "-crf", "20"]
    assert " ".join(shared) in " ".join(a) and " ".join(shared) in " ".join(_todays_argvs()[0])


@pytest.mark.parametrize("kw", [dict(frames=0), dict(frames=True), dict(out_file="c.ass"), dict(ass_file="../x.ass"),
                                dict(audio_file="a b.wav"), dict(threads=0)])
def test_the_anim_argv_refuses_a_broken_contract(kw):
    with pytest.raises(ValueError):
        _anim_argv(**kw)


_PASS1 = {"input_i": "-21.99", "input_tp": "-4.00", "input_lra": "2.20", "input_thresh": "-32.22",
          "output_i": "-14.35", "output_tp": "-1.50", "output_lra": "1.40", "output_thresh": "-24.51",
          "normalization_type": "dynamic", "target_offset": "0.35"}


def test_the_loudness_passes_mix_the_bed_and_measure_then_apply():
    p1 = vid.loudnorm_argv(ffmpeg="ffmpeg", narration_file="n.m4a", total=33.0667, threads=2, bed_file="bed.wav")
    g1 = _opt(p1, "-filter_complex")
    assert g1 == ("[0:a]aresample=48000,apad=whole_dur=33.067[anar];[anar][1:a]amix=inputs=2:duration=first:"
                  "dropout_transition=0:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json[aout]")
    assert p1[-3:] == ["-f", "null", "-"] and _opt(p1, "-loglevel") == "info" and "-nostats" in p1
    p2 = vid.loudnorm_argv(ffmpeg="ffmpeg", narration_file="n.m4a", total=33.0667, threads=2, bed_file="bed.wav",
                           measured=_PASS1, out_file="v.loud.wav")
    assert ("loudnorm=I=-14:TP=-1.5:LRA=11:measured_I=-21.99:measured_TP=-4.00:measured_LRA=2.20:"
            "measured_thresh=-32.22:offset=0.35:linear=true:print_format=json[aout]") in _opt(p2, "-filter_complex")
    assert p2[-3:] == ["-f", "wav", "v.loud.wav"] and _opt(p2, "-c:a") == "pcm_s16le" and _opt(p2, "-ar") == "48000"
    solo = vid.loudnorm_argv(ffmpeg="ffmpeg", narration_file="n.m4a", total=5, threads=2)
    assert _opt(solo, "-filter_complex") == ("[0:a]aresample=48000,apad=whole_dur=5.000,loudnorm=I=-14:TP=-1.5:"
                                             "LRA=11:print_format=json[aout]")     # no `sfx`: the narration alone
    assert solo.count("-i") == 1


@pytest.mark.parametrize("bad", [{**_PASS1, "input_i": "-inf"}, {**_PASS1, "input_tp": "x"},
                                 {k: v for k, v in _PASS1.items() if k != "target_offset"},
                                 {**_PASS1, "input_thresh": "1:2"}])
def test_pass_two_refuses_a_measurement_it_cannot_write_as_a_number(bad):
    with pytest.raises(ValueError):
        vid.loudnorm_argv(ffmpeg="ffmpeg", narration_file="n.m4a", total=5, threads=2, measured=bad,
                          out_file="o.wav")
    with pytest.raises(ValueError):
        vid.loudnorm_argv(ffmpeg="ffmpeg", narration_file="n.m4a", total=5, threads=2, measured=_PASS1)
    with pytest.raises(ValueError):
        vid.loudnorm_argv(ffmpeg="ffmpeg", narration_file="n.m4a", total=5, threads=2, measured=_PASS1,
                          out_file="n.m4a")


def test_the_remux_copies_the_video_moved_by_its_start_and_lowers_the_audio():
    r = vid.remux_argv(ffmpeg="ffmpeg", video_file="v.t0.mp4", audio_file="v.loud.wav", gain_db=-0.8,
                       out_file="v.t2.mp4", threads=2, total=33.0667, video_offset=2 / 30)
    assert r[r.index("-i") - 2:r.index("-i") + 2] == ["-itsoffset", "-0.066667", "-i", "v.t0.mp4"]
    assert _opt(r, "-c:v") == "copy" and _opt(r, "-filter_complex") == "[1:a]volume=-0.80dB,apad=whole_dur=33.067[aout]"
    assert _opt(r, "-metadata") == f"comment={vid.ANIM_VIDEO_VERSION}" and _opt(r, "-use_editlist") == "0"
    for kw in (dict(gain_db=0.0), dict(gain_db=0.4), dict(video_offset=-0.1), dict(video_offset=1.5),
               dict(out_file="v.t0.mp4"), dict(video_offset=math.nan)):
        args = dict(ffmpeg="ffmpeg", video_file="v.t0.mp4", audio_file="v.loud.wav", gain_db=-0.4,
                    out_file="v.t1.mp4", threads=2, total=5.0, video_offset=0.0667)
        args.update(kw)
        with pytest.raises(ValueError):
            vid.remux_argv(**args)


_LOUDNORM_STDERR = """size=N/A time=00:00:33.06 bitrate=N/A speed=47.5x
video:0kB audio:6200kB subtitle:0kB other streams:0kB global headers:0kB muxing overhead: unknown
[Parsed_loudnorm_2 @ 0xaaaadb813ad0] \n{
\t"input_i" : "-21.99",
\t"input_tp" : "-4.00",
\t"input_lra" : "2.20",
\t"input_thresh" : "-32.22",
\t"output_i" : "-14.35",
\t"output_tp" : "-1.50",
\t"output_lra" : "1.40",
\t"output_thresh" : "-24.51",
\t"normalization_type" : "dynamic",
\t"target_offset" : "0.35"
}
"""
_EBUR_STDERR = """[Parsed_ebur128_0 @ 0xaaaafc94e7c0] Summary:

  Integrated loudness:
    I:         -14.0 LUFS
    Threshold: -24.2 LUFS

  Loudness range:
    LRA:         1.3 LU
    Threshold: -34.2 LUFS
    LRA low:   -14.9 LUFS
    LRA high:  -13.6 LUFS

  True peak:
    Peak:       -1.4 dBFS
"""


def test_the_reports_are_read_from_ffmpeg_51s_own_output():
    """Both captured from the production image's ffmpeg 5.1.9 (caydex-videotest:bookworm, 2026-12-06)."""
    assert vid.parse_loudnorm("Input #0 {x}\n" + _LOUDNORM_STDERR)["target_offset"] == "0.35"
    assert vid.parse_ebur128("t: 1 M: -20 S: -20 I: -30.0 LUFS\n" + _EBUR_STDERR) == (-14.0, -1.4)
    for bad in ("", "no report", "[x] {not json}", '{"input_i": "-1"}'):
        with pytest.raises(vid.LoudnessFailed):
            vid.parse_loudnorm(bad)
    for bad in ("", "Summary:\n I: -14.0 LUFS\n", _EBUR_STDERR.replace("-1.4 dBFS", "-inf dBFS"),
                _EBUR_STDERR.replace("-14.0 LUFS", "-inf LUFS")):
        with pytest.raises(vid.LoudnessFailed):
            vid.parse_ebur128(bad)
    assert not issubclass(vid.LoudnessFailed, vid.RenderFailed)   # its fallback reason is "loudness"


def test_the_ebur128_argv_prints_only_the_summary_at_info():
    e = vid.ebur128_argv(ffmpeg="ffmpeg", in_file="v.t1.mp4", threads=2)
    assert _opt(e, "-loglevel") == "info" and "-nostats" in e and e[-3:] == ["-f", "null", "-"]
    assert _opt(e, "-filter_complex") == "[0:a:0]ebur128=peak=true:framelog=verbose[aout]"


# ── VR-1: the preflight's filter lists cover every anim graph ─────────────────


def _filter_names(argv: List[str]) -> set:
    graph = argv[argv.index("-filter_complex") + 1]
    names = set()
    for chain in graph.split(";"):
        body = re.sub(r"(\[[^\]]*\])+$", "", re.sub(r"^(\[[^\]]*\])+", "", chain))
        names |= {f.split("=", 1)[0] for f in body.split(",") if f}
    return names


def test_every_anim_filter_is_one_the_preflight_knows():
    from marketing import main as m

    argvs = [_anim_argv(),
             vid.loudnorm_argv(ffmpeg="ffmpeg", narration_file="n.m4a", total=5, threads=2),
             vid.loudnorm_argv(ffmpeg="ffmpeg", narration_file="n.m4a", total=5, threads=2, bed_file="b.wav"),
             vid.loudnorm_argv(ffmpeg="ffmpeg", narration_file="n.m4a", total=5, threads=2, bed_file="b.wav",
                               measured=_PASS1, out_file="o.wav"),
             vid.remux_argv(ffmpeg="ffmpeg", video_file="v.mp4", audio_file="o.wav", gain_db=-0.4, out_file="w.mp4",
                            threads=2, total=5, video_offset=0.0667),
             vid.ebur128_argv(ffmpeg="ffmpeg", in_file="w.mp4", threads=2)]
    names = set().union(*(_filter_names(a) for a in argvs))
    assert {"ass", "scale", "loudnorm", "ebur128", "volume", "amix", "apad", "aresample"} <= names   # not vacuous
    assert names <= set(m.RENDER_FILTERS) | set(vid.ANIM_FILTERS), sorted(names - set(m.RENDER_FILTERS))
    # ANIM_FILTERS is exactly what the anim graphs add: every name used, none the static render already checks.
    assert set(vid.ANIM_FILTERS) == names - set(m.RENDER_FILTERS)


# ── the runners, against real child processes ────────────────────────────────


def _py(code: str) -> List[str]:
    return [sys.executable, "-c", code]


_READ_ALL = "import sys\nb = sys.stdin.buffer\nwhile b.read(1 << 20): pass\n"
_FRAME = bytes(vid.FRAME_BYTES)


def _frames(n: int):
    for _ in range(n):
        yield _FRAME


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(vid, "_POLL_SECONDS", 0.05)
    monkeypatch.setattr(vid, "HEARTBEAT_SECONDS", 0.2)
    monkeypatch.setattr(vid, "_WRITER_JOIN_SECONDS", 5.0)
    procs = []
    real = vid._popen

    def popen(argv, **kw):
        procs.append(real(argv, **kw))
        return procs[-1]

    monkeypatch.setattr(vid, "_popen", popen)
    return procs


def test_a_clean_stream_delivers_every_frame(fast, tmp_path):
    n = vid.run_ffmpeg_rawvideo(_py(_READ_ALL), _frames(5), frame_count=5, cwd=str(tmp_path),
                                deadline=time.monotonic() + 30, run_id="r")
    assert n == 5 and fast[0].returncode == 0


def test_a_child_that_never_reads_stdin_cannot_stall_the_clock(fast, tmp_path):
    """The writer blocks on a full pipe (6.2 MB frames, a 64 KB pipe); the polling thread still reaches the deadline,
    still beats, kills the child, and the call ends as RenderTimeout — never a hang, never the writer's error."""
    beats = []
    t0 = time.monotonic()
    with pytest.raises(vid.RenderTimeout):
        vid.run_ffmpeg_rawvideo(_py("import time; time.sleep(60)"), _frames(100), frame_count=100,
                                cwd=str(tmp_path), deadline=t0 + 1.5, heartbeat=lambda: beats.append(1), run_id="r")
    wall = time.monotonic() - t0
    assert 1.4 < wall < 6.0, wall
    assert len(beats) >= 3
    assert fast[0].poll() is not None                     # the child never outlives the call


def test_a_child_killed_mid_stream_is_oom_not_a_broken_pipe(fast, tmp_path):
    code = ("import os, signal, sys\nb = sys.stdin.buffer\nb.read(%d)\nos.kill(os.getpid(), signal.SIGKILL)\n"
            % (2 * vid.FRAME_BYTES))
    with pytest.raises(vid.RenderOOM):
        vid.run_ffmpeg_rawvideo(_py(code), _frames(20), frame_count=20, cwd=str(tmp_path),
                                deadline=time.monotonic() + 30, run_id="r")


class _Refused(Exception):
    pass


def test_the_frames_own_failure_kills_the_child_and_keeps_its_type(fast, tmp_path):
    def frames():
        yield _FRAME
        yield _FRAME
        raise _Refused("two boxes overlap")

    t0 = time.monotonic()
    with pytest.raises(_Refused, match="overlap"):
        vid.run_ffmpeg_rawvideo(_py(_READ_ALL + "import time\ntime.sleep(60)\n"), frames(), frame_count=10,
                                cwd=str(tmp_path), deadline=t0 + 30, run_id="r")
    assert time.monotonic() - t0 < 10 and fast[0].poll() is not None


def test_frames_that_are_not_iterable_fail_at_once(fast, tmp_path):
    t0 = time.monotonic()
    with pytest.raises(TypeError):
        vid.run_ffmpeg_rawvideo(_py(_READ_ALL), 42, frame_count=2, cwd=str(tmp_path), deadline=t0 + 30, run_id="r")
    assert time.monotonic() - t0 < 10 and fast[0].poll() is not None


def test_a_malformed_frame_is_refused_and_the_child_killed(fast, tmp_path):
    with pytest.raises(ValueError, match="not 6220800 bytes"):
        vid.run_ffmpeg_rawvideo(_py(_READ_ALL), iter([_FRAME, b"short"]), frame_count=2, cwd=str(tmp_path),
                                deadline=time.monotonic() + 30, run_id="r")
    assert fast[0].poll() is not None


@pytest.mark.parametrize("code, frames, count", [
    ("import sys; sys.stdin.buffer.read(10)", 30, 30),     # exits 0 without reading the frames
    (_READ_ALL, 3, 5),                                      # the generator ended early
    (_READ_ALL, 6, 5),                                      # more frames than declared
])
def test_exit_zero_with_frames_undelivered_is_a_failure(fast, tmp_path, code, frames, count):
    with pytest.raises(vid.RenderFailed) as info:
        vid.run_ffmpeg_rawvideo(_py(code), _frames(frames), frame_count=count, cwd=str(tmp_path),
                                deadline=time.monotonic() + 30, run_id="r")
    assert type(info.value) is vid.RenderFailed


def test_a_nonzero_exit_is_render_failed(fast, tmp_path):
    with pytest.raises(vid.RenderFailed, match="exited 3") as info:
        vid.run_ffmpeg_rawvideo(_py("import sys; sys.stderr.write('boom'); sys.exit(3)"), _frames(3),
                                frame_count=3, cwd=str(tmp_path), deadline=time.monotonic() + 30, run_id="r")
    assert type(info.value) is vid.RenderFailed and "boom" in str(info.value)


def test_the_capture_runner_returns_the_whole_stderr(fast, tmp_path):
    code = ("import sys\nsys.stderr.write('HEAD ' + 'x' * 9000 + '\\n')\n"
            "sys.stderr.write('{\"input_i\": \"-20.00\"}\\n')\n")
    text = vid.run_ffmpeg_capture(_py(code), cwd=str(tmp_path), deadline=time.monotonic() + 30, run_id="r")
    assert text.startswith("HEAD ") and text.rstrip().endswith('{"input_i": "-20.00"}')   # not just the 4 KB tail


def test_the_capture_runner_keeps_the_end_of_a_huge_stderr(fast, tmp_path, monkeypatch):
    monkeypatch.setattr(vid, "CAPTURE_MAX_BYTES", 1000)
    code = "import sys\nsys.stderr.write('A' * 5000 + 'Summary: END')\n"
    text = vid.run_ffmpeg_capture(_py(code), cwd=str(tmp_path), deadline=time.monotonic() + 30, run_id="r")
    assert len(text) == 1000 and text.endswith("Summary: END")


@pytest.mark.parametrize("code, exc", [("import time; time.sleep(60)", vid.RenderTimeout),
                                       ("import os, signal; os.kill(os.getpid(), signal.SIGKILL)", vid.RenderOOM),
                                       ("import sys; sys.exit(1)", vid.RenderFailed)])
def test_the_capture_runner_fails_typed(fast, tmp_path, code, exc):
    t0 = time.monotonic()
    with pytest.raises(exc) as info:
        vid.run_ffmpeg_capture(_py(code), cwd=str(tmp_path), deadline=t0 + 1.0, run_id="r")
    assert type(info.value) is exc and time.monotonic() - t0 < 6.0 and fast[0].poll() is not None


def test_a_passed_deadline_starts_nothing(tmp_path, monkeypatch):
    for name in ("n.wav", "c.ass"):
        (tmp_path / name).write_bytes(b"x")
    (tmp_path / "fonts").mkdir()
    (tmp_path / "fonts" / "Inter-Bold.ttf").write_bytes(b"x")
    monkeypatch.setattr(vid, "_tool", lambda name, given, run_id: f"/usr/bin/{name}")
    started = []
    monkeypatch.setattr(vid, "_popen", lambda *a, **k: started.append(a))
    monkeypatch.setattr(vid.subprocess, "run", lambda *a, **k: started.append(a))
    with pytest.raises(vid.RenderTimeout):
        vid.render_anim_video(workdir=str(tmp_path), frames=_frames(30), frame_count=30, narration_file="n.wav",
                              ass_file="c.ass", fonts_dir="fonts", threads=2, deadline=time.monotonic() - 1)
    assert started == []


def test_render_anim_video_refuses_a_video_over_its_cap(tmp_path):
    with pytest.raises(ValueError, match="over the"):
        vid.render_anim_video(workdir=str(tmp_path), frames=_frames(1), frame_count=int(35 * vid.FPS),
                              narration_file="n.wav", ass_file="c.ass", fonts_dir="fonts", threads=2,
                              deadline=time.monotonic() + 100)


# ── real encodes (local ffmpeg with libass + loudnorm + ebur128) ──────────────


def _speechlike_wav(path: Path, seconds: float) -> None:
    """A deterministic narration stand-in: 4 Hz-gated bursts of two tones with a little noise (int16 stereo 48 kHz)."""
    import random

    rng = random.Random(7)
    rate = 48000
    frames = bytearray()
    for i in range(int(seconds * rate)):
        t = i / rate
        gate = 1.0 if (t * 4) % 1 < 0.6 else 0.08
        v = gate * (0.35 * math.sin(2 * math.pi * 190 * t) + 0.2 * math.sin(2 * math.pi * 1210 * t)
                    + 0.05 * (rng.random() - 0.5))
        s = max(-32767, min(32767, int(v * 32767)))
        frames += s.to_bytes(2, "little", signed=True) * 2
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))


def _job(tmp_path: Path, *, bed: bool, narration_s: float = 4.0, frames: int = 150):
    _speechlike_wav(tmp_path / "narration.wav", narration_s)
    (tmp_path / "fonts").mkdir(exist_ok=True)
    shutil.copy(_FONT, tmp_path / "fonts" / "Inter-Bold.ttf")
    words = _timed_lines(["So for every $100 of revenue, Nike kept $6.70 as net income."], step=0.3)
    (tmp_path / "c.ass").write_text(cap.build_ass_anim(words, cap.font_measurer(_FONT)))
    if bed:
        sfx.write_bed(str(tmp_path / "bed.wav"), sfx.events_at([(0.0, sfx.OPEN), (1.2, sfx.TICK), (2.4, sfx.TICK)],
                                                               total=frames / vid.FPS), frames / vid.FPS, anim=True)

    def gen():
        for k in range(frames):
            yield bytes(((k * 5) % 256, 60, 200)) * (vid.SIZE[0] * vid.SIZE[1])

    return dict(workdir=str(tmp_path), frames=gen(), frame_count=frames, narration_file="narration.wav",
                ass_file="c.ass", fonts_dir="fonts", threads=2, deadline=time.monotonic() + 120,
                bed_file="bed.wav" if bed else None, run_id="t")


def _ebur(path: Path):
    text = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a",
                           "-af", "ebur128=peak=true:framelog=verbose", "-f", "null", "-"],
                          capture_output=True, text=True, timeout=60).stderr
    return vid.parse_ebur128(text)


def _keyframes(path: Path) -> int:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=flags",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=60).stdout
    return sum("K" in line for line in out.splitlines())


@_needs_anim_ffmpeg
@pytest.mark.parametrize("bed", [True, False])
def test_a_real_anim_encode_is_loud_enough_under_the_peak_and_passes_the_gate(tmp_path, bed):
    data, probe, stats = vid.render_anim_video(**_job(tmp_path, bed=bed))
    out = tmp_path / "video.mp4"
    assert out.read_bytes() == data and probe.duration == pytest.approx(5.0, abs=vid.DURATION_TOLERANCE_SECONDS)
    lufs, tp = _ebur(out)                                   # measured independently of the render's own check
    assert abs(lufs - vid.LOUDNESS_I) <= 0.5 + vid.LOUDNESS_REDO_DB * (stats.tries - 1) and tp <= vid.LOUDNESS_TP_LIMIT
    assert (stats.lufs, stats.true_peak) == (lufs, tp) and stats.frames == 150
    assert sorted(os.listdir(tmp_path)) == sorted(["narration.wav", "fonts", "c.ass", "video.mp4"]
                                                  + (["bed.wav"] if bed else []))   # no intermediate left
    tags = json.loads(subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", str(out)],
                                     capture_output=True, text=True, timeout=60).stdout)["format"].get("tags", {})
    assert tags.get("comment") == vid.ANIM_VIDEO_VERSION
    assert _keyframes(out) == 1                             # 150 frames, a 300-frame GOP: one keyframe
    assert vid.moov_before_mdat(str(out))


@_needs_anim_ffmpeg
def test_two_anim_encodes_on_one_host_are_byte_identical(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a, _p, _s = vid.render_anim_video(**_job(tmp_path / "a", bed=True))
    b, _p, _s = vid.render_anim_video(**_job(tmp_path / "b", bed=True))
    assert hashlib.sha256(a).hexdigest() == hashlib.sha256(b).hexdigest()


@_needs_anim_ffmpeg
def test_a_loudness_redo_remuxes_a_cfr_file_a_little_quieter(tmp_path, monkeypatch):
    """Force one redo (the limit just under the first try's peak): the remux copies the video moved by its start, so
    the file stays CFR 30/1 (the gate inside the call would refuse it otherwise), 0.4 dB quieter."""
    (tmp_path / "a").mkdir()
    _data, _p, first = vid.render_anim_video(**_job(tmp_path / "a", bed=True))
    monkeypatch.setattr(vid, "LOUDNESS_TP_LIMIT", first.true_peak - 0.05)
    (tmp_path / "b").mkdir()
    data, probe, stats = vid.render_anim_video(**_job(tmp_path / "b", bed=True))
    assert stats.tries == 2 and stats.gain_db == -0.4 and stats.true_peak < first.true_peak
    assert probe.avg_frame_rate == "30/1" and probe.r_frame_rate == "30/1"
    assert stats.lufs == pytest.approx(first.lufs - 0.4, abs=0.15)
    assert sorted(os.listdir(tmp_path / "b")) == ["bed.wav", "c.ass", "fonts", "narration.wav", "video.mp4"]


@_needs_anim_ffmpeg
def test_a_peak_still_over_after_three_tries_is_loudness_failed_and_leaves_no_file(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(vid, "LOUDNESS_TP_LIMIT", -40.0)
    with caplog.at_level("WARNING", logger="marketing.video"):
        with pytest.raises(vid.LoudnessFailed, match="after 3 tries"):
            vid.render_anim_video(**_job(tmp_path, bed=True))
    assert sorted(os.listdir(tmp_path)) == ["bed.wav", "c.ass", "fonts", "narration.wav"]
    assert len([r for r in caplog.records if "true peak" in r.getMessage()]) == 3


@_needs_anim_ffmpeg
def test_a_narration_longer_than_the_animation_is_refused_not_cut(tmp_path):
    with pytest.raises(vid.RenderFailed, match="longer than"):
        vid.render_anim_video(**_job(tmp_path, bed=False, narration_s=6.0, frames=150))
