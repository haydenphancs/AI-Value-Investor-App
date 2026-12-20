"""
The weekend-review schedule (owner 2026-12-19: "after we are done or approved, set the time to post these … automatically
daily in the next week, and i don't have to approve on telegram anymore"; "Build it, replace daily"). Migration 222.

An approved story waits in `marketing_studio_items`. Two sides write it, every write a compare-and-swap on `version`:

* the LAPTOP page (`scripts/marketing_studio.py`) uploads the files and inserts the row, or cancels it;
* the WEB (`release_cycle`, a step of the publisher loop) turns each platform's post into ledger rows when its time comes:
  a `marketing_runs` row (lane studio_a / studio_b, already `media_ready`), its verified assets, then one `approved` post.
  The publish step right after it sends the post through the same adapters, claims and reconciliation as every other.

Crash safety: a platform is marked `released` BEFORE its post is inserted, and every released platform whose post is
missing is inserted on the next tick (`idempotency_key` is unique), so a story is never posted twice and never lost.

Nothing here runs, and neither table is read, while MARKETING_STUDIO_ENABLED is off.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.config import settings
from app.schemas.marketing import (
    IMAGE_ROLE_POST,
    POST_METADATA_FIRST_COMMENT,
    STUDIO_LANES,
)
from app.services.marketing import post_copy, smart_link, studio_rules
from app.services.marketing.run_service import (
    ASSETS,
    POSTS,
    RUNS,
    MarketingRunError,
    _exec,
    _now_iso,
    _one,
    get_marketing_run_service,
    idempotency_key_for,
    is_unique_violation,
    parse_first_comment_platforms,
    run_date_et,
)

logger = logging.getLogger(__name__)

ITEMS = "marketing_studio_items"
STATE = "marketing_studio_state"
APPROVED_BY = "owner:laptop"
#: The web says it is alive at most this often; the page calls it silent after STATE_STALE.
BEAT_EVERY = timedelta(minutes=10)
STATE_STALE = timedelta(minutes=45)
_SCAN = 20
_last_beat: Optional[datetime] = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _live(row: Any) -> bool:
    """Does this row take its day from the daily lanes? A rehearsal never does; a cancelled one only once part of it
    went out."""
    return (isinstance(row, dict) and row.get("dry_run") is False
            and (row.get("status") in ("scheduled", "done") or bool(row.get("released"))))


async def day_is_planned(day: date, *, sb: Any = None) -> bool:
    """True when `day` (ET) has an approved story. False with no read while the switch is off; a failed read raises."""
    if not settings.MARKETING_STUDIO_ENABLED:
        return False
    sb = sb or get_marketing_run_service().sb
    res = await _exec(sb.table(ITEMS).select("status,dry_run,released").eq("run_date", day.isoformat()).limit(50),
                      op="studio.day_is_planned", run_date=day)
    return any(_live(r) for r in (getattr(res, "data", None) or []))


async def update_item(sb: Any, item: Dict[str, Any], patch: Dict[str, Any], *, op: str) -> Optional[Dict[str, Any]]:
    """One fenced write: only while the row is still `scheduled` at the version we read. None = someone else moved it."""
    return _one(await _exec(
        sb.table(ITEMS).update({**patch, "version": int(item["version"]) + 1, "updated_at": _now_iso()})
        .eq("id", item["id"]).eq("status", "scheduled").eq("version", int(item["version"])),
        op=op, item_id=item["id"]))


# ── the web side ────────────────────────────────────────────────────────────────────────────────


async def _beat(sb: Any, now: datetime) -> None:
    """Tell the laptop page what production can do. Best effort: a miss only makes the page say "not heard from"."""
    global _last_beat
    if _last_beat is not None and now - _last_beat < BEAT_EVERY:
        return
    from app.services.marketing import outlets
    can = {p for p in outlets.enabled_platforms() if _can_take(p)}
    details = {"platforms": sorted(can), "dry_run": bool(settings.MARKETING_DRY_RUN),
               "store_state": smart_link.store_state(), "topics": sorted(studio_rules.TOPICS)}
    try:
        await _exec(sb.table(STATE).upsert({"id": 1, "seen_at": now.isoformat(), "details": details}), op="studio.beat")
        _last_beat = now
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning("marketing studio: the state row could not be written (%s: %s)", type(e).__name__, e)


async def _ensure_run(svc: Any, item: Dict[str, Any]) -> Dict[str, Any]:
    """The item's own run. A run left by a story cancelled before any of it went out is taken over (only such a story can
    share a day and slot with this one); one that holds a post is refused."""
    async def read() -> Optional[Dict[str, Any]]:
        return _one(await _exec(svc.sb.table(RUNS).select("*").eq("run_date", str(item["run_date"])[:10])
                                .eq("lane", item["lane"]).limit(1), op="studio.run.select", item_id=item["id"]))

    run = await read()
    topic = studio_rules.TOPICS[item["topic"]]
    if run is None:
        now = _now_iso()
        row = {"run_date": str(item["run_date"])[:10], "lane": item["lane"], "status": "media_ready",
               "stage": "assets_ready", "content_class": topic.content_class, "dry_run": bool(item["dry_run"]),
               "attempts": 0, "worker_version": "studio", "started_at": now, "finished_at": now, "updated_at": now,
               "metadata": {"studio_item_id": str(item["id"]), "series": f"studio_{item['topic']}"}}
        try:
            run = _one(await _exec(svc.sb.table(RUNS).insert(row), op="studio.run.insert", item_id=item["id"]))
        except Exception as e:
            if not is_unique_violation(e):
                raise
            run = await read()
    meta = run.get("metadata") if isinstance(run, dict) else None
    owner = meta.get("studio_item_id") if isinstance(meta, dict) else None
    if owner and owner != str(item["id"]):
        posts = await _exec(svc.sb.table(POSTS).select("id").eq("run_id", run["id"]).limit(1), op="studio.run.posts",
                            item_id=item["id"])
        if not getattr(posts, "data", None):
            run = _one(await _exec(
                svc.sb.table(RUNS).update({"content_class": topic.content_class, "dry_run": bool(item["dry_run"]),
                                           "status": "media_ready", "updated_at": _now_iso(),
                                           "metadata": {"studio_item_id": str(item["id"]),
                                                        "series": f"studio_{item['topic']}"}})
                .eq("id", run["id"]).eq("metadata->>studio_item_id", owner), op="studio.run.take_over",
                item_id=item["id"]))
            meta = run.get("metadata") if isinstance(run, dict) else None
    if not isinstance(meta, dict) or meta.get("studio_item_id") != str(item["id"]):
        raise MarketingRunError(f"studio item {item['id']}: {item['run_date']} {item['lane']} is another story's run")
    return run


async def _ensure_asset(svc: Any, run: Dict[str, Any], item: Dict[str, Any], kind: str) -> str:
    """The `ready` asset of the item's video or picture, recorded only after Storage confirms its size and type."""
    media = item["media"][kind]
    path = media["path"]
    found = _one(await _exec(svc.sb.table(ASSETS).select("*").eq("storage_path", path).limit(1),
                             op="studio.asset.select", item_id=item["id"]))
    if found is None:
        content_type = "video/mp4" if kind == "video" else "image/jpeg"
        stat = await svc._object_stat(path)
        if stat is None:
            raise MarketingRunError(f"studio item {item['id']}: the {kind} is not in Storage ({path})")
        got = str(stat.get("mimetype") or "").split(";", 1)[0].strip().lower()
        if str(stat.get("size")) != str(media["bytes"]) or got != content_type:
            raise MarketingRunError(f"studio item {item['id']}: the {kind} in Storage is not the approved one "
                                    f"(size {stat.get('size')} of {media['bytes']}, type {got!r})")
        md: Dict[str, Any] = {"studio_item_id": str(item["id"])}
        if kind == "image":
            md.update(image_role=IMAGE_ROLE_POST, studio_alt=media["alt"])
        row = {"run_id": run["id"], "kind": "video" if kind == "video" else "card", "storage_path": path,
               "content_type": content_type, "bytes": media["bytes"], "sha256": media["sha256"],
               "duration_seconds": media.get("seconds"), "status": "ready", "metadata": md, "updated_at": _now_iso()}
        try:
            found = _one(await _exec(svc.sb.table(ASSETS).insert(row), op="studio.asset.insert", item_id=item["id"]))
        except Exception as e:
            if not is_unique_violation(e):
                raise
            found = _one(await _exec(svc.sb.table(ASSETS).select("*").eq("storage_path", path).limit(1),
                                     op="studio.asset.reselect", item_id=item["id"]))
    if found is None or str(found.get("run_id")) != str(run["id"]) or found.get("status") != "ready":
        raise MarketingRunError(f"studio item {item['id']}: {path} belongs to another run or is not ready")
    return str(found["id"])


