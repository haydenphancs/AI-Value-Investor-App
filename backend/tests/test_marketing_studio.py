"""The weekend review (migration 222): the rules one approved story must pass, the web step that releases it, the days it
takes from the daily lanes, and the laptop page's door."""

import importlib.util
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.schemas import marketing as schemas
from app.services.marketing import digest_service, outlet_base, post_copy, publisher_service
from app.services.marketing import run_service as mrs
from app.services.marketing import studio_rules as R
from app.services.marketing import studio_service as S
from tests.test_marketing_run_service import FakeSupabase, _Query, _Table, _unique_violation

BACKEND = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("marketing_studio", BACKEND / "scripts" / "marketing_studio.py")
page = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(page)

DAY = date(2026, 12, 22)                                         # a Tuesday
NIGHT = datetime(2026, 12, 23, 0, 5, tzinfo=timezone.utc)        # 19:05 ET on DAY
BODY = "What makes Nvidia money?\n\nEvery $100 it takes in: $90 data centers, $7 gaming, $3 everything else."
CAPTIONS = {f: BODY for p in R.PLATFORMS for f in R.body_fields(p)} | {"youtube_title": "What makes Nvidia money?"}


class _Items(_Table):
    """marketing_studio_items with 222's partial unique index and column defaults."""

    def insert(self, payload):
        for r in self.rows:
            if (r["run_date"], r["lane"]) == (payload["run_date"], payload["lane"]) and (
                    r["status"] != "cancelled" or r.get("run_id")):
                raise _unique_violation(("run_date", "lane"))
        return super().insert(payload)


class _State(_Table):
    def upsert(self, payload):
        self.rows[:] = [r for r in self.rows if r["id"] != payload["id"]]
        return _Query(self, "insert", payload)


@pytest.fixture
def svc(monkeypatch):
    fake = FakeSupabase()
    fake.tables[S.ITEMS] = _Items([("id",)], {"status": "scheduled", "version": 1, "released": list, "run_id": None,
                                              "dry_run": False, "last_error": None})
    fake.tables[S.STATE] = _State([("id",)], {})
    service = mrs.MarketingRunService(supabase=fake)
    service.fake = fake
    for mod in (S, publisher_service, digest_service):
        monkeypatch.setattr(mod, "get_marketing_run_service", lambda: service)
    monkeypatch.setattr(mrs.settings, "MARKETING_STUDIO_ENABLED", True)
    monkeypatch.setattr(mrs.settings, "MARKETING_X_IMAGES", True)
    monkeypatch.setattr(mrs.settings, "MARKETING_FIRST_COMMENT_PLATFORMS", "")
    monkeypatch.setattr(S, "_last_beat", None)
    sent = []

    async def send(chat, text, **kw):
        sent.append(text)
        return True, None, False
    monkeypatch.setattr(digest_service, "_send_one", send)
    service.sent = sent
    return service


def rows(svc, table):
    return svc.fake.tables[table].rows


def fresh_at(post, now, today=DAY):
    """`run_service.is_fresh` as it answers at `now`. It takes no clock: it reads `datetime.now` from its own module, so
    that binding is the one pinned. Asked against the real clock, a post of the fixed DAY went stale at 21:00 UTC that day
    (X's send_by), and the test failed on every run after it."""
    class _Pinned(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is None else now.astimezone(tz)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(mrs, "datetime", _Pinned)
        return mrs.is_fresh(post, today)


def story(day=DAY, lane="studio_a", platforms=R.PLATFORMS, item_id="11111111-1111-4111-8111-111111111111", **over):
    posts = []
    for p in platforms:
        c = R.compose(p, CAPTIONS, topic="company", day=day)
        assert c["problems"] == [], (p, c)
        posts.append({"platform": p, "format": R.FORMAT_OF[p], "title": c["title"], "caption": c["caption"],
                      "at": R.at_utc(day, R.DEFAULT_TIME_ET[p]).isoformat()})
    return {"id": item_id, "slug": "2026-nvda-money", "run_date": day.isoformat(), "lane": lane, "topic": "company",
            "title": "What makes Nvidia money?", "subjects": ["NVDA"], "sources": [{"label": "NVIDIA annual report"}],
            "posts": posts, "dry_run": False, "media": {
                "video": {"path": f"studio/{item_id}/v.mp4", "sha256": "a" * 64, "bytes": 2_000_000, "width": 1080,
                          "height": 1920, "seconds": 27.5},
                "image": {"path": f"studio/{item_id}/i.jpg", "sha256": "b" * 64, "bytes": 120_000, "width": 1080,
                          "height": 1350, "alt": {"title": "What makes Nvidia money?", "paragraphs": ["$90", "$7"]}}}, **over}


async def put(svc, item=None, files=True):
    item = item or story()
    saved = await S.schedule(svc.sb, item)
    if files:
        for kind, m in item["media"].items():
            svc.fake.objects.add(m["path"])
            svc.fake.object_meta[m["path"]] = {"size": m["bytes"],
                                               "mimetype": "video/mp4" if kind == "video" else "image/jpeg"}
    return saved


# ── the rules ───────────────────────────────────────────────────────────────────────────────────


def test_a_good_story_passes_and_every_platform_has_one_recordable_format():
    assert R.item_problems(story()) == []
    for p, f in R.FORMAT_OF.items():
        assert f in schemas.recordable_formats(p)
    assert set(R.FORMAT_OF) == set(schemas.POST_FORMATS_BY_PLATFORM) == set(R.DEFAULT_TIME_ET)


@pytest.mark.parametrize("change,word", [
    (lambda i: i.update(topic="prices"), "topic"),
    (lambda i: i.update(lane="main"), "slot"),
    (lambda i: i.update(sources=[]), "source"),
    (lambda i: i.update(sources=[{"label": "  "}]), "source"),
    (lambda i: i.update(title=" "), "title"),
    (lambda i: i.update(slug="../x"), "name"),
    (lambda i: i.update(run_date="soon"), "day"),
    (lambda i: i.update(posts=[]), "platform"),
    (lambda i: i["posts"].append(dict(i["posts"][0])), "repeated"),
    (lambda i: i["posts"][0].update(format="image"), "cannot post"),
    (lambda i: i["posts"][0].update(at="2026-12-24T00:00:00+00:00"), "time"),
    (lambda i: i["posts"][0].update(at="2026-12-22T19:00:00"), "time"),
    (lambda i: i["posts"][0].update(at=None), "time"),
    (lambda i: i["posts"][0].update(caption="No disclaimer here at all."), "disclaimer"),
    (lambda i: i["posts"][0].update(caption="A hot stock. " + i["posts"][0]["caption"]), "hot"),
    (lambda i: i["posts"][0].update(caption="Profit will double. " + i["posts"][0]["caption"]), "will"),
    (lambda i: i["media"].pop("image"), "needs a picture"),
    (lambda i: i["media"]["video"].update(width=1920, height=1080), "1080×1920"),
    (lambda i: i["media"]["video"].update(seconds=61), "seconds"),
    (lambda i: i["media"]["video"].update(seconds=float("nan")), "seconds"),
    (lambda i: i["media"]["image"].update(bytes=950_001), "over"),
    (lambda i: i["media"]["image"].update(alt={}), "description"),
    (lambda i: i["media"]["video"].update(sha256=""), "fingerprint"),
    (lambda i: i.update(media={}), "no video"),
    (lambda i: i.update(media=None, posts="x"), "no video"),
])
def test_a_bad_story_is_refused_and_says_why(change, word):
    item = story()
    change(item)
    assert any(word in p for p in R.item_problems(item)), R.item_problems(item)


def test_yesterdays_caption_cannot_go_out_today():
    item = story()
    item["posts"][0]["caption"] = item["posts"][0]["caption"].replace("Dec 22", "Dec 21")
    assert any("disclaimer" in p for p in R.item_problems(item))


def test_compose_names_what_to_fix():
    got = R.compose("x", {"x": "word " * 80}, topic="company", day=DAY)
    assert any("characters too long" in p for p in got["problems"]) and got["length"] > got["limit"]
    assert "the caption is missing or too short" in R.compose("threads", {}, topic="company", day=DAY)["problems"]
    assert "the YouTube title is missing" in R.compose("youtube", {"youtube_description": BODY}, topic="company", day=DAY)["problems"]
    assert R.compose("x", {"x": BODY}, topic="lesson", day=DAY)["caption"].endswith("Not investment advice. Dec 22, 2026")


@pytest.mark.parametrize("text,word", [("See nvidia.com for it.", "link"), ("Ask @nvidia about it.", "@name"),
                                       ("$NVDA and $AMD both do this.", "$TICKER")])
def test_what_x_and_bluesky_refuse_is_said_while_it_can_be_fixed(text, word):
    for p in ("x", "bluesky"):
        assert any(word in x for x in R.compose(p, {p: f"What makes it money? {text}"}, topic="company", day=DAY)["problems"])
        item = story(platforms=(p,))
        item["posts"][0]["caption"] = f"{text} " + item["posts"][0]["caption"]
        assert any(word in x for x in R.item_problems(item))
    assert not any(word in x for x in R.compose("tiktok", {"tiktok": f"What makes it money? {text}"}, topic="company", day=DAY)["problems"])


def test_every_topic_has_a_class_and_hashtags():
    for t, topic in R.TOPICS.items():
        assert topic.content_class in schemas.CONTENT_CLASSES
        assert R.compose("tiktok", {"tiktok": BODY}, topic=t, day=DAY)["problems"] == []


def test_times_are_new_york_times_in_summer_and_winter():
    assert R.at_utc(date(2026, 12, 22), "19:00").hour == 0 and R.at_utc(date(2026, 7, 1), "19:00").hour == 23
    for bad in ("25:00", "7pm", None, "19:60", "19:00:00"):
        with pytest.raises(ValueError):
            R.at_utc(DAY, bad)
    assert page.at_home(DAY, "17:00") == R.at_utc(DAY, "19:00")
    assert R.default_platforms(date(2026, 12, 26), video=True, image=True) == ["tiktok", "instagram", "facebook", "youtube",
                                                                               "threads", "x", "bluesky"]


# ── the release step ────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_each_platform_is_released_at_its_own_time_once(svc):
    await put(svc)
    await S.release_cycle(datetime(2026, 12, 22, 14, 59, tzinfo=timezone.utc))      # 9:59 ET: nothing is due yet
    assert rows(svc, mrs.RUNS) == [] and rows(svc, mrs.POSTS) == []
    await S.release_cycle(datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc))       # 10:00 ET: X
    assert [p["platform"] for p in rows(svc, mrs.POSTS)] == ["x"]
    assert [a["kind"] for a in rows(svc, mrs.ASSETS)] == ["card"]
    assert rows(svc, S.ITEMS)[0]["status"] == "scheduled"
    await S.release_cycle(NIGHT)
    await S.release_cycle(NIGHT + timedelta(minutes=10))
    posts = rows(svc, mrs.POSTS)
    assert sorted(p["platform"] for p in posts) == sorted(R.PLATFORMS) and len(rows(svc, mrs.RUNS)) == 1
    item, run = rows(svc, S.ITEMS)[0], rows(svc, mrs.RUNS)[0]
    # A list, not a set: a platform marked released a second time (X again at NIGHT) would hide inside a set.
    assert item["status"] == "done" and sorted(item["released"]) == sorted(R.PLATFORMS) and item["run_id"] == run["id"]
    assert (run["status"], run["lane"], run["content_class"]) == ("media_ready", "studio_a", "F")
    for p in posts:
        assert p["metadata"]["dry_run"] is False and p["approved_by"] == S.APPROVED_BY
        assert p["metadata"]["made_with_ai"] is True
        at = R.at_utc(DAY, R.DEFAULT_TIME_ET[p["platform"]])
        assert p["metadata"]["send_by"] == (at + R.LATE_LIMIT).isoformat()
        assert mrs.post_lane(p) == "studio_a" and mrs.post_run_date(p) == DAY
        # Still sendable at its own time, closed the minute its late limit runs out, whatever the real clock says.
        assert fresh_at(p, at) and fresh_at(p, at + R.LATE_LIMIT)
        assert not fresh_at(p, at + R.LATE_LIMIT + timedelta(minutes=1))
        late = p["platform"] == "threads"           # due at noon, first looked at 19:05 (LinkedIn: 13:00, just over 6 h)
        assert p["status"] == ("skipped" if late or p["platform"] == "linkedin" else "approved"), p["platform"]


