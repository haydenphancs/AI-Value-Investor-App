"""
Phase 3 — voice + word-timed captions (worker side: marketing/timings.py, captions.py, voice.py;
SYSTEM_DESIGN_GUIDELINES §12.7). No torch here: the Kokoro child is faked at its process boundary,
and the token shapes below are the REAL ones kokoro 0.9.4 / misaki 0.9.4 produced in the
2026-09-26 spike (`$` untimed, punctuation as its own token, quotes attached, "3%"/"U.S." whole).

The table these modules produce is checked against the SERVER's own validators
(`app.schemas.marketing.validate_audio_words`, `run_service.narration_words`), so the two halves
of the contract cannot drift apart silently.
"""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
import wave
from pathlib import Path
from typing import List

import pytest

from app.schemas import marketing as sch
from app.services.marketing import run_service as mrs
from marketing import captions as cap
from marketing import timings as tm
from marketing import voice as vc

_PKG = Path(__file__).resolve().parents[1] / "marketing"
T = tm.Token


def _toks(*spec) -> List[tm.Token]:
    """("text", "ws", start|None, end|None) tuples → Token list."""
    return [T(*s) for s in spec]


# The spike's real shapes.
DOLLAR_LINE = "NVIDIA paid roughly $7.5 billion in 2019."
DOLLAR_TOKENS = _toks(("NVIDIA", " ", 0.3, 0.9), ("paid", " ", 0.91, 1.19), ("roughly", " ", 1.2, 1.56),
                      ("$", "", None, None), ("7.5", " ", 1.57, 2.58), ("billion", " ", 2.59, 3.1),
                      ("in", " ", 3.12, 3.25), ("2019", "", 3.3, 4.2), (".", "", 4.2, 4.4))
QUOTE_LINE = "“It’s a snapshot,” not a movie — one day."
QUOTE_TOKENS = _toks(("“", "", 0.23, 0.28), ("It’s", " ", 0.28, 0.41), ("a", " ", 0.41, 0.5),
                     ("snapshot", "", 0.5, 1.23), (",", "", 1.23, 1.27), ("”", " ", 1.27, 1.31),
                     ("not", " ", 1.31, 1.46), ("a", " ", 1.46, 1.52), ("movie", " ", 1.52, 1.89),
                     ("—", " ", 1.89, 1.95), ("one", " ", 1.95, 2.17), ("day", "", 2.17, 2.42),
                     (".", "", 2.42, 2.6))


# ── timings ──────────────────────────────────────────────────────────────────


def test_tokens_group_into_the_scripts_own_words():
    groups = tm.group_tokens(DOLLAR_TOKENS)
    assert [g[0] for g in groups] == ["NVIDIA", "paid", "roughly", "$7.5", "billion", "in", "2019."]
    # the untimed "$" borrows nothing: the group's start is its first KNOWN time
    assert groups[3][1] == 1.57


def test_an_exact_line_keeps_the_display_words_and_the_engines_times():
    timed, exact = tm.align_line(DOLLAR_LINE, DOLLAR_TOKENS, 4.5)
    assert exact and [w for w, _s, _e in timed] == DOLLAR_LINE.split()
    assert timed[3] == ("$7.5", 1.57, 2.58)
    timed, exact = tm.align_line(QUOTE_LINE, QUOTE_TOKENS, 2.7)
    assert exact and [w for w, _s, _e in timed] == QUOTE_LINE.split()
    assert timed[0][1] == 0.23 and timed[2][2] == 1.31      # "“It’s" starts at the quote; "snapshot,”" ends after it


def test_a_misaligned_line_falls_back_to_proportional_inside_the_timed_span():
    tokens = _toks(("Hello", " ", 0.2, 0.5), ("wor", "", 0.5, 0.7), ("ld", " ", 0.7, 0.9))
    timed, exact = tm.align_line("Hello big world", tokens, 1.0)
    assert not exact and [w for w, *_ in timed] == ["Hello", "big", "world"]
    assert timed[0][1] == pytest.approx(0.2) and timed[-1][2] == pytest.approx(0.9)
    assert all(s < e for _w, s, e in timed)


def test_a_line_with_no_timed_token_is_spread_over_its_audio():
    tokens = _toks(("Hi", " ", None, None), ("there", "", None, None))
    timed, exact = tm.align_line("Hi there", tokens, 1.2)
    assert not exact and timed[0][1] == 0.0 and timed[-1][2] == pytest.approx(1.2)


@pytest.mark.parametrize("line", ["", "   "])
def test_an_empty_line_has_no_words(line):
    assert tm.align_line(line, [], 0.5) == ([], True)


def test_a_single_word_line_and_an_untimed_middle_group():
    tokens = _toks(("Go", "", 0.1, 0.4))
    assert tm.align_line("Go", tokens, 0.5) == ([("Go", 0.1, 0.4)], True)
    tokens = _toks(("a", " ", 0.0, 0.2), ("$", " ", None, None), ("b", "", 0.6, 0.8))
    timed, exact = tm.align_line("a $ b", tokens, 1.0)
    assert exact and timed[1] == ("$", 0.2, 0.6)           # borrows the neighbours' edges


def test_assemble_offsets_every_line_by_the_audio_before_it_plus_a_pause():
    words = tm.assemble(["a b", "c"], [([("a", 0.0, 0.3), ("b", 0.3, 0.6)], 1.0), ([("c", 0.1, 0.4)], 0.5)])
    assert [(w.w, round(w.s, 3), w.line) for w in words] == [("a", 0.0, 0), ("b", 0.3, 0),
                                                             ("c", round(1.0 + tm.LINE_PAUSE_SECONDS + 0.1, 3), 1)]


def test_order_is_enforced_and_every_word_is_readable_where_the_timeline_allows():
    words = [tm.Word("a", 0.0, 0.05, 0), tm.Word("b", 0.02, 0.5, 0), tm.Word("c", 0.4, 0.3, 0),
             tm.Word("d", 0.6, 0.61, 0)]
    out = tm.enforce_order(words, total=2.0)
    for prev, nxt in zip(out, out[1:]):
        assert prev.e <= nxt.s + 1e-9
    assert all(w.e > w.s for w in out)
    assert out[-1].e - out[-1].s >= tm.MIN_WORD_SECONDS - 1e-9      # room after it: extended


def test_duplicate_and_crowded_stamps_never_produce_an_invalid_table():
    words = [tm.Word(f"w{i}", 1.0, 1.0, 0) for i in range(30)]
    table = tm.as_table(tm.enforce_order(words, total=1.0))
    sch.validate_audio_words(table, duration_seconds=1.0 + len(table) * 0.001)


def test_the_table_passes_the_servers_schema_and_word_check():
    script = {"hook": "Meet Mr. Market.", "video_script": [DOLLAR_LINE, QUOTE_LINE]}
    lines = tm.narrated_lines(script)
    per_line = [(tm.align_line(lines[0], _toks(("Meet", " ", 0.1, 0.4), ("Mr.", " ", 0.4, 0.7),
                                                ("Market", "", 0.7, 1.1), (".", "", 1.1, 1.2)), 1.3)[0], 1.3),
                (tm.align_line(lines[1], DOLLAR_TOKENS, 4.5)[0], 4.5),
                (tm.align_line(lines[2], QUOTE_TOKENS, 2.7)[0], 2.7)]
    table = tm.as_table(tm.assemble(lines, per_line))
    total = 1.3 + 4.5 + 2.7 + 2 * tm.LINE_PAUSE_SECONDS
    sch.validate_audio_words(table, duration_seconds=total)
    got = [w for entry in table for w in mrs.spoken_words(entry["w"])]
    assert got == mrs.narration_words(script)


def test_narrated_lines_skip_blanks_and_keep_order():
    assert tm.narrated_lines({"hook": " H ", "video_script": ["a", "  ", "b"]}) == ["H", "a", "b"]
    assert tm.narrated_lines({"video_script": []}) == []


# ── captions ─────────────────────────────────────────────────────────────────


def _timed(text: str, line: int = 0, step: float = 0.3) -> List[dict]:
    return [{"w": w, "s": round(i * step, 3), "e": round(i * step + step - 0.02, 3), "line": line}
            for i, w in enumerate(text.split())]


@pytest.mark.parametrize("raw, safe", [
    ("{\\p1}m 0 0 l 100 0{\\p0}", "(/p1)m 0 0 l 100 0(/p0)"),
    ("a\\Nb", "a/Nb"),
    ("tab\there\u0007bell", "tab here bell" if False else "tabherebell"),
    ("  spaced   out  ", "spaced out"),
    ("zero​width", "zerowidth"),
])
def test_model_text_cannot_carry_ass_overrides_or_control_characters(raw, safe):
    out = cap.sanitize(raw)
    assert "{" not in out and "}" not in out and "\\" not in out
    assert out == safe


