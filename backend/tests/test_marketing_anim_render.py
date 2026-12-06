"""The ANIMATED Money Map in the render stage (2026-12-06, DESIGN §3.4, owner: "Yes, as recommended"): `marketing/render.py`
routes a video to `anim_money_map` ONLY when the read-back froze `mm_animated` AND the voice stage spoke an animated
narration; every failure of the animation is today's static build-up video over the SAME narration, declared
(`mm_anim` False + `mm_anim_fallback`), never a lost day.

What is pinned here: the success path declares `mm_anim` True / its teaching line / its stats and every string the
animation drew, under its own render key and ANIM_VIDEO_VERSION; each failure class maps to its declared reason and
renders the static frames with what the animation left of the ONE 300 s ffmpeg clock (the animation ≤ 150 s of it);
an earlier attempt's marker means "interrupted" (never animated twice); the reuse order (animated key, then the static
fallback's); a static narration under the frozen feature declares "voice"; a day without the feature is today's,
keyword for keyword; and a REAL animator against a fake, hanging ffmpeg times out into the static video. The server's
own fences (`_check_declared_timeline`, the request schema) accept every video registered here. Hermetic: no network,
no real ffmpeg (the one real encode lives in test_marketing_anim_money_map.py).
"""
from __future__ import annotations

import copy
import hashlib
import logging
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

import test_marketing_anim_money_map as TA
import test_marketing_worker as TW
from app.schemas import marketing as sch
from app.services.marketing import run_service as mrs
from marketing import anim_draw as D
from marketing import anim_money_map as A
from marketing import cards
from marketing import main as wm
from marketing import render as rd
from marketing import video

_BACKEND = Path(__file__).resolve().parents[1]
FONTS_DIR = str(_BACKEND / "marketing" / "assets" / "fonts")
_AUDIO = b"fake-m4a:anim-narration"
_ANIM_MP4 = b"fake-anim-mp4"


class _Skip(Exception):
    pass


class _Api:
    """The render stage's view of the web: the asset listing, run PATCHes (recorded in order, beside every other
    call), asset registration (always a fresh upload)."""

    def __init__(self, listing: Dict[str, Any], *, fail_marker: bool = False, fail_drawn: bool = False) -> None:
        self.listing = listing
        self.fail_drawn = fail_drawn
        self.calls: List[Tuple[str, Any]] = []
        self.registered: List[Dict[str, Any]] = []
        self.fail_marker = fail_marker

    def list_assets(self, run_id):
        return copy.deepcopy(self.listing)

    def update_run(self, run_id, **kw):
        if self.fail_marker and rd.RUN_META_MM_ANIM_RENDER_TRY in (kw.get("metadata") or {}):
            raise RuntimeError("PATCH refused")
        if self.fail_drawn and rd.RUN_META_MM_ANIM_RENDER_DRAWN in (kw.get("metadata") or {}):
            raise RuntimeError("drawn PATCH refused")
        self.calls.append(("update_run", kw))

    def register_asset(self, run_id, **fields):
        self.calls.append(("register", fields.get("kind")))
        self.registered.append(fields)
        return {"asset": {"id": f"asset-{len(self.registered)}", **fields}, "upload": {"url": "signed"}}

    def complete_asset(self, asset_id):
        self.calls.append(("complete", asset_id))

    def marker_patches(self, key: str = rd.RUN_META_MM_ANIM_RENDER_TRY) -> List[Any]:
        return [kw["metadata"][key] for c, kw in self.calls
                if c == "update_run" and key in (kw.get("metadata") or {})]