@pytest.mark.asyncio
async def test_a_post_hours_late_is_closed_and_the_owner_is_told(svc):
    await put(svc, story(platforms=("tiktok",)))
    await S.release_cycle(R.at_utc(DAY, "19:00") + R.LATE_LIMIT + timedelta(minutes=1))
    (post,) = rows(svc, mrs.POSTS)
    assert post["status"] == "skipped" and post["metadata"]["alert_kind"] == "expired" and "TIKTOK" in post["metadata"]["alert_text"]


@pytest.mark.asyncio
async def test_a_crash_between_the_mark_and_the_insert_is_repaired_without_a_second_post(svc, monkeypatch):
    await put(svc, story(platforms=("tiktok", "instagram")))
    table, real = svc.fake.tables[mrs.POSTS], svc.fake.tables[mrs.POSTS].insert
    monkeypatch.setattr(table, "insert", lambda payload: (_ for _ in ()).throw(RuntimeError("520")))
    assert (await S.release_cycle(NIGHT))["failed"] == 1
    item = rows(svc, S.ITEMS)[0]
    assert set(item["released"]) == {"tiktok", "instagram"} and item["status"] == "scheduled" and "520" in item["last_error"]
    monkeypatch.setattr(table, "insert", real)
    await S.release_cycle(NIGHT + timedelta(minutes=10))
    assert sorted(p["platform"] for p in rows(svc, mrs.POSTS)) == ["instagram", "tiktok"]
    assert rows(svc, S.ITEMS)[0]["status"] == "done"


@pytest.mark.asyncio
async def test_a_story_taken_off_at_the_same_moment_posts_nothing(svc, monkeypatch):
    await put(svc, story(platforms=("tiktok",)))
    real = S._ensure_asset

    async def slow(*a):
        got = await real(*a)
        await S.cancel(svc.sb, rows(svc, S.ITEMS)[0]["id"])
        return got
    monkeypatch.setattr(S, "_ensure_asset", slow)
    await S.release_cycle(NIGHT)
    assert rows(svc, mrs.POSTS) == [] and rows(svc, S.ITEMS)[0]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_a_write_lands_only_on_the_row_it_read(svc):
    item = await put(svc)
    rows(svc, S.ITEMS)[0]["version"] = 2                        # another web process moved it
    assert await S.update_item(svc.sb, item, {"status": "done"}, op="t") is None
    rows(svc, S.ITEMS)[0].update(version=1, status="cancelled")
    assert await S.update_item(svc.sb, item, {"status": "done"}, op="t") is None
    assert rows(svc, S.ITEMS)[0]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_the_web_checks_the_words_again_before_it_posts(svc):
    await put(svc, story(platforms=("tiktok",)))
    post = rows(svc, S.ITEMS)[0]["posts"][0]
    post["caption"] = "A hot stock. " + post["caption"]         # a hand edit in the database
    assert await S.release_cycle(NIGHT) == {"released": 0, "failed": 1} and rows(svc, mrs.POSTS) == []