def test_the_ass_file_has_the_frame_font_and_one_event_per_readable_word():
    text = cap.build_ass(_timed("Meet your moody business partner."))
    assert "PlayResX: 1080" in text and "PlayResY: 1920" in text and "WrapStyle: 2" in text
    assert "YCbCr Matrix: None" in text and f"Style: Caption,{cap.FONT_NAME}," in text
    events = [ln for ln in text.splitlines() if ln.startswith("Dialogue:")]
    assert len(events) == 5
    assert all(cap.HIGHLIGHT_C in e for e in events)
    assert cap.HIGHLIGHT_C == "&HFAA560&"                   # #60A5FA in BGR


def test_events_are_monotonic_and_contiguous_inside_a_phrase():
    evs = cap.events(_timed("Every day he offers a price for your share of the business."))
    for a, b in zip(evs, evs[1:]):
        assert a.start < a.end <= b.start + 1e-9
    assert all(e.end - e.start > 0 for e in evs)


_FONT = str(_PKG / "assets" / "fonts" / "Inter-Bold.ttf")


def test_phrases_respect_lines_sentences_abbreviations_and_function_words():
    words = _timed("Meet Mr. Market today.") + _timed("He waits.", line=1)
    groups = [" ".join(w["w"] for w in g) for g in cap.phrases(words, cap.font_measurer(_FONT))]
    # news-v30: the 800 px caption box cuts after "Market" — never inside "Mr. Market"
    assert groups == ["Meet Mr. Market", "today.", "He waits."]
    groups = [" ".join(w["w"] for w in g) for g in cap.phrases(_timed("one two three four a five six"))]
    assert not any(g.split()[-1] in ("a", "the", "of") for g in groups if len(g.split()) > 1)


def test_a_word_wider_than_the_frame_is_shrunk_not_wrapped():
    evs = cap.events(_timed("Supercalifragilisticexpialidociousnesses"))
    assert evs and "\\fscx" in evs[0].text


def test_short_windows_fold_into_the_next_instead_of_flashing():
    words = [{"w": "a", "s": 0.0, "e": 0.05, "line": 0}, {"w": "b", "s": 0.05, "e": 0.5, "line": 0},
             {"w": "c", "s": 0.5, "e": 0.9, "line": 0}]
    evs = cap.events(words)
    assert evs[0].start == 0.0 and all(e.end - e.start >= cap.MIN_EVENT_SECONDS for e in evs[:-1])


def test_the_caption_file_is_deterministic():
    words = _timed("Meet your moody business partner.")
    assert cap.build_ass(words) == cap.build_ass(words)


def test_ass_time_format():
    assert cap.ts(0) == "0:00:00.00" and cap.ts(61.234) == "0:01:01.23" and cap.ts(3600) == "1:00:00.00"


# ── Batch 2: the hook card's words are not captioned twice ───────────────────


_HOOK = "Meet your moody business partner."


def _hook_table() -> List[dict]:
    """The hook (line 0) at 0.25-2.0 s, then two script lines — timings' own word split."""
    hook = [dict(w, s=round(w["s"] + 0.25, 3), e=round(w["e"] + 0.25, 3)) for w in _timed(_HOOK, line=0, step=0.35)]
    one = [dict(w, s=round(w["s"] + 2.3, 3), e=round(w["e"] + 2.3, 3)) for w in _timed("He names a price.", line=1)]
    two = [dict(w, s=round(w["s"] + 4.0, 3), e=round(w["e"] + 4.0, 3)) for w in _timed("Moods are not value.", line=2)]
    return hook + one + two


def test_the_hook_cards_words_leave_the_captions_while_it_shows():
    words = _hook_table()
    before = [dict(w) for w in words]
    out = cap.without_hook_card_words(words, _HOOK, 2.3)
    assert [w["w"] for w in out] == "He names a price. Moods are not value.".split()
    assert words == before                                       # the stage's table is never mutated
    text = cap.build_ass(out)
    assert "moody" not in text and "partner." not in text and "price." in text and "value." in text
    # The other lines' captions are exactly the ones they get without the hook line at all.
    assert text == cap.build_ass([w for w in words if w["line"] != cap.HOOK_LINE])


def test_a_script_line_spoken_while_the_hook_card_still_shows_keeps_its_captions():
    """A short hook: the timeline keeps the hook card up for its MIN_SEGMENT_SECONDS, into line 1 — the
    card does not show line 1's words, so they stay captioned; only the hook's go."""
    words = [{"w": "Look.", "s": 0.0, "e": 0.4, "line": 0},
             {"w": "Prices", "s": 0.6, "e": 0.9, "line": 1}, {"w": "swing.", "s": 0.9, "e": 1.3, "line": 1}]
    out = cap.without_hook_card_words(words, "Look.", 1.2)
    assert [w["w"] for w in out] == ["Prices", "swing."]
    assert "Prices" in cap.build_ass(out) and "Look." not in cap.build_ass(out)


def test_a_hook_word_spoken_after_the_card_left_keeps_its_caption():
    words = _hook_table()
    late = [w["w"] for w in words if w["line"] == 0 and w["s"] >= 1.0]
    assert late == ["business", "partner."]
    out = cap.without_hook_card_words(words, _HOOK, 1.0)          # the card left at 1.0 s
    assert [w["w"] for w in out if w["line"] == 0] == late
    assert [w["w"] for w in cap.without_hook_card_words(words, _HOOK, 0.0) if w["line"] == 0] == _HOOK.split()
    # B2V-4: the bound is STRICT — a word that starts exactly as the card leaves is not on the card any
    # more (the timeline's backward clamp can land a boundary on a word's start), so it keeps its caption
    business = next(w for w in words if w["w"] == "business")
    at_start = cap.without_hook_card_words(words, _HOOK, business["s"])
    assert [w["w"] for w in at_start if w["line"] == 0] == ["business", "partner."]
    just_after = cap.without_hook_card_words(words, _HOOK, business["s"] + 0.001)
    assert [w["w"] for w in just_after if w["line"] == 0] == ["partner."]


@pytest.mark.parametrize("hook, table", [
    ("Meet your moody partner.", None),                            # the card shows another text
    ("Meet  your moody business partner. ", None),                 # the same words: still the hook
    (_HOOK, "no_hook_line"),                                       # nothing narrated as line 0
    (_HOOK, "empty"),
    (None, None),
])
def test_a_caption_is_hidden_only_for_words_the_card_really_shows(hook, table, caplog):
    import logging

    words = _hook_table()
    if table == "no_hook_line":
        words = [w for w in words if w["line"] != 0]
    elif table == "empty":
        words = []
    caplog.set_level(logging.WARNING, logger="marketing.captions")
    out = cap.without_hook_card_words(words, hook, 2.3)
    if isinstance(hook, str) and hook.split() == _HOOK.split() and table is None:
        assert [w["w"] for w in out if w["line"] == 0] == []     # whitespace never decides it
        assert not caplog.records
    else:
        assert out == words                                      # every caption kept…
        assert any("every caption is kept" in r.getMessage() for r in caplog.records)   # …and said so


@pytest.mark.parametrize("until", [float("nan"), None, True, "2.3"])
def test_no_usable_card_time_keeps_every_caption(until, caplog):
    import logging

    words = _hook_table()
    caplog.set_level(logging.WARNING, logger="marketing.captions")
    assert cap.without_hook_card_words(words, _HOOK, until) == words
    assert any("no usable time" in r.getMessage() for r in caplog.records)


def test_the_vendored_font_draws_the_brand_copy():
    font = str(_PKG / "assets" / "fonts" / "Inter-Bold.ttf")
    assert cap.missing_glyphs(font, ["Meet “Mr. Market” — it’s 7.5% of S&P 500!"]) == []
    assert (_PKG / "assets" / "fonts" / "OFL.txt").read_text().startswith("Copyright")


# ── the voice stage (the Kokoro child faked at its boundary) ─────────────────


class _Api:
    def __init__(self, assets=None):
        self.assets = assets or []
        self.calls: List[tuple] = []

    def list_assets(self, run_id):
        self.calls.append(("list", run_id))
        return {"voice_asset_id": None, "assets": self.assets}

    def register_asset(self, run_id, **fields):
        self.calls.append(("register", fields))
        return {"asset": {"id": "audio-1", "storage_path": "p"}, "upload": {"url": "u"}}

    def complete_asset(self, asset_id):
        self.calls.append(("complete", asset_id))

    def update_run(self, run_id, **fields):
        self.calls.append(("patch", fields))


