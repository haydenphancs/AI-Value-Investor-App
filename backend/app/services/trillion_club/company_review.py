"""Asking the owner about a new Trillion-Dollar Club company (owner, 2026-12-18): one Telegram message
with ✅ Add and 🚫 Skip, sent by the review bot once the company has held $1T for ten closes.

Why: discovery has always inserted a new company UNPUBLISHED, with only a server-log WARNING to say so.
Anthropic sat there from 2026-11-23, a member since 2026-12-03, and nobody was told.

* ``notify_owner(now)`` runs after the stake finder's run (``scheduler._then_ask``; after the membership
  run while the finder is off), so the message can say how many stakes the search found. It is asked
  again at each run (every 3 days) until the owner answers — the registry row IS the open question, so
  there is nothing else to store. It also reminds the owner of a hand-kept market value (Aramco) that is
  about to expire: past ``MANUAL_CAP_WARN_DAYS`` the app hides the company.
* ``handle_company_callback`` applies a tap (``tc:<a|s>:<slug>``), handed over by
  ``marketing.review_service.handle_update`` AFTER its owner allow-list check. Add publishes the row, Skip
  sets ``membership_mode`` force_out; both are one conditional UPDATE (``store.decide_company``), so an old
  message or a double tap changes nothing. Every tap is answered exactly once.

Nothing here reads FMP or SEC, and no company is ever published without a tap.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from app.integrations import telegram
from app.services.marketing import review_service
from app.services.trillion_club import stake_review
from app.services.trillion_club.jobs import CAP_SOURCE_MANUAL, MANUAL_CAP_WARN_DAYS, Company, parse_company
from app.services.trillion_club.rules import CHECK_EVERY_DAYS
from app.services.trillion_club.stake_contracts import STATUS_PROPOSED
from app.services.trillion_club.store import TrillionClubStore
from app.utils.market_hours import ET

logger = logging.getLogger(__name__)

CALLBACK_PREFIX = "tc:"
VERB_ADD = "a"
VERB_SKIP = "s"
_CALLBACK_RE = re.compile(r"tc:([as]):([a-z0-9-]{1,40})")
#: Days before a hand-kept value expires that the weekly reminder starts. More than a week, so at
#: least one reminder always lands before the company disappears.
MANUAL_CAP_REMIND_DAYS = 10
_TAG = "[tc-company-review]"

TOAST_TRY_AGAIN = "Could not record that — tap again"

#: {slug: ET day asked}; "" is the reminder. A run that fails is retried the same day and the next
#: ones: without this each retry would ask again. Process-local — a restart costs one extra message.
_asked: Dict[str, date] = {}


def _asked_lately(key: str, today: date) -> bool:
    day = _asked.get(key)
    return day is not None and 0 <= (today - day).days < CHECK_EVERY_DAYS


def callback_data(verb: str, slug: str) -> str:
    data = f"{CALLBACK_PREFIX}{verb}:{slug}"
    if parse_callback_data(data) != (verb, slug):
        raise ValueError(f"company callback for {slug!r} does not round-trip")
    return data


def parse_callback_data(data: Any) -> Optional[Tuple[str, str]]:
    m = _CALLBACK_RE.fullmatch(data) if isinstance(data, str) else None
    return (m.group(1), m.group(2)) if m else None


def keyboard(slug: str) -> Dict[str, Any]:
    return {"inline_keyboard": [[
        {"text": "✅ Add", "callback_data": callback_data(VERB_ADD, slug)},
        {"text": "🚫 Skip", "callback_data": callback_data(VERB_SKIP, slug)},
    ]]}


def _companies(rows: Any) -> List[Company]:
    out: List[Company] = []
    for row in rows if isinstance(rows, (list, tuple)) else ():
        try:
            out.append(parse_company(row))
        except ValueError as e:
            logger.error("%s registry row skipped (%s) — fix it in Studio", _TAG, e)
    return out


def _name(c: Company) -> str:
    return stake_review._one_line(c.display_name, 60) or c.slug


def _day(d: date) -> str:
    return f"{d:%b} {d.day}"


def question_text(c: Company, *, live: Optional[int], proposed: Optional[int]) -> str:
    """The message. ``live`` / ``proposed`` are its stakes on file, None when they could not be read."""
    facts = [c.cap_symbol] if c.cap_symbol else []
    if c.prior.last_cap:
        cap = f"about ${c.prior.last_cap / 1e12:.2f}T"
        facts.append(f"{cap} on {_day(c.prior.last_cap_date)}" if c.prior.last_cap_date else cap)
    if c.prior.member_since:
        facts.append(f"in the club since {_day(c.prior.member_since)}")
    lines = [f"🆕 {_name(c)} passed $1 trillion"]
    if facts:
        lines.append(" · ".join(facts))
    if live is None or proposed is None:
        lines.append("Its stakes could not be counted just now.")
    elif live + proposed == 0:
        lines.append("No stakes found in recent SEC filings yet." if c.ciks else
                     "Its stakes are not searched: no SEC company number was found for it.")
    else:
        found = live + proposed
        lines.append(f"{found} stake{'' if found == 1 else 's'} found"
                     + (f" ({proposed} waiting for your Publish above)" if proposed else "") + ".")
    lines += ["", "✅ Add shows it on Home. It gets its own card once it has a stake with a figure; until then it "
                  "is listed by name.",
              "🚫 Skip leaves it out for good.",
              f"No answer: asked again in {CHECK_EVERY_DAYS} days."]
    return "\n".join(lines)


def expiring_text(companies: Sequence[Company], today: date) -> Optional[str]:
    """One reminder for every hand-kept market value that is about to expire or already has."""
    lines: List[str] = []
    for c in companies:
        if not (c.published and c.effective_member and c.cap_source == CAP_SOURCE_MANUAL and c.manual_cap_as_of):
            continue
        last = c.manual_cap_as_of + timedelta(days=MANUAL_CAP_WARN_DAYS)
        if (last - today).days > MANUAL_CAP_REMIND_DAYS:
            continue
        state = f"hidden since {_day(last + timedelta(days=1))}" if last < today else f"leaves the app after {_day(last)}"
        lines.append(f"• {_name(c)}: value from {_day(c.manual_cap_as_of)}, {state}")
    if not lines:
        return None
    return "\n".join(["⏰ Trillion-Dollar Club: market values to update by hand", *lines])


async def _stake_counts(stake_store: Any) -> Tuple[Dict[str, int], Dict[str, int]]:
    def tally(rows: Any) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for r in rows:
            slug = r.get("company_slug")
            if isinstance(slug, str):
                out[slug] = out.get(slug, 0) + 1
        return out

    stakes = await stake_store.read_stakes()
    findings = await stake_store.read_findings_by_status((STATUS_PROPOSED,))
    return (tally(s for s in stakes if s.get("published") is True and s.get("withdrawn_at") is None), tally(findings))


async def notify_owner(now: datetime, *, store: Any = None, stake_store: Any = None) -> Dict[str, Any]:
    """Ask about every member still waiting for an answer, and send the expiry reminder (weekly).
    A message that cannot be sent is logged and asked again at the next run."""
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError(f"notify_owner: now must be a timezone-aware datetime, got {now!r}")
    from app.services.trillion_club.stake_finder import awaiting_review

    today = now.astimezone(ET).date()
    out: Dict[str, Any] = {"asked": [], "not_sent": [], "reminded": False}
    companies = _companies(await (store or TrillionClubStore()).read_companies())
    waiting = [c for c in companies if awaiting_review(c) and not _asked_lately(c.slug, today)]
    live: Optional[Mapping[str, int]] = None
    proposed: Optional[Mapping[str, int]] = None
    if waiting:
        try:
            if stake_store is None:
                from app.services.trillion_club.stake_store import StakeStore

                stake_store = StakeStore()
            live, proposed = await _stake_counts(stake_store)
        except Exception as e:
            logger.warning("%s the stake counts could not be read (%s: %s) — asking without them", _TAG,
                           type(e).__name__, e)
    for c in waiting:
        text = question_text(c, live=None if live is None else live.get(c.slug, 0),
                             proposed=None if proposed is None else proposed.get(c.slug, 0))
        sent, _ = await stake_review._send(text, what="new-company question", ctx=f"slug={c.slug}", silent=False,
                                           board=keyboard(c.slug))
        if sent:
            _asked[c.slug] = today
            logger.info("%s asked the owner about %s", _TAG, c.slug)
        out["asked" if sent else "not_sent"].append(c.slug)
    # Monday-Wednesday holds exactly one of the 3-day runs: once a week.
    if today.weekday() < CHECK_EVERY_DAYS and not _asked_lately("", today):
        reminder = expiring_text(companies, today)
        if reminder:
            sent, _ = await stake_review._send(reminder, what="market-value reminder", ctx=f"day={today}", silent=False)
            out["reminded"] = sent
            if sent:
                _asked[""] = today
    return out


def _state_line(c: Optional[Company]) -> str:
    if c is None:
        return "That company is no longer in the list"
    if c.published:
        return f"{_name(c)} is already added"
    if c.membership_mode == "force_out":
        return f"{_name(c)} was already skipped"
    return f"{_name(c)} could not be changed — tap again"


async def _apply(verb: str, slug: str, now: datetime, store: Any) -> Tuple[bool, str]:
    """``(changed, what to tell the owner)``."""
    changed = await store.decide_company(slug, add=verb == VERB_ADD, now=now)
    company = next((c for c in _companies(await store.read_companies()) if c.slug == slug), None)
    if not changed:
        return False, _state_line(company)
    name = _name(company) if company else slug
    if verb == VERB_SKIP:
        return True, f"🚫 {name} skipped"
    from app.services.trillion_club.jobs import _invalidate_read_cache

    _invalidate_read_cache()
    if company is not None and not company.effective_member:
        return True, f"✅ {name} added — it shows once it is back above $1 trillion"
    return True, f"✅ {name} added to Home"


async def handle_company_callback(*, cq_id: str, chat_id: int, from_id: int, message: Any, data: Any,
                                  now: Optional[datetime] = None, store: Any = None) -> bool:
    """Apply one Add / Skip tap. Returns whether it changed anything; never raises (except
    CancelledError)."""
    async def answer(text: str) -> None:
        try:
            await telegram.answer_callback_query(cq_id, text)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("%s answerCallbackQuery failed (%s: %s) data=%r", _TAG, type(e).__name__, e, str(data)[:60])

    parsed = parse_callback_data(data)
    if parsed is None:
        logger.warning("%s unknown callback data %r from %s — nothing decided", _TAG, str(data)[:80], from_id)
        await answer(stake_review.TOAST_UNKNOWN)
        return False
    verb, slug = parsed
    try:
        changed, line = await _apply(verb, slug, now or datetime.now(timezone.utc), store or TrillionClubStore())
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error("%s tap %s on %s FAILED (%s: %s) — the buttons stay", _TAG, verb, slug, type(e).__name__, e,
                     exc_info=True)
        await answer(TOAST_TRY_AGAIN)
        return False
    logger.info("%s tap %s on %s by telegram:%s → changed=%s (%s)", _TAG, verb, slug, from_id, changed, line)
    await answer(line)
    msg = message if isinstance(message, dict) else {}
    original, message_id = msg.get("text"), msg.get("message_id")
    if isinstance(original, str) and original.strip() and stake_review._is_message_id(message_id):
        try:
            await telegram.edit_message_text(chat_id, message_id, review_service.append_verdict(original, line),
                                             reply_markup={"inline_keyboard": []})
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("%s the message about %s could not be edited (%s: %s)", _TAG, slug, type(e).__name__, e)
    return changed


__all__ = [
    "CALLBACK_PREFIX", "VERB_ADD", "VERB_SKIP", "MANUAL_CAP_REMIND_DAYS", "callback_data",
    "parse_callback_data", "keyboard", "question_text", "expiring_text", "notify_owner",
    "handle_company_callback",
]
