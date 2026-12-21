"""The weekend review page: plan the week (one topic a day, pick 1 of 3 ideas), then watch each story big, fix its
captions, approve it, and it posts by itself.

    cd backend && PYTHONPATH=. ./venv/bin/python scripts/marketing_studio.py             # opens the page on this laptop
    cd backend && PYTHONPATH=. ./venv/bin/python scripts/marketing_studio.py --add <plan.json> <folder of mp4s + -post.jpg>

Stories are folders in documents/research/weekend-review/<name>/ (git-ignored): item.json, video.mp4, image.jpg. Approving
one uploads its files and saves it to `marketing_studio_items`; production posts it at the times chosen
(`app/services/marketing/studio_service.py`). Nothing is sent to a social network from here.

plan.json is the week: {"days": [{"day": "2026-12-22", "label": "Insiders", "ideas": [ids of ideas.json], "pick": id or
null, "note": ""}]}. A story made from an idea carries that idea's id in its item.json ("idea").

The page answers this laptop only (127.0.0.1) and only the browser that opened it (a one-time key in the link).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import secrets
import subprocess
import sys
import uuid
import webbrowser
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from app.config import settings
from app.log_redaction import SecretRedactingFilter
from app.services.marketing import studio_rules as R
from app.services.marketing import studio_service as S

logger = logging.getLogger("marketing_studio")

ROOT = Path(__file__).resolve().parents[2] / "documents" / "research" / "weekend-review"
PAGE = Path(__file__).with_name("marketing_studio.html")
HOME = ZoneInfo("America/Denver")
PORT = 8765
FILES = {"video.mp4": "video/mp4", "image.jpg": "image/jpeg"}
STATES = ("review", "changes", "skipped")
CAPTION_FIELDS = tuple(f for p in R.PLATFORMS for f in R.body_fields(p))
NAMES = {"tiktok": "TikTok", "instagram": "Instagram", "facebook": "Facebook", "youtube": "YouTube", "linkedin": "LinkedIn",
         "threads": "Threads", "x": "X", "bluesky": "Bluesky"}


# ── stories on disk ─────────────────────────────────────────────────────────────────────────────


def folder(root: Path, slug: Any) -> Path:
    if not R.slug_ok(slug) or not (root / slug / "item.json").is_file():
        raise ValueError("no such story")
    return root / slug


def read_item(root: Path, slug: str) -> Dict[str, Any]:
    d = folder(root, slug)
    got = json.loads((d / "item.json").read_text())
    if not isinstance(got, dict):
        raise ValueError("item.json is not a story")
    return {**got, "slug": slug, "video": (d / "video.mp4").is_file(), "image": (d / "image.jpg").is_file(),
            "rev": revision(d)}


def revision(d: Path) -> str:
    """Names exactly what is on the page: the words and both files. Approving sends it back, so a story changed since the
    owner looked is never the one that posts."""
    h = hashlib.sha256((d / "item.json").read_bytes())
    for name in FILES:
        st = (d / name).stat() if (d / name).is_file() else None
        h.update(f"|{name}:{st and (st.st_size, st.st_mtime_ns)}".encode())
    return h.hexdigest()[:32]


def write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


CHANGED = "this story changed since you opened it. Reload the page and look again"


def save_item(root: Path, slug: str, change: Mapping[str, Any], *, rev: Any = None) -> Dict[str, Any]:
    """Change the words, the note or the state of a story. Anything else in the request is refused. `rev` is what the page
    shows: a save over a story changed elsewhere would hand the page a fresh rev for things the owner never saw."""
    path = folder(root, slug) / "item.json"
    if rev is not None and rev != revision(path.parent):
        raise S.StudioConflict(CHANGED)
    item = json.loads(path.read_text())
    for key, value in change.items():
        if key == "captions" and isinstance(value, dict) and set(value) <= set(CAPTION_FIELDS) \
                and all(isinstance(v, str) and len(v) <= 6000 for v in value.values()):
            item["captions"] = {**(item.get("captions") or {}), **value}
        elif key == "alt" and isinstance(value, str) and len(value) <= 3000:
            lines = [x.strip() for x in value.splitlines() if x.strip()]
            alt = {"title": lines[0] if lines else "", "paragraphs": lines[1:]}
            why = R.image_post_problem(alt)
            if why:
                raise ValueError("the picture's description needs a first line and 2 to 4 more lines")
            item["alt"] = alt
        elif key == "note" and isinstance(value, str) and len(value) <= 4000:
            item["note"] = value
        elif key == "state" and value in STATES:
            item["state"] = value
        elif key == "day" and isinstance(value, str) and len(value) == 10:
            item["day"] = date.fromisoformat(value).isoformat()      # the day it was last set for: it stays on that day
        else:
            raise ValueError(f"cannot change {str(key)[:30]!r}")
    write_json(path, item)
    return read_item(root, slug)


def all_items(root: Path) -> List[Dict[str, Any]]:
    out = []
    for p in sorted(root.glob("*/item.json")):
        try:
            out.append(read_item(root, p.parent.name))
        except (ValueError, OSError) as e:
            logger.warning("story %s cannot be read: %s: %s", p.parent.name, type(e).__name__, e)
    return out


# ── files ───────────────────────────────────────────────────────────────────────────────────────


def probe_video(path: Path) -> Dict[str, Any]:
    got = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, timeout=60)
    if got.returncode != 0:
        raise ValueError("the video cannot be opened")
    info = json.loads(got.stdout)
    streams = info.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    if v.get("codec_name") != "h264" or not any(s.get("codec_name") == "aac" for s in streams):
        raise ValueError("the video must be H.264 with AAC sound")
    return {"width": v.get("width"), "height": v.get("height"), "seconds": round(float(info["format"]["duration"]), 2)}


def probe_image(path: Path) -> Dict[str, Any]:
    from PIL import Image
    with Image.open(path) as im:
        if im.format != "JPEG" or im.mode != "RGB":
            raise ValueError("the picture must be a colour JPEG")
        return {"width": im.width, "height": im.height}


def media_of(d: Path, item: Mapping[str, Any], kinds: set, item_id: str) -> Tuple[Dict[str, Any], Dict[str, bytes]]:
    """(the records saved with the story, the bytes to upload): measured and fingerprinted from one read of each file."""
    media: Dict[str, Any] = {}
    data: Dict[str, bytes] = {}
    for kind, name in (("video", "video.mp4"), ("image", "image.jpg")):
        if kind not in kinds:
            continue
        path = d / name
        if not path.is_file():
            raise ValueError(f"this story has no {'video' if kind == 'video' else 'picture'}")
        raw = path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        rec = {"path": f"studio/{item_id}/{sha[:32]}{path.suffix}", "sha256": sha, "bytes": len(raw),
               **(probe_video(path) if kind == "video" else {**probe_image(path), "alt": item.get("alt")})}
        media[kind], data[kind] = rec, raw
    return media, data


def upload(sb: Any, media: Mapping[str, Any], data: Mapping[str, bytes]) -> None:
    for kind, rec in media.items():
        sb.storage.from_(settings.MARKETING_MEDIA_BUCKET).upload(
            rec["path"], data[kind], {"content-type": FILES["video.mp4" if kind == "video" else "image.jpg"],
                                      "cache-control": "31536000", "upsert": "false"})


# ── scheduling ──────────────────────────────────────────────────────────────────────────────────


def at_home(day: date, hhmm: Any) -> datetime:
    """A Denver clock time on `day`, as an instant."""
    try:
        h, m = (int(x) for x in str(hhmm).split(":"))
        return datetime.combine(day, time(h, m), tzinfo=HOME).astimezone(timezone.utc)
    except ValueError:
        raise ValueError(f"not a time: {str(hhmm)[:20]!r}") from None


def defaults(day: date, item: Mapping[str, Any]) -> Dict[str, Any]:
    on = R.default_platforms(day, video=bool(item.get("video")), image=bool(item.get("image")))
    return {p: {"on": p in on, "time": R.at_utc(day, R.DEFAULT_TIME_ET[p]).astimezone(HOME).strftime("%H:%M")}
            for p in R.PLATFORMS}


def build(item: Mapping[str, Any], day: date, chosen: Any, *, store_state: str, now: datetime) -> List[Dict[str, Any]]:
    """The finished posts of one story, or ValueError naming everything to fix."""
    problems: List[str] = []
    posts: List[Dict[str, Any]] = []
    if not isinstance(chosen, list) or not chosen:
        raise ValueError("choose at least one platform")
    if not R.run_day_ok(day, now):
        raise ValueError(f"choose a day from today to {R.MAX_DAYS_AHEAD} days ahead")
    for c in chosen:
        p = c.get("platform") if isinstance(c, dict) else None
        if p not in R.FORMAT_OF:
            raise ValueError("unknown platform")
        at = at_home(day, c.get("time"))
        if at < now + R.MIN_LEAD:
            problems.append(f"{NAMES[p]}: that time has passed")
        got = R.compose(p, item.get("captions") or {}, topic=item["topic"], day=day, store_state=store_state)
        problems += [f"{NAMES[p]}: {x}" for x in got["problems"]]
        posts.append({"platform": p, "format": R.FORMAT_OF[p], "title": got["title"], "caption": got["caption"],
                      "at": at.isoformat()})
    if problems:
        raise ValueError("; ".join(problems))
    return posts


def server_takes(state: Mapping[str, Any], topic: str, posts: List[Dict[str, Any]]) -> None:
    """ValueError when production (while we hear from it) would refuse this story."""
    if not state["on"]:
        return
    if topic not in state["topics"]:
        raise ValueError(f"the server cannot post “{R.TOPICS[topic].label}” stories yet: it needs the newest version")
    off = [NAMES[p["platform"]] for p in posts if p["platform"] not in state["platforms"]]
    if off:
        raise ValueError(f"switched off on the server: {', '.join(off)}. Untick it, or switch it on first")


async def closed_to(sb: Any, rows: List[Dict[str, Any]], rehearsal: bool) -> List[Dict[str, Any]]:
    """The rows that stop their story from being scheduled again: not a rehearsal (unless this is one), and not a story of
    which nothing was ever sent."""
    unposted = await S.finished_unposted(sb, rows)
    return [r for r in rows if r["id"] not in unposted and (rehearsal or not r.get("dry_run"))]


async def prepare(sb: Any, root: Path, slug: str, day: date, chosen: Any, *, rev: Any, rehearsal: bool, now: datetime,
                  moving: Optional[str] = None) -> Dict[str, Any]:
    """Every check and the upload: the row, ready to be saved. `moving` is the row this one will replace."""
    item = read_item(root, slug)
    changed = S.StudioConflict(CHANGED)
    if item["rev"] != rev:
        raise changed
    if item.get("topic") not in R.TOPICS:
        raise ValueError("unknown topic")
    state = await S.production_state(sb, now)
    posts = build(item, day, chosen, store_state=state["store_state"], now=now)
    rows = [r for r in await S.list_items(sb, day - timedelta(days=60), day + timedelta(days=60)) if r["status"] != "cancelled"
            or r.get("released")]
    rows = [r for r in rows if r["id"] != moving]
    again = next((r for r in await closed_to(sb, rows, rehearsal) if r["slug"] == slug), None)
    if again is not None:
        raise S.StudioConflict(f"this story is already set for {again['run_date']}")
    taken = {r["lane"] for r in rows if str(r["run_date"])[:10] == day.isoformat()}
    lane = next((x for x in S.STUDIO_LANES if x not in taken), None)
    if lane is None:
        raise S.StudioConflict(f"{day} already has {len(S.STUDIO_LANES)} stories")
    server_takes(state, item["topic"], posts)
    item_id = str(uuid.uuid4())
    media, data = await asyncio.to_thread(media_of, folder(root, slug), item, {p["format"] for p in posts}, item_id)
    if revision(folder(root, slug)) != rev:
        raise changed
    row = {"id": item_id, "slug": slug, "run_date": day.isoformat(), "lane": lane, "topic": item["topic"],
           "title": item.get("question") or "", "subjects": list(item.get("subjects") or []),
           "sources": item.get("sources") or [], "posts": posts, "media": media, "dry_run": rehearsal}
    problems = R.item_problems(row)
    if problems:
        raise ValueError("; ".join(problems))
    await asyncio.to_thread(upload, sb, media, data)
    return row


async def approve(sb: Any, root: Path, slug: str, day: date, chosen: Any, *, rev: Any, rehearsal: bool = False,
                  now: Optional[datetime] = None) -> Dict[str, Any]:
    """Check, upload, then save. The row is written last, so production never sees a story whose files are missing."""
    row = await prepare(sb, root, slug, day, chosen, rev=rev, rehearsal=rehearsal, now=now or datetime.now(timezone.utc))
    saved = await S.schedule(sb, row)
    try:
        save_item(root, slug, {"state": "review"})
    except (OSError, ValueError) as e:      # the story IS scheduled: never answer that it is not
        logger.warning("story %s is scheduled but its state was not saved: %s: %s", slug, type(e).__name__, e)
    return saved


def _plan_key(chosen: Any) -> Any:
    """Where and when, order ignored; anything malformed never equals a real plan (then `build` names the problem)."""
    try:
        return sorted((str(c["platform"]), str(c["time"])) for c in chosen)
    except (TypeError, KeyError):
        return None


def safe_changed(root: Path, row: Mapping[str, Any]) -> bool:
    """`changed_since` for the week view: a story whose folder is gone or unreadable shows as unchanged, never breaks the page."""
    try:
        return changed_since(root, row)
    except (OSError, ValueError, KeyError) as e:
        logger.warning("could not compare %s with its approved version: %s: %s", row.get("slug"), type(e).__name__, e)
        return False


def live_row(rows: Sequence[Mapping[str, Any]], slug: str, rehearsal: bool) -> Optional[Dict[str, Any]]:
    """The story's row that will still post: scheduled, nothing sent yet, and of this page's kind (real or rehearsal)."""
    return next((dict(r) for r in rows if r["slug"] == slug and r["status"] == "scheduled" and not r.get("released")
                 and bool(r.get("dry_run")) == rehearsal), None)


async def approve_now(sb: Any, root: Path, slug: str, *, rev: Any, day: Optional[date] = None, rehearsal: bool = False,
                      chosen: Any = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The ONE approve (owner 2026-12-20: "only one approve is enough"). Not scheduled → set for `day` at the usual times on
    the usual platforms. Scheduled and unchanged → nothing to do. Scheduled but changed on the laptop → the new version takes
    its place, same day, same platforms and times. Every check and the upload come BEFORE the old version is taken off."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(HOME).date()
    row = live_row(await S.list_items(sb, today - timedelta(days=60), today + timedelta(days=R.MAX_DAYS_AHEAD + 1)), slug,
                   rehearsal)
    if row is not None:
        set_day = date.fromisoformat(str(row["run_date"])[:10])
        had = [{"platform": p["platform"], "time": R.parse_at(p["at"]).astimezone(HOME).strftime("%H:%M")}
               for p in row["posts"]]
        same = chosen is None or _plan_key(chosen) == _plan_key(had)     # the owner ticked or re-timed a platform
        if same and not changed_since(root, row):
            return {"id": row["id"], "run_date": row["run_date"], "already": True}
        chosen = had if chosen is None else chosen
        new = await prepare(sb, root, slug, set_day, chosen, rev=rev, rehearsal=rehearsal, now=now, moving=row["id"])
        await S.cancel(sb, row["id"], version=row["version"])
        try:
            saved = await S.schedule(sb, new)
        except Exception as e:
            logger.exception("replacing %s on %s failed after the old version was taken off", slug, set_day)
            raise ValueError(f"The old version is off {set_day}, and the new one may not be on. Press Approve again") from e
    else:
        if day is None:
            raise ValueError("this story has no day yet: press Edit and choose one")
        if chosen is None:
            chosen = [{"platform": p, "time": t["time"]} for p, t in defaults(day, read_item(root, slug)).items() if t["on"]]
        saved = await approve(sb, root, slug, day, chosen, rev=rev, rehearsal=rehearsal, now=now)
        set_day = day
    try:
        save_item(root, slug, {"day": set_day.isoformat(), "state": "review"})
    except (OSError, ValueError) as e:      # it IS scheduled: never answer that it is not
        logger.warning("story %s is scheduled but its day was not saved: %s: %s", slug, type(e).__name__, e)
    return {"id": saved["id"], "run_date": saved["run_date"], "already": False}


def changed_since(root: Path, row: Mapping[str, Any]) -> bool:
    """Do the words or files on the laptop differ from what the owner approved?"""
    d = folder(root, row["slug"])
    item, day = read_item(root, row["slug"]), date.fromisoformat(str(row["run_date"])[:10])
    for kind, name in (("video", "video.mp4"), ("image", "image.jpg")):
        rec = (row.get("media") or {}).get(kind)
        if rec and (not (d / name).is_file() or hashlib.sha256((d / name).read_bytes()).hexdigest() != rec["sha256"]
                    or (kind == "image" and item.get("alt") != rec.get("alt"))):
            return True
    for p in row["posts"]:
        # the store line may differ by the store's state alone: compare under each
        if not any((got["title"], got["caption"]) == (p.get("title"), p.get("caption")) for got in (
                R.compose(p["platform"], item.get("captions") or {}, topic=item["topic"], day=day, store_state=s)
                for s in ("live", "preorder", "prelaunch"))):
            return True
    return False


async def move(sb: Any, root: Path, item_id: str, day: date, *, version: int, rehearsal: bool = False,
               now: Optional[datetime] = None) -> Dict[str, Any]:
    """Put a scheduled story on another day, at the same clock times. Every check and the upload come BEFORE the old day is
    given up: between the two database writes only the second one can still fail, and then the error says so."""
    now = now or datetime.now(timezone.utc)
    row = next((r for r in await S.list_items(sb, day - timedelta(days=60), day + timedelta(days=60)) if r["id"] == item_id),
               None)
    if row is None or row["status"] != "scheduled" or row.get("released"):
        raise S.StudioConflict("part of it has already gone out, or it was taken off. Reload the page")
    if bool(row.get("dry_run")) != rehearsal:       # else a live story silently becomes a rehearsal, or the reverse
        raise S.StudioConflict("a rehearsal story can only be moved from a rehearsal page, and a real one from the normal page")
    if row["version"] != version:
        raise S.StudioConflict("it changed since this page was loaded. Reload the page")
    if str(row["run_date"])[:10] == day.isoformat():
        raise ValueError("it is already on that day")
    item = read_item(root, row["slug"])
    if changed_since(root, row):
        raise S.StudioConflict("this story changed since you approved it. Take it off, look at it again, then approve it")
    chosen = [{"platform": p["platform"], "time": R.parse_at(p["at"]).astimezone(HOME).strftime("%H:%M")} for p in row["posts"]]
    new = await prepare(sb, root, row["slug"], day, chosen, rev=item["rev"], rehearsal=rehearsal, now=now, moving=item_id)
    await S.cancel(sb, item_id, version=version)
    try:
        return await S.schedule(sb, new)
    except Exception as e:
        logger.exception("move of %s to %s failed after it was taken off", row["slug"], day)
        raise ValueError(f"It is off {row['run_date']}, and may not be on {day}. Look at the week. If it is not there, open "
                         "it and approve it again") from e


# ── the page ────────────────────────────────────────────────────────────────────────────────────


def missing_tables(e: BaseException) -> bool:
    return "PGRST205" in str(e) or "42P01" in str(e)


def make_app(sb: Any, root: Path, *, token: str, port: int = PORT, rehearsal: bool = False) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    one_at_a_time = asyncio.Lock()      # two approvals of one story would both pass "not scheduled yet" and post twice
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    @app.middleware("http")
    async def only_this_browser(request: Request, call_next: Any) -> Any:
        """The service key lives in this process: no other site, device or local page may drive it."""
        if request.headers.get("host") not in hosts:
            return JSONResponse({"error": "not here"}, 403)
        if request.url.path == "/start":
            if request.method != "GET" or not secrets.compare_digest(request.query_params.get("key", "").encode(),
                                                                      token.encode()):
                return JSONResponse({"error": "open the link the terminal printed"}, 403)
            r = RedirectResponse("/", 303)
            r.set_cookie("studio", token, httponly=True, samesite="strict")
            return r
        if not secrets.compare_digest(request.cookies.get("studio", "").encode(), token.encode()):
            return JSONResponse({"error": "open the link the terminal printed"}, 403)
        if request.method != "GET" and (request.headers.get("origin") not in {f"http://{h}" for h in hosts}
                                        or request.headers.get("content-type") != "application/json"):
            return JSONResponse({"error": "not from this page"}, 403)
        r = await call_next(request)
        r.headers["Cache-Control"] = "no-store"
        r.headers["Content-Security-Policy"] = ("default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                "script-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        r.headers["Referrer-Policy"] = "no-referrer"
        return r

    @app.exception_handler(Exception)
    async def any_error(_: Request, e: Exception) -> JSONResponse:
        logger.exception("the page hit an error")
        return JSONResponse({"error": f"{type(e).__name__}: look at the terminal"}, 500)

    async def answer(work: Any) -> JSONResponse:
        try:
            return JSONResponse(await work)
        except S.StudioConflict as e:
            return JSONResponse({"error": str(e)}, 409)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        except S.MarketingRunError as e:
            logger.error("%s", e)
            words = ("The schedule is not set up in the database yet (migration 222)." if missing_tables(e)
                     else "The database did not answer. Nothing was changed for sure; look at the week before you try again.")
            return JSONResponse({"error": words}, 502)

    @app.get("/", response_class=HTMLResponse)
    async def page() -> str:
        return PAGE.read_text()

    @app.get("/media/{slug}/{name}")
    async def media(slug: str, name: str) -> Any:
        try:
            path = folder(root, slug) / name
        except ValueError:
            return JSONResponse({"error": "no such story"}, 404)
        if name not in FILES or not path.is_file():
            return JSONResponse({"error": "no such file"}, 404)
        return FileResponse(path, media_type=FILES[name])

    @app.get("/api/state")
    async def state() -> Any:
        today = datetime.now(HOME).date()
        out: Dict[str, Any] = {"today": today.isoformat(), "rehearsal": rehearsal, "items": all_items(root), "week": [],
                               "topics": {k: t.label for k, t in R.TOPICS.items()}, "ideas": read_ideas(root),
                               "plan": read_plan(root),
                               "platforms": [{"id": p, "name": NAMES[p], "format": R.FORMAT_OF[p],
                                              "fields": R.body_fields(p)} for p in R.PLATFORMS]}
        try:
            out["production"] = await S.production_state(sb)
            rows = [r for r in await S.list_items(sb, today - timedelta(days=60),
                                                  today + timedelta(days=R.MAX_DAYS_AHEAD + 1))
                    if r["status"] != "cancelled" or r.get("released")]
            closed = {r["id"] for r in await closed_to(sb, rows, rehearsal)}
            out["week"] = [{"again": r["id"] not in closed,
                            "changed": r["status"] == "scheduled" and not r.get("released") and safe_changed(root, r),
                            **{k: r.get(k) for k in ("id", "slug", "run_date", "lane", "title", "status", "released",
                                                     "last_error", "dry_run", "version")},
                            "posts": [{"platform": p["platform"], "at": p["at"],
                                       "time": R.parse_at(p["at"]).astimezone(HOME).strftime("%H:%M")} for p in r["posts"]]}
                           for r in rows]
        except S.MarketingRunError as e:
            logger.error("%s", e)
            out["production"] = {"topics": [], "on": False, "setup": missing_tables(e), "unreachable": not missing_tables(e),
                                 "platforms": [], "dry_run": True, "store_state": "live"}
        return out

    @app.post("/api/item")
    async def item(body: Dict[str, Any]) -> Any:
        async def work() -> Any:
            slug, rev = body.pop("slug", None), body.pop("rev", None)
            if not isinstance(rev, str):
                raise ValueError("reload the page")
            return save_item(root, slug, body, rev=rev)
        return await answer(work())

    @app.post("/api/day")
    async def for_day(body: Dict[str, Any]) -> Any:
        """Every platform's finished caption and usual time for one story on one day."""
        async def work() -> Any:
            it, day = read_item(root, body.get("slug")), date.fromisoformat(str(body.get("day")))
            live = body.get("store_state")
            live = live if live in ("live", "preorder", "prelaunch") else "live"
            return {"times": defaults(day, it),
                    "captions": {p: R.compose(p, it.get("captions") or {}, topic=it["topic"], day=day, store_state=live)
                                 for p in R.PLATFORMS}}
        return await answer(work())

    @app.post("/api/approve")
    async def do_approve(body: Dict[str, Any]) -> Any:
        async def work() -> Any:
            async with one_at_a_time:
                saved = await approve(sb, root, body.get("slug"), date.fromisoformat(str(body.get("day"))),
                                      body.get("posts"), rev=body.get("rev"), rehearsal=rehearsal)
            return {"id": saved["id"], "run_date": saved["run_date"]}
        return await answer(work())

    @app.post("/api/approve_now")
    async def do_approve_now(body: Dict[str, Any]) -> Any:
        async def work() -> Any:
            d = body.get("day")
            async with one_at_a_time:
                return await approve_now(sb, root, body.get("slug"), rev=body.get("rev"),
                                         day=date.fromisoformat(str(d)) if d else None, rehearsal=rehearsal,
                                         chosen=body.get("posts"))
        return await answer(work())

    @app.post("/api/cancel")
    async def do_cancel(body: Dict[str, Any]) -> Any:
        async def work() -> Any:
            if type(body.get("version")) is not int:
                raise ValueError("reload the page")
            async with one_at_a_time:
                row = await S.cancel(sb, str(uuid.UUID(str(body.get("id")))), version=body["version"])
            try:                            # taken off, it stays on its day in the week, ready to approve again
                save_item(root, row["slug"], {"day": str(row["run_date"])[:10]})
            except (OSError, ValueError, KeyError) as e:
                logger.warning("taken off, but its day was not kept: %s: %s", type(e).__name__, e)
            return {"released": row.get("released") or []}
        return await answer(work())

    @app.post("/api/plan")
    async def plan(body: Dict[str, Any]) -> Any:
        async def work() -> Any:
            return change_plan(root, body)
        return await answer(work())

    return app