class _Skip(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


SCRIPT = {"hook": "Meet Mr. Market.", "video_script": ["He names a price.", "You may say no."],
          "outlets": ["tiktok", "x"]}


def _runner(durations):
    calls = []
    budgets = _runner.budgets = []

    def run(lines, *, voice, speed, out_dir, heartbeat=None, timeout=None):
        calls.append(speed)
        budgets.append(timeout)
        d = durations[len(calls) - 1]
        per_line = [(tm.proportional(line.split(), 0.0, 1.0), 1.0) for line in lines]
        return vc.Narration(Path(out_dir) / "n.wav", tm.as_table(tm.assemble(lines, per_line)), d, speed, len(lines))
    return run, calls


def _stage(api, runner, uploads=None):
    uploads = uploads if uploads is not None else []
    return vc.stage_voice(api, {"id": "run-1"}, {"script": SCRIPT}, skip=_Skip,
                          uploader=lambda up, data, apikey=None: uploads.append(len(data)),
                          hasher=lambda b: "f" * 64, runner=runner,
                          encoder=lambda wav, out: (b"m4a-bytes", 3.0 + 2 * tm.LINE_PAUSE_SECONDS))


def test_a_day_with_no_video_outlet_is_never_narrated():
    """No Kokoro load, no public audio object, and no narration fault (too long, OOM) can cost a
    day whose outlets are all text (review 2026-09-29)."""
    api, (run, calls) = _Api(), _runner([999.0])
    out = vc.stage_voice(api, {"id": "run-1"}, {"script": {**SCRIPT, "outlets": ["x", "threads", "facebook"]}},
                         skip=_Skip, uploader=lambda *a, **k: None, hasher=lambda b: "f" * 64, runner=run)
    assert out == {} and calls == [] and api.calls == []


def test_the_stage_registers_uploads_completes_and_returns_the_pointer():
    api, (run, calls), uploads = _Api(), _runner([3.0]), []
    out = _stage(api, run, uploads)
    assert out == {"voice_asset_id": "audio-1"} and calls == [1.0] and uploads == [9]
    (reg,) = [f for k, f in api.calls if k == "register"]
    md = reg["metadata"]
    assert reg["kind"] == "audio" and reg["ext"] == "m4a"
    assert reg["duration_seconds"] == round(3.0 + 2 * tm.LINE_PAUSE_SECONDS, 3)
    assert md["pipeline_version"] == vc.PIPELINE_VERSION and md["script_sha256"] == vc.script_sha256(SCRIPT)
    assert [w for e in md["words"] for w in mrs.spoken_words(e["w"])] == mrs.narration_words(SCRIPT)
    sch.AssetRegisterRequest(kind="audio", ext="m4a", sha256="f" * 64, bytes=9,
                             duration_seconds=reg["duration_seconds"], metadata=md)   # the server accepts it


def test_a_word_past_the_encoded_audio_is_clamped_not_refused():
    words = [{"w": "a", "s": 0.0, "e": 1.0, "line": 0}, {"w": "b", "s": 1.0, "e": 2.4, "line": 0},
             {"w": "c", "s": 2.4, "e": 2.6, "line": 0}]
    out = vc.clamp_to_duration(words, 2.0)
    sch.validate_audio_words(out, duration_seconds=2.0)
    assert all(w["e"] <= 2.0 for w in out) and [w["w"] for w in out] == ["a", "b", "c"]
    assert vc.clamp_to_duration(words, 3.0) == words          # nothing past the audio: untouched


def _squeezed(at: float, overrun: float) -> list:
    """A 1 ms punctuation word ("—") butted against its successor — what `enforce_order` emits
    when the engine gives the next word no gap — in a 60 s table whose last word overruns."""
    return [{"w": "a", "s": 0.0, "e": at, "line": 0},
            {"w": "\u2014", "s": at, "e": round(at + 0.001, 3), "line": 0},
            {"w": "c", "s": round(at + 0.001, 3), "e": 40.0, "line": 0},
            {"w": "z", "s": 40.0, "e": round(60.0 + overrun, 3), "line": 1}]


def test_clamping_never_makes_a_word_start_before_the_previous_end():
    """Review 2026-09-26: rounding s and e separately after scaling collapsed the 1 ms word and
    let the next one start before its bumped end — refused by the server on every retry."""
    out = vc.clamp_to_duration(_squeezed(2.145, 0.07), 60.0)
    sch.validate_audio_words(out, duration_seconds=60.0)
    # A deterministic sweep over the placements that used to fail (75 of 56,700 in review).
    for step in range(0, 3000):
        at = round(1.0 + step * 0.001, 3)
        for overrun in (0.01, 0.07, 0.12, 0.3):
            out = vc.clamp_to_duration(_squeezed(at, overrun), 60.0)
            sch.validate_audio_words(out, duration_seconds=60.0)
            assert all(w["s"] < w["e"] for w in out)
            assert all(b["s"] >= a["e"] for a, b in zip(out, out[1:]))
            assert out[-1]["e"] <= 60.0 + 0.004, out[-1]


def test_a_matching_ready_narration_is_reused_without_synthesis():
    ready = {"id": "audio-9", "kind": "audio", "status": "ready",
             "metadata": {"script_sha256": vc.script_sha256(SCRIPT), "pipeline_version": vc.PIPELINE_VERSION,
                          "voice": vc.DEFAULT_VOICE, "words": [{"w": "x", "s": 0, "e": 1}]}}
    api, (run, calls) = _Api([ready]), _runner([3.0])
    assert _stage(api, run) == {"voice_asset_id": "audio-9"} and calls == []
    for stale in ({"pipeline_version": "old"}, {"voice": "other"}, {"script_sha256": "0" * 64}):
        api, (run, calls) = _Api([{**ready, "metadata": {**ready["metadata"], **stale}}]), _runner([3.0])
        _stage(api, run)
        assert calls == [1.0], stale


def test_an_overlong_narration_is_re_synthesised_once_faster_then_skipped(monkeypatch):
    monkeypatch.setenv("MARKETING_MAX_VIDEO_SECONDS", "20")
    budget = vc.video_budget_seconds()
    api, (run, calls) = _Api(), _runner([budget + 1.0, budget - 0.5])
    assert _stage(api, run) == {"voice_asset_id": "audio-1"}
    assert calls[0] == 1.0 and 1.0 < calls[1] <= vc.MAX_SPEED
    api, (run, calls) = _Api(), _runner([budget * 2, budget * 1.5])
    with pytest.raises(_Skip) as info:
        _stage(api, run)
    assert info.value.reason == "narration_too_long" and len(calls) == 2
    assert not [k for k, _f in api.calls if k == "register"]


def test_both_attempts_share_one_synthesis_budget(monkeypatch):
    """The faster retry gets what the first attempt LEFT of one budget — never a fresh one — so
    the stage's worst case stays inside the worker's start margin (review 2026-09-29)."""
    clock = {"t": 100.0}
    monkeypatch.setattr(vc.time, "monotonic", lambda: clock["t"])
    budget = 10.0
    durations = [budget + 1.0, budget - 1.0]
    calls, budgets = [], []

    def slow(lines, *, voice, speed, out_dir, heartbeat=None, timeout=None):
        calls.append(speed)
        budgets.append(timeout)
        clock["t"] += 200.0                                   # each attempt burns 200 s
        per_line = [(tm.proportional(line.split(), 0.0, 1.0), 1.0) for line in lines]
        return vc.Narration(Path(out_dir) / "n.wav", tm.as_table(tm.assemble(lines, per_line)),
                            durations[len(calls) - 1], speed, len(lines))

    import tempfile

    with tempfile.TemporaryDirectory() as d:
        vc.synthesize_fitting(["a b"], voice="af_heart", speed=1.0, workdir=Path(d), heartbeat=None,
                              budget=budget, runner=slow, synth_budget=360.0)
        assert budgets == [360.0, 160.0]                      # the retry got the remainder
        clock["t"] = 100.0
        calls.clear()
        budgets.clear()
        with pytest.raises(vc.VoiceFailed, match="synthesis budget"):
            vc.synthesize_fitting(["a b"], voice="af_heart", speed=1.0, workdir=Path(d), heartbeat=None,
                                  budget=budget, runner=slow, synth_budget=210.0)
        assert len(calls) == 1                                # no retry without budget


def test_speed_and_budget_come_from_the_workers_environment(monkeypatch):
    from app.config import Settings

    monkeypatch.delenv("MARKETING_MAX_VIDEO_SECONDS", raising=False)
    # The worker mirrors the web setting of the same name; the defaults must agree.
    assert vc.DEFAULT_MAX_VIDEO_SECONDS == Settings.model_fields["MARKETING_MAX_VIDEO_SECONDS"].default
    assert vc.video_budget_seconds() == vc.DEFAULT_MAX_VIDEO_SECONDS - vc.DISCLAIMER_CARD_SECONDS
    monkeypatch.setenv("MARKETING_MAX_VIDEO_SECONDS", "not a number")
    assert vc.video_budget_seconds() == vc.DEFAULT_MAX_VIDEO_SECONDS - vc.DISCLAIMER_CARD_SECONDS


def test_torch_threads_prefer_the_override_then_the_cgroup(monkeypatch, tmp_path):
    monkeypatch.setenv("MARKETING_TTS_THREADS", "3")
    assert vc.torch_threads() == 3
    monkeypatch.delenv("MARKETING_TTS_THREADS")
    real = Path.read_text

    def fake_read(self, *a, **k):
        if str(self) == "/sys/fs/cgroup/cpu.max":
            return "150000 100000\n"
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", fake_read)
    assert vc.torch_threads() == 2


class _Proc:
    def __init__(self, code, waits=0):
        self.returncode, self.waits, self.killed = code, waits, False
        self.stdout = None

    def wait(self, timeout=None):
        if self.waits > 0 and timeout is not None:
            self.waits -= 1
            raise subprocess.TimeoutExpired("x", timeout)
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


@pytest.mark.parametrize("code, exc", [(-9, vc.VoiceOOM), (137, vc.VoiceOOM), (1, vc.VoiceFailed)])
def test_a_dead_child_is_a_typed_failure(monkeypatch, tmp_path, code, exc):
    monkeypatch.setattr(vc.subprocess, "Popen", lambda *a, **k: _Proc(code))
    with pytest.raises(exc):
        vc.run_child(["a"], voice="af_heart", speed=1.0, out_dir=tmp_path)


def test_a_slow_child_heartbeats_and_a_wedged_one_is_killed(monkeypatch, tmp_path):
    clock = {"t": 0.0}
    monkeypatch.setattr(vc.time, "monotonic", lambda: clock.__setitem__("t", clock["t"] + 40) or clock["t"])
    proc = _Proc(0, waits=10**6)
    monkeypatch.setattr(vc.subprocess, "Popen", lambda *a, **k: proc)
    beats = []
    with pytest.raises(vc.VoiceFailed, match="timed out"):
        vc.run_child(["a"], voice="af_heart", speed=1.0, out_dir=tmp_path, heartbeat=lambda: beats.append(1),
                     timeout=600)
    assert proc.killed and len(beats) >= 3


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")
def test_the_encode_is_bit_exact_and_the_right_shape(tmp_path):
    wav = tmp_path / "in.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(bytes(2 * 24000))
    a, da = vc.encode_m4a(wav, tmp_path / "a.m4a")
    b, db = vc.encode_m4a(wav, tmp_path / "b.m4a")
    assert a == b and abs(da - 1.0) < 0.1
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,sample_rate,channels",
                            "-of", "csv=p=0", str(tmp_path / "a.m4a")], capture_output=True, text=True)
    assert probe.stdout.strip() == "aac,48000,2"


