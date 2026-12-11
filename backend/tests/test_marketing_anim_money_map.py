"""The ANIMATED Money Map's animator (2026-12-06, owner: "Yes, as recommended"): `marketing/anim_money_map.py` +
`marketing/anim_draw.py` and the cards.py helpers they stand on (`mm_anim`, the animated `narration_variants`,
`badge_box`, `badged_reference_specs`, `layout_data`).

What is pinned here: the worker's mirrors equal the server's; the read-back reader never raises on a dict and turns a
malformed block into None + ERROR (the voice then speaks today's build-up); the frames just before L3 / L4 / L5 (L6)
EQUAL the badged stills byte for byte (a profit year with a teaching line, a flow.none L3, a loss year); every runtime
guard refuses its broken twin; no `sfx` → no bed at all, no `entrance` → no entrance band; and one real encode.
Fixtures are the server's own composed samples (test_marketing_news_templates), hermetic — no network, no app runtime.
"""
from __future__ import annotations

import copy
import math
import dataclasses
import hashlib
import logging
import shutil
import time
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from app.schemas import marketing as sch
from app.services.marketing import money_map_anim as mma
from app.services.marketing import post_copy, run_service
from marketing import anim_draw as D
from marketing import anim_money_map as A
from marketing import cards, look, motion, video

_BACKEND = Path(__file__).resolve().parents[1]
FONT = str(_BACKEND / "marketing" / "assets" / "fonts" / "Inter-Bold.ttf")
LOGO = str(_BACKEND / "marketing" / "assets" / "brand" / "caydex-logo.png")
BADGE = "Out of Every $100"
FEATS = ("build_up", "mm_animated", "short_end")
ALL_FEATS = ("build_up", "entrance", "mm_animated", "sfx", "short_end")


# ── fixtures: the server's composed samples, read back as the worker sees them ───────────────────────────────────────


def pepsico():
    """PepsiCo FY2025 (rebuilt from the 2026-11-29 production picture): a LONG first-part name ("PepsiCo Beverages
    North America") and an L3 spoken as flow.none — the record whose real render sat at SPEC §4's still limit."""
    import test_marketing_news_templates as NT
    from app.services.marketing import company_news_rules as R

    return NT.costco(company=NT.co("PEP", "PepsiCo"), fiscal_year="2025", period_end=date(2025, 12, 27),
                     segments=(R.Segment("PepsiCo Beverages North America", 28_200_000_000.0),
                               R.Segment("PepsiCo Foods North America", 27_530_000_000.0),
                               R.Segment("Europe, Middle East and Africa", 18_030_000_000.0),
                               R.Segment("Latin America", 10_550_000_000.0),
                               R.Segment("International Beverages Franchise", 4_997_000_000.0)),
                     other_usd=4_618_000_000.0, revenue_usd=93_925_000_000.0, gross_profit_usd=50_860_000_000.0,
                     operating_profit_usd=11_497_000_000.0, net_income_usd=8_240_000_000.0)


#: The PepsiCo render's run date (its real Kokoro word table, tests/fixtures/marketing_anim/, was spoken for it).
PEP_DAY = date(2026, 12, 10)


