"""The Myth vs Fact lesson's split picture + two-lane animation (owner decisions 2026-12-12).

Server: app/services/marketing/lesson_visuals.py (blocks, allow-lists), script_service (freeze, read-back),
schemas (capability, declarations). Worker: marketing/anim_lesson.py (drawing), render.py (fallbacks).
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from app.schemas import marketing as schemas
from app.services.marketing import lesson_visuals as L
from app.services.marketing import script_service
from marketing import anim_lesson as A

FONT = str(Path(__file__).resolve().parents[1] / "marketing" / "assets" / "fonts" / "Inter-Bold.ttf")
DISCLAIMER = "Educational content only. Not investment advice."


def _output(**over):
    out = {
        "template_id": "myth_vs_fact",
        "cards": [{"title": "The myth", "body": "Tesla won just because it built a better car."},
                  {"title": "Software first", "body": "Its cars keep improving through updates sent over the air."},
                  {"title": "Sold direct", "body": "No dealer in the middle, so the company owns the customer."}],
        "image_post": {"title": "Myth: Tesla won by building a better car",
                       "paragraphs": ["The real edge was the business model.", "Rivals answered with scale.",
                                      "Two different battlefields."]},
        "disclaimer_card": DISCLAIMER,
        "post_formats": {"bluesky": "image", "tiktok": "video"},
    }
    out.update(over)
    return out


def _words(n_lines=6, per=10):
    words, t = [], 0.3
    for line in range(n_lines):
        for _ in range(per):
            words.append({"w": "word", "s": round(t, 3), "e": round(t + 0.3, 3), "line": line})
            t += 0.4
        t += 0.4
    return words, t


# ── mirrors ──────────────────────────────────────────────────────────────────────────────────────────────────────


def test_worker_mirrors_the_server_constants():
    assert A.SHAPES == L.SCENE_SHAPES
    for name in ("PICTURE_MYTH_TAG", "PICTURE_HEAD_THE", "PICTURE_HEAD_FACT", "PICTURE_HEAD_NOTE", "LESSON_EDU_FOOTER",
                 "ANIM_TAG_MYTH", "ANIM_TAG_FACT", "ANIM_QUESTION", "ANIM_COMMENT", "SHAPE_MARKS"):
        assert getattr(A, name) == getattr(L, name), name
    assert A.LESSON_ANIM_FALLBACK_REASONS == schemas.LESSON_ANIM_FALLBACK_REASONS
    assert A.RUN_META_LESSON_ANIM_RENDER_TRY == schemas.RUN_META_LESSON_ANIM_RENDER_TRY
    assert A.RUN_META_LESSON_ANIM_RENDER_DRAWN == schemas.RUN_META_LESSON_ANIM_RENDER_DRAWN
    assert (A.BRAND_WORD, A.LESSON_KICKER) == schemas.LESSON_BRAND_TEXT
    assert set(A.SCENES) == set(L.SCENE_SHAPES)


def test_lesson_v2_is_the_last_capability_and_within_the_claim_cap():
    from marketing import main as worker_main

    assert schemas.WORKER_CAPABILITIES[-1] == schemas.WORKER_CAPABILITY_LESSON_V2 == "lesson_v2"
    assert len(schemas.WORKER_CAPABILITIES) <= 16
    assert tuple(worker_main.BackendClient.WORKER_CAPABILITIES) == schemas.WORKER_CAPABILITIES


def test_switches_default_off():
    from app.config import Settings

    fields = Settings.model_fields
    assert fields["MARKETING_LESSON_SPLIT_IMAGE"].default is False
    assert fields["MARKETING_LESSON_ANIM_ENABLED"].default is False


# ── the split picture block ──────────────────────────────────────────────────────────────────────────────────────


def test_split_block_facts_are_the_pictures_own_paragraphs():
    """Owner 2026-12-12 ("why its only 2 points again?" → "Picture's 3 paragraphs (Recommended)"): the facts are the
    picture's own paragraphs, verbatim and in order — three here although the first video card is the myth."""
    b = L.split_picture_block(_output())
    assert b["myth"] == "“Tesla won just because it built a better car.”"
    assert b["facts"] == ["The real edge was the business model.", "Rivals answered with scale.",
                          "Two different battlefields."]
    assert b["v"] == L.PICTURE_BLOCK_VERSION == 2 and L.split_picture_problem(b) is None