# ── licences on the media path (rules marketing.md §5) ───────────────────────


def _code_references(path: Path) -> List[str]:
    """Names, attributes, imports and STRING constants in code — not comments or docstrings."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                  if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                  and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            out.append(n.id)
        elif isinstance(n, ast.Attribute):
            out.append(n.attr)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            out += [a.name for a in n.names] + ([n.module] if isinstance(n, ast.ImportFrom) and n.module else [])
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings:
            out.append(n.value)
    return out


def _banned_reference(ref: str) -> bool:
    """The non-commercial aligner (MMS_FA, forced_align) or the scripts tree."""
    low = ref.lower()
    return "mms_fa" in low or "forced_align" in low or low == "scripts" or low.startswith("scripts.")


def test_the_worker_never_references_the_non_commercial_aligner_or_the_scripts_tree(tmp_path):
    files = [p for p in _PKG.rglob("*.py") if "out" not in p.relative_to(_PKG).parts[:1]]
    assert len(files) >= 5
    bad = [(f.name, ref) for f in files for ref in _code_references(f) if _banned_reference(ref)]
    assert bad == [], bad
    # Anti-vacuity, in pytest's own tmp_path — never the shared checkout, where a probe file is seen by
    # every other session's scan and `git status`, and survives a killed run. The scanner sees a real
    # reference when there is one and the predicate flags EACH banned shape (the aligner by name, the
    # aligner call, the scripts tree by `from` and by dotted import); a docstring that only NAMES them
    # does not count.
    probe = tmp_path / "_mms_probe.py"
    probe.write_text("from torchaudio.pipelines import MMS_FA\n"
                     "from scripts import align_journey_audio\n"
                     "import scripts.clone_learn_audio\n"
                     "torchaudio.functional.forced_align(emission, tokens)\n", encoding="utf-8")
    refs = _code_references(probe)
    assert "MMS_FA" in refs
    assert sorted(r for r in refs if _banned_reference(r)) == sorted(
        ["MMS_FA", "scripts", "scripts.clone_learn_audio", "forced_align"])
    named_only = tmp_path / "_named_only.py"
    named_only.write_text('"""MMS_FA, forced_align and scripts.x are only named here."""\n', encoding="utf-8")
    assert not [r for r in _code_references(named_only) if _banned_reference(r)]


# ── review fixes (2026-09-26, M9) ─────────────────────────────────────────────


@pytest.mark.parametrize("base", [1.0, 1.0375, 10.3025, 2.0005, 7.1235, 123.4565])
def test_a_crowded_table_never_rounds_a_word_to_zero_length(base):
    """Kokoro times sit on a 0.5 ms grid, so a float 1 ms sliver rounded to 3 decimals could
    tie to s == e; the pass now works in whole milliseconds."""
    words = [tm.Word(f"w{i}", base, base, 0) for i in range(40)]
    table = tm.as_table(tm.enforce_order(words, total=base))
    sch.validate_audio_words(table, duration_seconds=table[-1]["e"])
    assert all(w["e"] > w["s"] for w in table)


def test_an_untimed_last_word_keeps_the_rest_of_its_line():
    """Kokoro 0.9.4 leaves a line's last words untimed after a phoneme-less token (" - ")."""
    tokens = _toks(("Profit", " ", 0.2, 0.6), ("-", " ", None, None), ("not", " ", 0.7, 0.9),
                   ("revenue", " ", 0.9, 1.4), ("-", " ", None, None), ("matters", "", None, None),
                   (".", "", None, None))
    timed, exact = tm.align_line("Profit - not revenue - matters.", tokens, 2.4)
    assert exact
    last = timed[-1]
    assert last[0] == "matters." and last[2] == pytest.approx(2.4) and last[2] - last[1] > 0.5


def test_widths_are_measured_at_the_em_libass_draws():
    """libass sizes Inter so ascent+descent = Fontsize (1.21 em): the drawn em is ~0.83×."""
    ratio = cap.font_em_ratio(_FONT)
    assert ratio == pytest.approx(2048 / (1984 + 494), rel=1e-6)
    m = cap.font_measurer(_FONT)
    from PIL import ImageFont

    at_fontsize = ImageFont.truetype(_FONT, cap.FONT_SIZE).getlength("Every day he offers")
    assert m("Every day he offers") == pytest.approx(at_fontsize * ratio, rel=0.03)


@pytest.mark.parametrize("text, groups", [
    ("Call it “luck.” It is not.", ["Call it “luck.”", "It is not."]),
    ("Is it risky? No. It is simple.", ["Is it risky?", "No.", "It is simple."]),
    ("Meet Mr. Market in the U.S. today.", None),
])
def test_sentence_ends_behind_quotes_and_short_answers_end_a_phrase(text, groups):
    got = [" ".join(w["w"] for w in g) for g in cap.phrases(_timed(text), cap.font_measurer(_FONT))]
    if groups is not None:
        assert got == groups, got
    else:
        assert not any(g.endswith("Mr.") or g.endswith("U.S.") for g in got), got


# ── LIVE-CAP-1 (2026-10-20): a figure is never captioned apart from the word it is read with ──────────
# The company_stakes hook "Amazon invested $50 billion in OpenAI." is 1095 px as one phrase (the safe width
# is 920), and the cut fell after "$50": "Amazon invested $50" was the caption on the 500 ms platform cover.


_REAL_NEWS_LINES = [   # narrated by the 2026-10-20 live renders (company_stakes, earnings, money_map, insider_buys)
    "Amazon invested $50 billion in OpenAI.",
    "Eli Lilly invested $35 million in Scribe Therapeutics.",
    "Microsoft invested $11.9 billion in OpenAI Group PBC.",
    "Berkshire Hathaway's Berkadia Commercial Mortgage stake had a carrying value of $461 million.",
    "Revenue was $12.4 billion, against an analyst estimate of $11.4 billion.",
    "Revenue was $2.7 billion, against an analyst estimate of $2.6 billion.",
    "Alcoa reported $1.82 a share on the analysts' basis; the estimate was $1.51.",
    "Travelers reported $9.18 a share on the analysts' basis; the estimate was $7.39.",
    "Amazon reported revenue of $716.9 billion in fiscal 2025.",
    "They report 4 purchases, about 5.3 million shares in total, for $25.1 million.",
]


def _groups(text: str, measure=None) -> List[str]:
    return [" ".join(w["w"] for w in g) for g in cap.phrases(_timed(text), measure or cap.font_measurer(_FONT))]