def _post_row(item: Dict[str, Any], run: Dict[str, Any], post: Dict[str, Any], asset_id: str,
              now: datetime) -> Dict[str, Any]:
    platform, fmt = post["platform"], post["format"]
    topic = studio_rules.TOPICS[item["topic"]]
    day = date.fromisoformat(str(item["run_date"])[:10])
    series = f"studio_{item['topic']}"
    meta: Dict[str, Any] = {
        "dry_run": bool(item["dry_run"]), "source_ref": f"studio:{item['slug']}", "template_id": series,
        "content_class": topic.content_class, "series": series, "authorship": post_copy.AUTHORSHIP_AI,
        "series_trail": [], "made_with_ai": post_copy.made_with_ai(post_copy.AUTHORSHIP_AI, fmt),
        "studio_item_id": str(item["id"]),
    }
    comment = post_copy.store_line(smart_link.store_state())
    if comment is not None and platform in parse_first_comment_platforms(settings.MARKETING_FIRST_COMMENT_PLATFORMS):
        meta[POST_METADATA_FIRST_COMMENT] = comment
    row = {"run_id": run["id"], "platform": platform, "format": fmt, "status": "approved", "title": post.get("title"),
           "caption": post["caption"], "asset_ids": [asset_id],
           "idempotency_key": idempotency_key_for(day, platform, fmt, lane=item["lane"]), "metadata": meta,
           "approved_at": item["approved_at"], "approved_by": item["approved_by"], "updated_at": _now_iso()}
    at = studio_rules.parse_at(post["at"])
    if at is not None:
        meta["send_by"] = (at + studio_rules.LATE_LIMIT).isoformat()    # a capped or paused post is closed by then too
    if at is None or now - at > studio_rules.LATE_LIMIT:
        # Hours late (the web was down): an evening video posted at dawn helps nobody, so say it instead.
        hours = studio_rules.LATE_LIMIT.total_seconds() / 3600
        row["status"] = "skipped"
        meta.update(skip_reason="expired", expired_at=_now_iso(), expired_from="approved", alert_kind="expired",
                    alert_at=_now_iso(),
                    alert_text=f"⏰ {platform.upper()}: “{item['title'][:120]}” was not posted. Its time passed more "
                               f"than {hours:.0f} hours ago while the server could not post.")
    return row