def _readback(rec: str, *, teach: bool = True, features=FEATS, run_date=None,
              cap=None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    import test_marketing_news_templates as NT

    run_date = run_date or NT.THU
    record = (pepsico() if rec == "pepsico" else NT.rivian(gross_profit_usd=None) if rec == "rivian_nogross"
              else getattr(NT, rec)())
    keep = mma.MM_ANIM_NARRATION_WORDS
    try:
        if cap is not None:                     # a tighter word cap: the ladder's shorter lines (test-only)
            mma.MM_ANIM_NARRATION_WORDS = (keep[0], cap)
        out = NT.compose_anim(record, run_date=run_date, mm_anim={"teach": teach, "avoid": []})
    finally:
        mma.MM_ANIM_NARRATION_WORDS = keep
    entries = [{"key": r["key"], "name": r["name"], "url": None, "sha256": None} for r in out["logo_refs"]]
    s = {k: out[k] for k in ("hook", "video_script", "cards", "disclaimer_card", "authorship", "content_class",
                             "series", "video_layout", "opening_card", "image_spec", "image_footer")}
    s.update(logos=entries, look=cards.LOOK, video_features=sorted(features), carousel_slides=[],
             end_card_cta=cards.DOWNLOAD_CTA, build_up=out[sch.BUILD_UP_KEY],
             end_card=post_copy.end_card(run_date, "live"))
    if "mm_animated" in features:
        s["mm_anim"] = {**out[sch.MM_ANIM_KEY], "badge": BADGE}
    return s, out


def _words(script: Dict[str, Any], name: str) -> Tuple[List[Dict[str, Any]], float]:
    """A word table the voice stage could return for the animated narration `name` (a figure spoken ~0.9 s)."""
    anim = cards.mm_anim(script, tuple(script["video_features"]))
    lines = list(anim.variant(name).narration) + [cards.end_card(script).voice]
    out, t = [], 0.2
    for i, line in enumerate(lines):
        for w in line.split():
            d = 0.9 if w.startswith("$") else 0.12 + 0.045 * len(w)
            out.append({"line": i, "w": w, "s": round(t, 3), "e": round(t + d, 3)})
            t += d + 0.04
        t += 0.35
    return out, round(t, 3)


def _server_output(script: Dict[str, Any], out: Dict[str, Any], run_date=None) -> Dict[str, Any]:
    """The accepted output as the server stores it: the composed sample + the frozen features + the end card."""
    import test_marketing_news_templates as NT

    return dict(out, video_features=list(script["video_features"]), store_state="live",
                **{run_service.END_CARD_KEY: post_copy.end_card(run_date or NT.THU, "live")})


def _logos(script: Dict[str, Any]) -> Dict[str, cards.LogoArt]:
    return cards.logo_table(script, {r["key"]: LOGO for r in script["logos"]})


_CASES = {
    "nike_teach": ("nike", True, cards.NARRATION_MM_ANIM_TEACH),
    "nike_plain": ("nike", False, cards.NARRATION_MM_ANIM),
    "costco_teach": ("costco", True, cards.NARRATION_MM_ANIM_TEACH),     # L3 spoken as flow.none (fix F6)
    "rivian_loss": ("rivian", True, cards.NARRATION_MM_ANIM),            # a loss year: plain only, the costs card
    # fix pass 2026-12-06: the loss year's SHORTER L3 (mm.bu.cost.after.total — no cost part spoken inside L3)
    "rivian_total": ("rivian", True, cards.NARRATION_MM_ANIM),
    # fix pass 2026-12-06: PepsiCo over its REAL Kokoro word table (a long part name; a gross ring on a tight flow)
    "pepsico_teach": ("pepsico", True, cards.NARRATION_MM_ANIM_TEACH),
    # review 2026-12-10: a loss year with no gross line (a smaller costs card, so a bigger line 1) — its rightward
    # flight lane would run onto the platforms' button rail
    "rivian_nogross": ("rivian_nogross", True, cards.NARRATION_MM_ANIM),
}
_CASE_KW: Dict[str, Dict[str, Any]] = {"rivian_total": {"cap": 63}, "pepsico_teach": {"run_date": PEP_DAY}}
_PLANS: Dict[Tuple[str, Tuple[str, ...]], Any] = {}


def _pepsico_words() -> Tuple[List[Dict[str, Any]], float]:
    import json

    got = json.loads((_BACKEND / "tests" / "fixtures" / "marketing_anim" / "pepsico_kokoro_words.json").read_text())
    return got["words"], float(got["narration_seconds"])


def _plan(case: str, features=FEATS):
    key = (case, tuple(features))
    if key not in _PLANS:
        rec, teach, name = _CASES[case]
        s, out = _readback(rec, teach=teach, features=features, **_CASE_KW.get(case, {}))
        w, dur = _pepsico_words() if case == "pepsico_teach" else _words(s, name)
        p = A.plan(s, w, dur, features=s["video_features"], logos=_logos(s), font_path=FONT, run_id="t")
        _PLANS[key] = (s, out, w, dur, p)
    return _PLANS[key]


# ── the mirrors ─────────────────────────────────────────────────────────────────────────────────────────────────────


def test_the_animators_mirrors_are_the_servers():
    assert cards.APP_BEAT_TEXT == mma.APP_BEAT_TEXT and cards.APP_SAMPLE_VALUES == mma.APP_SAMPLE_VALUES
    assert cards.APP_FOOTER == post_copy.IMAGE_FOOTER_HEAD == "Not investment advice"
    assert cards.MM_ANIM_RING_TARGETS == mma.RING_TARGET_NAMES
    assert cards.MM_ANIM_ROWS_TEACH == tuple(mma.anim_rows(True)) and cards.MM_ANIM_ROWS_PLAIN == tuple(
        mma.anim_rows(False))
    assert cards.MM_ANIM_TEACH_RE.pattern == sch.MM_ANIM_TEACH_RE.pattern
    assert cards.MM_ANIM_TEACH_MAX_CHARS == sch.MM_ANIM_TEACH_MAX_CHARS
    assert (cards.NARRATION_MM_ANIM_TEACH, cards.NARRATION_MM_ANIM) == (run_service.NARRATION_MM_ANIM_TEACH,
                                                                         run_service.NARRATION_MM_ANIM)
    assert cards.VIDEO_FEATURE_MM_ANIMATED == sch.VIDEO_FEATURE_MM_ANIMATED
    assert A.FPS == video.FPS and A.TAIL == video.ANIM_END_HOLD_SECONDS
    assert BADGE in cards.SERIES_BADGES["money_map"]
    assert A.HEADER_BADGE_PX == look.SERIES_BADGE_SIZES[0]
    assert len(dataclasses.fields(A.AnimStats)) <= sch.MM_ANIM_STATS_MAX


# ── the reader ──────────────────────────────────────────────────────────────────────────────────────────────────────


def _broken_blocks(block: Dict[str, Any]) -> List[Any]:
    v0 = block["variants"][0]
    return [
        "not a dict", [], {}, dict(block, extra=1), dict(block, variants=[]),
        dict(block, variants=block["variants"] * 2), dict(block, ghost=block["ghost"][:-1]),
        dict(block, ghost=[1] * len(block["ghost"])), dict(block, badge="Quarter Shuffle"), dict(block, badge=None),
        dict(block, variants=[dict(v0, teach="mm.Teach.X")] + block["variants"][1:]),
        dict(block, variants=[dict(v0, rows=[1, 2, 3])] + block["variants"][1:]),
        dict(block, variants=[dict(v0, hook="")] + block["variants"][1:]),
        dict(block, variants=[dict(v0, ring={"target": "nope", "label": "x"})] + block["variants"][1:]),
        dict(block, variants=list(reversed(block["variants"]))),                # the plain variant first
        dict(block, variants=[dict(block["variants"][-1], ring={"target": "net", "label": "Net income"})]),
    ]


def test_the_reader_never_raises_on_a_dict_and_a_broken_block_is_none_with_an_error(caplog):
    s, _out = _readback("nike")
    good = cards.mm_anim(s, FEATS)
    assert good is not None and good.badge == BADGE and len(good.variants) == 2
    assert good.variant(cards.NARRATION_MM_ANIM_TEACH).teach == "mm.teach.bottom"
    assert good.variant(cards.NARRATION_MM_ANIM).teach is None
    for broken in _broken_blocks(s["mm_anim"]):
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="marketing.cards"):
            assert cards.mm_anim(dict(s, mm_anim=broken), FEATS) is None, broken
        assert any("mm_anim is frozen" in r.getMessage() for r in caplog.records), broken
    # not frozen → never read (a WARNING); another series → None
    with caplog.at_level(logging.WARNING, logger="marketing.cards"):
        assert cards.mm_anim(s, ("build_up", "short_end")) is None
    assert cards.mm_anim(dict(s, series="thirteen_f"), FEATS) is None
    with pytest.raises(ValueError):
        cards.mm_anim("script", FEATS)


def test_a_broken_block_leaves_only_todays_narrations():
    s, _out = _readback("nike")
    names = [n for n, _e, _l in cards.narration_variants(s)]
    assert names[-2:] == [cards.NARRATION_MM_ANIM_TEACH, cards.NARRATION_MM_ANIM]
    broken = dict(s, mm_anim=dict(s["mm_anim"], ghost=[]))
    names = [n for n, _e, _l in cards.narration_variants(broken)]
    assert cards.NARRATION_MM_ANIM not in names and cards.NARRATION_BUILD_UP in names