@pytest.mark.parametrize("text, groups", [
    # news-v30 (2026-12-10): the caption box is 800 px (x 80-880, clear of the platforms' button rail) — shorter phrases
    ("Amazon invested $50 billion in OpenAI.", ["Amazon invested", "$50 billion", "in OpenAI."]),
    ("Eli Lilly invested $35 million in Scribe Therapeutics.",
     ["Eli Lilly invested", "$35 million in Scribe", "Therapeutics."]),
])
def test_the_stakes_hooks_keep_their_figure_with_its_scale_word(text, groups):
    got = _groups(text)
    assert got == groups, got
    m = cap.font_measurer(_FONT)
    assert all(m(g) <= cap.SAFE_WIDTH for g in got)                  # still one line each, never shrunk


@pytest.mark.parametrize("text", _REAL_NEWS_LINES)
def test_no_real_news_line_strands_a_figure_from_its_scale_word(text):
    words = _timed(text)
    pos = 0
    for group in cap.phrases(words, cap.font_measurer(_FONT)):
        pos += len(group)
        assert not (pos < len(words) and cap._binds_forward(group[-1], words[pos:pos + 2])), (text, group)
    assert " ".join(_groups(text)) == text                            # every word, in order, once


@pytest.mark.parametrize("figure, following, binds", [
    ("$50", ["billion"], True), ("$11.9", ["billion"], True), ("12", ["percent."], True),
    ("5.3", ["million", "shares"], True), ("1,000", ["thousand"], True), ("€3", ["million"], True),
    ("£2.5", ["Trillion"], True), ("$9.18", ["a", "share"], True), ("$9.18", ["per", "share,"], True),
    ("$4.10", ["per-share"], True), ("$50", ["billion-dollar"], True), ("“$50", ["billion”"], True),
    ("$50", ["shares"], False), ("1,000,000", ["shares"], False), ("$9.18", ["a", "day"], False),
    ("$9.18", ["a"], False), ("10%", ["of"], False), ("$50,", ["billion"], False),      # a clause mark ends it
    ("$50.", ["Billion"], False), ("fifty", ["billion"], False), ("2025.", ["Revenue"], False),
    ("$", ["billion"], False), ("50", [], False),
])
def test_what_a_figure_is_read_with(figure, following, binds):
    word = {"w": figure, "s": 0.0, "e": 0.2, "line": 0}
    assert cap._binds_forward(word, [{"w": f, "s": 0.0, "e": 0.2, "line": 0} for f in following]) is binds


def test_a_figure_alone_before_its_scale_word_is_kept_whole_even_past_the_safe_width():
    """The width edge: when even "<figure> <scale word>" is wider than the frame, the two stay ONE phrase
    (shrunk horizontally, like one long word) — never "$12.4" on its own; the word before it may be left as a
    phrase of one."""
    wide = {"$12.4", "billion"}

    def measure(text: str) -> float:                    # any phrase holding both words overflows
        return 2000.0 if wide <= set(text.split()) else 100.0 * len(text.split())

    assert _groups("Revenue was $12.4 billion today.", measure) == ["Revenue was", "$12.4 billion", "today."]
    assert _groups("$12.4 billion today.", measure) == ["$12.4 billion", "today."]
    evs = cap.events(_timed("$12.4 billion today."), measure)
    assert "\\fscx" in evs[0].text and "$12.4" in evs[0].text and "billion" in evs[0].text


def test_the_figure_carry_takes_the_function_word_before_it_but_keeps_the_two_word_floor():
    """"…revenue of | $716.9 billion": the figure is carried, and a function word before it only while the
    phrase it leaves keeps two words (the drop-1 rule); a figure no scale word follows splits as before."""
    def at(n):                                           # overflow at the n-th word, whatever it is
        return lambda text: 1000.0 if len(text.split()) >= n else 10.0

    assert _groups("Amazon reported revenue of $716.9 billion", at(6)) == [
        "Amazon reported revenue", "of $716.9 billion"]
    assert _groups("Revenue of $716.9 billion", at(4)) == ["Revenue of", "$716.9 billion"]
    assert _groups("They bought 1,000,000 shares in total", at(4)) == ["They bought 1,000,000", "shares in total"]


def test_a_figure_ending_a_narrated_line_is_never_carried_toward_the_next_line():
    """Phrases never cross a narrated line, so the words that make a figure's pair are looked for on ITS line
    only: "a" ending line 0 does not pair with "share" opening line 1 (carrying "$9.18" could not reunite
    them anyway — it would only reshuffle line 0)."""
    def measure(text: str) -> float:                    # "$9.18" and "a" together overflow
        return 2000.0 if {"$9.18", "a"} <= set(text.split()) else 10.0

    words = _timed("It costs $9.18 a") + [dict(w, s=w["s"] + 2.0, e=w["e"] + 2.0) for w in _timed("share today.", 1)]
    got = [" ".join(w["w"] for w in g) for g in cap.phrases(words, measure)]
    assert got == ["It costs $9.18", "a", "share today."], got


def test_quantized_events_never_overlap_or_collapse():
    evs = [cap.Event(0.40, 0.41, "a"), cap.Event(0.40, 0.90, "b"), cap.Event(2.875, 2.885, "c"),
           cap.Event(2.88, 3.2, "d")]
    q = cap.quantize(evs)
    assert all(e.end > e.start for e in q)
    for a, b in zip(q, q[1:]):
        assert a.end <= b.start
    text = cap.build_ass([{"w": "calm,", "s": 0.0, "e": 0.004, "line": 0},
                          {"w": "then", "s": 0.004, "e": 0.3, "line": 0}])
    for ln in [x for x in text.splitlines() if x.startswith("Dialogue:")]:
        start, end = ln.split(",")[1:3]
        assert start != end, ln


# ── news-v26 (owner decisions 2026-11-28): the planned narration and the store line ──────────────────────────────────
#
# "AI only read "Download Caydex on the App Store" only": the store line is narrated LAST, over the end card. It never
# costs a day that fits without it and never speeds a narration up more than today would (DESIGN_REVIEW_2 M5): with the
# line → the SAME audio cut before the line on exact sample counts (DESIGN_REVIEW_1 R1-5) → a faster re-synthesis with
# the line at today's speed choice → its cut. What is narrated is planned by `cards.narration_plan` (R1-3 / R1-4).

_STORE = "Download Caydex on the App Store."


def _wav_runner(line_seconds, calls=None):
    """A runner writing a REAL 24 kHz mono WAV: line i is `line_seconds(speed, i)` of samples valued i + 1, the
    pauses zeros — and reporting each line's timings, as the Kokoro child does."""
    calls = [] if calls is None else calls

    def run(lines, *, voice, speed, out_dir, heartbeat=None, timeout=None):
        calls.append((list(lines), speed, timeout))
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        pause = b"\x00\x00" * int(tm.LINE_PAUSE_SECONDS * tm.SAMPLE_RATE)
        pcm, per_line = b"", []
        for i, line in enumerate(lines):
            n = int(round(line_seconds(speed, i) * tm.SAMPLE_RATE))
            pcm += (i + 1).to_bytes(2, "little") * n + (pause if i + 1 < len(lines) else b"")
            d = n / tm.SAMPLE_RATE
            per_line.append((tuple(tm.proportional(line.split(), 0.0, d)), d))
        path = out_dir / "narration.wav"
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(tm.SAMPLE_RATE)
            w.writeframes(pcm)
        words = tm.as_table(tm.assemble(list(lines), [(list(t), d) for t, d in per_line]))
        return vc.Narration(path, words, len(pcm) / 2 / tm.SAMPLE_RATE, speed, len(lines), lines=tuple(lines),
                            per_line=tuple(per_line))
    return run, calls


def test_news_v26_the_pipeline_version_and_the_reuse_identity():
    assert vc.PIPELINE_VERSION == "kokoro-0.9.4+misaki-0.9.4/aac160k-48k/v3"
    assert vc.script_sha256(SCRIPT) == vc.script_sha256(SCRIPT, tm.narrated_lines(SCRIPT))   # today's digest
    assert vc.script_sha256(SCRIPT, [*tm.narrated_lines(SCRIPT), _STORE]) != vc.script_sha256(SCRIPT)
    assert vc.worst_case_seconds(120.0) == (vc.NARRATION_PLAN_SECONDS + vc.VOICE_TIMEOUT_SECONDS
                                            + vc.ENCODE_TIMEOUT_SECONDS + vc.PROBE_TIMEOUT_SECONDS + 120.0)