def read_ideas(root: Path) -> List[Dict[str, Any]]:
    try:
        got = json.loads((root / "ideas.json").read_text())
    except FileNotFoundError:
        return []
    except ValueError as e:
        logger.warning("ideas.json cannot be read: %s", e)
        return []
    return [i for i in got if isinstance(i, dict) and i.get("id")] if isinstance(got, list) else []


def read_plan(root: Path) -> List[Dict[str, Any]]:
    """The week's days, in order. An unreadable day is left out with a warning, never guessed."""
    try:
        got = json.loads((root / "plan.json").read_text())
    except FileNotFoundError:
        return []
    except ValueError as e:
        logger.warning("plan.json cannot be read: %s", e)
        return []
    out = []
    for d in (got.get("days") if isinstance(got, dict) else None) or []:
        try:
            out.append({"day": date.fromisoformat(d["day"]).isoformat(), "label": str(d["label"]),
                        "ideas": [str(x) for x in d["ideas"]], "pick": d.get("pick"), "note": str(d.get("note") or "")})
        except (KeyError, TypeError, ValueError) as e:
            logger.warning("a day of plan.json cannot be read: %s: %s", type(e).__name__, e)
    return sorted(out, key=lambda d: d["day"])


def change_plan(root: Path, body: Mapping[str, Any]) -> Dict[str, Any]:
    """Pick one of a day's ideas (null = undo), or leave a note on the day."""
    days = read_plan(root)
    one = next((d for d in days if d["day"] == body.get("day")), None)
    if one is None or not set(body) - {"day"} or set(body) - {"day", "pick", "note"}:
        raise ValueError("no such day in the plan")
    if "pick" in body:
        if body["pick"] is not None and body["pick"] not in one["ideas"]:
            raise ValueError("no such idea on that day")
        one["pick"] = body["pick"]
    if "note" in body:
        if not isinstance(body["note"], str) or len(body["note"]) > 4000:
            raise ValueError("the note is too long")
        one["note"] = body["note"]
    raw = json.loads((root / "plan.json").read_text())      # only the changed words: a day this page cannot read stays
    for d in raw["days"]:
        if isinstance(d, dict) and d.get("day") == one["day"]:
            d.update({k: one[k] for k in ("pick", "note") if k in body})
    write_json(root / "plan.json", raw)
    return one