@pytest.mark.parametrize("rec,teach", [("nike", True), ("nike", False), ("costco", True), ("rivian", True)])
def test_the_animated_narrations_are_the_servers(rec, teach):
    import test_marketing_news_templates as NT

    s, out = _readback(rec, teach=teach)
    worker = [(n, e, [w for line in lines for w in run_service.spoken_words(line)])
              for n, e, lines in cards.narration_variants(s)
              if n in (cards.NARRATION_MM_ANIM_TEACH, cards.NARRATION_MM_ANIM)]
    server_out = _server_output(s, out)
    server = [(n, e, list(w)) for n, e, w in run_service.narration_variants(server_out, NT.THU)
              if n in (run_service.NARRATION_MM_ANIM_TEACH, run_service.NARRATION_MM_ANIM)]
    assert worker and worker == server


# ── the badge and the checkpoint references ─────────────────────────────────────────────────────────────────────────


def test_badge_box_is_the_looks_and_the_header_badge_is_unchanged():
    engine = cards.resolve_layout_engine(None)
    for text in cards.SERIES_BADGES["money_map"] + ("Quarter Shuffle",):
        for px in look.SERIES_BADGE_SIZES:
            assert cards.badge_box(text, px, FONT) == look.series_badge_box(text, px, FONT, engine)


def test_the_checkpoint_references_carry_the_badge_without_series_badge_frozen():
    s, _out = _readback("nike")
    assert "series_badge" not in s["video_features"]
    engine = cards.resolve_layout_engine(None)
    specs = cards.cards_for_script(s, _logos(s), font_path=FONT, layout_engine=engine, build_up=True)
    assert not any(sp.series_badge for sp in specs)                         # today's video stays unbadged
    ref = cards.badged_reference_specs(s, [cards.template_cover_spec(s, _logos(s))] + specs, FONT, engine, BADGE)
    assert ref is not None and len(ref) == 5
    assert all(sp.series_badge == BADGE and sp.series_badge_px == A.HEADER_BADGE_PX for sp in ref
               if sp.kind != "brand")
    assert not any(sp.series_badge for sp in specs)                         # the originals are not touched


# ── the frames ─────────────────────────────────────────────────────────────────────────────────────────────────────


#: SPEC §4's still rule: a frame is STILL when fewer than STILL_PX pixels change by more than STILL_GREY grey levels
#: from the frame before, outside the burned-caption band (news-v30: rows 1290-1430, was 1170-1310) — so the Clerk's idle bob alone (≤ 364 px)
#: never counts as motion. Fix pass 2026-12-06: the earlier exact-hash rule counted any 1 px change as motion.
STILL_PX, STILL_GREY, CAPTION_ROWS = 1000, 10, (A.CAP_BAND[0], A.CAP_BAND[1] + 1)
#: The longest still run allowed before the 1.0 s end hold (SPEC §4): 1.5 s starting in the first 10 s, 2.5 s after.
#: PepsiCo (its real narration) must stay WELL under the first (it sat exactly AT 1.5 s before the fix): ≤ 1.25 s.
#: news-v30 (safe zone, 2026-12-10): 1.35 (was 1.25) — the 800 px column wraps the cover's headline to four lines, so
#: the cover card sits lower and the Clerk's walk no longer fits above the caption band; the cover holds 1.33 s until
#: the badge pops. Still under SPEC's 1.5 s — an owner-visible change reported with the news-v30 previews.
STILL_MAX_FIRST_10S, STILL_MAX_AFTER, PEPSICO_MAX_FIRST_10S = 1.5, 2.5, 1.35


def _still_runs(frames: List[bytes]) -> List[Tuple[int, int]]:
    """[(first frame, length in frames)] of every run of SPEC-still frames (each still against the frame before it;
    the run counts the frame it holds from)."""
    import numpy as np

    runs: List[Tuple[int, int]] = []
    prev, start, n = None, 0, 0
    for k, f in enumerate(frames):
        im = np.frombuffer(f, dtype=np.uint8).reshape(A.H, A.W, 3).astype(np.int32)
        grey = (im[..., 0] * 299 + im[..., 1] * 587 + im[..., 2] * 114) // 1000
        grey[CAPTION_ROWS[0]:CAPTION_ROWS[1]] = 0
        if prev is not None:
            if int((np.abs(grey - prev) > STILL_GREY).sum()) < STILL_PX:
                if n == 0:
                    start = k - 1
                n += 1
            elif n:
                runs.append((start, n + 1))
                n = 0
        prev = grey
    if n:
        runs.append((start, n + 1))
    return runs


def test_the_still_rule_counts_what_spec_counts():
    """The helper's own twins: a 1 px change is still; 999 px is still; 1,000 px is motion; a change inside the caption
    band never counts; a 10-grey change never counts."""
    import numpy as np

    base = np.zeros((A.H, A.W, 3), dtype=np.uint8)

    def poke(n_px: int, value: int, row: int = 0) -> bytes:
        im = base.copy()
        im.reshape(-1, 3)[row * A.W: row * A.W + n_px] = value
        return im.tobytes()
    still = base.tobytes()
    assert _still_runs([still, poke(1, 255), still]) == [(0, 3)]
    assert _still_runs([still, poke(999, 255), still]) == [(0, 3)]
    assert _still_runs([still, poke(1000, 255), still]) == []
    assert _still_runs([still, poke(5000, 255, row=1320), still]) == [(0, 3)]
    assert _still_runs([still, poke(5000, 10), still]) == [(0, 3)]
    assert _still_runs([still, still, poke(5000, 255), poke(5000, 255)]) == [(0, 2), (2, 2)]