def test_news_v26_the_store_line_fits_by_the_end_cards_own_rule(tmp_path):
    run, _ = _wav_runner(lambda speed, i: 2.0)
    n = run(["One two three.", "Four five six.", _STORE], voice="v", speed=1.0, out_dir=tmp_path)
    e = min(w["s"] for w in n.words if w["line"] == 2)
    total = n.duration + max(1.5, vc.DISCLAIMER_CARD_SECONDS - (n.duration - e))
    assert vc.store_line_fits(n, total) and not vc.store_line_fits(n, total - 0.01)
    assert not vc.store_line_fits(vc.Narration(tmp_path / "x.wav", [], 3.0, 1.0, 0), 75.0)


def test_news_v26_the_cut_drops_exactly_the_store_lines_samples(tmp_path):
    run, _ = _wav_runner(lambda speed, i: 1.5 + 0.25 * i)
    lines = ["Trillion Club: Alphabet's portfolio.", "Qualcomm: a new holding of 3 million shares.", _STORE]
    full = run(lines, voice="v", speed=1.0, out_dir=tmp_path / "full")
    cut = vc.cut_store_line(full, tmp_path / "cut")
    only, _ = _wav_runner(lambda speed, i: 1.5 + 0.25 * i)
    content = only(lines[:-1], voice="v", speed=1.0, out_dir=tmp_path / "content")
    with wave.open(str(cut.wav_path), "rb") as a, wave.open(str(content.wav_path), "rb") as b:
        assert a.getparams() == b.getparams()
        assert a.readframes(a.getnframes()) == b.readframes(b.getnframes())   # today's narration, sample for sample
    assert cut.words == content.words and cut.duration == content.duration and cut.lines == tuple(lines[:-1])
    assert all(w["line"] < 2 for w in cut.words) and cut.words[-1]["e"] <= cut.duration
    again = vc.cut_store_line(full, tmp_path / "cut2")
    assert again.wav_path.read_bytes() == cut.wav_path.read_bytes()            # deterministic
    # a runner that reports no per-line timings cannot be cut (the caller re-synthesises instead)
    assert vc.cut_store_line(vc.Narration(full.wav_path, full.words, full.duration, 1.0, 3), tmp_path / "x") is None


def _fit(run, content, max_seconds, tmp_path, **kw):
    return vc.synthesize_with_store_line(content, _STORE, voice="v", speed=1.0, workdir=tmp_path, heartbeat=None,
                                         max_seconds=max_seconds, runner=run, **kw)


def test_news_v26_the_store_line_is_kept_when_the_video_fits(tmp_path):
    run, calls = _wav_runner(lambda speed, i: 2.0 / speed)
    n, spoke = _fit(run, ["One two three.", "Four five six."], 75.0, tmp_path)
    assert spoke and n.lines[-1] == _STORE and [c[1] for c in calls] == [1.0]


def test_news_v26_the_store_line_is_cut_before_anything_is_sped_up(tmp_path, caplog):
    """Content 2 × 30 s fits today's 71 s; with the line it would not: the line is CUT (no second synthesis, never a
    faster narration) — the owner has pushed back on narration pace before."""
    run, calls = _wav_runner(lambda speed, i: (30.0 if i < 2 else 3.0) / speed)
    with caplog.at_level("WARNING", logger="marketing.voice"):
        n, spoke = _fit(run, ["One two three.", "Four five six."], 64.5, tmp_path)   # 65.06 s with the line
    assert not spoke and n.lines == ("One two three.", "Four five six.") and [c[1] for c in calls] == [1.0]
    assert n.duration == pytest.approx(60.0 + tm.LINE_PAUSE_SECONDS, abs=1e-4)
    assert any("store line was left out" in r.getMessage() for r in caplog.records)


def test_news_v26_a_content_that_needs_speed_is_sped_up_exactly_as_today_with_the_line_kept_if_it_fits(tmp_path):
    content = ["One two three.", "Four five six."]
    base = lambda speed, i: (36.0 if i < 2 else 1.0) / speed        # noqa: E731 — 72.28 s of content at 1.0
    run, calls = _wav_runner(base)
    n, spoke = _fit(run, content, 75.0, tmp_path / "a")
    # today's choice for the same content: synthesize_fitting re-synthesises at exactly this speed
    today_run, today_calls = _wav_runner(base)
    today = vc.synthesize_fitting(content, voice="v", speed=1.0, workdir=tmp_path / "b", heartbeat=None,
                                  budget=75.0 - vc.DISCLAIMER_CARD_SECONDS, runner=today_run)
    assert [c[1] for c in calls] == [1.0, today_calls[1][1]] and today.speed == calls[1][1]
    assert spoke and n.speed == today.speed and calls[1][0] == [*content, _STORE]


def test_news_v26_the_faster_narration_drops_the_line_when_only_the_content_fits(tmp_path):
    content = ["One two three.", "Four five six."]
    # the store line is long only at speed (a 4.5 s line at the faster speed pushes the video past 75 s)
    run, calls = _wav_runner(lambda speed, i: (36.0 / speed) if i < 2 else 6.0)
    n, spoke = _fit(run, content, 75.0, tmp_path)
    assert not spoke and n.lines == tuple(content) and len(calls) == 2 and calls[1][1] > 1.0
    assert n.duration <= 75.0 - vc.DISCLAIMER_CARD_SECONDS


def test_news_v26_a_narration_too_long_even_without_the_line_is_too_long(tmp_path):
    run, calls = _wav_runner(lambda speed, i: 50.0)                 # never faster: too long at any speed
    with pytest.raises(vc.NarrationTooLong):
        _fit(run, ["One two three.", "Four five six."], 75.0, tmp_path)
    assert len(calls) == 2


def test_news_v26_a_runner_without_line_timings_re_synthesises_the_content_instead_of_cutting(tmp_path):
    calls = []

    def run(lines, *, voice, speed, out_dir, heartbeat=None, timeout=None):
        calls.append(list(lines))
        per_line = [(tm.proportional(line.split(), 0.0, 30.0), 30.0) for line in lines]
        return vc.Narration(Path(out_dir) / "n.wav", tm.as_table(tm.assemble(lines, per_line)),
                            30.0 * len(lines) + 0.28 * (len(lines) - 1), speed, len(lines))

    n, spoke = _fit(run, ["One two three.", "Four five six."], 67.0, tmp_path)
    assert not spoke and calls == [["One two three.", "Four five six.", _STORE], ["One two three.", "Four five six."]]


def test_news_v26_the_stage_narrates_the_plan_and_says_what_it_spoke():
    """A 13F build-up day, live: the stage narrates the build-up block's lines then the store line, keys reuse on
    them, records what it spoke — and the SERVER's own narration check accepts the words (run_service)."""
    import test_marketing_cards as TC
    from app.services.marketing import news_templates as T

    fonts = str(_PKG / "assets" / "fonts")
    script = dict(TC._f13_readback(), outlets=["tiktok"])
    api, (run, calls) = _Api(), _runner([20.0])
    out = vc.stage_voice(api, {"id": "run-1"}, {"script": script, "fonts_dir": fonts}, skip=_Skip,
                         uploader=lambda *a, **k: None, hasher=lambda b: "f" * 64, runner=run,
                         encoder=lambda wav, o: (b"m4a", 25.0))
    assert out == {"voice_asset_id": "audio-1"}
    (reg,) = [f for k, f in api.calls if k == "register"]
    md = reg["metadata"]
    block = script["build_up"]
    lines = [block["hook"], *block["video_script"], _STORE]
    assert md["script_sha256"] == vc.script_sha256(script, lines) != vc.script_sha256(script)
    assert md["narrated_build_up"] is True and md["narrated_store_line"] is True and md["lines"] == 5
    # never the VIDEO's declaration keys: the server refuses build_up / end_line on an audio asset
    assert not {"build_up", "end_line", "build_up_fallback"} & set(md)
    output = T.compose(TC._alphabet_record(), run_date=TC._V26_DAY, store_state="live", allow_x_url=False)
    output.update(video_features=["build_up", "short_end"], end_card=TC.post_copy.end_card(TC._V26_DAY, "live"))
    got = [w for e in md["words"] for w in mrs.spoken_words(e["w"])]
    assert mrs.match_narration(output, got, TC._V26_DAY) == ("build_up", True)
    sch.AssetRegisterRequest(kind="audio", ext="m4a", sha256="f" * 64, bytes=3, duration_seconds=25.0, metadata=md)
    # a day without either feature registers today's metadata, key for key
    api, (run, _c) = _Api(), _runner([3.0])
    _stage(api, run)
    (reg,) = [f for k, f in api.calls if k == "register"]
    assert not {"narrated_build_up", "narrated_store_line"} & set(reg["metadata"])