@pytest.mark.asyncio
async def test_a_story_replacing_a_cancelled_one_takes_over_its_empty_run(svc):
    bad = await put(svc, story(platforms=("tiktok",)), files=False)
    await S.release_cycle(NIGHT)                                # the run exists, the file does not
    assert "not in Storage" in rows(svc, S.ITEMS)[0]["last_error"] and rows(svc, mrs.POSTS) == []
    await S.cancel(svc.sb, bad["id"])
    new = "22222222-2222-4222-8222-222222222222"
    await put(svc, story(platforms=("tiktok",), item_id=new, topic="lesson"))
    await S.release_cycle(NIGHT + timedelta(minutes=10))
    (run,), (post,) = rows(svc, mrs.RUNS), rows(svc, mrs.POSTS)
    assert run["metadata"]["studio_item_id"] == new == post["metadata"]["studio_item_id"] and run["content_class"] == "A"


@pytest.mark.asyncio
async def test_a_run_that_already_posted_is_never_taken_over(svc):
    await put(svc, story(platforms=("tiktok",)))
    await S.release_cycle(NIGHT)
    rows(svc, S.ITEMS)[0].update(status="cancelled", run_id=None)         # a hand edit
    await put(svc, story(platforms=("youtube",), item_id="22222222-2222-4222-8222-222222222222"))
    await S.release_cycle(NIGHT)
    assert len(rows(svc, mrs.POSTS)) == 1 and "another story's run" in rows(svc, S.ITEMS)[1]["last_error"]


@pytest.mark.parametrize("meta", [{"size": 5, "mimetype": "video/mp4"}, {"size": 2_000_000, "mimetype": "text/html"}])
@pytest.mark.asyncio
async def test_a_file_that_is_not_the_approved_one_is_never_posted(svc, meta):
    item = story(platforms=("tiktok",))
    await put(svc, item)
    svc.fake.object_meta[item["media"]["video"]["path"]] = meta
    await S.release_cycle(NIGHT)
    assert rows(svc, mrs.POSTS) == [] and "not the approved one" in rows(svc, S.ITEMS)[0]["last_error"]


@pytest.mark.asyncio
async def test_one_bad_story_does_not_stop_the_next_and_an_old_one_is_closed_with_one_message(svc, monkeypatch):
    from app.services.marketing import review_service
    monkeypatch.setattr(review_service, "review_chat_id", lambda: 1)
    monkeypatch.setattr(review_service, "is_configured", lambda: True)
    await put(svc, story(platforms=("tiktok",)))
    rows(svc, S.ITEMS)[0]["topic"] = "nonsense"
    await put(svc, story(platforms=("tiktok",), lane="studio_b", item_id="22222222-2222-4222-8222-222222222222"))
    assert await S.release_cycle(NIGHT) == {"released": 1, "failed": 1} and svc.sent == []
    for _ in range(3):                                          # it keeps failing: said once, the same evening
        await S.release_cycle(NIGHT + timedelta(minutes=10))
    assert len(svc.sent) == 1 and "cannot be posted yet" in svc.sent[0]
    for _ in range(2):
        await S.release_cycle(NIGHT + timedelta(days=2))
    assert rows(svc, S.ITEMS)[0]["status"] == "done" and len(svc.sent) == 1


@pytest.mark.asyncio
async def test_a_message_telegram_refused_is_sent_again(svc, monkeypatch):
    from app.services.marketing import review_service
    monkeypatch.setattr(review_service, "review_chat_id", lambda: 1)
    monkeypatch.setattr(review_service, "is_configured", lambda: True)
    answers, tried = [False, True], []

    async def send(chat, text, **kw):
        tried.append(text)
        return answers.pop(0), None, False
    monkeypatch.setattr(digest_service, "_send_one", send)
    await put(svc, story(platforms=("tiktok",)))
    for _ in range(3):
        await S.release_cycle(NIGHT + timedelta(days=2))
    assert len(tried) == 2 and "not fully posted" in tried[0] and rows(svc, S.ITEMS)[0]["status"] == "done"


@pytest.mark.asyncio
async def test_a_rehearsal_is_recorded_as_one(svc):
    await put(svc, story(platforms=("tiktok",), dry_run=True))
    await S.release_cycle(NIGHT)
    assert rows(svc, mrs.POSTS)[0]["metadata"]["dry_run"] is True and rows(svc, mrs.RUNS)[0]["dry_run"] is True
    assert not await S.day_is_planned(DAY)


@pytest.mark.asyncio
async def test_the_pictures_alt_text_comes_from_the_approved_story(svc, monkeypatch):
    await put(svc, story(platforms=("bluesky",)))
    await S.release_cycle(NIGHT)
    monkeypatch.setattr(mrs, "get_marketing_run_service", lambda: svc)
    got = await outlet_base.load_post_image(rows(svc, mrs.POSTS)[0])
    assert isinstance(got, outlet_base.PostImage) and (got.title, got.paragraphs) == ("What makes Nvidia money?", ("$90", "$7"))


# ── the switch, the daily lanes and the reports ─────────────────────────────────────────────────


class _NoTouch:
    def __getattr__(self, name):
        raise AssertionError(f"read while off: {name}")


@pytest.mark.asyncio
async def test_off_reads_nothing(monkeypatch):
    monkeypatch.setattr(S, "get_marketing_run_service", lambda: _NoTouch())
    monkeypatch.setattr(mrs.settings, "MARKETING_STUDIO_ENABLED", False)
    assert await S.release_cycle(NIGHT) == {"released": 0, "failed": 0} and await S.day_is_planned(DAY) is False
    assert type(mrs.settings).model_fields["MARKETING_STUDIO_ENABLED"].default is False


@pytest.mark.parametrize("enabled,studio,ran", [(False, True, False), (True, False, False), (True, True, True)])
@pytest.mark.asyncio
async def test_the_release_runs_before_the_publish_step_and_only_when_both_switches_are_on(monkeypatch, enabled, studio, ran):
    order = []

    async def step(name, fn):
        order.append(name)
    monkeypatch.setattr(publisher_service, "_step", step)
    monkeypatch.setattr(publisher_service.settings, "MARKETING_ENABLED", enabled)
    monkeypatch.setattr(publisher_service.settings, "MARKETING_STUDIO_ENABLED", studio)
    await publisher_service.publisher_tick()
    assert ("studio" in order) is ran
    if ran:
        assert order.index("studio") < order.index("publish")


async def claim(svc, lane="main", now=datetime(2026, 12, 22, 21, 0, tzinfo=timezone.utc)):
    return await svc.claim_run(DAY, worker_version="t", dry_run=False, now=now, claim_nonce="a" * 32, lane=lane)


@pytest.mark.parametrize("over,planned", [({}, True), ({"dry_run": True}, False), ({"status": "done"}, True),
                                          ({"status": "cancelled"}, False),
                                          ({"status": "cancelled", "released": ["x"]}, True)])
@pytest.mark.asyncio
async def test_a_planned_day_starts_no_daily_run(svc, over, planned):
    await put(svc)
    rows(svc, S.ITEMS)[0].update(over)
    run, reason = await claim(svc)
    assert (run is None and reason == mrs.NOT_SCHEDULED) is planned and (rows(svc, mrs.RUNS) == []) is planned


@pytest.mark.asyncio
async def test_a_daily_run_already_started_still_finishes_on_a_planned_day(svc):
    run, reason = await claim(svc)
    assert reason == mrs.CLAIMED
    await put(svc)
    rows(svc, mrs.RUNS)[0]["status"] = "failed"
    again, reason = await claim(svc, now=datetime(2026, 12, 22, 22, 0, tzinfo=timezone.utc))
    assert reason == mrs.CLAIMED and again["id"] == run["id"]


@pytest.mark.asyncio
async def test_a_replacement_the_owner_asked_for_still_runs_on_a_planned_day(svc, monkeypatch):
    run, _ = await claim(svc)
    rows(svc, mrs.RUNS)[0]["status"] = "skipped"
    rows(svc, mrs.RUNS).append({**run, "id": "r1", "replacement": 1, "status": "planned", "stage": "planned", "attempts": 0,
                                "metadata": {}, "created_at": "2026-12-22T21:30:00+00:00"})
    monkeypatch.setattr(mrs.selection, "replacement_on", lambda: True)
    await put(svc)
    got, reason = await claim(svc, now=datetime(2026, 12, 22, 22, 0, tzinfo=timezone.utc))
    assert reason == mrs.CLAIMED and got["id"] == "r1"