@pytest.mark.parametrize("case", ["nike_teach", "costco_teach", "rivian_loss", "rivian_total", "pepsico_teach"])
def test_every_frame_passes_the_guards_and_the_checkpoints_equal_the_stills(case):
    s, _out, _w, _dur, p = _plan(case)
    a = p.animation
    drawn = list(A.frames(p))                                              # every guard, every checkpoint
    hashes = [hashlib.sha256(f).hexdigest() for f in drawn]
    _STREAMS[case] = _stream_digest(hashes)                                # reused by the version pin below
    assert len(hashes) == p.frames == int(round(p.seconds * A.FPS))
    for k, name in zip(p.checkpoints, ("frame1", "frame2", "frame3")):
        assert hashes[k] == hashlib.sha256(a.im[name].tobytes()).hexdigest(), (case, name)
        assert a.frame(A.frame_time(k)).tobytes() == a.im[name].tobytes()
    assert p.checkpoints[0] < p.checkpoints[1] < p.checkpoints[2] < p.frames
    # deterministic: a second pass draws the same bytes
    assert hashlib.sha256(a.frame(A.frame_time(p.checkpoints[1] + 21)).tobytes()).hexdigest() == hashes[
        p.checkpoints[1] + 21]
    # frame k draws the narration time frame_time(k) — CLOCK_LEAD ahead of k / FPS (the encode's offsets), and the
    # difference is visible on a moving frame (not vacuous)
    sample = range(3, p.frames, 31)
    assert all(hashlib.sha256(a.frame(A.frame_time(k)).tobytes()).hexdigest() == hashes[k] for k in sample)
    assert any(hashlib.sha256(a.frame(k / A.FPS).tobytes()).hexdigest() != hashes[k] for k in sample)
    # nothing holds still too long before the end hold — SPEC §4's rule (`_still_runs`)
    end_frame = int(math.ceil((a.T["total"] - A.TAIL - A.CLOCK_LEAD) * A.FPS))
    first10 = STILL_MAX_FIRST_10S if case != "pepsico_teach" else PEPSICO_MAX_FIRST_10S
    for start, n in _still_runs(drawn[:end_frame]):
        limit = first10 if A.frame_time(start) < 10 else STILL_MAX_AFTER
        assert n / A.FPS <= limit, (case, round(A.frame_time(start), 2), n / A.FPS)
    # the ticks sit on spoken value words; the variant's teach is the plan's
    assert all(any(abs(t - w["s"]) < 1e-9 and w["w"].startswith("$") for w in a.words) for t in p.ticks)
    assert p.teach == a.variant.teach and p.rows == a.variant.rows


def test_the_loss_years_shorter_cost_line_speaks_no_part_and_still_lands_every_part():
    """rivian_total: L3 is the costs card's total ALONE (`mm.bu.cost.after.total`) — no cost part is spoken inside L3,
    so the parts land unspoken, in order, before L4; the checkpoints still equal the stills (the frames test above)."""
    _s, _out, _w, _dur, p = _plan("rivian_total")
    a = p.animation
    assert a.loss and a.variant.lines[1] == "Costs, after other items, came to $9.7 billion."
    assert a.T["c_cos_val"] is None and a.T["c_opex_val"] is None
    assert a.T["flow"] + A.COSTS_REV_HOME < a.T["c_cos"] - A.SEG0_LEAD < a.T["c_opex"]
    # the net loss and the unspoken note home before L4's margin (the frame-2 checkpoint is the still)
    assert a.T["c_opex"] + 0.5 + A.COSTS_NOTE_TAIL <= a.T["callout"] - A.UNSPOKEN_ROW_MARGIN + 1e-9
    # review of the fix pass (2026-12-06): "panel 2 is still" (the hold sweep's start) waits for the same unspoken
    # note tail `_panel2_costs` waits for — never a sheen over a hatch still wiping in
    assert a.c_hatch and a.T["c_note"] is None
    net_t = max(a.T["c_opex"] + 0.5, (a.T["c_opex_val"] or 0) + 0.2)
    assert a.p2_done() >= net_t + A.COSTS_NOTE_TAIL - 1e-9


def test_the_unspoken_flow_rows_land_in_order_inside_l3():
    _s, _out, _w, _dur, p = _plan("costco_teach")
    a = p.animation
    words = a.T["flow_word"][1:]
    assert all(b > x for x, b in zip(words, words[1:]))
    for i, w0 in enumerate(words, start=1):
        assert a.T["flow"] < w0 and w0 + a._row_done(i, spoken=False) <= a.T["callout"] - A.UNSPOKEN_ROW_MARGIN


def _assert_ring_and_hole_clear(a, box, what) -> None:
    """Fix pass 2026-12-06: the ring's STROKE (its full width, at every pulse amplitude) and the EDGE of the undimmed
    area around it stay A.RING_TEXT_MARGIN px clear of every text of frame 3 — each text wholly lit or wholly dimmed."""
    texts = a.ring_texts()
    m = A.RING_TEXT_MARGIN
    half = A.RING_STROKE / 2
    for amp in range(a.ring_amp + 1):
        g = D.pad(box, amp)
        for e in A._ring_edges(g):
            stroke = D.pad(D.shrink(e, A.RING_EDGE - half), m)            # the stroke ± its half width, + the margin
            assert not any(D.overlaps(stroke, b) for b in texts), (what, amp)
    hole = D.pad(box, a.ring_hole)
    assert a.ring_hole in A.RING_HOLE_PADS
    for b in texts:
        assert D.inside(b, D.shrink(hole, m)) or not D.overlaps(D.pad(hole, m), b), (what, b, hole)


def test_the_pepsico_gross_ring_leaves_no_text_half_dimmed():
    """The PepsiCo gross ring (a tight flow: "Operating profit" right under it) — the approved mock's pad(box, 6) hole
    left the top 2 px of that row undimmed: the fitted hole cuts no text, and in the drawn teaching frame every text of
    the neighbouring row is dimmed alike (its rows of pixels darken together, none stays lit)."""
    import numpy as np

    _s, _out, _w, _dur, p = _plan("pepsico_teach")
    a = p.animation
    box, _on = a.teach_ring
    assert a.variant.ring == ("gross", "Gross profit") and a.ring_hole < 6
    _assert_ring_and_hole_clear(a, box, "pepsico")
    op = [r for r in a.rows if r["label"].startswith("Operating ")][0]
    lab = tuple(int(v) for v in op["lab"][1])
    lit = np.asarray(a.F3.crop(lab).convert("L")).astype(np.int32)
    t = (a.T["teach"] + a.T["app"]) / 2
    seen = np.asarray(a.frame(t).crop(lab).convert("L")).astype(np.int32)
    ink = lit < 200                                                           # the label's glyph pixels
    rows = [r for r in range(ink.shape[0]) if ink[r].any()]
    assert rows
    # every glyph row is dimmed (≥ 25 grey levels darker on average where the card is bright), none left lit
    bright = lit > 150
    for r in range(lit.shape[0]):
        if bright[r].any():
            assert (lit[r][bright[r]] - seen[r][bright[r]]).mean() > 25, (r, lab)