class _Clock:
    """render._monotonic's stand-in: advances only when a test says so (the fake animator / renders spend time)."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _script(rec: str = "nike", *, teach: bool = True, features=TA.FEATS) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    s, out = TA._readback(rec, teach=teach, features=features)
    s = copy.deepcopy(s)
    s.update(outlets=["tiktok"], post_formats={"tiktok": "video"})
    return s, out


def _voice_row(words, seconds, *, tries: Optional[int] = 1) -> Dict[str, Any]:
    md: Dict[str, Any] = {"words": words, "speed": 1.05}
    if tries is not None:
        md["narrated_mm_anim_tries"] = tries
    return {"id": "voice-1", "kind": "audio", "status": "ready", "metadata": md, "duration_seconds": seconds,
            "public_url": "https://example.invalid/n.m4a", "sha256": hashlib.sha256(_AUDIO).hexdigest()}


def _listing(voice: Dict[str, Any], *extra: Dict[str, Any], **top: Any) -> Dict[str, Any]:
    return {"voice_asset_id": voice["id"], "assets": [voice, *extra], **top}


_PLAN_CACHE: Dict[Tuple[Any, ...], Any] = {}


class _Day:
    """One render stage over a read-back + narration, with the fakes wired: `produce` (the STATIC render, really laid
    out and timed by test_marketing_worker._v26_spy), the animator's plan (real, cached) and render (fake unless
    `real_render`)."""

    def __init__(self, monkeypatch, *, rec="nike", teach=True, narration=cards.NARRATION_MM_ANIM_TEACH,
                 features=TA.FEATS, run_md: Optional[Dict[str, Any]] = None, listing_top: Optional[Dict] = None,
                 extra_assets=(), fail_marker=False, fail_drawn=False, plan_raises: Optional[BaseException] = None,
                 render_raises: Optional[BaseException] = None, anim_seconds: float = 0.0,
                 static_seconds: Optional[List[float]] = None, static_raises: Optional[List[Any]] = None,
                 real_render: bool = False) -> None:
        self.script, self.out = _script(rec, teach=teach, features=features)
        if narration in (cards.NARRATION_MM_ANIM_TEACH, cards.NARRATION_MM_ANIM):
            self.words, self.seconds = TA._words(self.script, narration)
        else:
            self.words, self.seconds = _build_up_words(self.script)
        self.voice = _voice_row(self.words, self.seconds)
        self.api = _Api(_listing(self.voice, *extra_assets, **(listing_top or {})), fail_marker=fail_marker,
                        fail_drawn=fail_drawn)
        self.run = {"id": "run-anim", "attempts": 3, "metadata": dict(run_md or {})}
        self.clock = _Clock()
        self.static: List[Dict[str, Any]] = []
        self.anim_calls: List[Dict[str, Any]] = []
        self.plans: List[Any] = []
        spy = TW._v26_spy(self.static)
        static_seconds = list(static_seconds or [])
        static_raises = list(static_raises or [])

        def produce(**kw):
            if static_seconds:
                self.clock.t += static_seconds.pop(0)
            if static_raises:
                err = static_raises.pop(0)
                if err is not None:
                    self.static.append(kw)
                    raise err
            return spy(**kw)

        real_plan = A.plan
        plan_key = (rec, teach, narration, tuple(features))

        def plan(*a, **kw):
            if plan_raises is not None:
                raise plan_raises
            if plan_key not in _PLAN_CACHE:          # the real plan (Pillow stills, seconds): drawn once per case
                _PLAN_CACHE[plan_key] = real_plan(*a, **kw)
            p = _PLAN_CACHE[plan_key]
            self.plans.append(p)
            return p

        def render(p, **kw):
            self.anim_calls.append(kw)
            assert self.api.marker_patches() == [3], "the marker is PATCHed BEFORE the animation"
            self.clock.t += anim_seconds
            if render_raises is not None:
                raise render_raises
            stats = A.AnimStats(frames=p.frames, draw_ms_mean=31.5, encode_s=12.25, lufs=-14.0, true_peak=-1.6,
                                tries=1)
            return _ANIM_MP4, video.ProbeResult(duration=p.seconds), stats

        monkeypatch.setattr(rd, "produce_video", produce)
        monkeypatch.setattr(rd, "_monotonic", self.clock)
        monkeypatch.setattr(rd, "download", lambda url, **kw: _AUDIO)
        monkeypatch.setattr(A, "plan", plan)
        if not real_render:
            monkeypatch.setattr(A, "render", render)

    def go(self) -> Dict[str, Any]:
        self.produced = rd.stage_render(self.api, self.run, {"script": self.script, "fonts_dir": FONTS_DIR,
                                                             "template_id": "money_map"},
                                        skip=_Skip, uploader=lambda *a, **k: None,
                                        hasher=lambda b: hashlib.sha256(b).hexdigest())
        return self.produced

    @property
    def video_md(self) -> Dict[str, Any]:
        (v,) = [r for r in self.api.registered if r.get("kind") == "video"]
        return v["metadata"]

    def server_accepts(self) -> None:
        """The SERVER's fences over what was registered: the request schema's shape of the mm_anim keys, then the
        declared timeline + the animation declaration against the narration (`_check_declared_timeline`)."""
        md = self.video_md
        sch._validate_mm_anim_metadata("video", md)
        from app.services.marketing import news_templates

        out = TA._server_output(self.script, self.out)
        out["logos"] = [{"key": r["key"], "name": r["name"], "url": None, "sha256": None, "bytes": None,
                         "width": None, "height": None} for r in news_templates.logo_refs(out)]
        import test_marketing_news_templates as NT

        run = {"id": "run-anim", "run_date": NT.THU.isoformat()}
        mrs.MarketingRunService._check_declared_timeline("run-anim", run, out, md, {"words": self.words},
                                                         md["onscreen_text"], out["opening_card"])


def _server_registers(day: "_Day", monkeypatch, *, drop: Tuple[str, ...] = ()) -> Dict[str, Any]:
    """Fix pass 2026-12-06 (F14): the worker↔server JOIN — the day's accepted output stored on a real
    MarketingRunService over the fake database, the day's narration registered (ready) with ITS timed words, then the
    video registered with EXACTLY the metadata this render stage built (its real AnimPlan's `onscreen_text`, its
    `mm_anim*` declarations), minus `drop` (a string removed from what it declares). Every server fence of a video
    runs: the allow-list and its required strings (`_check_onscreen_text`), the declared timeline."""
    import asyncio
    import uuid
    from datetime import datetime, timezone

    import test_marketing_news_templates as NT
    import test_marketing_run_service as RS
    from app.services.marketing import news_templates

    for name, value in (("MARKETING_RUN_STALE_SECONDS", 3600), ("MARKETING_MAX_RUN_ATTEMPTS", 6),
                        ("MARKETING_AUTO_PUBLISH", False), ("MARKETING_VIDEO_EXTRA_PLATFORMS", ""),
                        ("MARKETING_POST_WEEKDAYS", "mon,tue,thu,sat"), ("MARKETING_INSTAGRAM_TRIAL_MODE", "off")):
        monkeypatch.setattr(mrs.settings, name, value)
    RS._declared_spotlight_lane(monkeypatch, mrs.settings)
    out = TA._server_output(day.script, day.out)
    out["logos"] = [{"key": r["key"], "name": r["name"], "url": None, "sha256": None, "bytes": None, "width": None,
                     "height": None} for r in news_templates.logo_refs(out)]
    out["post_formats"] = {"tiktok": "video"}
    out["judge"] = {"mode": "enforce"}
    md = dict(day.video_md)
    md["onscreen_text"] = [t for t in md["onscreen_text"] if t not in drop]

    async def go() -> Dict[str, Any]:
        fake = RS.FakeSupabase()
        svc = mrs.MarketingRunService(supabase=fake)
        svc.fake = fake
        row, _ = await svc.claim_run(NT.THU, worker_version="v6", dry_run=True,
                                     now=datetime(2026, 11, 19, 21, 30, tzinfo=timezone.utc), claim_nonce=RS._n(),
                                     capabilities=tuple(sch.WORKER_CAPABILITIES))
        rid = row["id"]
        _, ours = await svc.insert_script({"run_id": rid, "status": "accepted", "source_ref": out["source_ref"],
                                           "template_id": "money_map", "generation_id": str(uuid.uuid4()),
                                           "output": out})
        assert ours
        voice, _ = await svc.register_asset(rid, kind="audio", ext="m4a", sha256="a" * 64, size_bytes=10,
                                            duration_seconds=day.seconds, metadata={"words": day.words},
                                            claim=RS._holder(svc, rid))
        next(a for a in fake.tables[mrs.ASSETS].rows if a.get("id") == voice["id"])["status"] = "ready"
        asset, _ = await svc.register_asset(rid, kind="video", ext="mp4", sha256="b" * 64, size_bytes=1,
                                            metadata={**md, "voice_asset_id": voice["id"]},
                                            claim=RS._holder(svc, rid))
        return asset

    return asyncio.run(go())


def _build_up_words(script: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], float]:
    """Today's build-up narration + the store line (the voice stage's `voice` fallback)."""
    block = script["build_up"]
    lines = [block["hook"], *block["video_script"], cards.end_card(script).voice]
    out, t = [], 0.2
    for i, line in enumerate(lines):
        for w in line.split():
            out.append({"line": i, "w": w, "s": round(t, 3), "e": round(t + 0.3, 3)})
            t += 0.34
        t += 0.35
    return out, round(t, 3)


# ── the mirrors ─────────────────────────────────────────────────────────────────────────────────────────────────────


def test_the_render_stages_mirrors_are_the_servers():
    assert rd.MM_ANIM_FALLBACK_REASONS == sch.MM_ANIM_FALLBACK_REASONS
    assert rd.RUN_META_MM_ANIM_RENDER_TRY == sch.RUN_META_MM_ANIM_RENDER_TRY == "mm_anim_render_try"
    assert rd.RUN_META_MM_ANIM_RENDER_DRAWN == sch.RUN_META_MM_ANIM_RENDER_DRAWN == "mm_anim_render_drawn"
    assert wm.ANIM_FILTERS == video.ANIM_FILTERS
    assert rd.ANIM_BUDGET_SECONDS == 150.0 <= video.RENDER_TIMEOUT_SECONDS / 2
    assert len(rd.ANIM_CARD_KINDS) == 5


@pytest.mark.parametrize("exc, reason", [
    (D.AnimRefused("guard"), "refused"),
    (video.RenderTimeout("t"), "timeout"),
    (video.RenderOOM("o"), "oom"),
    (video.LoudnessFailed("l"), "loudness"),
    (video.RenderFailed("f"), "render_failed"),
    (video.RenderRejected("r"), "render_failed"),
    (OSError("disk"), "render_failed"),
    (ValueError("pillow"), "render_failed"),
])
def test_each_failure_class_is_its_declared_reason(exc, reason):
    assert rd.mm_anim_fallback_reason(exc) == reason and reason in sch.MM_ANIM_FALLBACK_REASONS


def test_render_key_keeps_a_static_key_byte_for_byte_and_keys_the_animation_apart():
    base = dict(audio_sha256="a" * 64, words=[{"w": "x", "s": 0, "e": 1}], card_texts=[["x"]], threads=2,
                card_version="c", video_version="v", max_seconds=60.0, layout_engine="basic")
    static = rd.render_key(**base)
    assert rd.render_key(**base, anim=None) == static
    anim = rd.render_key(**base, anim=A.ANIM_RENDER_VERSION, anim_block={"variants": []})
    assert anim != static
    assert anim != rd.render_key(**base, anim=A.ANIM_RENDER_VERSION, anim_block={"variants": [1]})
    for bad in ("", 7):
        with pytest.raises(ValueError):
            rd.render_key(**base, anim=bad)
    with pytest.raises(ValueError):
        rd.render_key(**base, anim_block={"variants": []})


# ── success ──────────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("rec, teach, narration", [("nike", True, cards.NARRATION_MM_ANIM_TEACH),
                                                   ("nike", False, cards.NARRATION_MM_ANIM),
                                                   ("rivian", True, cards.NARRATION_MM_ANIM)])
def test_an_animated_narration_renders_the_animation_and_declares_it(monkeypatch, caplog, rec, teach, narration):
    caplog.set_level(logging.INFO, logger="marketing.render")
    day = _Day(monkeypatch, rec=rec, teach=teach, narration=narration, anim_seconds=40.0)
    assert set(day.go()) == {"video_asset_id"}
    assert not day.static, "no static render when the animation succeeds"
    (p,) = day.plans
    assert p.variant == narration
    (call,) = day.anim_calls
    # the animation's deadline is ABSOLUTE time.monotonic(), ANIM_BUDGET_SECONDS from the stage's ffmpeg clock
    assert abs(call["deadline"] - (time.monotonic() + rd.ANIM_BUDGET_SECONDS)) < 30
    assert call["narration_file"] == "narration.m4a" and call["fonts_dir"] == "fonts" and call["out_file"] == "anim.mp4"
    md = day.video_md
    assert md[sch.ASSET_METADATA_MM_ANIM] is True
    assert md[sch.ASSET_METADATA_MM_ANIM_TEACH] == p.teach
    assert (p.teach is None) is (narration == cards.NARRATION_MM_ANIM)
    assert sch.ASSET_METADATA_MM_ANIM_FALLBACK not in md and "build_up_fallback" not in md
    stats = md[sch.ASSET_METADATA_MM_ANIM_STATS]
    assert stats == {"frames": p.frames, "draw_ms_mean": 31.5, "encode_s": 12.25, "lufs": -14.0, "true_peak": -1.6,
                     "tries": 1, "speed": 1.05, "voice_tries": 1}
    assert md["onscreen_text"] == list(p.onscreen)
    assert md["video_version"] == video.ANIM_VIDEO_VERSION and md["card_kinds"] == list(rd.ANIM_CARD_KINDS)
    assert md["build_up"] is True and md["end_line"] is True
    assert cards.VIDEO_FEATURE_MM_ANIMATED in md["video_features"]
    # its OWN key: not the static fallback's
    assert md["render_key"] != _static_key(monkeypatch, rec, teach, narration)
    (v,) = [r for r in day.api.registered if r["kind"] == "video"]
    assert v["duration_seconds"] == round(p.seconds, 3)
    day.server_accepts()
    assert any("mm_anim video run_id=run-anim" in r.getMessage() and "mm_anim=True" in r.getMessage()
               for r in caplog.records)


def _static_key(monkeypatch, rec, teach, narration) -> str:
    """The render key the static fallback video of the same day carries."""
    day = _Day(monkeypatch, rec=rec, teach=teach, narration=narration, render_raises=video.RenderFailed("x"))
    day.go()
    return day.video_md["render_key"]


# ── every failure: today's build-up video over the SAME narration ─────────────────────────────────────────────────


_FAILURES = [
    ("plan_refused", dict(plan_raises=D.AnimRefused("cast", "no fit")), "refused"),
    ("render_refused", dict(render_raises=D.AnimRefused("guard", "overlap")), "refused"),
    ("timeout", dict(render_raises=video.RenderTimeout("deadline"), anim_seconds=150.0), "timeout"),
    ("oom", dict(render_raises=video.RenderOOM("killed"), anim_seconds=20.0), "oom"),
    ("failed", dict(render_raises=video.RenderFailed("exit 1"), anim_seconds=5.0), "render_failed"),
    ("rejected", dict(render_raises=video.RenderRejected("probe"), anim_seconds=5.0), "render_failed"),
    ("loudness", dict(render_raises=video.LoudnessFailed("-9 LUFS"), anim_seconds=30.0), "loudness"),
    ("oserror", dict(render_raises=OSError("no space left"), anim_seconds=1.0), "render_failed"),
    ("pillow", dict(render_raises=ValueError("bad image"), anim_seconds=1.0), "render_failed"),
    ("marker_patch", dict(fail_marker=True), "render_failed"),
]


@pytest.mark.parametrize("name, kw, reason", _FAILURES, ids=[f[0] for f in _FAILURES])
def test_any_anim_failure_falls_back_to_the_static_video(monkeypatch, caplog, name, kw, reason):
    caplog.set_level(logging.INFO, logger="marketing.render")
    day = _Day(monkeypatch, **kw)
    assert set(day.go()) == {"video_asset_id"}
    (static,) = day.static
    variant = cards.mm_anim(day.script, tuple(day.script["video_features"])).variant(cards.NARRATION_MM_ANIM_TEACH)
    # the static frames follow the ANIMATED narration's rows (its lines), timed on its words
    assert static["build_up_rows"] == list(variant.rows)
    assert static["words"] == day.words
    spent = kw.get("anim_seconds", 0.0)
    assert static["ffmpeg_timeout"] == pytest.approx(video.RENDER_TIMEOUT_SECONDS - spent)
    md = day.video_md
    assert md[sch.ASSET_METADATA_MM_ANIM] is False and md[sch.ASSET_METADATA_MM_ANIM_FALLBACK] == reason
    assert sch.ASSET_METADATA_MM_ANIM_TEACH not in md and sch.ASSET_METADATA_MM_ANIM_STATS not in md
    assert md["video_version"] == video.VIDEO_RENDER_VERSION and md["build_up"] is True
    assert cards.VIDEO_FEATURE_MM_ANIMATED in md["video_features"]
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR and "the animation failed" in r.getMessage()]
    assert len(errors) == 1 and errors[0].exc_info is not None and f"mm_anim_fallback={reason}" in errors[0].getMessage()
    assert any(r.levelno == logging.WARNING and "today's build-up video over the animated narration" in r.getMessage()
               for r in caplog.records)
    if name == "marker_patch":
        assert not day.anim_calls and not day.plans
    elif name != "plan_refused":
        assert day.api.marker_patches() == [3]
    day.server_accepts()


def test_the_static_key_never_carries_the_animation_and_the_animated_key_carries_it_once(monkeypatch):
    """The static fallback's key is the key of what it DRAWS (no animation: never `mm_animated`, so a day keys the same
    static video with or without the feature beside it), the animated video's carries `mm_animated` once, with
    ANIM_RENDER_VERSION and the block."""
    seen: List[Dict[str, Any]] = []
    real = rd.render_key

    def spy(**kw):
        seen.append(kw)
        return real(**kw)

    monkeypatch.setattr(rd, "render_key", spy)
    _Day(monkeypatch, anim_seconds=1.0).go()
    static = [kw for kw in seen if kw.get("anim") is None]
    anim = [kw for kw in seen if kw.get("anim") is not None]
    assert static and anim
    for kw in static:
        assert cards.VIDEO_FEATURE_MM_ANIMATED not in kw["video_features"]
        assert kw["video_version"] == video.VIDEO_RENDER_VERSION
    (kw,) = anim
    assert list(kw["video_features"]).count(cards.VIDEO_FEATURE_MM_ANIMATED) == 1
    assert kw["anim"] == A.ANIM_RENDER_VERSION and kw["video_version"] == video.ANIM_VIDEO_VERSION
    assert kw["anim_block"] == _script()[0]["mm_anim"]


def test_a_render_marker_means_interrupted_and_is_never_animated_again(monkeypatch, caplog):
    for where in ("run", "listing"):
        caplog.clear()
        kw = ({"run_md": {rd.RUN_META_MM_ANIM_RENDER_TRY: 2}} if where == "run"
              else {"listing_top": {rd.RUN_META_MM_ANIM_RENDER_TRY: 2}})
        day = _Day(monkeypatch, **kw)
        day.go()
        assert not day.anim_calls and not day.plans and day.api.marker_patches() == []
        (static,) = day.static
        assert "ffmpeg_timeout" not in static          # nothing of the clock was spent: today's full budget
        md = day.video_md
        assert md[sch.ASSET_METADATA_MM_ANIM] is False and md[sch.ASSET_METADATA_MM_ANIM_FALLBACK] == "interrupted"
        assert any(r.levelno == logging.ERROR and "interrupted" in r.getMessage() for r in caplog.records)
        day.server_accepts()


# ── fix pass 2026-12-06 (F6): "drew it, then lost the video" is told apart from a death inside the animation ──────


_DRAWN = rd.RUN_META_MM_ANIM_RENDER_DRAWN


def test_a_drawn_animation_patches_its_drawn_marker_before_registering(monkeypatch):
    day = _Day(monkeypatch, anim_seconds=10.0)
    day.go()
    assert day.api.marker_patches() == [3] and day.api.marker_patches(_DRAWN) == [3]
    kinds = [c if c != "update_run" else next(iter(kw["metadata"])) for c, kw in day.api.calls
             if c != "update_run" or kw.get("metadata")]
    assert kinds.index(rd.RUN_META_MM_ANIM_RENDER_TRY) < kinds.index(_DRAWN) < kinds.index("register")


@pytest.mark.parametrize("kw", [dict(render_raises=video.RenderFailed("exit 1")),
                                dict(plan_raises=D.AnimRefused("cast", "no fit")), dict(fail_marker=True)])
def test_a_failed_animation_never_claims_it_was_drawn(monkeypatch, kw):
    day = _Day(monkeypatch, **kw)
    day.go()
    assert day.api.marker_patches(_DRAWN) == [] and day.video_md[sch.ASSET_METADATA_MM_ANIM] is False


@pytest.mark.parametrize("where", ["run", "listing"])
@pytest.mark.parametrize("drawn, wording", [(2, "DREW the animation"), (1, "started the animation"),
                                            (None, "started the animation")])
def test_a_reclaim_tells_a_drawn_animation_from_a_crash(monkeypatch, caplog, where, drawn, wording):
    md = {rd.RUN_META_MM_ANIM_RENDER_TRY: 2, **({_DRAWN: drawn} if drawn is not None else {})}
    day = _Day(monkeypatch, **({"run_md": md} if where == "run" else {"listing_top": md}))
    with caplog.at_level(logging.ERROR, logger="marketing.render"):
        day.go()
    assert not day.anim_calls and not day.plans and day.api.marker_patches() == [] == day.api.marker_patches(_DRAWN)
    assert day.video_md[sch.ASSET_METADATA_MM_ANIM_FALLBACK] == "interrupted"
    msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR and "earlier attempt" in r.getMessage()]
    assert len(msgs) == 1 and wording in msgs[0] and "run_id=run-anim" in msgs[0]
    day.server_accepts()


def test_a_refused_drawn_marker_keeps_the_animated_video(monkeypatch, caplog):
    day = _Day(monkeypatch, fail_drawn=True, anim_seconds=10.0)
    with caplog.at_level(logging.WARNING, logger="marketing.render"):
        day.go()
    assert day.video_md[sch.ASSET_METADATA_MM_ANIM] is True and not day.static
    assert "drawn marker was not written (RuntimeError: drawn PATCH refused)" in caplog.text
    day.server_accepts()


# ── fix pass 2026-12-06 (F14): what the render stage registers is what the server's fences accept ─────────────────


@pytest.mark.parametrize("rec, teach, narration", [("nike", True, cards.NARRATION_MM_ANIM_TEACH),
                                                   ("rivian", True, cards.NARRATION_MM_ANIM)])
def test_the_servers_fences_accept_the_animated_video_this_stage_registers(monkeypatch, rec, teach, narration):
    day = _Day(monkeypatch, rec=rec, teach=teach, narration=narration, anim_seconds=10.0)
    day.go()
    md = day.video_md
    assert md[sch.ASSET_METADATA_MM_ANIM] is True
    asset = _server_registers(day, monkeypatch)
    assert asset["kind"] == "video" and asset["metadata"][sch.ASSET_METADATA_MM_ANIM] is True
    # the strings the server REQUIRES are among what the animation declares: the opening card's kicker and headline,
    # the short end card's note and date, and "Sample data" beside the sample figures
    from app.services.marketing import money_map_anim, template_onscreen

    out = TA._server_output(day.script, day.out)
    drawn = set(md["onscreen_text"])
    assert drawn & set(money_map_anim.APP_SAMPLE_VALUES) and money_map_anim.APP_SAMPLE_LABEL in drawn
    assert out[sch.END_CARD_KEY]["note"] in drawn and out[sch.END_CARD_KEY]["date"] in drawn
    card = out["opening_card"]
    assert card["kicker"] in drawn and card["headline"] in drawn
    assert drawn & set(template_onscreen.opening_strings(card, out["logo_refs"])) >= {card["kicker"], card["headline"]}


@pytest.mark.parametrize("what", ["sample_label", "end_note", "headline", "foreign"])
def test_the_join_is_not_vacuous(monkeypatch, what):
    """The broken twins: the same registration minus a REQUIRED string, or plus a foreign one, is a 422."""
    from app.services.marketing import money_map_anim

    day = _Day(monkeypatch, rec="nike", teach=True, narration=cards.NARRATION_MM_ANIM_TEACH, anim_seconds=10.0)
    day.go()
    out = TA._server_output(day.script, day.out)
    if what == "foreign":
        md = day.video_md
        md["onscreen_text"] = [*md["onscreen_text"], "Buy now"]
        drop: Tuple[str, ...] = ()
    else:
        drop = {"sample_label": (money_map_anim.APP_SAMPLE_LABEL,), "end_note": (out[sch.END_CARD_KEY]["note"],),
                "headline": (out["opening_card"]["headline"],)}[what]
    with pytest.raises(mrs.MarketingRequestInvalid):
        _server_registers(day, monkeypatch, drop=drop)


def test_reuse_finds_the_animated_video_then_the_static_fallback_before_rendering_again(monkeypatch):
    first = _Day(monkeypatch, anim_seconds=10.0)
    first.go()
    anim_key = first.video_md["render_key"]
    fallback = _Day(monkeypatch, render_raises=video.RenderFailed("x"))
    fallback.go()
    static_key = fallback.video_md["render_key"]
    assert anim_key != static_key

    def ready(i, key):
        return {"id": f"video-{i}", "kind": "video", "status": "ready", "metadata": {"render_key": key}}

    # the animated video an earlier attempt registered: reused, nothing rendered, no marker
    again = _Day(monkeypatch, extra_assets=[ready(1, static_key), ready(2, anim_key)],
                 run_md={rd.RUN_META_MM_ANIM_RENDER_TRY: 2})
    assert again.go() == {"video_asset_id": "video-2"}
    assert not again.static and not again.anim_calls and not again.api.registered and not again.api.marker_patches()
    # only the static fallback: reused — never animated again
    again = _Day(monkeypatch, extra_assets=[ready(1, static_key)])
    assert again.go() == {"video_asset_id": "video-1"}
    assert not again.static and not again.anim_calls and not again.api.marker_patches()


def test_a_static_narration_under_the_frozen_feature_declares_voice(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="marketing.render")
    day = _Day(monkeypatch, narration=cards.NARRATION_BUILD_UP)
    day.go()
    assert not day.anim_calls and not day.plans and day.api.marker_patches() == []
    (static,) = day.static
    assert "ffmpeg_timeout" not in static and static["build_up_rows"] == list(day.script["build_up"]["rows"])
    md = day.video_md
    assert md[sch.ASSET_METADATA_MM_ANIM] is False and md[sch.ASSET_METADATA_MM_ANIM_FALLBACK] == "voice"
    day.server_accepts()


def test_a_day_without_the_feature_is_todays_keyword_for_keyword(monkeypatch):
    day = _Day(monkeypatch, narration=cards.NARRATION_BUILD_UP, features=("build_up", "short_end"))
    day.go()
    (static,) = day.static
    assert "ffmpeg_timeout" not in static and not day.anim_calls and day.api.marker_patches() == []
    md = day.video_md
    assert not {k for k in md if k.startswith("mm_anim")}
    assert md["video_version"] == video.VIDEO_RENDER_VERSION
    assert cards.VIDEO_FEATURE_MM_ANIMATED not in md["video_features"]


# ── the ONE ffmpeg clock ─────────────────────────────────────────────────────────────────────────────────────────


def test_the_animation_the_static_video_and_its_effects_fallback_share_one_300s_clock(monkeypatch):
    """The worst case DESIGN §3.4 budgets: the animation times out at its 150 s, today's static render (with its
    frozen entrance + SFX) fails after 60 s, and the effects-off fallback gets what is left — 90 s, never a second
    300 s. The three together stay inside RENDER_TIMEOUT_SECONDS."""
    day = _Day(monkeypatch, features=TA.ALL_FEATS, render_raises=video.RenderTimeout("deadline"), anim_seconds=150.0,
               static_seconds=[60.0, 0.0], static_raises=[video.RenderFailed("entrance"), None])

    # the first static render reported effects (an entrance that drew frames, sound effects in the bed)
    orig = rd.produce_video

    def produce(**kw):
        if kw.get("effects") is not None and len(day.static) == 0:
            kw["effects"].update(entrance_frames=12, sfx_events=3)
        return orig(**kw)

    monkeypatch.setattr(rd, "produce_video", produce)
    day.go()
    first, second = day.static
    assert first["ffmpeg_timeout"] == pytest.approx(video.RENDER_TIMEOUT_SECONDS - 150.0)
    assert second["ffmpeg_timeout"] == pytest.approx(video.RENDER_TIMEOUT_SECONDS - 150.0 - 60.0)
    assert 150.0 + 60.0 + second["ffmpeg_timeout"] <= video.RENDER_TIMEOUT_SECONDS
    md = day.video_md
    assert md[sch.ASSET_METADATA_MM_ANIM_FALLBACK] == "timeout" and md["effects_fallback"]
    day.server_accepts()


def test_an_animation_that_used_the_whole_clock_leaves_no_static_render(monkeypatch):
    day = _Day(monkeypatch, render_raises=video.RenderTimeout("deadline"),
               anim_seconds=video.RENDER_TIMEOUT_SECONDS + 1)
    with pytest.raises(video.RenderTimeout):
        day.go()
    assert not day.static and not day.api.registered and day.api.marker_patches() == [3]


# ── a REAL animator against a fake, hanging ffmpeg ─────────────────────────────────────────────────────────────────


_FAKE_FFMPEG = """#!{python}
import os, sys, time
open(os.path.join(os.getcwd(), "fake_ffmpeg_started"), "w").close()
time.sleep(120)
"""
_FAKE_FFPROBE = """#!{python}
import json
print(json.dumps({{"streams": [{{"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000",
                                 "channels": 1}}], "format": {{"duration": "{seconds}"}}}}))