def _can_take(platform: str) -> bool:
    """X refuses every picture post while its own switch is off, for good: such a post waits here instead of failing there."""
    return platform != "x" or bool(settings.MARKETING_X_IMAGES)


async def _clear_error(svc: Any, item: Dict[str, Any]) -> None:
    """A pass that went well forgets the last one's error, so "two failed ticks in a row" means in a row."""
    if item.get("last_error") or item.get("alerted_at"):
        await update_item(svc.sb, item, {"last_error": None, "alerted_at": None}, op="studio.recovered")


async def _release(svc: Any, item: Dict[str, Any], now: datetime) -> int:
    """Hand every due post of one story to the ledger. Returns how many rows were written."""
    problems = studio_rules.item_problems(item)
    if problems:
        raise MarketingRunError(f"studio item {item['id']} fails its check: {'; '.join(problems)[:400]}")
    released = list(item.get("released") or [])
    due = [p for p in item["posts"] if p["platform"] not in released and studio_rules.parse_at(p["at"]) <= now
           and (_can_take(p["platform"]) or now - studio_rules.parse_at(p["at"]) > studio_rules.LATE_LIMIT)]
    if not due and not released:
        await _clear_error(svc, item)
        return 0
    run = await _ensure_run(svc, item)
    assets = {kind: await _ensure_asset(svc, run, item, kind)
              for kind in sorted({p["format"] for p in item["posts"]
                                  if p["platform"] in released or p in due})}
    if due:
        moved = await update_item(svc.sb, item, {"released": released + [p["platform"] for p in due],
                                                 "run_id": run["id"], "last_error": None, "alerted_at": None}, op="studio.mark_released")
        if moved is None:
            logger.info("marketing studio: item %s changed while it was being released — asked again next tick", item["id"])
            return 0
        item.update(moved)      # in place: a failure below is noted against the version just written
    wanted = [p for p in item["posts"] if p["platform"] in item["released"]]
    res = await _exec(svc.sb.table(POSTS).select("platform").eq("run_id", run["id"]), op="studio.posts", item_id=item["id"])
    have = {r.get("platform") for r in (getattr(res, "data", None) or []) if isinstance(r, dict)}
    wrote = 0
    for post in wanted:
        if post["platform"] in have:
            continue
        row = _post_row(item, run, post, assets[post["format"]], now)
        try:
            await _exec(svc.sb.table(POSTS).insert(row), op="studio.post.insert", key=row["idempotency_key"])
            wrote += 1
        except Exception as e:
            if not is_unique_violation(e):
                raise
    if len(wanted) == len(item["posts"]):
        await update_item(svc.sb, item, {"status": "done", "last_error": None, "alerted_at": None}, op="studio.done")
    else:
        await _clear_error(svc, item)
    logger.info("marketing studio RELEASED item=%s slug=%s day=%s lane=%s posts=%d (%d of %d platforms so far)", item["id"],
                item["slug"], item["run_date"], item["lane"], wrote, len(wanted), len(item["posts"]))
    return wrote