def test_a_capped_or_paused_post_is_not_sent_hours_late():
    now = datetime.now(timezone.utc)
    today = mrs.run_date_et(now)
    post = {"idempotency_key": f"{today}:studio_a:x:image", "metadata": {"send_by": (now + timedelta(minutes=5)).isoformat()}}
    assert mrs.is_fresh(post, today)
    assert not mrs.is_fresh({**post, "metadata": {"send_by": (now - timedelta(minutes=5)).isoformat()}}, today)
    assert mrs.is_fresh({**post, "metadata": {}}, today) and mrs.is_fresh({**post, "metadata": None}, today)


@pytest.mark.asyncio
async def test_a_failed_plan_read_never_starts_a_daily_run(svc, monkeypatch):
    async def broken(day, **_):
        raise mrs.MarketingRunError("520")
    monkeypatch.setattr(S, "day_is_planned", broken)
    with pytest.raises(mrs.MarketingRunError):
        await claim(svc)
    assert rows(svc, mrs.RUNS) == []


def test_no_worker_can_claim_a_weekend_lane():
    assert schemas.LEDGER_LANES == schemas.RUN_LANES + schemas.STUDIO_LANES and schemas.RUN_LANES == ("main", "spotlight")
    with pytest.raises(Exception, match="unknown lane"):
        mrs._check_lane("studio_a", op="claim")
    with pytest.raises(ValueError):
        mrs.idempotency_key_for(DAY, "tiktok", "video", lane="studio_a", replacement=1)


def test_keys_and_labels_read_back():
    for lane, label in (("studio_a", "2026-12-22 · weekend"), ("studio_b", "2026-12-22 · weekend 2")):
        key = mrs.idempotency_key_for(DAY, "tiktok", "video", lane=lane)
        assert key == f"2026-12-22:{lane}:tiktok:video" and mrs.post_lane({"idempotency_key": key}) == lane
        assert mrs.lane_label("2026-12-22", lane) == label


def test_the_weekly_report_misses_no_run_on_a_planned_day(monkeypatch):
    monkeypatch.setattr(mrs.settings, "MARKETING_POST_WEEKDAYS", "mon,tue,wed,thu,fri,sat,sun")
    run = {"run_date": DAY.isoformat(), "lane": "studio_a", "status": "media_ready", "dry_run": False, "metadata": {}}
    got, _ = digest_service._run_rows([run], DAY, DAY)
    assert len(got) == 1 and got[0][1].startswith("weekend: ")
    got, _ = digest_service._run_rows([{**run, "dry_run": True}], DAY, DAY)
    assert "no run (a posting day)" in [t for _, t in got]


@pytest.mark.parametrize("planned", [True, False])
@pytest.mark.asyncio
async def test_the_nightly_check_is_quiet_about_a_planned_day(svc, monkeypatch, planned):
    monkeypatch.setattr(mrs.settings, "MARKETING_POST_WEEKDAYS", "mon,tue,wed,thu,fri,sat,sun")
    if planned:
        await put(svc)
    counters = {"checked": 0, "sent": 0, "failed": 0, "rate_limited": 0}
    await digest_service._health_work(1, datetime(2026, 12, 23, 3, 0, tzinfo=timezone.utc), counters)
    await digest_service.metrics_service.asyncio.sleep(0)
    assert (svc.sent == []) is planned


# ── migration 222 ───────────────────────────────────────────────────────────────────────────────


def test_the_migration_lists_every_lane_and_keeps_both_tables_service_role_only():
    sql = re.sub(r"--[^\n]*", "", (BACKEND / "database/migrations/222_marketing_studio_items.sql").read_text())
    lanes = re.search(r"marketing_runs_lane_valid\s+CHECK \(lane IN \(([^)]*)\)", sql).group(1)
    assert tuple(re.findall(r"'(\w+)'", lanes)) == schemas.LEDGER_LANES
    items = re.search(r"marketing_studio_items_lane_valid\s+CHECK \(lane IN \(([^)]*)\)", sql).group(1)
    assert tuple(re.findall(r"'(\w+)'", items)) == schemas.STUDIO_LANES
    for t in (S.ITEMS, S.STATE):
        assert f"ALTER TABLE public.{t} ENABLE ROW LEVEL SECURITY" in sql
        assert f"REVOKE ALL ON public.{t} FROM anon, authenticated" in sql
    assert "marketing_scripts" not in sql


# ── the laptop page ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def root(tmp_path):
    d = tmp_path / "2026-nvda-money"
    d.mkdir()
    (d / "item.json").write_text(json.dumps({"topic": "company", "question": "What makes Nvidia money?", "answer": "Chips.",
                                             "sources": [{"label": "NVIDIA annual report"}], "captions": CAPTIONS,
                                             "alt": {"title": "t", "paragraphs": ["a", "b"]}, "state": "review"}))
    (d / "video.mp4").write_bytes(b"v" * 100)
    (d / "image.jpg").write_bytes(b"i" * 100)
    return tmp_path


@pytest.fixture
def door(svc, root, monkeypatch):
    monkeypatch.setattr(page, "probe_video", lambda p: {"width": 1080, "height": 1920, "seconds": 27.0})
    monkeypatch.setattr(page, "probe_image", lambda p: {"width": 1080, "height": 1350})
    uploads = []
    monkeypatch.setattr(page, "upload", lambda sb, media, data: uploads.append(media))
    c = TestClient(page.make_app(svc.sb, root, token="right-key"), base_url="http://127.0.0.1:8765", follow_redirects=False)
    c.uploads = uploads
    return c


def inside(door):
    assert door.get("/start?key=right-key").status_code == 303
    door.headers.update({"origin": "http://127.0.0.1:8765", "content-type": "application/json"})
    return door


def test_the_page_answers_only_the_browser_that_opened_it(door, root):
    assert door.get("/").status_code == 403 and door.get("/api/state").status_code == 403
    assert door.get("/start?key=wrong").status_code == 403 and door.get("/start?key=é").status_code == 403
    assert inside(door).get("/").status_code == 200
    assert door.get("/api/state", headers={"host": "evil.example"}).status_code == 403
    body = {"slug": "2026-nvda-money", "note": "x", "rev": rev_of(root)}
    assert door.post("/api/item", json=body, headers={"origin": "https://evil.example"}).status_code == 403
    assert door.post("/api/item", content=json.dumps(body), headers={"content-type": "text/plain"}).status_code == 403
    assert door.post("/api/item", json=body).status_code == 200


def test_the_page_reads_only_the_two_files_of_a_story(door):
    inside(door)
    assert door.get("/media/2026-nvda-money/image.jpg").status_code == 200
    for bad in ("/media/2026-nvda-money/item.json", "/media/..%2F..%2Fetc/passwd", "/media/nope/video.mp4"):
        assert door.get(bad).status_code == 404, bad


def test_only_words_notes_and_the_state_can_be_changed(door, root):
    inside(door)
    for bad in ({"topic": "news"}, {"captions": {"nope": "x"}}, {"captions": {"x": 5}}, {"state": "approved"}, {"note": None},
                {"alt": "Only a title"}, {"alt": ""}, {"alt": {"title": "t"}}):
        assert door.post("/api/item", json={"slug": "2026-nvda-money", "rev": rev_of(root), **bad}).status_code == 400, bad
    assert door.post("/api/item", json={"slug": "../x", "note": "a", "rev": rev_of(root)}).status_code == 400
    assert door.post("/api/item", json={"slug": "2026-nvda-money", "rev": rev_of(root),
                                        "captions": {"x": "New words for X."}}).status_code == 200
    saved = json.loads((root / "2026-nvda-money/item.json").read_text())
    assert saved["captions"]["x"] == "New words for X." and saved["captions"]["threads"] == BODY and saved["topic"] == "company"