def test_news_v26_a_stage_without_a_font_never_narrates_the_build_up():
    import test_marketing_cards as TC

    script = dict(TC._f13_readback(), outlets=["tiktok"])
    api, (run, calls) = _Api(), _runner([20.0])
    vc.stage_voice(api, {"id": "run-1"}, {"script": script}, skip=_Skip, uploader=lambda *a, **k: None,
                   hasher=lambda b: "f" * 64, runner=run, encoder=lambda wav, o: (b"m4a", 25.0))
    (reg,) = [f for k, f in api.calls if k == "register"]
    assert reg["metadata"]["narrated_build_up"] is False and reg["metadata"]["narrated_store_line"] is True
    words = [e["w"] for e in reg["metadata"]["words"]]
    assert words[:3] == script["hook"].split()[:3]                       # today's hook, not the block's


# ── 2026-12-05: the voice's SHAPE (owner: "do first 2 second fix", "sound effects yes") ─────────────────────────────


def _wav(path: Path, samples, rate: int = tm.SAMPLE_RATE) -> None:
    import array as _array
    import wave as _wave

    with _wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(_array.array("h", samples).tobytes())


def _read(path: Path):
    import array as _array
    import wave as _wave

    with _wave.open(str(path), "rb") as w:
        return _array.array("h", w.readframes(w.getnframes())), w.getframerate()


def test_the_lead_cut_keeps_a_breath_before_the_first_sound_and_never_cuts_a_word():
    rate = 1000
    quiet = [0] * 400 + [50] * 10                         # under LEAD_SILENCE_LEVEL (327): still silence
    loud = [3000] * 100
    keep = int(vc.LEAD_KEEP_SECONDS * rate)
    assert vc.lead_cut(quiet + loud, rate, None) == 410 - keep
    assert vc.lead_cut(quiet + loud, rate, 0.30) == int((0.30 - vc.LEAD_KEEP_SECONDS) * rate)   # the word wins
    assert vc.lead_cut(quiet + loud, rate, 0.01) == 0
    assert vc.lead_cut([0] * 500, rate, 0.2) == 0                                  # no sound: nothing cut
    assert vc.lead_cut(loud, rate, 0.0) == 0
    assert vc.lead_cut([0] * 20 + loud, rate, None) == 0                           # inside the kept breath


def test_the_peak_gain_raises_to_the_peak_by_at_most_max_gain_and_never_lowers():
    target = 10 ** (vc.PEAK_DBFS / 20) * 32767
    assert vc.peak_gain([1000, -10000]) == pytest.approx(target / 10000)
    assert vc.peak_gain([10, -20]) == pytest.approx(10 ** (vc.MAX_GAIN_DB / 20))
    assert vc.peak_gain([32767]) == 1.0 and vc.peak_gain([]) == 1.0 and vc.peak_gain([0, 0]) == 1.0