def test_the_ring_is_chosen_by_its_label_and_clears_every_text():
    _s, _out, _w, _dur, p = _plan("costco_teach")
    a = p.animation
    assert a.variant.ring == ("cos", "Gross profit")
    box, _on = a.teach_ring
    row = [r for r in a.rows if r["label"] == "Gross profit"][0]
    assert D.inside(row["lab"][1], box) and D.inside(row["val"][1], box)
    _assert_ring_and_hole_clear(a, box, "costco")
    # a label the stills do not draw is refused, never rung by index
    a.variant = dataclasses.replace(a.variant, ring=("cos", "Gross margin"))
    with pytest.raises(A.AnimRefused) as e:
        a.teach_box()
    assert e.value.reason == "ring"
    a.variant = dataclasses.replace(a.variant, ring=("cos", "Gross profit"))


def test_the_loss_plate_carries_the_figure_with_its_100_qualifier():
    _s, _out, _w, _dur, p = _plan("rivian_loss")
    a = p.animation
    # news-v30 review: at most LOSS_PLATE_SCALE, capped so the plate fits the content column (x 80-880)
    assert a.loss and 1.0 < a.plate_scale <= A.LOSS_PLATE_SCALE and a.min_label_px >= 18
    assert a.hold[2] - a.hold[0] <= cards.SAFE_X[1] - cards.SAFE_X[0] + 0.5
    texts = [t for t, _b in a.plate_texts]
    assert any("$100" in t for t in texts) and a.figure in texts
    assert {"costs.revenue", "costs.net", "costs.total", "part0"} <= set(a.c_layer)   # the costs card, from frame 2
    assert a.rows == [] and a.ghost == tuple(a.ghost)


def test_the_onscreen_strings_are_what_the_server_allows():
    for case in ("nike_teach", "rivian_loss"):
        s, out, _w, _dur, p = _plan(case)
        assert len(p.onscreen) <= cards.ONSCREEN_TEXT_MAX
        engine = cards.resolve_layout_engine(None)
        specs = cards.cards_for_script(s, _logos(s), font_path=FONT, layout_engine=engine, build_up=True)
        allowed = {t for sp in specs + [cards.template_cover_spec(s, _logos(s))] for t in cards.onscreen_strings(sp)}
        server_out = _server_output(s, out)
        anim = run_service.mm_anim_frame_strings(server_out)
        assert anim, case
        assert set(p.onscreen) <= allowed | set(anim), set(p.onscreen) - allowed - set(anim)
        assert not any(A._ASCII_MINUS.search(t) for t in p.onscreen)


# ── effects ────────────────────────────────────────────────────────────────────────────────────────────────────────


def test_no_sfx_means_no_bed_and_no_entrance_means_no_entrance_band():
    _s, _o, _w, _d, plain = _plan("nike_teach")
    assert plain.events == () and A.sfx_events(plain) == [] and plain.entrance_frames == 0
    card = tuple(int(v) for v in D.pad(plain.animation.cover_card, 3))
    assert plain.animation.frame(0.0).crop(card).tobytes() == plain.animation.frame(0.3).crop(card).tobytes()
    _s, _o, _w, _d, full = _plan("nike_teach", ALL_FEATS)
    assert full.entrance_frames == motion.ENTRANCE_FRAMES and full.events
    from marketing import sfx

    kinds = [k for _t, k in full.events]
    assert set(kinds) <= set(sfx.ANIM_KINDS) and kinds[0] == sfx.OPEN and kinds[-1] == sfx.END
    assert sfx.TICK in kinds and len(kinds) <= sfx.MAX_EVENTS
    assert full.animation.frame(0.0).crop(card).tobytes() != full.animation.frame(0.6).crop(card).tobytes()
    assert full.animation.frame(0.6).crop(card).tobytes() == plain.animation.frame(0.6).crop(card).tobytes()
    assert full.checkpoints == plain.checkpoints and full.onscreen == plain.onscreen


# ── the guards' broken twins ───────────────────────────────────────────────────────────────────────────────────────


def _frame_at(a, scene: str, t: float):
    a.frame(t, check=True)
    assert a.scene == scene
    a.check_frame(0)                                                         # the clean twin passes


def _refused(a, reason: str):
    with pytest.raises(A.AnimRefused) as e:
        a.check_frame(0)
    assert e.value.reason == reason, e.value


def test_each_runtime_guard_refuses_its_broken_twin():
    _s, _out, _w, _dur, p = _plan("nike_teach")
    a = p.animation
    T = a.T
    t_p1 = T["flow"] - 0.2
    # an overlay over a text of another layer
    _frame_at(a, "p1", t_p1)
    txt = [r for r in a.R if r[2] == "text" and r[4] > 0.5 and r[1] == "hdr"][0]
    a.R.append((len(a.R), "clerk", "opaque", txt[3], 1.0, None))
    _refused(a, "overlap")
    # the figure without its $100 qualifier
    P = a.payoff_times()
    _frame_at(a, "p3", (P["land"] + P["plate_out"]) / 2)
    assert any(r[5] == a.figure for r in a.R)
    a.R = [r for r in a.R if not (r[5] and "$100" in r[5] and r[5] != a.badge_text)]
    _refused(a, "qualifier")
    # an undeclared string
    _frame_at(a, "p1", t_p1)
    a.R.append((len(a.R), "hdr", "text", (60, 1500, 200, 1530), 1.0, "Buy now"))
    _refused(a, "undeclared")
    # an ASCII minus before a figure (declared, so only the minus rule can catch it)
    _frame_at(a, "p1", t_p1)
    a.declared = a.declared + (A._fold("-$3.1B"),)
    a.R.append((len(a.R), "hdr", "text", (60, 1500, 200, 1530), 1.0, "-$3.1B"))
    _refused(a, "ascii_minus")
    a.declared = a.declared[:-1]
    # a sample figure more visible than its "Sample data" pill
    _frame_at(a, "app", T["app"] + 1.2)
    a.R = [r if r[5] != "Sample data" else r[:4] + (0.2,) + r[5:] for r in a.R]
    _refused(a, "sample_pill")
    # the phone outside the app scene
    _frame_at(a, "app", T["app"] + 1.2)
    a.scene = "p3"
    _refused(a, "sample_outside_app")
    # a real figure that happens to equal a sample value is NOT a sample (it is not on the phone)
    _frame_at(a, "p1", t_p1)
    a.R.append((len(a.R), "p1", "text", (60, 1500, 200, 1530), 1.0, cards.APP_SAMPLE_VALUES[0]))
    a.declared = a.declared + (A._fold(cards.APP_SAMPLE_VALUES[0]),)
    a.check_frame(0)