def rev_of(root):
    return page.read_item(root, "2026-nvda-money")["rev"]


CHOSEN = [{"platform": "tiktok", "time": "17:00"}, {"platform": "x", "time": "08:00"}]


@pytest.mark.asyncio
async def test_approving_uploads_then_saves_what_the_web_accepts(svc, root, door):
    now = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)
    saved = await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=now, rev=rev_of(root))
    assert saved["lane"] == "studio_a" and saved["approved_by"] == S.APPROVED_BY and len(door.uploads) == 1
    assert R.item_problems(saved) == [] and {p["at"][:16] for p in saved["posts"]} == {"2026-12-23T00:00", "2026-12-22T15:00"}
    with pytest.raises(S.StudioConflict, match="already set"):
        await page.approve(svc.sb, root, "2026-nvda-money", DAY + timedelta(days=1), CHOSEN, now=now, rev=rev_of(root))


@pytest.mark.parametrize("day,chosen,word", [
    (DAY, [], "platform"), (DAY, "x", "platform"), (DAY, [{"platform": "myspace", "time": "17:00"}], "unknown"),
    (DAY, [{"platform": "x", "time": "nope"}], "time"), (date(2026, 12, 19), CHOSEN, "day"),
    (date(2027, 3, 1), CHOSEN, "day"), (date(2026, 12, 20), CHOSEN, "passed"),
    (DAY, [{"platform": "x", "time": "23:30"}], "time is not on"),           # already the next day in New York
])
@pytest.mark.asyncio
async def test_a_bad_choice_uploads_nothing(svc, root, door, day, chosen, word):
    with pytest.raises(ValueError, match=word):
        await page.approve(svc.sb, root, "2026-nvda-money", day, chosen, rev=rev_of(root), now=datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc))
    assert door.uploads == [] and rows(svc, S.ITEMS) == []


@pytest.mark.asyncio
async def test_a_day_holds_two_stories(svc, root, door):
    await put(svc)
    rows(svc, S.ITEMS)[0]["slug"] = "one"
    now = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)
    assert (await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=now, rev=rev_of(root)))["lane"] == "studio_b"
    rows(svc, S.ITEMS)[1]["slug"] = "two"
    with pytest.raises(S.StudioConflict, match="already has 2"):
        await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=now, rev=rev_of(root))


@pytest.mark.asyncio
async def test_cancel_stops_only_what_has_not_gone(svc):
    saved = await put(svc)
    await S.release_cycle(datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc))
    assert (await S.cancel(svc.sb, saved["id"]))["released"] == ["x"]
    rows(svc, mrs.POSTS).clear()                                # its insert was lost: still repaired
    await S.release_cycle(NIGHT)
    assert [p["platform"] for p in rows(svc, mrs.POSTS)] == ["x"] and await S.day_is_planned(DAY)
    assert rows(svc, S.ITEMS)[0]["status"] == "done"
    with pytest.raises(S.StudioConflict):
        await S.cancel(svc.sb, saved["id"])
    with pytest.raises(S.StudioConflict):                        # that slot really posted: it is not free again
        await put(svc, story(item_id="22222222-2222-4222-8222-222222222222"))


@pytest.mark.asyncio
async def test_cancel_from_an_old_page_is_refused(svc):
    saved = await put(svc)
    await S.release_cycle(datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc))
    with pytest.raises(S.StudioConflict, match="changed since"):
        await S.cancel(svc.sb, saved["id"], version=saved["version"])
    await S.cancel(svc.sb, saved["id"], version=rows(svc, S.ITEMS)[0]["version"])


@pytest.mark.parametrize("change", ["words", "video"])
@pytest.mark.asyncio
async def test_a_story_changed_since_the_owner_looked_is_not_approved(svc, root, door, change):
    seen, d = rev_of(root), root / "2026-nvda-money"
    if change == "words":
        page.save_item(root, "2026-nvda-money", {"captions": {"x": "Something he never read at all."}})
    else:
        (d / "video.mp4").write_bytes(b"w" * 101)
    with pytest.raises(S.StudioConflict, match="changed since"):
        await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, rev=seen,
                           now=datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc))
    assert door.uploads == [] and rows(svc, S.ITEMS) == []


@pytest.mark.parametrize("images", [False, True])
@pytest.mark.asyncio
async def test_x_is_offered_only_while_it_takes_pictures(svc, root, door, monkeypatch, images):
    from app.services.marketing import outlets
    monkeypatch.setattr(outlets, "enabled_platforms", lambda: ("tiktok", "x"))
    monkeypatch.setattr(mrs.settings, "MARKETING_X_IMAGES", images)
    now = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)
    await S.release_cycle(now)
    assert (await S.production_state(svc.sb, now))["platforms"] == (["tiktok", "x"] if images else ["tiktok"])
    if images:
        assert await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=now, rev=rev_of(root))
    else:
        with pytest.raises(ValueError, match="switched off on the server: X"):
            await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=now, rev=rev_of(root))


@pytest.mark.asyncio
async def test_the_page_knows_whether_production_is_listening(svc):
    assert (await S.production_state(svc.sb, NIGHT))["on"] is False
    await S.release_cycle(NIGHT)
    assert (await S.production_state(svc.sb, NIGHT + timedelta(minutes=5)))["on"] is True
    assert (await S.production_state(svc.sb, NIGHT + timedelta(hours=1)))["on"] is False


def test_the_real_files_are_measured(tmp_path):
    from PIL import Image
    Image.new("RGB", (1080, 1350), "red").save(tmp_path / "image.jpg")
    Image.new("RGB", (10, 10), "red").save(tmp_path / "p.png")
    assert page.probe_image(tmp_path / "image.jpg") == {"width": 1080, "height": 1350}
    with pytest.raises(ValueError):
        page.probe_image(tmp_path / "p.png")
    (tmp_path / "v.mp4").write_bytes(b"nope")
    try:
        with pytest.raises(ValueError):
            page.probe_video(tmp_path / "v.mp4")
    except FileNotFoundError:
        pytest.skip("no ffprobe here")


def test_first_captions_of_a_money_story_fit_every_platform():
    spec = {"template": "money_one", "kind": "not_only", "names": ["Nvidia"], "symbols": ["NVDA"], "lines": [],
            "hook": {"top": "What makes Nvidia money?", "big": "$7", "bottom": "of every $100 comes from gaming"},
            "blocks": [{"label": "Data centers", "amount": "$90", "share": 90.0}, {"label": "Everything else", "amount": "$3", "share": 3.0},
                       {"label": "Gaming", "amount": "$7", "share": 7.0}],
            "costs": [{"label": "Cost of making", "amount": "−$29"}, {"label": "Running costs", "amount": "−$11"}],
            "left": {"amount": "$60"}, "foot": ["NVIDIA annual report, fiscal 2026 · rounded", "Not investment advice"]}
    got = page.words_for(spec)
    assert "$90 data centers, $7 gaming, $3 everything else" in got["answer"]
    for p in R.PLATFORMS:
        assert R.compose(p, got["captions"], topic=got["topic"], day=DAY)["problems"] == [], p


@pytest.mark.parametrize("rev,code", [(None, 400), ("old", 409)])
def test_a_save_from_an_old_page_never_hands_back_a_fresh_rev(door, root, rev, code):
    """The page approves with the rev its last save returned: saving a note over a video changed meanwhile would approve a
    video the owner never saw."""
    inside(door)
    seen = rev_of(root)
    (root / "2026-nvda-money/video.mp4").write_bytes(b"another video")
    for r in ([seen, rev] if code == 409 else [rev]):
        assert door.post("/api/item", json={"slug": "2026-nvda-money", "note": "x", "rev": r}).status_code == code
    assert "note" not in json.loads((root / "2026-nvda-money/item.json").read_text())