def test_split_block_myth_from_the_title_when_the_first_card_is_not_the_myth():
    out = _output()
    out["cards"][0]["title"] = "Why it matters"
    b = L.split_picture_block(out)
    assert b["myth"] == "“Tesla won by building a better car”" and len(b["facts"]) == 3


@pytest.mark.parametrize("n", [2, 4])
def test_split_block_takes_two_to_four_paragraphs(n):
    out = _output()
    out["image_post"]["paragraphs"] = [f"Point number {i}." for i in range(n)]
    b = L.split_picture_block(out)
    assert len(b["facts"]) == n
    img, drawn = A.draw_split_picture(b, FONT)
    assert all(f in drawn for f in b["facts"])
    assert set(drawn) <= set(L.split_picture_strings(b)) | set(schemas.LESSON_BRAND_TEXT)


@pytest.mark.parametrize("mutate", [
    lambda o: o.update(template_id="three_takeaways"),
    lambda o: (o["cards"][0].update(title="Why"), o["image_post"].update(title="Tesla's secret")),
    lambda o: o["image_post"].update(paragraphs=["Only one."]),
    lambda o: o["image_post"].update(paragraphs=["a.", "b.", "c.", "d.", "e."]),
    lambda o: o["image_post"].update(paragraphs=["a.", "   "]),
    lambda o: o["image_post"].update(paragraphs=["a.", "x" * 221]),
    lambda o: o["image_post"].update(paragraphs=["a.", 7]),
    lambda o: o["image_post"].update(paragraphs="not a list"),
    lambda o: o.update(image_post=None, cards=[{"title": "Why", "body": "b"}]),
    lambda o: (o["cards"][0].update(title="Why"), o["image_post"].update(title="Myth:   ")),
])
def test_split_block_degrades_to_none(mutate):
    out = _output()
    mutate(out)
    assert L.split_picture_block(out) is None


def test_split_problem_refuses_a_tampered_block():
    b = L.split_picture_block(_output())
    for bad in ({**b, "extra": 1}, {**b, "myth": "unquoted"}, {**b, "facts": b["facts"][:1]}, {**b, "v": 1},
                {**b, "facts": [{"title": "t", "body": "b"}] * 2}, {**b, "facts": [" padded", "b"]}, None):
        assert L.split_picture_problem(bad) is not None


# ── the scene sheet ──────────────────────────────────────────────────────────────────────────────────────────────


def test_every_scene_entry_is_valid_and_reads_back():
    for key in L.SCENES:
        b = L.scene_block(_output(), key)
        assert b is not None and L.scene_problem(b) is None, key


def test_scene_block_none_for_unknown_lesson_or_other_template():
    assert L.scene_block(_output(), "journey:not_a_lesson") is None
    assert L.scene_block(_output(), None) is None
    assert L.scene_block(_output(template_id="three_takeaways"), "journey:compound_interest") is None


def test_scene_problem_refuses_words_the_sheet_does_not_hold():
    b = L.scene_block(_output(), "journey:compound_interest")
    bad = copy.deepcopy(b)
    bad["moral"][0] = "BUY NOW"
    assert L.scene_problem(bad) == "differs from the reviewed scene"
    assert L.scene_problem({**b, "key": "journey:nope"}) is not None


# ── the worker: picture ──────────────────────────────────────────────────────────────────────────────────────────


def test_split_picture_draws_only_allowed_strings_and_the_footer():
    b = L.split_picture_block(_output())
    img, drawn = A.draw_split_picture(b, FONT)
    assert img.size == (1080, 1350)
    allowed = set(L.split_picture_strings(b)) | set(schemas.LESSON_BRAND_TEXT)
    assert set(drawn) <= allowed
    assert L.LESSON_EDU_FOOTER in drawn and b["myth"] in drawn
    assert drawn == A.picture_strings(b)


@pytest.mark.parametrize("myth_len,body_len,n", [(4, 1, 2), (60, 60, 3), (199, 220, 2), (199, 220, 4), (120, 180, 4)])
def test_split_picture_fits_or_refuses_cleanly_at_the_bounds(myth_len, body_len, n):
    """Outliers: the longest strings the block allows either draw or raise SplitNoFit (→ today's picture) — never
    another exception, never a clipped line."""
    words = "investors often believe".split()
    myth = "“" + (" ".join(words * 40))[: myth_len - 2].strip() + "”"
    body = (" ".join(["compounding"] * 40))[:body_len].strip() or "x"
    b = {"v": 2, "myth": myth, "facts": [body] * n}
    try:
        A.draw_split_picture(b, FONT)
    except A.SplitNoFit:
        pass