def test_the_registry_checks_on_their_own():
    fig, badge = "$6.68", BADGE
    q = (0, "p3", "text", (100, 100, 400, 130), 1.0, "For every $100 of revenue,")
    f = (1, "p3", "text", (100, 140, 300, 170), 1.0, "$6.68 was net income")
    assert A.qualifier_violations([q, f], fig, badge) == []
    assert A.qualifier_violations([f], fig, badge)
    assert A.qualifier_violations([q[:4] + (0.2,) + q[5:], f], fig, badge)
    assert A.qualifier_violations([(0, "hdr", "text", (0, 0, 9, 9), 1.0, badge), f], fig, badge)   # the badge: no
    t1 = (0, "p1", "text", (100, 100, 300, 130), 1.0, "Revenue")
    assert A.overlap_violations([t1, (1, "clerk", "opaque", (250, 110, 350, 200), 1.0, None)])
    assert not A.overlap_violations([t1, (1, "clerk", "opaque", (310, 110, 350, 200), 1.0, None)])
    assert not A.overlap_violations([t1, (1, "clerk", "opaque", (250, 110, 350, 200), 0.05, None)])
    assert not A.overlap_violations([t1, (1, "x", "text", (101, 100, 301, 130), 1.0, "Revenue")])   # in place
    assert A.overlap_violations([t1, (1, "x", "text", (150, 100, 350, 130), 1.0, "Other")])
    assert not A.overlap_violations([t1, (1, "x", "opaque", (100, 1300, 300, 1420), 1.0, None),
                                     (2, "y", "text", (100, 1300, 300, 1420), 1.0, "caption band")])


def test_a_changed_still_fails_its_checkpoint_and_a_passed_deadline_stops_the_frames():
    s, _out, w, dur, _p = _plan("nike_plain")
    p = A.plan(s, w, dur, features=s["video_features"], logos=_logos(s), font_path=FONT)
    a = p.animation
    real = a.im["frame1"]
    a.im["frame1"] = real.point(lambda v: min(255, v + 1))
    with pytest.raises(A.AnimRefused) as e:
        for _ in A.frames(p):
            pass
    assert e.value.reason == "checkpoint"
    a.im["frame1"] = real
    with pytest.raises(video.RenderTimeout):
        next(A.frames(p, deadline=time.monotonic() - 1))


@pytest.mark.parametrize("reason, poison", [
    ("undeclared", lambda a: a.R.append((len(a.R), "hdr", "text", (60, 1500, 200, 1530), 1.0, "Buy now"))),
    ("overlap", lambda a: a.R.append((len(a.R), "clerk", "opaque",
                                      next(r for r in a.R if r[2] == "text" and r[4] > 0.5)[3], 1.0, None))),
])
def test_frames_runs_the_runtime_guards_on_every_frame(reason, poison):
    """Fix pass 2026-12-06 (F11): `frames` draws each frame WITH its registry and checks it — a frame whose registry
    breaks a guard (poisoned here at frame 7, after six clean ones) stops the stream with that guard's AnimRefused."""
    s, _out, w, dur, _p = _plan("nike_plain")
    p = A.plan(s, w, dur, features=s["video_features"], logos=_logos(s), font_path=FONT)
    a = p.animation
    real, seen = a.frame, []

    def frame(t, check=False):
        img = real(t, check=check)
        seen.append(check)
        if len(seen) == 7 and a.R is not None:
            poison(a)
        return img

    a.frame = frame
    got = 0
    with pytest.raises(A.AnimRefused) as e:
        for _ in A.frames(p):
            got += 1
    assert e.value.reason == reason and "frame 6" in str(e.value)
    assert got == 6 and seen == [True] * 7                                  # every frame drawn with its registry


# ── fix pass 2026-12-06 (F7): the drawing is pinned until ANIM_RENDER_VERSION moves (DESIGN §5.2) ───────────────


#: The frame stream's digest (sha256 over each frame's sha256, in order) per host signature — Pillow, FreeType and
#: the layout engine decide the glyph pixels, so each host keeps its own pin (this Mac: basic layout; the worker image:
#: raqm). A change to anim_money_map / anim_draw / cards that moves a pixel fails here: bump ANIM_RENDER_VERSION
#: (the animated video's reuse key) in the same change, then re-pin.
_STREAM_PINS: Dict[str, Dict[str, str]] = {
    "pillow12.0.0/ft2.14.1/basic": {
        "nike_teach": "179a8cc3330a4d03e4499726b37951f9ed56244223b56dbc49d03d5850298067",
        "rivian_loss": "0d346437740b80e427ba699b0d8b699c18dbd253bd953fe5c5c579ef22cab256",
    },
}
_STREAMS: Dict[str, str] = {}


def _stream_digest(hashes: List[str]) -> str:
    h = hashlib.sha256()
    for x in hashes:
        h.update(bytes.fromhex(x))
    return h.hexdigest()


def _host_signature() -> str:
    import PIL
    from PIL import features

    return f"pillow{PIL.__version__}/ft{features.version('freetype2')}/{cards.resolve_layout_engine(None)}"


def test_the_animated_video_version_names_its_effects_version():
    from marketing import sfx

    assert A.ANIM_RENDER_VERSION == "mm-anim/v2"
    assert f"/{sfx.ANIM_SFX_VERSION}/" in video.ANIM_VIDEO_VERSION


@pytest.mark.parametrize("case", ["nike_teach", "rivian_loss"])
def test_the_drawing_is_pinned_until_its_version_is_bumped(case):
    sig = _host_signature()
    pins = _STREAM_PINS.get(sig)
    if pins is None:
        pytest.skip(f"no frame-stream pin for host {sig} (pinned: {sorted(_STREAM_PINS)})")
    if case not in _STREAMS:                                                # run alone: draw the stream here
        _s, _out, _w, _dur, p = _plan(case)
        _STREAMS[case] = _stream_digest([hashlib.sha256(f).hexdigest() for f in A.frames(p)])
    assert A.ANIM_RENDER_VERSION == "mm-anim/v2", "re-pin _STREAM_PINS for the new version"
    assert _STREAMS[case] == pins[case], (
        f"{case}: the animation's frames changed on {sig} — bump ANIM_RENDER_VERSION, then re-pin _STREAM_PINS")