def test_the_pictures_description_can_be_fixed_and_is_checked(door, root):
    inside(door)
    got = door.post("/api/item", json={"slug": "2026-nvda-money", "rev": rev_of(root), "alt": "What?\n\n$90 chips\n $7 games "})
    assert got.status_code == 200 and got.json()["alt"] == {"title": "What?", "paragraphs": ["$90 chips", "$7 games"]}
    item = story()
    item["media"]["image"]["alt"]["paragraphs"][1] = "A hot stock."
    assert any("description" in p and "hot" in p for p in R.item_problems(item))
    html = page.PAGE.read_text()
    assert 'id:"alt"' in html and "save({alt:t.value})" in html and "rev:st.items[k].rev" in html


@pytest.mark.parametrize("text,word", [
    ("Apple stock is up 5% today.", "price move"), ("Shares have just fallen at Nike; shares fell 3%.", "price move"),
    ("It trades at $230.", "price"), ("The stock is trading for about $230.", "price"), ("You pay $230 a share.", None),
    ("The share price says it all.", "price"), ("A record high.", "price"), ("Insiders paid for it at $230 a share.", "price"),
    ("Cost: at $230.15 a share, as filed.", None), ("Costco charges you $65 a year.", None),
    ("It earned $2.10 a share.", None), ("Sales are up 12%. Profit fell 3%.", None),
    ("Nancy Pelosi disclosed purchases.", "Congress"), ("Seven members of Congress disclosed purchases.", None),
    ("Buy it now.", "buy it now"), ("People buy coffee every day.", None),
])
def test_a_stock_price_a_member_of_congress_or_an_order_is_caught(text, word):
    got = " ".join(R.wording_problems(text))
    assert (word in got) if word else got == "", got


@pytest.mark.asyncio
async def test_x_waits_while_its_switch_is_off_and_is_never_lost_in_silence(svc, monkeypatch):
    await put(svc, story(platforms=("x",)))
    monkeypatch.setattr(mrs.settings, "MARKETING_X_IMAGES", False)
    ten = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)
    await S.release_cycle(ten)
    assert rows(svc, mrs.POSTS) == [] and rows(svc, S.ITEMS)[0]["released"] == []
    monkeypatch.setattr(mrs.settings, "MARKETING_X_IMAGES", True)
    await S.release_cycle(ten + timedelta(hours=1))
    assert rows(svc, mrs.POSTS)[0]["status"] == "approved"


@pytest.mark.asyncio
async def test_x_held_too_long_is_closed_with_a_message(svc, monkeypatch):
    await put(svc, story(platforms=("x",)))
    monkeypatch.setattr(mrs.settings, "MARKETING_X_IMAGES", False)
    await S.release_cycle(NIGHT)
    post = rows(svc, mrs.POSTS)[0]
    assert post["status"] == "skipped" and "not posted" in post["metadata"]["alert_text"]


@pytest.mark.parametrize("platforms", [("tiktok",), ("tiktok", "youtube", "x")])
@pytest.mark.asyncio
async def test_a_good_pass_forgets_the_last_error(svc, monkeypatch, platforms):
    await put(svc, story(platforms=platforms))
    table, real = svc.fake.tables[mrs.POSTS], svc.fake.tables[mrs.POSTS].insert
    monkeypatch.setattr(table, "insert", lambda payload: (_ for _ in ()).throw(RuntimeError("520")))
    start = NIGHT if platforms == ("tiktok",) else datetime(2026, 12, 22, 15, 1, tzinfo=timezone.utc)
    await S.release_cycle(start)
    assert "520" in rows(svc, S.ITEMS)[0]["last_error"]
    monkeypatch.setattr(table, "insert", real)
    await S.release_cycle(start + timedelta(minutes=1))
    item = rows(svc, S.ITEMS)[0]
    assert item["last_error"] is None and item["status"] == ("done" if platforms == ("tiktok",) else "scheduled")
    monkeypatch.setattr(S, "_ensure_asset", lambda *a: (_ for _ in ()).throw(RuntimeError("one bad read")))
    await S.release_cycle(start + timedelta(hours=1))
    assert svc.sent == []                                        # a single failure after a good pass is not news


@pytest.mark.parametrize("case,again", [("rehearsal", True), ("expired", True), ("closed", True), ("posted", False),
                                        ("failed", False), ("half", False)])
@pytest.mark.asyncio
async def test_a_story_that_never_went_out_can_be_scheduled_again(svc, root, door, case, again):
    two = ("tiktok", "instagram")
    await put(svc, story(platforms=two, dry_run=case == "rehearsal"))
    await S.release_cycle(NIGHT + (timedelta(hours=8) if case == "expired" else timedelta(days=3) if case == "closed"
                                   else timedelta()))
    assert rows(svc, S.ITEMS)[0]["status"] == "done"
    if case == "failed":
        for r in rows(svc, mrs.POSTS):
            r["status"] = "failed"
    if case == "half":
        rows(svc, mrs.POSTS)[0]["status"] = "skipped"
    inside(door)
    now = datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc)
    go = page.approve(svc.sb, root, "2026-nvda-money", date(2026, 12, 28), CHOSEN, now=now, rev=rev_of(root))
    if again:
        assert (await go)["run_date"] == "2026-12-28"
    else:
        with pytest.raises(S.StudioConflict, match="already set"):
            await go


@pytest.mark.asyncio
async def test_a_finished_rehearsal_still_stops_a_second_rehearsal(svc, root, door):
    await put(svc, story(platforms=("tiktok",), dry_run=True))
    await S.release_cycle(NIGHT)
    with pytest.raises(S.StudioConflict, match="already set"):
        await page.approve(svc.sb, root, "2026-nvda-money", date(2026, 12, 28), CHOSEN, rehearsal=True, rev=rev_of(root),
                           now=datetime(2026, 12, 26, 18, 0, tzinfo=timezone.utc))


# ── the week plan (2026-12-20: "for each topic/post, you need to show me 3 ideas, then, i will pick 1") ──

NOW = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)
PLAN = {"days": [{"day": "2026-12-23", "label": "Learn", "ideas": ["c", "d"]},
                 {"day": "2026-12-22", "label": "Insiders", "ideas": ["a", "b"], "pick": None, "note": ""}]}


def test_one_idea_is_picked_for_a_day(door, root):
    (root / "plan.json").write_text(json.dumps(PLAN))
    (root / "ideas.json").write_text(json.dumps([{"id": x} for x in "abcd"]))
    inside(door)
    assert [d["day"] for d in door.get("/api/state").json()["plan"]] == ["2026-12-22", "2026-12-23"]
    assert door.post("/api/plan", json={"day": "2026-12-22", "pick": "a"}).json()["pick"] == "a"
    assert door.post("/api/plan", json={"day": "2026-12-22", "pick": "b"}).json()["pick"] == "b"
    assert door.post("/api/plan", json={"day": "2026-12-22", "note": "more bosses"}).json()["pick"] == "b"
    for bad in ({"day": "2026-12-22", "pick": "c"}, {"day": "2026-12-25", "pick": "a"}, {"day": "2026-12-22"},
                {"day": "2026-12-22", "ideas": []}, {"day": "2026-12-22", "note": 5}, {"pick": "a"}):
        assert door.post("/api/plan", json=bad).status_code == 400, bad
    got = page.read_plan(root)
    assert [(d["pick"], d["note"], d["ideas"]) for d in got] == [("b", "more bosses", ["a", "b"]), (None, "", ["c", "d"])]
    assert door.post("/api/plan", json={"day": "2026-12-22", "pick": None}).json()["pick"] is None


@pytest.mark.parametrize("text,n", [("", 0), ("[]", 0), ("{", 0), ('{"days": null}', 0), ('{"days": [{"day": "soon"}, 5]}', 0),
                                    ('{"days": [{"day": "2026-12-22", "label": "x", "ideas": []}, {"day": 3}]}', 1)])