def _shaped(tmp_path, shape):
    rate = tm.SAMPLE_RATE
    lead = int(0.4 * rate)
    sound = [(4000 if (i // 40) % 2 else -4000) for i in range(int(0.6 * rate))]
    _wav(tmp_path / "n.wav", [0] * lead + sound + [0] * int(0.28 * rate) + sound)
    words = [{"w": "Meet", "s": 0.42, "e": 0.7, "line": 0}, {"w": "him.", "s": 0.7, "e": 1.0, "line": 0},
             {"w": "Now.", "s": 1.28, "e": 1.88, "line": 1}]
    per_line = (((("Meet", 0.42, 0.7), ("him.", 0.7, 1.0)), 1.0), ((("Now.", 0.0, 0.6),), 0.6))
    n = vc.Narration(tmp_path / "n.wav", words, 1.88, 1.0, 2, lines=("Meet him.", "Now."), per_line=per_line)
    return vc.shape_narration(n, shape), lead


def test_trimming_moves_every_word_and_the_first_line_back_by_the_cut(tmp_path):
    out, lead = _shaped(tmp_path, "trim")
    cut = (lead - int(vc.LEAD_KEEP_SECONDS * tm.SAMPLE_RATE)) / tm.SAMPLE_RATE
    assert out.duration == pytest.approx(1.88 - cut, abs=1e-4)
    assert [w["s"] for w in out.words] == [round(0.42 - cut, 3), round(0.7 - cut, 3), round(1.28 - cut, 3)]
    assert out.words[0]["s"] == pytest.approx(vc.LEAD_KEEP_SECONDS + 0.02, abs=0.002)
    assert out.per_line[0][1] == pytest.approx(1.0 - cut) and out.per_line[1] == ((("Now.", 0.0, 0.6),), 0.6)
    pcm, rate = _read(tmp_path / "n.wav")
    assert rate == tm.SAMPLE_RATE and len(pcm) == round(out.duration * rate)
    assert max(abs(v) for v in pcm) == 4000                                       # trim only: no gain
    sch.validate_audio_words(out.words, duration_seconds=out.duration)


def test_the_peak_shape_scales_the_samples_and_keeps_the_timings(tmp_path):
    out, _lead = _shaped(tmp_path, "peak")
    pcm, _ = _read(tmp_path / "n.wav")
    assert max(abs(v) for v in pcm) == round(4000 * vc.peak_gain([4000]))
    assert out.words[0]["s"] == 0.42 and out.duration == pytest.approx(1.88, abs=1e-4)


def test_no_shape_is_the_narration_untouched(tmp_path):
    rate = tm.SAMPLE_RATE
    _wav(tmp_path / "n.wav", [0] * rate)
    before = (tmp_path / "n.wav").read_bytes()
    n = vc.Narration(tmp_path / "n.wav", [{"w": "a", "s": 0.4, "e": 0.9, "line": 0}], 1.0, 1.0, 1)
    assert vc.shape_narration(n, "") is n and (tmp_path / "n.wav").read_bytes() == before
    assert vc.voice_shape(()) == "" and vc.voice_shape(("push_in", "short_end")) == ""
    assert vc.voice_shape(("entrance",)) == "trim" and vc.voice_shape(("sfx",)) == "peak"
    assert vc.voice_shape(("sfx", "entrance", "hook_card")) == "trim+peak"


def test_a_shaped_narration_is_reused_only_for_the_same_shape():
    md = {"script_sha256": "s", "pipeline_version": vc.PIPELINE_VERSION, "voice": "v", "words": [{"w": "a"}]}
    plain = {"assets": [{"id": "a1", "kind": "audio", "status": "ready", "metadata": md}]}
    shaped_md = {**md, "pipeline_version": vc.pipeline_version_for("trim"), "voice_shape": "trim"}
    shaped = {"assets": [{"id": "a2", "kind": "audio", "status": "ready", "metadata": shaped_md}]}
    assert vc._reusable(plain, "s", "v") == "a1" and vc._reusable(plain, "s", "v", "trim") is None
    assert vc._reusable(shaped, "s", "v", "trim") == "a2" and vc._reusable(shaped, "s", "v") is None
    assert vc._reusable(shaped, "s", "v", "trim+peak") is None
    # review 2026-12-05: a worker from before the shapes compares PIPELINE_VERSION alone — it must never match a
    # shaped narration (its re-claim renders today's video, with today's audio)
    assert vc.pipeline_version_for("") == vc.PIPELINE_VERSION
    assert shaped_md["pipeline_version"] != vc.PIPELINE_VERSION
    assert vc.pipeline_version_for("trim+peak") == vc.PIPELINE_VERSION + "/trim+peak"


def test_the_stage_shapes_a_run_that_froze_the_entrance_and_the_sfx(tmp_path):
    """The stage reads the run's frozen features (cards' ONE reader): `entrance` trims, `sfx` raises — and says so on
    the asset (`voice_shape`), which the server accepts."""
    rate = tm.SAMPLE_RATE

    def run(lines, *, voice, speed, out_dir, heartbeat=None, timeout=None):
        sound = [3000] * int(0.5 * rate)
        _wav(Path(out_dir) / "n.wav", [0] * int(0.4 * rate) + sound)
        per_line = [(tm.proportional(line.split(), 0.4, 0.9), 0.9) for line in lines[:1]]
        words = tm.as_table(tm.assemble(lines[:1], per_line))
        return vc.Narration(Path(out_dir) / "n.wav", words, 0.9, speed, 1)

    api = _Api()
    script = {**SCRIPT, "video_features": ["entrance", "sfx"]}
    vc.stage_voice(api, {"id": "run-1"}, {"script": script}, skip=_Skip, uploader=lambda *a, **k: None,
                   hasher=lambda b: "f" * 64, runner=run, encoder=lambda wav, out: (b"m4a", 0.55))
    (reg,) = [f for k, f in api.calls if k == "register"]
    md = reg["metadata"]
    assert md["voice_shape"] == "trim+peak" and md["pipeline_version"] == vc.PIPELINE_VERSION + "/trim+peak"
    assert md["words"][0]["s"] == pytest.approx(vc.LEAD_KEEP_SECONDS, abs=0.002)
    sch.AssetRegisterRequest(kind="audio", ext="m4a", sha256="f" * 64, bytes=3, duration_seconds=0.55, metadata=md)
    # a run without them: the v2 narration, no shape key
    api2 = _Api()
    vc.stage_voice(api2, {"id": "run-1"}, {"script": SCRIPT}, skip=_Skip, uploader=lambda *a, **k: None,
                   hasher=lambda b: "f" * 64, runner=run, encoder=lambda wav, out: (b"m4a", 0.9))
    (reg2,) = [f for k, f in api2.calls if k == "register"]
    assert "voice_shape" not in reg2["metadata"] and reg2["metadata"]["words"][0]["s"] == pytest.approx(0.4)
    assert reg2["metadata"]["pipeline_version"] == vc.PIPELINE_VERSION        # v2's audio, byte for byte


# ── 2026-12-10: the build-up's 3.8 s floor per card (owner: "Floor of 3.8 s per card (Recommended)") ───────────────


def _first_starts(narration) -> dict:
    out: dict = {}
    for w in narration.words:
        out.setdefault(w["line"], w["s"])
    return out


def test_pace_holds_every_short_card_line_to_the_floor_and_leaves_the_rest_alone(tmp_path):
    # the hook (2.5 s), card lines of 1.2 / 4.0 / 1.0 s, the store line
    secs = [2.5, 1.2, 4.0, 1.0, 1.8]
    run, _ = _wav_runner(lambda speed, i: secs[i])
    lines = ["Hook line here now.", "Acme: $1.3 million.", "Bigco: a long line of words here.", "Zed: $640,000.",
             _STORE]
    n = run(lines, voice="v", speed=1.0, out_dir=tmp_path / "n")
    paced = vc.pace_build_up(n, content_lines=4, spoke_store_line=True, max_seconds=75.0, out_dir=tmp_path / "p")
    s0, s1 = _first_starts(n), _first_starts(paced)
    # the hook is never stretched: line 1 starts where it did
    assert s1[1] == s0[1]
    # card 1 opens at 0 beside the hook (video.build_up_timeline): hook 2.5 + 0.28 + 1.2 + 0.28 > 3.8 — no pause added
    # (review 2026-12-10: measured from its line's first word it was padded for nothing)
    assert s1[2] == s0[2]
    for i in (2, 3):
        assert s1[i + 1] - s1[i] >= vc.MIN_CARD_SECONDS - 0.002, (i, s1)
    # a long card line (4.0 s) keeps today's pause
    assert abs((s1[3] - s1[2]) - (s0[3] - s0[2])) < 0.002
    # every word's audio is moved, never cut: the WAV holds the same non-silent samples, in order
    with wave.open(str(n.wav_path), "rb") as a, wave.open(str(paced.wav_path), "rb") as b:
        x, y = a.readframes(a.getnframes()), b.readframes(b.getnframes())
    nz = lambda pcm: [pcm[k:k + 2] for k in range(0, len(pcm), 2) if pcm[k:k + 2] != b"\x00\x00"]
    assert nz(x) == nz(y) and len(y) > len(x)
    assert abs(paced.duration - len(y) / 2 / tm.SAMPLE_RATE) < 1e-9 and paced.words[-1]["e"] <= paced.duration
    # deterministic
    again = vc.pace_build_up(n, content_lines=4, spoke_store_line=True, max_seconds=75.0, out_dir=tmp_path / "q")
    assert again.wav_path.read_bytes() == paced.wav_path.read_bytes() and again.words == paced.words


def test_pace_changes_nothing_when_every_card_line_is_long_enough(tmp_path):
    run, _ = _wav_runner(lambda speed, i: 4.0)
    n = run(["Hook.", "Acme: one.", "Bigco: two.", _STORE], voice="v", speed=1.0, out_dir=tmp_path / "n")
    assert vc.pace_build_up(n, content_lines=3, spoke_store_line=True, max_seconds=75.0, out_dir=tmp_path / "p") is n


def test_pace_holds_card_one_from_zero_and_the_last_card_to_the_end_when_no_store_line_follows(tmp_path):
    """Review 2026-12-10: card 1 is on screen from 0 (beside the hook) to line 2's first word; with no store line the
    LAST card runs from its first word to D, where the end card starts — both held to the floor, the last one by a
    silent tail (D moves), never by stretching a word."""
    run, _ = _wav_runner(lambda speed, i: 1.0)
    n = run(["Hook.", "Acme: one.", "Bigco: two."], voice="v", speed=1.0, out_dir=tmp_path / "n")
    paced = vc.pace_build_up(n, content_lines=3, spoke_store_line=False, max_seconds=75.0, out_dir=tmp_path / "p")
    s = _first_starts(paced)
    assert s[2] >= vc.MIN_CARD_SECONDS - 0.002                     # card 1: 0 → line 2's first word
    assert paced.duration - s[2] >= vc.MIN_CARD_SECONDS - 0.002   # the last card: its first word → D
    assert paced.words[-1]["e"] <= paced.duration
    assert paced.duration < s[2] + vc.MIN_CARD_SECONDS + 0.05     # held, not more
    with wave.open(str(n.wav_path), "rb") as a, wave.open(str(paced.wav_path), "rb") as b:
        x, y = a.readframes(a.getnframes()), b.readframes(b.getnframes())
    assert y.endswith(b"\x00\x00" * int(0.5 * tm.SAMPLE_RATE))  # the hold is silence after the last word
    # with the store line after it, the last card is ended by the store line's first word instead
    n2 = run(["Hook.", "Acme: one.", "Bigco: two.", _STORE], voice="v", speed=1.0, out_dir=tmp_path / "n2")
    p2 = vc.pace_build_up(n2, content_lines=3, spoke_store_line=True, max_seconds=75.0, out_dir=tmp_path / "p2")
    s2 = _first_starts(p2)
    assert s2[3] - s2[2] >= vc.MIN_CARD_SECONDS - 0.002 and s2[2] >= vc.MIN_CARD_SECONDS - 0.002


def test_pace_shrinks_or_skips_rather_than_run_past_the_video_budget(tmp_path, caplog):
    run, _ = _wav_runner(lambda speed, i: 1.0)
    n = run(["Hook.", "Acme: one.", "Bigco: two.", "Cee: three.", _STORE], voice="v", speed=1.0, out_dir=tmp_path / "n")
    # a budget that holds the narration but not the full floor: halved until it fits
    full = vc.pace_build_up(n, content_lines=4, spoke_store_line=True, max_seconds=75.0, out_dir=tmp_path / "f")
    tight = vc.pace_build_up(n, content_lines=4, spoke_store_line=True, max_seconds=full.duration + 1.0,
                             out_dir=tmp_path / "t")
    assert n.duration < tight.duration < full.duration and vc.store_line_fits(tight, full.duration + 1.0)
    # no room at all: today's narration, a WARNING
    with caplog.at_level("WARNING", logger="marketing.voice"):
        same = vc.pace_build_up(n, content_lines=4, spoke_store_line=True, max_seconds=n.duration + 1.6,
                                out_dir=tmp_path / "s")
    assert same is n and "pacing skipped" in caplog.text
    # no per-line timings: today's narration
    bare = vc.Narration(n.wav_path, n.words, n.duration, 1.0, 5)
    assert vc.pace_build_up(bare, content_lines=4, spoke_store_line=True, max_seconds=75.0,
                            out_dir=tmp_path / "b") is bare


def test_assemble_without_pauses_is_todays_table():
    timed = [([("a", 0.1, 0.4), ("b", 0.5, 0.9)], 1.0), ([("c", 0.0, 0.3)], 0.5)]
    assert tm.assemble(["a b", "c"], timed) == tm.assemble(["a b", "c"], timed, pauses=[tm.LINE_PAUSE_SECONDS] * 2)
    wide = tm.assemble(["a b", "c"], timed, pauses=[2.0, 0.0])
    assert abs(wide[2].s - 3.0) < 1e-3


def test_the_voice_stage_paces_only_a_build_up_narration():
    src = (Path(vc.__file__)).read_text(encoding="utf-8")
    stage = src[src.index("def stage_voice"):]
    body = "\n".join(l for l in stage.splitlines() if not l.strip().startswith("#"))
    assert "if plan.build_up:\n                narration = pace_build_up(" in body
    # never on the animated narration: pacing sits in the today's-narration branch only
    assert body.index("pace_build_up(") > body.index("if got is not None:")
    assert body.index("pace_build_up(") > body.index("else:", body.index("if got is not None:"))


def test_pace_keeps_todays_narration_when_its_wav_cannot_be_read(tmp_path, caplog):
    run, _ = _wav_runner(lambda speed, i: 1.0)
    n = run(["Hook.", "Acme: one.", "Bigco: two.", _STORE], voice="v", speed=1.0, out_dir=tmp_path / "n")
    n.wav_path.unlink()
    with caplog.at_level("WARNING", logger="marketing.voice"):
        assert vc.pace_build_up(n, content_lines=3, spoke_store_line=True, max_seconds=75.0,
                                out_dir=tmp_path / "p") is n
    assert "cannot be read" in caplog.text