# ── putting drawn stories on the page ───────────────────────────────────────────────────────────


def words_for(spec: Mapping[str, Any]) -> Dict[str, Any]:
    """First captions for a money story, from the figures in its own spec: the owner edits them on the page."""
    names = spec["names"]
    hook = spec["hook"]
    if spec["template"] == "money_one":
        n, blocks = names[0], spec["blocks"]
        rows = [f"{b['amount']} {_lower(b['label'])}"
                for b in sorted(blocks, key=lambda b: (b["label"] == "Everything else", -b["share"]))]
        if spec["kind"] == "thin":
            question = f"{hook['top']} and have just {hook['big']} left of every $100?"
        elif hook["bottom"].endswith("?"):
            question = f"{hook['top']} {hook['big']} {hook['bottom']}"
        else:
            question = hook["top"]
        costs = [c["amount"].lstrip("−") for c in spec["costs"]]
        answer = f"Every $100 {n} takes in: " + ", ".join(rows) + "."
        left = (f"Then {costs[0]} goes to the {spec['costs'][0]['label'].lower()} and {costs[1]} runs the business. "
                f"{spec['left']['amount']} is left, before interest and tax.")
        topic, short = "company", f"{question}\n\nEvery $100 it takes in:\n" + "\n".join(f"• {r}" for r in rows)
        source = [{"label": spec["foot"][0].replace(" · rounded", "")}]
        close = "Which company next?"
    else:
        a, b = names
        question = f"{spec['lines'][0]['text']} {spec['lines'][1]['text']}"
        answer = (f"{a}: {spec['revenue'][0]} taken in, {spec['profit'][0]} profit. "
                  f"{b}: {spec['revenue'][1]} taken in, {spec['profit'][1]} profit.")
        left = f"Of every $100, {a} keeps {spec['keeps'][0]} and {b} keeps {spec['keeps'][1]}. " \
               f"{a}: {_lower(spec['why'][0])}. {b}: {_lower(spec['why'][1])}." if "why" in spec else answer
        topic = "rivals"
        short = (f"{hook['label']}. {hook['question']}\n\n"
                 f"{a}: {spec['revenue'][0]} in, {spec['profit'][0]} profit\n"
                 f"{b}: {spec['revenue'][1]} in, {spec['profit'][1]} profit")
        source = [{"label": f"{spec['foot'][0].split(' · ')[0]}: {spec['foot'][1]}"}]
        close = "Which two companies next?"
    long = f"{question}\n\n{answer}\n\n{left}"
    title = question if len(question) <= 90 else spec["hook"].get("question", question)[:90]
    captions = {"tiktok": f"{short}\n\n{close}", "instagram": f"{long}\n\nFollow for one company a day.", "facebook": long,
                "linkedin": f"{long}\n\nFigures are from the company's own filings, rounded.", "threads": short, "x": short,
                "bluesky": short, "youtube_title": title, "youtube_description": long}
    return {"topic": topic, "question": question, "answer": answer, "subjects": list(spec["symbols"]), "sources": source,
            "captions": captions, "alt": {"title": question[:200], "paragraphs": [answer, left]}, "note": "", "state": "review"}