def test_an_unreadable_plan_never_stops_the_page(door, root, text, n):
    (root / "plan.json").write_text(text)
    assert len(inside(door).get("/api/state").json()["plan"]) == n


@pytest.mark.asyncio
async def test_a_story_moves_to_another_day_at_the_same_clock_times(svc, root, door):
    first = await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=NOW, rev=rev_of(root))
    got = await page.move(svc.sb, root, first["id"], date(2026, 12, 28), version=1, now=NOW)
    assert got["run_date"] == "2026-12-28" and R.item_problems(got) == []
    assert {p["platform"]: p["at"][:16] for p in got["posts"]} == {"tiktok": "2026-12-29T00:00", "x": "2026-12-28T15:00"}
    assert all("12/28" in p["caption"] or "Dec 28" in p["caption"] or "December 28" in p["caption"] for p in got["posts"])
    assert [r["status"] for r in rows(svc, S.ITEMS)] == ["cancelled", "scheduled"]


@pytest.mark.parametrize("case,word", [("full", "already has 2"), ("words", "changed since you approved"),
                                       ("alt", "changed since you approved"), ("video", "changed since you approved"),
                                       ("old page", "Reload"), ("went", "already gone out"), ("same", "already on that day"),
                                       ("past", "choose a day"), ("topic", "newest version"), ("off", "switched off"),
                                       ("unknown", "Reload"), ("source", "no source"), ("upload", "storage is down")])
@pytest.mark.asyncio
async def test_a_move_that_cannot_work_leaves_the_story_where_it_is(svc, root, door, monkeypatch, case, word):
    to, version, d = date(2026, 12, 28), 1, root / "2026-nvda-money"
    first = await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=NOW, rev=rev_of(root))
    ident = first["id"]
    if case == "full":
        for n, lane in (("2", "studio_a"), ("3", "studio_b")):
            await S.schedule(svc.sb, story(day=to, lane=lane, item_id=f"{n * 8}-1111-4111-8111-111111111111", slug=f"other-{n}"))
    if case in ("words", "alt"):
        item = json.loads((d / "item.json").read_text())
        item["alt" if case == "alt" else "captions"] = ({"title": "new", "paragraphs": ["a", "b"]} if case == "alt"
                                                        else {**CAPTIONS, "x": BODY + " More."})
        (d / "item.json").write_text(json.dumps(item))
    if case == "video":
        (d / "video.mp4").write_bytes(b"w" * 100)
    if case == "went":
        rows(svc, S.ITEMS)[0]["released"] = ["x"]
    version, ident = (9 if case == "old page" else 1), ("nope" if case == "unknown" else ident)
    to = {"same": DAY, "past": date(2026, 12, 19)}.get(case, to)
    if case == "source":                                                    # nothing a reader sees, but the server refuses it
        (d / "item.json").write_text(json.dumps({**json.loads((d / "item.json").read_text()), "sources": []}))
    if case == "upload":
        def broken(*_):
            raise ValueError("storage is down")
        monkeypatch.setattr(page, "upload", broken)
    if case in ("topic", "off"):
        async def state(*_):
            return {"on": True, "topics": ["news"] if case == "topic" else ["company"], "platforms": ["x"], "store_state": "live"}
        monkeypatch.setattr(S, "production_state", state)
    with pytest.raises((ValueError, S.StudioConflict), match=word):
        await page.move(svc.sb, root, ident, to, version=version, now=NOW)
    kept = next(r for r in rows(svc, S.ITEMS) if r["id"] == first["id"])
    assert kept["status"] == "scheduled" and kept["run_date"] == DAY.isoformat()


@pytest.mark.asyncio
async def test_a_move_that_fails_halfway_says_the_story_is_off(svc, root, door, monkeypatch):
    first = await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=NOW, rev=rev_of(root))

    async def broken(*_):
        raise S.MarketingRunError("no answer")
    monkeypatch.setattr(S, "schedule", broken)
    with pytest.raises(ValueError, match="may not be on 2026-12-28. Look at the week"):
        await page.move(svc.sb, root, first["id"], date(2026, 12, 28), version=1, now=NOW)
    assert [r["status"] for r in rows(svc, S.ITEMS)] == ["cancelled"]


@pytest.mark.asyncio
async def test_a_topic_the_server_does_not_know_yet_is_said_on_the_laptop(svc, root, door):
    assert (await S.production_state(svc.sb, NOW))["topics"] == list(R.FIRST_TOPICS)
    await S.release_cycle(NOW)
    assert (await S.production_state(svc.sb, NOW))["topics"] == sorted(R.TOPICS) and "congress" in R.TOPICS
    rows(svc, S.STATE)[0]["details"].pop("topics")                # a web from before 2026-12-20
    item = json.loads((root / "2026-nvda-money/item.json").read_text())
    (root / "2026-nvda-money/item.json").write_text(json.dumps({**item, "topic": "congress"}))
    svc.fake.tables[S.STATE].rows[0]["details"]["platforms"] = ["tiktok", "x"]
    with pytest.raises(ValueError, match="Congress.*newest version"):
        await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=NOW, rev=rev_of(root))
    assert door.uploads == []


def test_the_page_calls_only_doors_that_exist(door):
    """A button whose address was renamed or removed on one side only."""
    import re as _re
    html = page.PAGE.read_text()
    used = set(_re.findall(r'api\("(/api/[a-z_]+)"', html))
    have = {r.path for r in door.app.routes if r.path.startswith("/api/")}
    assert used == have


@pytest.mark.parametrize("live", [True, False])
@pytest.mark.asyncio
async def test_a_move_never_turns_a_real_story_into_a_rehearsal_or_back(svc, root, door, live):
    first = await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=NOW, rev=rev_of(root), rehearsal=not live)
    with pytest.raises(S.StudioConflict, match="rehearsal"):
        await page.move(svc.sb, root, first["id"], date(2026, 12, 28), version=1, now=NOW, rehearsal=live)
    assert [(r["status"], r["dry_run"]) for r in rows(svc, S.ITEMS)] == [("scheduled", not live)]
    moved = await page.move(svc.sb, root, first["id"], date(2026, 12, 28), version=1, now=NOW, rehearsal=not live)
    assert moved["dry_run"] is (not live)


@pytest.mark.asyncio
async def test_two_clicks_at_once_never_schedule_a_story_twice(svc, root, door, monkeypatch):
    import asyncio
    import time

    import httpx
    real = datetime.now(timezone.utc).date()
    monkeypatch.setattr(page, "upload", lambda *_: time.sleep(0.2))
    web = httpx.ASGITransport(app=door.app)
    async with httpx.AsyncClient(transport=web, base_url="http://127.0.0.1:8765", cookies={"studio": "right-key"},
                                 headers={"origin": "http://127.0.0.1:8765", "content-type": "application/json"}) as c:
        def go(n):
            return c.post("/api/approve", json={"slug": "2026-nvda-money", "day": (real + timedelta(days=n)).isoformat(),
                                                "posts": CHOSEN, "rev": rev_of(root)})
        got = await asyncio.gather(go(3), go(4))
        assert sorted(r.status_code for r in got) == [200, 409]
        (root / "2026-nvda-money" / "image.jpg").write_bytes(b"a new picture" * 40)      # changed: Approve swaps it
        both = await asyncio.gather(c.post("/api/approve_now", json={"slug": "2026-nvda-money", "rev": rev_of(root)}), go(7))
    assert [r.status_code for r in both] == [200, 409]
    assert [r["status"] for r in rows(svc, S.ITEMS)].count("scheduled") == 1


def test_a_pick_keeps_what_the_page_cannot_read(door, root):
    raw = {"week": "kept", "days": [{"day": "2026-12-22", "label": "Insiders", "ideas": ["a"], "extra": 1}, {"day": "2026-12-23"}]}
    (root / "plan.json").write_text(json.dumps(raw))
    assert inside(door).post("/api/plan", json={"day": "2026-12-22", "pick": "a"}).status_code == 200
    raw["days"][0]["pick"] = "a"
    assert json.loads((root / "plan.json").read_text()) == raw