def test_a_narration_that_is_not_animated_is_refused():
    s, _out, _w, dur, _p = _plan("nike_teach")
    block = cards.build_up(s, tuple(s["video_features"]))
    words, t = [], 0.2
    for i, line in enumerate(list(block.narration) + [cards.end_card(s).voice]):
        for wd in line.split():
            words.append({"line": i, "w": wd, "s": t, "e": t + 0.3})
            t += 0.34
    with pytest.raises(A.AnimRefused) as e:
        A.plan(s, words, t, features=s["video_features"], logos=_logos(s), font_path=FONT)
    assert e.value.reason == "narration"
    with pytest.raises(A.AnimRefused) as e:
        A.plan(dict(s, mm_anim=None), words, t, features=s["video_features"], logos=_logos(s), font_path=FONT)
    assert e.value.reason == "no_block"


# ── the cast and the phone ─────────────────────────────────────────────────────────────────────────────────────────


def test_the_cast_is_money_map_only_and_the_phone_is_sample_data_everywhere():
    fonts = D.Fonts(FONT, cards.resolve_layout_engine(None))
    with pytest.raises(D.AnimRefused) as e:
        D.Cast("thirteen_f", fonts)
    assert e.value.reason == "series"
    ph = D.Cast("money_map", fonts).phone()
    drawn = [x["text"] for x in ph.strings]
    assert "Sample data" in drawn and set(drawn) <= set(cards.APP_BEAT_TEXT) | set(cards.APP_SAMPLE_VALUES)
    panels = {"card": (ph.card, D.APP_PAD), "pill": (ph.pill, D.APP_PILL_PAD)}
    assert {x["panel"] for x in ph.strings} <= set(panels)
    for x in ph.strings:
        box, pad = panels[x["panel"]]
        assert D.inside(x["bbox"], box, pad), x
    # the pill reads: its ink is a real word, not a smudge
    pb = tuple(int(v) for v in ph.pill)
    pill = ph.layer.crop(pb).convert("RGB")
    fill = pill.getpixel((3, pill.height // 2))
    ink = sum(1 for px in pill.getdata() if sum(abs(c - f) for c, f in zip(px, fill)) > 120)
    assert ink >= 600, ink


# ── one real encode ────────────────────────────────────────────────────────────────────────────────────────────────


def _have_anim_ffmpeg() -> bool:
    import test_marketing_anim_video as TV

    return {"ass", "loudnorm", "ebur128", "volume", "aresample", "amix", "apad", "crop"} <= TV._HAVE


@pytest.mark.skipif(not _have_anim_ffmpeg(), reason="needs ffmpeg + ffprobe with libass, loudnorm and ebur128 "
                    "(macOS: /opt/homebrew/opt/ffmpeg-full/bin first on PATH)")
def test_a_real_animated_render(tmp_path):
    import test_marketing_anim_video as TV

    _s, _out, _w, dur, p = _plan("nike_teach", ALL_FEATS)
    TV._speechlike_wav(tmp_path / "narration.wav", dur)
    (tmp_path / "fonts").mkdir()
    shutil.copy(FONT, tmp_path / "fonts" / "Inter-Bold.ttf")
    data, probe, stats = A.render(p, workdir=str(tmp_path), narration_file="narration.wav", fonts_dir="fonts",
                                  threads=2, deadline=time.monotonic() + 300, run_id="t")
    assert data[4:8] == b"ftyp" and stats.frames == p.frames and stats.draw_ms_mean > 0
    assert (tmp_path / "captions_anim.ass").exists() and (tmp_path / "sfx_anim.wav").exists()
    # the captions are timed on the frames' clock (CLOCK_LEAD earlier than the words), never on the raw words
    from marketing import captions

    measure = captions.font_measurer(FONT)
    ass = (tmp_path / "captions_anim.ass").read_text(encoding="utf-8")
    assert ass == captions.build_ass_anim(A.caption_words(p.animation.words), measure)
    assert ass != captions.build_ass_anim(p.animation.words, measure)
    metadata = {sch.ASSET_METADATA_MM_ANIM: True, sch.ASSET_METADATA_MM_ANIM_TEACH: p.teach,
                sch.ASSET_METADATA_MM_ANIM_STATS: dataclasses.asdict(stats)}
    sch._validate_mm_anim_metadata("video", metadata)
    assert probe.duration is not None and abs(probe.duration - p.seconds) < 0.2


def _noise_wav(path: Path, seconds: float) -> None:
    """Seeded gated white noise (int16 stereo 48 kHz): a narration stand-in whose cross-correlation has ONE peak."""
    import wave

    import numpy as np

    rate = 48000
    rng = np.random.default_rng(20261206)
    n = int(seconds * rate)
    t = np.arange(n) / rate
    v = rng.uniform(-0.3, 0.3, n) * np.where((t * 3) % 1 < 0.7, 1.0, 0.1)
    pcm = (v * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.repeat(pcm, 2).tobytes())


def _decode_mono(path: Path, seconds: float) -> Any:
    import subprocess

    import numpy as np

    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-t", str(seconds), "-ac", "1",
                          "-ar", "48000", "-f", "s16le", "-"], check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype="<i2").astype(np.float64)


def test_the_clock_lead_is_the_encodes_offsets():
    """CLOCK_LEAD = the B-frame delay − the AAC priming, both of `video.build_anim_argv`'s flags."""
    argv = video.build_anim_argv(ffmpeg="ffmpeg", audio_file="a.wav", ass_file="c.ass", fonts_dir="fonts",
                                 out_file="v.mp4", threads=2, frames=30)
    assert argv[argv.index("-bf") + 1] == "3" and argv[argv.index("-use_editlist") + 1] == "0"
    assert argv[argv.index("-ar") + 1] == "48000" and argv[argv.index("-c:a") + 1] == "aac"
    assert A.ENCODE_VIDEO_START == 2 / A.FPS and A.ENCODE_AUDIO_DELAY == 1024 / 48000
    assert abs(A.CLOCK_LEAD - 0.04533) < 1e-4
    assert A.frame_time(0) == A.CLOCK_LEAD and A.frame_index(A.frame_time(417)) == 417 and A.frame_index(0.0) == 0
    words = [{"line": 0, "w": "Do", "s": 0.0, "e": 0.079}, {"line": 0, "w": "you", "s": 0.5, "e": 0.62}]
    assert A.caption_words(words) == [dict(words[0], s=0.0, e=round(0.079 - A.CLOCK_LEAD, 4)),
                                      dict(words[1], s=round(0.5 - A.CLOCK_LEAD, 4), e=round(0.62 - A.CLOCK_LEAD, 4))]