def _lower(s: str) -> str:
    """A label inside a sentence; a brand keeps its capital."""
    if s.split(" ", 1)[0] in {"Google", "YouTube", "Windows", "Office", "AWS", "Xbox"}:
        return s
    return s[:1].lower() + s[1:]


def add(root: Path, plan: Path, made: Path) -> int:
    """Put every story of a drawn plan on the page. A story already there is left alone (its words may be edited)."""
    n = 0
    for i, spec in enumerate(json.loads(plan.read_text()), 1):
        name = spec.get("slug") or f"{i:02d}-{'-'.join(x.lower() for x in spec['symbols'])}"
        video, image = made / f"{name}.mp4", made / f"{name}-post.jpg"
        slug = spec.get("slug") or f"{spec['fiscal_year']}-{'-'.join(x.lower() for x in spec['symbols'])}-money"
        d = root / slug
        if not video.is_file() or (d / "item.json").exists():
            print(f"left out {name}: {'already on the page' if d.exists() else 'no video'}")
            continue
        d.mkdir(parents=True, exist_ok=True)
        (d / "video.mp4").write_bytes(video.read_bytes())
        if image.is_file():
            (d / "image.jpg").write_bytes(image.read_bytes())
        write_json(d / "item.json", spec.get("item") or words_for(spec))      # a picked idea brings its own words
        n += 1
    print(f"{n} stories added to {root}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--add", nargs=2, type=Path, metavar=("PLAN", "FOLDER"), help="add drawn stories, then stop")
    ap.add_argument("--rehearsal", action="store_true", help="save stories that production records but never sends")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-open", action="store_true", help="print the link instead of opening the browser")
    a = ap.parse_args(argv)
    if a.port == 8000:
        ap.error("8000 is the app's own port")
    ROOT.mkdir(parents=True, exist_ok=True)
    if a.add:
        return add(ROOT, *a.add)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s", force=True)
    for h in logging.getLogger().handlers:
        h.addFilter(SecretRedactingFilter())
    import uvicorn

    from app.database import get_supabase
    token = secrets.token_urlsafe(24)
    link = f"http://127.0.0.1:{a.port}/start?key={token}"
    app = make_app(get_supabase(), ROOT, token=token, port=a.port, rehearsal=a.rehearsal)
    print(f"Weekend review: {link}\nKeep this window open while you review. Control-C stops it.", flush=True)
    if not a.no_open:
        webbrowser.open(link)
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning", access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