"""


def test_a_hanging_ffmpeg_times_out_into_the_static_video(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    day = _Day(monkeypatch, real_render=True)
    for name, body in (("ffmpeg", _FAKE_FFMPEG.format(python=sys.executable)),
                       ("ffprobe", _FAKE_FFPROBE.format(python=sys.executable, seconds=day.seconds))):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    # the plan (Pillow stills, seconds) is drawn before the clock this test shortens: cached outside it
    script_plan = A.plan(day.script, day.words, day.seconds, features=day.script["video_features"],
                         logos=TA._logos(day.script), font_path=TA.FONT, run_id="t")
    monkeypatch.setattr(A, "plan", lambda *a, **k: script_plan)
    started_files: List[Path] = []
    real_render = A.render

    def render(p, **kw):
        out = None
        try:
            out = real_render(p, **kw)
        finally:
            started_files.extend(Path(kw["workdir"]).glob("fake_ffmpeg_started"))
        return out

    monkeypatch.setattr(A, "render", render)
    monkeypatch.setattr(rd, "ANIM_BUDGET_SECONDS", 3.0)
    t0 = time.monotonic()
    day.go()
    assert time.monotonic() - t0 < 30, "the hanging ffmpeg was killed at the animation's deadline"
    assert started_files, "the fake ffmpeg really ran (loudness pass 1) before the deadline"
    (static,) = day.static
    md = day.video_md
    assert md[sch.ASSET_METADATA_MM_ANIM] is False and md[sch.ASSET_METADATA_MM_ANIM_FALLBACK] == "timeout"
    assert static["build_up_rows"] == list(script_plan.rows)
    day.server_accepts()