async def _tell_owner(item: Dict[str, Any], text: str) -> bool:
    """One Telegram line. True when it went out, or when there is nowhere to send it."""
    from app.services.marketing import digest_service, review_service
    chat = review_service.review_chat_id()
    if item.get("dry_run") is not False or not review_service.is_configured() or chat is None:
        return True
    ok, *_ = await digest_service._send_one(chat, text, what="weekend story failure")
    return bool(ok)


async def _note_failure(svc: Any, item: Dict[str, Any], error: str, *, close: bool, give_up: bool) -> None:
    """Keep the reason on the row (the page shows it). The owner is told once: when the same story fails a second tick in a
    row (one bad read is not news), or when its day is over. Only a message that went out is remembered."""
    try:
        patch: Dict[str, Any] = {} if item.get("last_error") == error else {"last_error": error}
        told = bool(item.get("alerted_at"))
        if not told and (close or item.get("last_error")):
            name = f"“{str(item.get('title'))[:120]}” ({str(item['run_date'])[:10]})"
            told = await _tell_owner(item, f"❌ {name} was not fully posted: {error[:300]}" if close else
                                     f"⚠️ {name} cannot be posted yet: {error[:300]}. The server keeps trying; that day's "
                                     "automatic posts are off.")
            if told:
                patch["alerted_at"] = _now_iso()
        if close and (told or give_up):
            patch["status"] = "done"
        if patch:
            await update_item(svc.sb, item, patch, op="studio.failure")
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error("marketing studio: failure of item %s not recorded (%s: %s)", item.get("id"), type(e).__name__, e,
                     exc_info=True)


async def release_cycle(now: Optional[datetime] = None) -> Dict[str, int]:
    """One pass: every scheduled story of today and yesterday (ET); an older one is closed, never posted late."""
    out = {"released": 0, "failed": 0}
    if not settings.MARKETING_STUDIO_ENABLED:
        return out
    now = now or _now()
    svc = get_marketing_run_service()
    await _beat(svc.sb, now)
    today = run_date_et(now)
    res = await _exec(svc.sb.table(ITEMS).select("*").eq("status", "scheduled").lte("run_date", today.isoformat())
                      .order("run_date").limit(_SCAN), op="studio.due")
    for item in getattr(res, "data", None) or []:
        error = None
        day = str(item.get("run_date"))[:10]
        too_old = day < (today - timedelta(days=1)).isoformat()
        if too_old:
            error = item.get("last_error") or "its day passed before it could be posted"
        else:
            try:
                out["released"] += await _release(svc, item, now)
            except asyncio.CancelledError:
                raise
            except Exception as e:      # one story never stops the next
                error = f"{type(e).__name__}: {e}"[:500]
                logger.error("marketing studio: item %s (%s, %s) NOT released: %s", item.get("id"), item.get("slug"), day,
                             error, exc_info=True)
        if error is not None:
            out["failed"] += 1
            await _note_failure(svc, item, error, close=too_old,
                                give_up=day < (today - timedelta(days=4)).isoformat())
    return out


# ── the laptop side ─────────────────────────────────────────────────────────────────────────────


async def list_items(sb: Any, start: date, end: date) -> List[Dict[str, Any]]:
    res = await _exec(sb.table(ITEMS).select("*").gte("run_date", start.isoformat()).lte("run_date", end.isoformat())
                      .order("run_date").order("lane").limit(900), op="studio.list")
    return [r for r in (getattr(res, "data", None) or []) if isinstance(r, dict)]