def test_split_picture_unbreakable_word_is_split_no_fit():
    b = {"v": 2, "myth": "“" + "x" * 150 + "”", "facts": ["B", "C"]}
    with pytest.raises(A.SplitNoFit):
        A.draw_split_picture(b, FONT)


def test_worker_picture_reader_refuses_malformed():
    assert A.picture_block({}) is None
    assert A.picture_block({"lesson_picture": {"v": 2, "myth": "x", "facts": []}}) is None
    assert A.picture_block({"lesson_picture": {"v": 1, "myth": "x", "facts": ["a", "b"]}}) is None
    good = L.split_picture_block(_output())
    assert A.picture_block({"lesson_picture": good}) == good


def test_render_split_picture_falls_back_on_no_fit():
    from marketing import render

    bad = {"v": 2, "myth": "“" + "x" * 150 + "”", "facts": ["B", "C"]}
    assert render._split_picture({"lesson_picture": bad}, run_id="t", font=FONT, logo=None) is None
    good = render._split_picture({"lesson_picture": L.split_picture_block(_output())}, run_id="t", font=FONT,
                                 logo=None)
    assert good is not None and len(good.rendered.data) <= 950_000 and L.LESSON_EDU_FOOTER in good.drawn


# ── the worker: animation ────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("key", sorted(L.SCENES))
def test_animation_draws_only_allowed_strings_inside_the_safe_zone(key):
    block = L.scene_block(_output(), key)
    words, dur = _words()
    p = A.plan({"lesson_anim": block, "disclaimer_card": DISCLAIMER}, words, dur, end_line=None, font_path=FONT,
               max_seconds=75)
    for st in A.CHECK_STORY_T:
        real = next(r0 + (st - s0) * (r1 - r0) / (s1 - s0)
                    for (s0, r0), (s1, r1) in zip(p.knots, p.knots[1:]) if s0 <= st <= s1)
        img = A.draw_frame(p, real)
        assert img.size == (1080, 1920)
        assert A.safe_zone_problem(img, A.dim_at(st)) is None, st
    allowed = set(L.scene_strings(block)) | {DISCLAIMER}
    assert set(p.drawn) <= allowed
    assert DISCLAIMER in p.drawn and block["moral"][0] in p.drawn


def test_animation_timeline_follows_the_narration():
    block = L.scene_block(_output(), "journey:compound_interest")
    words, dur = _words(n_lines=7)
    p = A.plan({"lesson_anim": block, "disclaimer_card": DISCLAIMER}, words, dur, end_line=6, font_path=FONT,
               max_seconds=75)
    # the store line (6) is neither a stage nor captioned; the moral holds 4.5 s
    assert all(w.get("line") != 6 for w in p.caption_words)
    (s3, moral), (s4, question) = p.knots[3], p.knots[4]
    assert question - moral == pytest.approx(A.MORAL_SECONDS)
    assert p.total >= dur
    assert [k for _t, k in p.events][0] == "open"


@pytest.mark.parametrize("case", ["two_lines", "no_disclaimer", "too_long", "no_block"])
def test_animation_refuses_what_it_cannot_honour(case):
    block = L.scene_block(_output(), "money_moves:tesla-vs-traditional-auto")
    words, dur = _words(n_lines=2 if case == "two_lines" else 6)
    script = {"lesson_anim": None if case == "no_block" else block,
              "disclaimer_card": "" if case == "no_disclaimer" else DISCLAIMER}
    with pytest.raises(A.LessonAnimRefused):
        A.plan(script, words, dur, end_line=None, font_path=FONT, max_seconds=10 if case == "too_long" else 75)


def test_worker_scene_reader_refuses_an_unknown_shape():
    block = dict(L.scene_block(_output(), "journey:compound_interest"), shape="flow")
    assert A.scene_block({"lesson_anim": block}) is None


# ── declarations, freeze and read-back ───────────────────────────────────────────────────────────────────────────