def test_a_made_idea_brings_its_own_words_and_never_overwrites_edited_ones(tmp_path):
    made, out = tmp_path / "made", tmp_path / "root"
    made.mkdir(), out.mkdir()
    (made / "2026-clf-father-son.mp4").write_bytes(b"v"), (made / "2026-clf-father-son-post.jpg").write_bytes(b"i")
    words = {"idea": "insiders-x", "topic": "insiders", "question": "Q?", "state": "review"}
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps([{"slug": "2026-clf-father-son", "symbols": ["CLF"], "item": words}]))
    page.add(out, plan, made)
    f = out / "2026-clf-father-son" / "item.json"
    assert json.loads(f.read_text()) == words
    f.write_text(json.dumps({**words, "note": "mine"}))
    page.add(out, plan, made)
    assert json.loads(f.read_text())["note"] == "mine"


def test_the_note_box_has_its_own_send_button_beside_it():
    html = page.PAGE.read_text() if hasattr(page, "PAGE") else (Path(page.__file__).parent / "marketing_studio.html").read_text()
    box, bar = html.split("What should Claude change?")[1].split("Where and when it posts")[0], html.split("function bar(")[1].split("\n}")[0]
    assert "send,sent" in box and 'mark("changes")' not in bar
    send = html.split("async function sendNote(")[1].split("\nasync function ")[0]
    assert 'state:"changes"' in send and "noteLook(b,s,true)" in send and "show(" not in send   # it stays here and says so
    assert "Sent ✓" in html and "Not sent." in send


# ── the ONE approve (owner 2026-12-20: "only 2 modes: edit and approve ... only one approve is enough") ───────────────


@pytest.mark.asyncio
async def test_one_approve_sets_a_new_story_at_the_usual_times_and_keeps_its_day(svc, root, door):
    got = await page.approve_now(svc.sb, root, "2026-nvda-money", rev=rev_of(root), day=DAY, now=NOW)
    assert got["already"] is False and got["run_date"] == DAY.isoformat()
    (row,) = rows(svc, S.ITEMS)
    usual = {p for p, t in page.defaults(DAY, page.read_item(root, "2026-nvda-money")).items() if t["on"]}
    assert {p["platform"] for p in row["posts"]} == usual and R.item_problems(row) == []
    assert page.read_item(root, "2026-nvda-money")["day"] == DAY.isoformat()


@pytest.mark.asyncio
async def test_approving_an_unchanged_story_again_does_nothing(svc, root, door):
    first = await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=NOW, rev=rev_of(root))
    got = await page.approve_now(svc.sb, root, "2026-nvda-money", rev=rev_of(root), now=NOW)
    assert got == {"id": first["id"], "run_date": first["run_date"], "already": True}
    assert [r["status"] for r in rows(svc, S.ITEMS)] == ["scheduled"]


@pytest.mark.asyncio
async def test_approving_a_changed_story_swaps_in_the_new_version_same_day_and_times(svc, root, door):
    first = await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=NOW, rev=rev_of(root))
    (root / "2026-nvda-money" / "image.jpg").write_bytes(b"a new picture" * 40)
    got = await page.approve_now(svc.sb, root, "2026-nvda-money", rev=rev_of(root), day=date(2026, 12, 28), now=NOW)
    old, new = rows(svc, S.ITEMS)
    assert old["id"] == first["id"] and old["status"] == "cancelled" and new["status"] == "scheduled"
    assert got["already"] is False and new["run_date"] == first["run_date"]          # its own day wins over the page's
    assert [(p["platform"], p["at"]) for p in new["posts"]] == [(p["platform"], p["at"]) for p in first["posts"]]
    assert new["media"]["image"]["sha256"] != first["media"]["image"]["sha256"]


@pytest.mark.asyncio
async def test_a_swap_that_cannot_work_leaves_the_old_version_on(svc, root, door, monkeypatch):
    first = await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=NOW, rev=rev_of(root))
    (root / "2026-nvda-money" / "image.jpg").write_bytes(b"a new picture" * 40)
    def broken(*_):
        raise ValueError("storage is down")
    monkeypatch.setattr(page, "upload", broken)
    with pytest.raises(ValueError, match="storage is down"):
        await page.approve_now(svc.sb, root, "2026-nvda-money", rev=rev_of(root), now=NOW)
    (only,) = rows(svc, S.ITEMS)
    assert only["id"] == first["id"] and only["status"] == "scheduled"


@pytest.mark.asyncio
async def test_a_swap_that_fails_halfway_says_the_old_version_is_off(svc, root, door, monkeypatch):
    await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=NOW, rev=rev_of(root))
    (root / "2026-nvda-money" / "image.jpg").write_bytes(b"a new picture" * 40)
    async def broken(*_):
        raise RuntimeError("database went away")
    monkeypatch.setattr(S, "schedule", broken)
    with pytest.raises(ValueError, match="old version is off"):
        await page.approve_now(svc.sb, root, "2026-nvda-money", rev=rev_of(root), now=NOW)


@pytest.mark.asyncio
async def test_one_approve_without_a_day_asks_for_one(svc, root, door):
    with pytest.raises(ValueError, match="no day yet"):
        await page.approve_now(svc.sb, root, "2026-nvda-money", rev=rev_of(root), now=NOW)
    assert rows(svc, S.ITEMS) == []


def test_the_page_has_two_buttons_per_story_edit_and_approve():
    html = (Path(page.__file__).parent / "marketing_studio.html").read_text()
    row = html[html.index("function storyRow("):html.index("async function approveNow(")]
    assert 'textContent:"Edit"' in row and '"Approve"' in row and "/api/approve_now" in html
    assert "Take off" not in row and "Move to" not in row          # the week row is two buttons, nothing else


def test_threads_is_ticked_every_day_and_linkedin_only_tue_to_thu():
    """Owner 2026-12-20: "Yes, Threads daily"."""
    monday = date(2026, 12, 21)
    for n in range(7):
        on = R.default_platforms(monday + timedelta(days=n), video=True, image=True)
        assert "threads" in on and ("linkedin" in on) == (n in (1, 2, 3))


@pytest.mark.asyncio
async def test_ticking_a_platform_on_an_approved_story_adds_it_on_the_same_day(svc, root, door):
    first = await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=NOW, rev=rev_of(root))
    more = [*CHOSEN, {"platform": "bluesky", "time": "16:00"}]
    got = await page.approve_now(svc.sb, root, "2026-nvda-money", rev=rev_of(root), chosen=more, now=NOW)
    old, new = rows(svc, S.ITEMS)
    assert old["status"] == "cancelled" and new["status"] == "scheduled" and got["already"] is False
    assert new["run_date"] == first["run_date"] and {p["platform"] for p in new["posts"]} == {"tiktok", "x", "bluesky"}


@pytest.mark.asyncio
async def test_the_same_platforms_in_another_order_change_nothing(svc, root, door):
    await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=NOW, rev=rev_of(root))
    got = await page.approve_now(svc.sb, root, "2026-nvda-money", rev=rev_of(root), chosen=list(reversed(CHOSEN)), now=NOW)
    assert got["already"] is True and [r["status"] for r in rows(svc, S.ITEMS)] == ["scheduled"]


@pytest.mark.asyncio
async def test_a_malformed_plan_is_refused_and_the_old_version_stays(svc, root, door):
    await page.approve(svc.sb, root, "2026-nvda-money", DAY, CHOSEN, now=NOW, rev=rev_of(root))
    with pytest.raises(ValueError):
        await page.approve_now(svc.sb, root, "2026-nvda-money", rev=rev_of(root), chosen=[{"platform": "myspace"}], now=NOW)
    assert [r["status"] for r in rows(svc, S.ITEMS)] == ["scheduled"]