async def finished_unposted(sb: Any, items: List[Dict[str, Any]]) -> set:
    """Ids of the `done` stories of which nothing was ever sent: closed before any hand-over, or every post expired here.
    Such a story may be scheduled again. A post in any other state (sent, waiting, failed) keeps it closed."""
    done = [r for r in items if r.get("status") == "done"]
    out = {r["id"] for r in done if not r.get("released")}
    asked = {str(r["run_id"]): r for r in done if r.get("released") and r.get("run_id")}
    if asked:
        res = await _exec(sb.table(POSTS).select("run_id,platform,status").in_("run_id", sorted(asked)).limit(500),
                          op="studio.finished")
        status: Dict[str, Dict[str, Any]] = {}
        for p in getattr(res, "data", None) or []:
            status.setdefault(str(p.get("run_id")), {})[p.get("platform")] = p.get("status")
        out |= {r["id"] for run, r in asked.items()
                if all(status.get(run, {}).get(p) == "skipped" for p in r["released"])}
    return out


async def production_state(sb: Any, now: Optional[datetime] = None) -> Dict[str, Any]:
    """What the web last said about itself: {"on", "platforms", "topics", "dry_run", "store_state", "seen_at"}."""
    row = _one(await _exec(sb.table(STATE).select("*").eq("id", 1).limit(1), op="studio.state")) or {}
    seen = studio_rules.parse_at(row.get("seen_at"))
    d = row.get("details") if isinstance(row.get("details"), dict) else {}
    return {"on": seen is not None and (now or _now()) - seen < STATE_STALE, "seen_at": row.get("seen_at"),
            "platforms": list(d.get("platforms") or []), "dry_run": bool(d.get("dry_run", True)),
            "topics": list(d.get("topics") or studio_rules.FIRST_TOPICS),
            "store_state": d.get("store_state") or post_copy.STORE_LIVE}


class StudioConflict(MarketingRunError):
    """The day and slot are taken, or the story changed meanwhile."""


async def schedule(sb: Any, item: Dict[str, Any]) -> Dict[str, Any]:
    """Save one approved story whose files are already in Storage. ValueError names what is wrong with it."""
    problems = studio_rules.item_problems(item)
    if problems:
        raise ValueError("; ".join(problems))
    row = {k: item[k] for k in ("id", "slug", "run_date", "lane", "topic", "title", "subjects", "sources", "posts", "media",
                                "dry_run")}
    row.update(approved_by=APPROVED_BY, approved_at=_now_iso())
    try:
        saved = _one(await _exec(sb.table(ITEMS).insert(row), op="studio.schedule", slug=item["slug"]))
    except Exception as e:
        if is_unique_violation(e):
            raise StudioConflict("that day and slot already have a story") from e
        raise
    if saved is None:
        raise MarketingRunError("studio.schedule: the row did not come back")
    return saved


async def cancel(sb: Any, item_id: str, *, version: Optional[int] = None) -> Dict[str, Any]:
    """Stop what has not gone out yet. A story of which nothing went out is cancelled; otherwise only its remaining platforms
    are dropped, and the web still finishes (and repairs) the released ones. `version` is the row the page showed: a story
    that moved since is a StudioConflict, so "it will not post on …" is never said of a post already on its way."""
    item = _one(await _exec(sb.table(ITEMS).select("*").eq("id", item_id).limit(1), op="studio.cancel.read"))
    if item is None or item.get("status") != "scheduled":
        raise StudioConflict("it already went out or was cancelled")
    if version is not None and item.get("version") != version:
        raise StudioConflict("it changed since this page was loaded. Look again")
    released = list(item.get("released") or [])
    kept = [p for p in item["posts"] if p["platform"] in released]
    if released and len(kept) == len(item["posts"]):
        raise StudioConflict("every post of it has already been handed over")
    moved = await update_item(sb, item, {"posts": kept} if released else {"status": "cancelled"}, op="studio.cancel")
    if moved is None:
        raise StudioConflict("it changed while you clicked. Look again")
    return moved


__all__ = ["APPROVED_BY", "STUDIO_LANES", "StudioConflict", "cancel", "day_is_planned", "finished_unposted", "list_items", "production_state",
           "release_cycle", "schedule"]