def test_asset_declaration_shape():
    v = schemas._validate_lesson_anim_metadata
    v("video", {"lesson_anim": True})
    v("video", {"lesson_anim": False, "lesson_anim_fallback": "timeout"})
    for kind, md in (("card", {"lesson_anim": True}), ("video", {"lesson_anim": False}),
                     ("video", {"lesson_anim": True, "lesson_anim_fallback": "timeout"}),
                     ("video", {"lesson_anim_fallback": "timeout"}), ("video", {"lesson_anim": "yes"})):
        with pytest.raises(ValueError):
            v(kind, md)


def _holder(*caps):
    return ({"id": "r", "metadata": {"worker_capabilities": list(caps)}}, None)


def test_freeze_needs_the_capability_and_an_image_format():
    f = script_service.MarketingScriptService._lesson_blocks
    out = _output()
    key = "money_moves:tesla-vs-traditional-auto"
    assert f(out, _holder("video_v2"), run_id="r", gen_id="g", split=True, anim=True, content_key=key) == {}
    assert f(out, (None, RuntimeError("down")), run_id="r", gen_id="g", split=True, anim=True, content_key=key) == {}
    got = f(out, _holder("lesson_v2"), run_id="r", gen_id="g", split=True, anim=True, content_key=key)
    assert set(got) == {L.LESSON_PICTURE_KEY, L.LESSON_ANIM_KEY}
    no_image = _output(post_formats={"tiktok": "video"})
    assert set(f(no_image, _holder("lesson_v2"), run_id="r", gen_id="g", split=True, anim=True,
                 content_key=key)) == {L.LESSON_ANIM_KEY}
    assert f(out, _holder("lesson_v2"), run_id="r", gen_id="g", split=False, anim=True,
             content_key="journey:unknown") == {}
    assert f(_output(template_id="three_takeaways"), _holder("lesson_v2"), run_id="r", gen_id="g", split=True,
             anim=True, content_key=key) == {}


def test_readback_sends_blocks_only_to_a_lesson_v2_holder():
    out = _output()
    out[L.LESSON_PICTURE_KEY] = L.split_picture_block(out)
    out[L.LESSON_ANIM_KEY] = L.scene_block(out, "journey:compound_interest")
    script = {"image_post": out["image_post"]}
    f = script_service._worker_lesson_fields
    assert f(out, script, run_id="r", capabilities=["video_v2"]) == {}
    got = f(out, script, run_id="r", capabilities=["lesson_v2"])
    assert got["lesson_picture"] == out[L.LESSON_PICTURE_KEY] and got["lesson_anim"] == out[L.LESSON_ANIM_KEY]
    assert "lesson_picture" not in f(out, {"image_post": None}, run_id="r", capabilities=None)
    tampered = dict(out, **{L.LESSON_ANIM_KEY: dict(out[L.LESSON_ANIM_KEY], myth_label="BUY")})
    assert "lesson_anim" not in f(tampered, script, run_id="r", capabilities=["lesson_v2"])
    assert f(_output(), script, run_id="r", capabilities=["lesson_v2"]) == {}


def test_worker_script_schema_carries_both_fields():
    assert {"lesson_picture", "lesson_anim"} <= set(schemas.WorkerScript.model_fields)


def test_the_animated_lesson_narration_reads_faster_but_capped():
    from marketing import voice

    assert 1.0 < A.VOICE_SPEED_UP and round(min(voice.MAX_SPEED, A.VOICE_SPEED_UP), 3) <= voice.MAX_SPEED
    src = Path(voice.__file__).read_text(encoding="utf-8")
    # the speed-up is gated on the scene block and capped at MAX_SPEED
    assert "if anim_lesson.scene_block(script) is not None:" in src
    assert "speed = round(min(MAX_SPEED, speed * anim_lesson.VOICE_SPEED_UP), 3)" in src


def test_moral_and_question_hold_fixed_real_seconds_whatever_the_narration_speed():
    block = L.scene_block(_output(), "journey:compound_interest")
    for per in (8, 14):
        words, dur = _words(per=per)
        p = A.plan({"lesson_anim": block, "disclaimer_card": DISCLAIMER}, words, dur, end_line=None, font_path=FONT,
                   max_seconds=75)
        assert p.knots[4][1] - p.knots[3][1] == pytest.approx(A.MORAL_SECONDS)