@pytest.mark.skipif(not _have_anim_ffmpeg(), reason="needs ffmpeg + ffprobe with libass, loudnorm and ebur128 "
                    "(macOS: /opt/homebrew/opt/ffmpeg-full/bin first on PATH)")
def test_a_real_encode_presents_frames_and_voice_on_the_animations_clock(tmp_path):
    """Fix pass 2026-12-06 (the mock was encoded WITH an edit list): in the delivered MP4 the first frame is presented
    at its B-frame delay and the voice is heard late by the AAC priming — measured here (ffprobe; a cross-correlation of
    the decoded audio against the narration fed in) — and their difference is the CLOCK_LEAD the frames draw at, so a
    word-tied event is SEEN when its word is HEARD (≤ 3 ms)."""
    import json
    import subprocess

    import numpy as np

    _s, _out, _w, dur, p = _plan("nike_plain")
    _noise_wav(tmp_path / "narration.wav", dur)
    (tmp_path / "fonts").mkdir()
    shutil.copy(FONT, tmp_path / "fonts" / "Inter-Bold.ttf")
    A.render(p, workdir=str(tmp_path), narration_file="narration.wav", fonts_dir="fonts", threads=2,
             deadline=time.monotonic() + 300, run_id="t")
    probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time",
                                       "-of", "json", str(tmp_path / "video.mp4")], check=True,
                                      capture_output=True).stdout)
    starts = {st["codec_type"]: float(st["start_time"]) for st in probe["streams"]}
    assert abs(starts["video"] - A.ENCODE_VIDEO_START) < 1e-3 and starts["audio"] == 0.0
    got, ref = _decode_mono(tmp_path / "video.mp4", 4.0), _decode_mono(tmp_path / "narration.wav", 4.0)
    n = min(len(got), len(ref))
    size = 1 << (2 * n - 1).bit_length()
    corr = np.fft.irfft(np.fft.rfft(got[:n], size) * np.conj(np.fft.rfft(ref[:n], size)), size)
    window = int(0.1 * 48000)
    lag = int(np.argmax(corr[:window])) / 48000                     # the voice is heard this late
    assert abs(lag - A.ENCODE_AUDIO_DELAY) < 0.002, lag
    assert abs((starts["video"] - lag) - A.CLOCK_LEAD) < 0.003


@pytest.mark.parametrize("case,target", [("nike_teach", "revenue"), ("nike_teach", "stack"), ("nike_teach", "gross"),
                                         ("nike_teach", "op"), ("nike_teach", "callout"),
                                         ("nike_teach", "subtitle"), ("rivian_loss", "net_loss"),
                                         ("rivian_loss", "costs"), ("rivian_loss", "opex")])
def test_every_ring_target_finds_its_drawn_label_and_clears_the_text(case, target):
    _s, _out, _w, _dur, p = _plan(case)
    a = p.animation
    label = {
        "revenue": lambda: a.need_line("frame3", a.tot_label_field)["text"],
        "stack": lambda: a.spec["segments"][0]["label"],
        "gross": lambda: [r["label"] for r in a.rows if r["label"].startswith("Gross ")][0],
        "op": lambda: [r["label"] for r in a.rows if r["label"].startswith("Operating ")][0],
        "callout": lambda: " ".join(ln["text"] for ln in a.lines("frame3", "callout")),
        "subtitle": lambda: a.spec["subtitle"],
        "net_loss": lambda: a.need_line("frame3", "costs.net.label")["text"],
        "costs": lambda: a.need_line("frame3", "costs.total.label")["text"],
        "opex": lambda: a.need_line("frame3", "costs.total.label")["text"],
    }[target]()
    keep = a.variant
    try:
        a.variant = dataclasses.replace(keep, ring=(target, label))
        box, _on = a.teach_box()
        _assert_ring_and_hole_clear(a, box, target)
        a.variant = dataclasses.replace(keep, ring=(target, label + " x"))       # a label it does not draw
        with pytest.raises(A.AnimRefused) as e:
            a.teach_box()
        assert e.value.reason == "ring"
    finally:
        a.variant = keep
        a.teach_ring = a.teach_box() if keep.ring is not None else None


@pytest.mark.parametrize("case", ["nike_teach", "costco_teach", "rivian_loss", "rivian_total", "pepsico_teach"])
def test_news_v30_the_payoff_plate_never_reaches_the_button_rail(case):
    """Review 2026-12-10: a loss year's payoff plate (both callout lines, scaled) was centred on the 1080 px canvas, so
    its right part (x 900-986, from y 900) sat under the platforms' like / comment / share column for the whole hold.
    It is now centred on the content column and scaled at most to its width; a profit plate (the cover's own card)
    stays clear of the rail too."""
    _s, _out, _w, _dur, p = _plan(case)
    a = p.animation
    assert not D.overlaps(a.hold, D.RAIL, 0), (case, a.hold)
    if a.loss:
        assert cards.SAFE_X[0] - 0.5 <= a.hold[0] and a.hold[2] <= cards.SAFE_X[1] + 0.5, (case, a.hold)
        assert abs((a.hold[0] + a.hold[2]) / 2 - (cards.SAFE_X[0] + cards.SAFE_X[1]) / 2) < 1


@pytest.mark.parametrize("case", ["nike_teach", "costco_teach", "rivian_loss", "rivian_total", "pepsico_teach",
                                  "rivian_nogross"])
def test_news_v30_the_flying_figure_never_crosses_the_button_rail(case):
    """Review 2026-12-10 (confirmed): the payoff figure's L-shaped flight lane (`_solve_lane`) tried the rightward lane
    first and only kept clear of line 1 — with no gross line (Rivian without one: line 1 ends ~25 px further right)
    the figure flew ~18 px into `cards.RAIL` for ~40% of its flight. Every sampled step now stays off the rail; a
    flight with no clear lane is refused ("payoff") — the day's static video with a declared fallback, never a lost day."""
    if case == "rivian_nogross":
        with pytest.raises(A.AnimRefused) as e:
            _plan(case)
        assert e.value.reason == "payoff" and "button rail" in str(e.value)
        return
    _s, _out, _w, _dur, p = _plan(case)
    a = p.animation
    boxes = [a.fly_box(k / 200)[0] for k in range(201)]
    assert not [b for b in boxes if D.overlaps(b, D.RAIL, 0)], case
