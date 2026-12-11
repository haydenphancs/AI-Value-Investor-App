"""Cay AI's PORTFOLIO chat context (batch 2, 2026-12-10): the grounding block built by the
server for a chat about ONE portfolio the user entered, and the per-turn gates around it.

WHAT THE MODEL MAY SEE (decisions2 "Chat (PORTFOLIO context)", owner 2026-12-10)
-------------------------------------------------------------------------------------
Tickers, % weights (each holding's share of the ENTERED value), sectors, industries, company
sizes, concentration, the diversification score and its bars, Caydex quality ratings and
dated earnings days. NEVER dollar amounts, share counts, the portfolio's name or any text
from the phone. The block is built here from server reads only; `request.context` never
reaches it (PORTFOLIO is a CONTROL context in `chat_context_resolver`: server-built or
nothing).

FAIL CLOSED UNTIL THE HOOKS LAND
--------------------------------
A grounded PORTFOLIO turn is only safe with the chat_service / endpoint hooks that turn the
tools, web search and ANSWER FIRST off, add `PORTFOLIO_DESCRIPTIVE_BOUNDARY`, pin the session
to its portfolio, refuse an old consent before the charge and force the disclaimer. Those
files are held by another change, so this module ships first and refuses to ground until
BOTH halves have run on THIS turn:

1. the endpoint calls `authorize_portfolio_turn(...)` (session pinning + consent) — it sets a
   per-request grant (`_TURN_GRANT`, a ContextVar: one request, one grant);
2. chat_service calls `portfolio_turn_policy(...)` before resolving — it acknowledges the
   grant and returns the restrictive policy it must apply.

`resolve_portfolio_grounding` answers None (ungrounded) without a matching, acknowledged
grant — so flipping `PORTFOLIO_CHAT_ENABLED` on before the hooks exist grounds nothing
(`tests/test_portfolio_chat_context.py::test_switch_on_without_the_hooks_grounds_nothing`).
The consent is re-read here too (`app.core.ai_consent`, filled by the router dependency the
endpoint hunk adds), so a missing dependency also fails closed.

SWITCHED OFF MEANS OFF
----------------------
While `PORTFOLIO_CHAT_ENABLED` is off (owner 2026-12-10: "switched off until a lawyer OKs"),
the endpoint hooks REFUSE every portfolio turn and new portfolio session before the charge
(403 `PORTFOLIO_CHAT_UNAVAILABLE`), rather than answering without the holdings: an answer
that cannot see the portfolio is not worth a credit, and a portfolio chat's history may
quote holdings, so no turn of it may reach the model. `portfolio_chat_available()` (switch on
AND the hooks installed) is what the insights route reports as `ask_cay_ai`, so the app
offers the chat only when it can work.

PRIVACY IN LOGS
---------------
Counts and identifiers only (`CHAT_PORTFOLIO_GROUNDING`). A failure is logged with its type
and the innermost code location, never `exc_info`: error monitoring records every frame's
locals, and the frames here hold the holdings.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
import re
import time
import traceback
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from app.config import settings
from app.core import ai_consent
from app.services.agents.portfolio_boundary import (
    PORTFOLIO_DATA_LABEL,
    PORTFOLIO_DESCRIPTIVE_BOUNDARY,
)
from app.services.chat_security import normalize_text, sanitize_symbol
from app.utils.market_hours import ET

logger = logging.getLogger(__name__)

# ── Constants ────────────────────────────────────────────────────────────────────────

PORTFOLIO_CONTEXT_TYPE = "PORTFOLIO"
# The persisted `chat_sessions.session_type` of a portfolio chat (`_CONTEXT_TO_SESSION_TYPE`).
# An iOS build that does not know it shows the history row as a general chat (its
# `historyItemType` default) — never a decode failure.
PORTFOLIO_SESSION_TYPE = "PORTFOLIO"

BLOCK_MAX_CHARS = 4000
MAX_HOLDING_ROWS = 25
# The fit order: holdings rows 25 → 15 → 10, then the quality ticker lists become counts,
# then whole lines are dropped by rank, never a pinned one (`_fit_lines`).
_ROW_STEPS = (25, 15, 10)
LABEL_CAP = 40
DETAIL_CAP = 160
_MAX_SECTORS = 15
_MAX_ROLLUP = 10
_MAX_INDUSTRIES = 6
_MAX_SIZES = 8
_MAX_FUNDS = 10
_MAX_OVERLAP = 10
_MAX_NOT_COUNTED = 15
_MAX_EARNINGS_ROWS = 20

# The service rounds each holding's weight to 0.1 (`round(w * 100, 1)`), so a carried weight
# is within half a step of the true one. `_FLOAT_SLACK` absorbs float noise only (in % points
# for the completeness check, in tenths when a bound is widened to a 0.1 step).
_ROUNDING_HALF_STEP = 0.05
_FLOAT_SLACK = 1e-6

# One portfolio read caps here (PostgREST's own default ceiling).
MAX_ENTERED_ROWS = 1000

# A built block is reused for this long for the SAME entered holdings (the key carries the
# fingerprint, so an edit rebuilds at once). Prices drift; the header says "as of".
MEMO_TTL_SECONDS = 60.0
MEMO_MAX_ENTRIES = 256

# The resolver's ceiling is 4.0 s (`_RESOLVE_TIMEOUT_SECONDS`); the quality peeks get what is
# left of this, never more than their own budget. A late build still finishes (the resolver
# shields it) and fills the memo for the next turn.
_BUILD_DEADLINE_SECONDS = 3.6
QUALITY_PEEK_BUDGET_SECONDS = 1.2
QUALITY_MAX_TICKERS = 10
QUALITY_PEEK_CONCURRENCY = 6
EARNINGS_DAYS = 7
# A held earnings day older than this many times its own memo TTL is "Not known" for the
# "none listed" claim (`_read_earnings_window`).
EARNINGS_STALE_TTL_MULTIPLE = 2

# The thinking card's source pill (`_CONTEXT_SOURCE_LABEL`) — never the portfolio's name.
PORTFOLIO_SOURCE_LABEL = "Your portfolio"
# The iOS grounding chip (iOS phase): no name.
PORTFOLIO_CHIP_LABEL = "Grounded on Portfolio"

# Descriptive starter questions for the chat's empty state (and the closed follow-up list
# below). Each is answerable from the block alone, names no security and asks for no action;
# pinned against `portfolio_ai_compliance` and `chat_intent.is_trade_intent` by the tests.
PORTFOLIO_STARTER_QUESTIONS: Tuple[str, ...] = (
    "Where is this portfolio most concentrated?",
    "How is this portfolio spread across sectors?",
    "Which of these holdings have earnings dates in the next 7 days?",
    "What do Caydex's quality ratings say about these holdings?",
)
# Follow-up chips for a PORTFOLIO answer: a CLOSED server list, never an LLM call (a generated
# chip is one tap from a what-if the boundary refuses).
PORTFOLIO_FOLLOWUP_CHIPS: Tuple[str, ...] = PORTFOLIO_STARTER_QUESTIONS + (
    "How does Caydex's diversification score describe this portfolio?",
    "Which sectors and company sizes make up most of this portfolio?",
)

# Refusal copy for the endpoint hooks (server-authored; old builds show `user_message`).
REFUSAL_CONTEXT_OVERRIDE = "context_override"
REFUSAL_INVALID_REFERENCE = "invalid_reference"
REFUSAL_CONSENT_PREFIX = "consent_"
# `PORTFOLIO_CHAT_ENABLED` is off: a portfolio chat is refused BEFORE the charge, never answered
# without its holdings (a paid answer that cannot see the portfolio), and never sent to the
# model at all — its history may quote holdings from earlier answers, so "switched off"
# (owner 2026-12-10: "switched off until a lawyer OKs") must mean no turn reaches the model.
REFUSAL_DISABLED = "disabled"
OVERRIDE_USER_MESSAGE = (
    "This chat is about one portfolio. Start a new chat to ask about something else."
)
INVALID_REFERENCE_USER_MESSAGE = "That portfolio couldn't be opened in Cay AI. Please try again."
CONSENT_USER_MESSAGE = (
    "To chat about your portfolio, review and accept Caydex's updated AI data permission. "
    "If you don't see it, update the app first."
)
DISABLED_USER_MESSAGE = (
    "Chatting with Cay AI about a portfolio isn't available right now. You can still ask "
    "Cay AI general questions in a new chat."
)
# The `ErrorCode` VALUE each refusal is answered with (the held endpoint hunk maps it with
# `ErrorCode(decision.error_code)`; `error_response.py` defines the two new ones). 403 for
# consent and the switch: the credential is fine, the turn is not allowed — never 401 (a
# refresh cannot help, and the session must stay). 422 for a bad or overriding reference.
ERROR_CODE_CONSENT = "AI_CONSENT_REQUIRED"
ERROR_CODE_DISABLED = "PORTFOLIO_CHAT_UNAVAILABLE"
ERROR_CODE_INVALID = "INVALID_INPUT"


def _refusal_status(refusal: Optional[str]) -> Optional[int]:
    if refusal is None:
        return None
    if refusal == REFUSAL_DISABLED or refusal.startswith(REFUSAL_CONSENT_PREFIX):
        return 403
    return 422


def _refusal_error_code(refusal: Optional[str]) -> Optional[str]:
    if refusal is None:
        return None
    if refusal == REFUSAL_DISABLED:
        return ERROR_CODE_DISABLED
    if refusal.startswith(REFUSAL_CONSENT_PREFIX):
        return ERROR_CODE_CONSENT
    return ERROR_CODE_INVALID


def _refusal_user_message(refusal: Optional[str]) -> Optional[str]:
    if refusal is None:
        return None
    if refusal == REFUSAL_DISABLED:
        return DISABLED_USER_MESSAGE
    if refusal.startswith(REFUSAL_CONSENT_PREFIX):
        return CONSENT_USER_MESSAGE
    if refusal == REFUSAL_INVALID_REFERENCE:
        return INVALID_REFERENCE_USER_MESSAGE
    return OVERRIDE_USER_MESSAGE

# Same shape as `endpoints/portfolios.py::_PORTFOLIO_ID_RE` (a canonical UUID).
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_LABEL_SPACE_RE = re.compile(r"\s+")
# A label from a data vendor reaches a fenced block: no angle brackets (fence delimiters),
# no currency or backticks, nothing that reads as markup.
_LABEL_DROP_RE = re.compile(r"[<>$`{}\[\]|\\]")

_STATUS_REASON = {
    "unpriced": "no price for the entered shares",
    "zero": "entered as zero",
    "not_entered": "no shares or amount entered",
}


# ── Small helpers ────────────────────────────────────────────────────────────────────

def is_portfolio_context(context_type: Any) -> bool:
    """True for "PORTFOLIO" in any case / surrounding space. Never raises."""
    return isinstance(context_type, str) and context_type.strip().upper() == PORTFOLIO_CONTEXT_TYPE


def canonical_portfolio_id(raw: Any) -> Optional[str]:
    """A canonical lower-case portfolio UUID, or None for anything else (checked BEFORE any
    query: a malformed id never reaches PostgREST)."""
    if not isinstance(raw, str) or len(raw) > 64:
        return None
    s = raw.strip()
    return s.lower() if _UUID_RE.fullmatch(s) else None


def portfolio_chat_enabled() -> bool:
    """`PORTFOLIO_CHAT_ENABLED`, exactly True (anything else is off)."""
    return getattr(settings, "PORTFOLIO_CHAT_ENABLED", False) is True


def _chat_hooks_installed() -> bool:
    """Has the held chat patch landed? Its two `ErrorCode` members ship in the same `git apply`
    (atomic across files) as the endpoint / chat_service hooks, so their presence is the
    signal. Never raises (an import problem reads as "not installed")."""
    try:
        from app.api.error_response import ErrorCode

        members = ErrorCode.__members__
        return ERROR_CODE_CONSENT in members and ERROR_CODE_DISABLED in members
    except Exception as e:  # noqa: BLE001
        logger.warning("CHAT_PORTFOLIO availability check failed (%s at %s) — reported as off",
                       type(e).__name__, _failure_site(e))
        return False


def portfolio_chat_available() -> bool:
    """May the app OFFER a portfolio chat right now? The switch is on AND the chat hooks are
    installed. The insights route sets `PortfolioInsightsResponse.ask_cay_ai` from this on
    every LIVE answer, and iOS shows the "Ask Cay AI about this portfolio" entry only when a
    live (never an on-disk snapshot's) answer says True — a build with the switch off, the
    hooks missing or an older backend hides it. Read at call time. Never raises."""
    return portfolio_chat_enabled() and _chat_hooks_installed()


def _clean_user_id(user_id: Any) -> Optional[str]:
    if not isinstance(user_id, str):
        return None
    s = user_id.strip()
    return s if 0 < len(s) <= 128 else None


def _norm_ctype(raw: Any) -> str:
    return raw.strip().upper() if isinstance(raw, str) else ""


def _get(obj: Any, name: str, default: Any = None) -> Any:
    """Attribute or key — the insights answer is a Pydantic model, a test may hand a dict."""
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _finite(v: Any) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _num(v: Any) -> Optional[str]:
    """The number AS THE ANSWER CARRIES IT (no re-rounding), or None."""
    f = _finite(v)
    if f is None:
        return None
    text = f"{f:.10g}"
    return "0" if text in ("-0", "-0.0") else text


def _pct(v: Any) -> Optional[str]:
    """A 0..100 share as "32.1%", or None for anything outside that range (a wrong number is
    never rendered: the slot is left out instead)."""
    f = _finite(v)
    if f is None or f < 0.0 or f > 100.05:
        return None
    return f"{_num(f)}%"


def _label(raw: Any, cap: int = LABEL_CAP) -> Optional[str]:
    """A vendor/server label safe for the block: normalised, one line, no markup characters,
    capped. None when nothing usable is left."""
    if not isinstance(raw, str):
        return None
    s = normalize_text(raw)
    s = _LABEL_DROP_RE.sub("", s)
    s = _LABEL_SPACE_RE.sub(" ", s).strip()
    if not s:
        return None
    if len(s) > cap:
        s = s[: cap - 1].rstrip() + "…"
    return s


def _ticker(raw: Any) -> Optional[str]:
    return sanitize_symbol(raw) if isinstance(raw, str) else None


def _failure_site(e: BaseException) -> str:
    """`file:line function` of the innermost frame — legible without the frame locals."""
    try:
        frames = traceback.extract_tb(e.__traceback__)
        if not frames:
            return "?"
        fs = frames[-1]
        return f"{os.path.basename(fs.filename)}:{fs.lineno} {fs.name}"
    except Exception:  # noqa: BLE001 — a log helper must never raise
        return "?"


def _log_failure(step: str, user_id: str, portfolio_id: str, e: BaseException) -> None:
    logger.warning(
        "CHAT_PORTFOLIO_GROUNDING_FAILED step=%s user=%s portfolio=%s error=%s at %s — "
        "this turn is ungrounded",
        step, user_id, portfolio_id, type(e).__name__, _failure_site(e),
    )


# ── The entered rows and their fingerprint ───────────────────────────────────────────

def _decimal_text(raw: Any, quantum: Optional[Decimal] = None) -> str:
    """A stable text for an entered number: "-" for none, "?" for garbage, else the value
    (normalised; `quantum` rounds money to cents)."""
    if raw is None:
        return "-"
    if isinstance(raw, bool):
        return "?"
    try:
        d = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError, TypeError):
        return "?"
    if not d.is_finite():
        return "?"
    if quantum is not None:
        d = d.quantize(quantum, rounding=ROUND_HALF_UP)
    d = d.normalize()
    return "0" if d.is_zero() else format(d, "f")


def holdings_fingerprint(rows: Iterable[Mapping[str, Any]]) -> str:
    """A hash of what the user ENTERED (ticker, shares, amount to the cent) plus the row
    count — order-free, and independent of prices, so the memo turns over exactly when the
    holdings are edited and never because a quote moved."""
    parts: List[str] = []
    n = 0
    for row in rows or ():
        if not isinstance(row, Mapping):
            continue
        n += 1
        t = row.get("ticker")
        ticker = t.strip().upper() if isinstance(t, str) else "?"
        parts.append(
            f"{ticker}|{_decimal_text(row.get('shares'))}|"
            f"{_decimal_text(row.get('market_value'), Decimal('0.01'))}"
        )
    parts.sort()
    h = hashlib.sha256()
    h.update(f"v1|{n}".encode())
    for p in parts:
        h.update(b"\n")
        h.update(p.encode("utf-8", "replace"))
    return h.hexdigest()[:32]


def _entered_tickers(rows: Sequence[Mapping[str, Any]]) -> Tuple[List[str], int]:
    """Sanitised, de-duplicated tickers in a stable order, and how many rows had no usable
    symbol (they are counted, never rendered)."""
    seen: Dict[str, None] = {}
    bad = 0
    for row in rows:
        t = _ticker(row.get("ticker")) if isinstance(row, Mapping) else None
        if t is None:
            bad += 1
        elif t not in seen:
            seen[t] = None
    return sorted(seen), bad


# ── The per-turn grant (fail closed until both hooks ran) ───────────────────────────

@dataclass
class _TurnGrant:
    user_id: str
    portfolio_id: str
    session_id: str
    acknowledged: bool = False


_TURN_GRANT: ContextVar[Optional[_TurnGrant]] = ContextVar(
    "portfolio_chat_turn_grant", default=None
)


@dataclass(frozen=True)
class PortfolioTurnDecision:
    """The endpoint hook's answer for one turn.

    ``is_portfolio`` False → not a portfolio turn: the door keeps its own context lines,
    byte for byte. True → the turn uses ``context_type`` / ``reference_id`` (the SESSION's,
    never the request's), unless ``refusal`` is set: the door answers ``status_code`` with
    the ``error_code`` value and ``user_message`` BEFORE any charge."""

    is_portfolio: bool
    context_type: Optional[str] = None
    reference_id: Optional[str] = None
    refusal: Optional[str] = None

    @property
    def status_code(self) -> Optional[int]:
        return _refusal_status(self.refusal)

    @property
    def error_code(self) -> Optional[str]:
        return _refusal_error_code(self.refusal)

    @property
    def user_message(self) -> Optional[str]:
        return _refusal_user_message(self.refusal)


def authorize_portfolio_turn(
    session_row: Any,
    request_context_type: Any,
    request_reference_id: Any,
    *,
    user_id: Any,
    session_id: Any,
) -> PortfolioTurnDecision:
    """The endpoint hook (both doors), after the session ownership read and BEFORE the charge.

    * A per-message ``context_type`` INTO a portfolio from any other chat → 422
      ``context_override`` (a chat about something else never becomes a portfolio chat).
    * Any turn on a portfolio session while `PORTFOLIO_CHAT_ENABLED` is off → 403
      ``disabled`` (`PORTFOLIO_CHAT_UNAVAILABLE`): nothing of a portfolio chat reaches the
      model or is charged while the feature is switched off — its history may carry
      holdings from earlier answers.
    * A session is pinned to its portfolio: a per-message ``context_type`` / ``reference_id``
      OUT of it or to ANOTHER portfolio → 422 ``context_override``. An absent request field
      means "the session's" (old builds resend the stored reference id with no context
      type — that passes).
    * Every turn needs the portfolio consent (≥ `PORTFOLIO_AI_MIN_CONSENT_VERSION`, read from
      `app.core.ai_consent`) → 403 ``consent_*`` (`AI_CONSENT_REQUIRED`).
    * Otherwise the per-request grant is set for this user + portfolio, and the decision
      carries the session's own context. Never raises (an error refuses as a 422)."""
    def _refuse(refusal: str, why: str) -> PortfolioTurnDecision:
        # ONE greppable line per refused turn (ids only; never the request's text).
        logger.info(
            "CHAT_PORTFOLIO_TURN_REFUSED reason=%s why=%s session=%s user=%s",
            refusal, why, str(session_id)[:64], str(user_id)[:64],
        )
        return PortfolioTurnDecision(is_portfolio=True, refusal=refusal)

    try:
        row = session_row if isinstance(session_row, Mapping) else {}
        stored_ct = _norm_ctype(row.get("context_type"))
        req_ct = _norm_ctype(request_context_type)
        stored_is_p = stored_ct == PORTFOLIO_CONTEXT_TYPE
        req_is_p = req_ct == PORTFOLIO_CONTEXT_TYPE
        if not stored_is_p and not req_is_p:
            return PortfolioTurnDecision(is_portfolio=False)
        if not stored_is_p:
            # A chat about something else cannot become a portfolio chat for one message.
            return _refuse(REFUSAL_CONTEXT_OVERRIDE, "into_portfolio")
        if not portfolio_chat_enabled():
            return _refuse(REFUSAL_DISABLED, "switch_off")
        if req_ct and not req_is_p:
            return _refuse(REFUSAL_CONTEXT_OVERRIDE, "out_of_portfolio")
        stored_pid = canonical_portfolio_id(row.get("reference_id"))
        req_ref = request_reference_id
        if isinstance(req_ref, str) and req_ref.strip():
            if canonical_portfolio_id(req_ref) != stored_pid or stored_pid is None:
                return _refuse(REFUSAL_CONTEXT_OVERRIDE, "other_reference")
        elif req_ref is not None and not isinstance(req_ref, str):
            return _refuse(REFUSAL_CONTEXT_OVERRIDE, "reference_type")
        consent = ai_consent.portfolio_ai_consent_refusal()
        if consent is not None:
            return _refuse(REFUSAL_CONSENT_PREFIX + consent, "consent")
        uid = _clean_user_id(user_id)
        if stored_pid is not None and uid is not None:
            _TURN_GRANT.set(_TurnGrant(
                user_id=uid, portfolio_id=stored_pid, session_id=str(session_id)[:128],
            ))
        else:
            # A stored portfolio chat with an unusable id stays answerable, ungrounded.
            logger.warning(
                "CHAT_PORTFOLIO_TURN_UNGROUNDED reason=%s session=%s",
                "bad_reference" if stored_pid is None else "no_user", str(session_id)[:64],
            )
        return PortfolioTurnDecision(
            is_portfolio=True, context_type=PORTFOLIO_CONTEXT_TYPE, reference_id=stored_pid,
        )
    except Exception as e:  # noqa: BLE001 — a gate must never 500 a turn
        logger.warning(
            "CHAT_PORTFOLIO_TURN_REFUSED reason=error session=%s error=%s at %s",
            str(session_id)[:64], type(e).__name__, _failure_site(e),
        )
        return PortfolioTurnDecision(is_portfolio=True, refusal=REFUSAL_CONTEXT_OVERRIDE)


@dataclass(frozen=True)
class NewPortfolioSession:
    """`create_chat_session`'s values for a portfolio chat (or a ``refusal``: 403 ``disabled``,
    422 ``invalid_reference``)."""

    context_type: Optional[str] = None
    reference_id: Optional[str] = None
    session_type: Optional[str] = None
    refusal: Optional[str] = None

    @property
    def status_code(self) -> Optional[int]:
        return _refusal_status(self.refusal)

    @property
    def error_code(self) -> Optional[str]:
        return _refusal_error_code(self.refusal)

    @property
    def user_message(self) -> Optional[str]:
        return _refusal_user_message(self.refusal)


def prepare_new_session_context(context_type: Any, reference_id: Any) -> Optional[NewPortfolioSession]:
    """None when the new session is not a portfolio chat. Otherwise the canonical values to
    store ("PORTFOLIO", the lower-case UUID, session type "PORTFOLIO"), or a refusal: 403
    ``disabled`` while `PORTFOLIO_CHAT_ENABLED` is off, 422 ``invalid_reference`` for an id
    that is not a UUID. The door must also skip the client context and its snapshot for a
    portfolio chat (nothing from the phone is kept). Ownership is checked on every turn by
    the resolver, not here. Never raises."""
    if not is_portfolio_context(context_type):
        return None
    if not portfolio_chat_enabled():
        return NewPortfolioSession(refusal=REFUSAL_DISABLED)
    pid = canonical_portfolio_id(reference_id)
    if pid is None:
        return NewPortfolioSession(refusal=REFUSAL_INVALID_REFERENCE)
    return NewPortfolioSession(
        context_type=PORTFOLIO_CONTEXT_TYPE, reference_id=pid, session_type=PORTFOLIO_SESSION_TYPE,
    )


@dataclass(frozen=True)
class PortfolioTurnPolicy:
    """What chat_service must apply to a PORTFOLIO turn (v1). Constant on purpose: the
    restrictions do not depend on whether the block arrived."""

    tools: bool = False
    web_search: bool = False
    answer_first: bool = False
    specialist_lenses: bool = False
    force_disclaimer: bool = True
    persist_context_snapshot: bool = False
    llm_followup_chips: bool = False
    boundary: str = PORTFOLIO_DESCRIPTIVE_BOUNDARY
    source_label: str = PORTFOLIO_SOURCE_LABEL


PORTFOLIO_TURN_POLICY = PortfolioTurnPolicy()


def portfolio_turn_policy(
    context_type: Any, reference_id: Any, user_id: Any,
) -> Optional[PortfolioTurnPolicy]:
    """The chat_service hook, called before `_resolve_grounding` on both doors: None for any
    other context; for PORTFOLIO the (always restrictive) policy, and it ACKNOWLEDGES this
    request's grant when the grant names the same user and portfolio. Never raises."""
    if not is_portfolio_context(context_type):
        return None
    try:
        grant = _TURN_GRANT.get()
        pid = canonical_portfolio_id(reference_id)
        uid = _clean_user_id(user_id)
        if grant is not None and pid is not None and grant.portfolio_id == pid \
                and uid is not None and grant.user_id == uid:
            grant.acknowledged = True
        elif grant is not None:
            logger.warning(
                "CHAT_PORTFOLIO_POLICY grant does not match this turn (session=%s) — "
                "the turn stays ungrounded", grant.session_id[:64],
            )
    except Exception as e:  # noqa: BLE001
        logger.warning("CHAT_PORTFOLIO_POLICY acknowledge failed: %s at %s",
                       type(e).__name__, _failure_site(e))
    return PORTFOLIO_TURN_POLICY


def _turn_refusal(user_id: Optional[str], portfolio_id: Optional[str]) -> Optional[str]:
    """Why this turn may NOT ground on holdings (None = it may). Order: the switch, the ids,
    the endpoint grant, chat_service's acknowledgement, the consent."""
    if not portfolio_chat_enabled():
        return "switch_off"
    if portfolio_id is None:
        return "bad_reference"
    if user_id is None:
        return "no_user"
    grant = _TURN_GRANT.get()
    if grant is None:
        return "no_endpoint_hook"
    if grant.user_id != user_id or grant.portfolio_id != portfolio_id:
        return "grant_mismatch"
    if grant.acknowledged is not True:
        return "no_service_hook"
    consent = ai_consent.portfolio_ai_consent_refusal()
    if consent is not None:
        return f"consent_{consent}"
    return None


def portfolio_followup_chips(last_question: Any = None, limit: int = 2) -> List[str]:
    """Up to ``limit`` chips from the CLOSED list, never the question just asked; the choice
    rotates with the question so consecutive answers do not repeat one pair."""
    try:
        n = max(0, min(int(limit), len(PORTFOLIO_FOLLOWUP_CHIPS)))
    except (TypeError, ValueError):
        n = 2
    asked = normalize_text(last_question).strip().casefold() if isinstance(last_question, str) else ""
    pool = [c for c in PORTFOLIO_FOLLOWUP_CHIPS if c.casefold() != asked]
    if not pool or n == 0:
        return []
    start = int(hashlib.sha256(asked.encode("utf-8", "replace")).hexdigest()[:8], 16) % len(pool)
    return [pool[(start + i) % len(pool)] for i in range(min(n, len(pool)))]


def scan_portfolio_answer(answer: Any, *, door: str, session_id: Any) -> List[str]:
    """LOG-ONLY advice scan of a PORTFOLIO chat answer (both doors, after the guardrails and
    BEFORE the code-written notes): `portfolio_ai_compliance.find_portfolio_advice` in "chat"
    mode, monitor-only — it never changes, blocks or refunds the answer (the digest is where
    the same rules are ENFORCED). Logs the violation CODES only (never the matched text, which
    is model output), as evidence for the legal review. Returns the codes; never raises."""
    try:
        from app.services import portfolio_ai_compliance as pac

        codes = pac.violation_codes(pac.find_portfolio_advice(answer, mode=pac.MODE_CHAT))
        if codes:
            logger.warning(
                "CHAT_PORTFOLIO_ADVICE_SCAN door=%s codes=%s session=%s",
                str(door)[:16], ",".join(codes)[:200], str(session_id)[:64],
            )
        return codes
    except Exception as e:  # noqa: BLE001 — log-only by design
        logger.warning(
            "CHAT_PORTFOLIO_ADVICE_SCAN failed door=%s session=%s error=%s at %s",
            str(door)[:16], str(session_id)[:64], type(e).__name__, _failure_site(e),
        )
        return []


# ── Seams (lazy imports; tests replace these) ───────────────────────────────────────

def _supabase() -> Any:
    from app.database import get_supabase

    return get_supabase()


async def _exec(query: Any) -> Any:
    from app.utils.supabase_async import sb_exec

    return await sb_exec(query)


async def _compute_insights(user_id: str, portfolio_id: str) -> Any:
    """The SAME computation as the Tracking card (`PortfolioInsightsService`), so the chat's
    numbers are the card's numbers."""
    from app.services.portfolio_insights_service import PortfolioInsightsService

    return await PortfolioInsightsService().compute_insights_for_portfolio(user_id, portfolio_id)


def _is_pricing_outage(e: BaseException) -> bool:
    try:
        from app.services.portfolio_insights_service import PortfolioPricingUnavailableError
    except Exception:  # noqa: BLE001 — a missing class is not an outage
        return False
    return isinstance(e, PortfolioPricingUnavailableError)


def _is_fund_read_outage(e: BaseException) -> bool:
    """The outage was a held fund's makeup (pending or failed read), not the prices — the
    insights service's `PortfolioLookThroughUnavailableError`, a subclass of the pricing one."""
    try:
        from app.services.portfolio_insights_service import PortfolioLookThroughUnavailableError
    except Exception:  # noqa: BLE001 — a missing class is not that outage
        return False
    return isinstance(e, PortfolioLookThroughUnavailableError)


def _quality_tools() -> Optional[Tuple[Dict[str, Any], Any, Any, List[Tuple[str, str]], Dict[str, str]]]:
    """(peekers, rating_of, bucket_of, dimensions, bucket labels) from the insights service —
    the card's own CACHE-ONLY reads and bands — or None when they cannot be had."""
    try:
        from app.services import portfolio_insights_service as pis

        peekers = pis.PortfolioInsightsService._quality_peekers()
        return (peekers, pis._rating_of, pis._quality_bucket, list(pis.QUALITY_DIMENSIONS),
                dict(pis.QUALITY_BUCKETS))
    except Exception as e:  # noqa: BLE001
        logger.warning("CHAT_PORTFOLIO_GROUNDING quality ratings unavailable (%s at %s) — "
                       "the block leaves them out", type(e).__name__, _failure_site(e))
        return None


def _read_earnings_window(tickers: Sequence[str]) -> Tuple[List[Tuple[str, str]], int]:
    """((ticker, YYYY-MM-DD) listed for the next `EARNINGS_DAYS` ET days, the number of those
    days NOT KNOWN). Memo-only — the Tracking feed's earnings calendar, no I/O. A day is not
    known when the memo never held it, it is a blank today on a trading day
    (`_earnings_day_unread`), or it was stored more than `EARNINGS_STALE_TTL_MULTIPLE` times
    its own TTL ago (`_earnings_day_ttl`: 30 min near, 6 h far) — nobody opened Tracking
    since, and "none of these holdings is listed" must never rest on a day read hours ago.
    A STALE day's rows are still listed (a calendar row is a scheduled date, still true
    later); it only stops counting as known. Raises on an import/shape problem (the caller
    says "Not known")."""
    from app.integrations.fmp import get_fmp_client
    from app.services import tracking_service as ts

    fmp = get_fmp_client()
    today = ts._et_today()
    days = [today + timedelta(days=i) for i in range(EARNINGS_DAYS)]
    rows, missing = ts._held_earnings_window(fmp, days)
    unread = set(missing)
    for d in days:
        if d not in unread and ts._earnings_day_unread(fmp, d, today):
            unread.add(d)
    # The memo's own clock (`time.monotonic`, the module tracking_service stamps with).
    now = time.monotonic()
    unknown = set(unread)
    for d in days:
        if d in unknown:
            continue
        stored = ts.earnings_day_stored_at(fmp, d)
        if not isinstance(stored, (int, float)) or isinstance(stored, bool) \
                or now - stored > EARNINGS_STALE_TTL_MULTIPLE * ts._earnings_day_ttl(d, today):
            unknown.add(d)
    window = {d.isoformat() for d in days if d not in unread}
    wanted = set(tickers)
    listed: Dict[Tuple[str, str], None] = {}
    for row in rows or ():
        if not isinstance(row, Mapping):
            continue
        sym = _ticker(row.get("symbol"))
        day = row.get("date")
        if sym is None or sym not in wanted or not isinstance(day, str):
            continue
        day = day.strip()[:10]
        if day in window:
            listed[(sym, day)] = None
    out = sorted(listed, key=lambda r: (r[1], r[0]))
    return out, len(unknown)


# ── Facts ────────────────────────────────────────────────────────────────────────────

STATUS_SCORED = "scored"
STATUS_PRICING_OUTAGE = "pricing_outage"
STATUS_TOO_FEW = "too_few"
STATUS_EMPTY = "empty"


@dataclass
class PortfolioFacts:
    """Everything the block may say — already sanitised. Built by `build_portfolio_facts`,
    rendered by the pure `render_portfolio_block`."""

    as_of: str
    status: str
    entered_count: int
    entered_tickers: List[str] = field(default_factory=list)
    scored_count: int = 0
    # (ticker, weight text, sector, size), largest weight first.
    rows: List[Tuple[str, str, Optional[str], Optional[str]]] = field(default_factory=list)
    # The rows' weights as the answer carries them (each rounded to 0.1 by the service), for
    # the "N more holdings" bounds (`_rest_text`).
    row_weights: List[float] = field(default_factory=list)
    # True when EVERY scored holding of the answer is in `rows` (none dropped for a bad
    # ticker or weight), so the scored weights are the whole 100% and the tail may also be
    # bounded as 100 − the shown rows.
    weights_complete: bool = False
    not_counted: List[Tuple[str, str]] = field(default_factory=list)
    concentration: Optional[str] = None
    sectors: List[str] = field(default_factory=list)
    sector_rollup: List[str] = field(default_factory=list)
    sizes: List[str] = field(default_factory=list)
    funds_line: Optional[str] = None
    overlap: List[str] = field(default_factory=list)
    score_line: Optional[str] = None
    effective_line: Optional[str] = None
    # [(dimension label, [(bucket label, [tickers])])]; None = not read.
    quality: Optional[List[Tuple[str, List[Tuple[str, List[str]]]]]] = None
    quality_considered: int = 0
    earnings: List[Tuple[str, str]] = field(default_factory=list)
    earnings_unknown_days: int = EARNINGS_DAYS
    earnings_read: bool = False
    # Only for STATUS_PRICING_OUTAGE: True when what could not be read was a held fund's
    # makeup (the prices may have been fine), so the block does not blame the prices.
    fund_read_outage: bool = False


def _as_of_text(now: Optional[datetime] = None) -> str:
    now = now or datetime.now(timezone.utc)
    return now.astimezone(ET).strftime("%Y-%m-%d %H:%M")


def _alloc_list(items: Any, cap: int) -> List[str]:
    out: List[str] = []
    for a in (items or [])[: cap]:
        name = _label(_get(a, "name"))
        pct = _pct(_get(a, "percentage"))
        if name and pct:
            out.append(f"{name} {pct}")
    return out


def _concentration_text(c: Any) -> Optional[str]:
    if c is None:
        return None
    parts: List[str] = []
    largest = _ticker(_get(c, "largest_ticker"))
    largest_pct = _pct(_get(c, "largest_pct"))
    if largest and largest_pct:
        parts.append(f"largest holding {largest} {largest_pct}")
    for key, words in (("top3_pct", "top 3 holdings"), ("top5_pct", "top 5 holdings")):
        p = _pct(_get(c, key))
        if p:
            parts.append(f"{words} {p}")
    sector = _label(_get(c, "top_sector"))
    sector_pct = _pct(_get(c, "top_sector_pct"))
    if sector and sector_pct:
        # The industries come from the stocks held DIRECTLY in that sector (a fund's
        # constituents carry no industry here), each as a share of the WHOLE portfolio — so
        # they can sum to less than the sector, which also counts funds' look-through slices.
        inds = _alloc_list(_get(c, "top_sector_industries"), _MAX_INDUSTRIES)
        parts.append(
            f"largest sector {sector} {sector_pct}"
            + (f" (stocks in it held directly, by industry, as shares of the whole "
               f"portfolio: {', '.join(inds)})" if inds else "")
        )
    return "; ".join(parts) or None


def _score_text(resp: Any) -> Tuple[Optional[str], Optional[str]]:
    score = _get(resp, "score")
    lines: Optional[str] = None
    if isinstance(score, int) and not isinstance(score, bool) and 0 <= score <= 100:
        bars: List[str] = []
        for sub in (_get(resp, "sub_scores") or [])[:6]:
            label = _label(_get(sub, "label"))
            pts, mx = _get(sub, "points"), _get(sub, "max_points")
            if not label or isinstance(pts, bool) or isinstance(mx, bool) \
                    or not isinstance(pts, int) or not isinstance(mx, int) \
                    or not (0 <= pts <= mx <= 100):
                continue
            detail = _label(_get(sub, "detail"), DETAIL_CAP)
            bars.append(f"{label} {pts} of {mx}" + (f" ({detail})" if detail else ""))
        lines = (
            f"Diversification score (a Caydex measure, the same method for every portfolio): "
            f"{score} of 100"
            + (". " + "; ".join(bars) if bars else "")
        )
    eff = _finite(_get(resp, "effective_holdings"))
    eff_line = (
        f"Effective number of holdings (a Caydex measure): {_num(eff)}"
        if eff is not None and eff >= 0.0 else None
    )
    return lines, eff_line


def _funds_text(lt: Any) -> Tuple[Optional[str], List[str]]:
    if lt is None:
        return None, []
    phrases: List[str] = []
    for f in (_get(lt, "funds") or [])[:_MAX_FUNDS]:
        sym = _ticker(_get(f, "symbol"))
        w = _pct(_get(f, "weight"))
        if not sym or not w:
            continue
        how: List[str] = []
        if _get(f, "sectors_status") == "split":
            how.append("counted inside the sector shares")
        else:
            bucket = _label(_get(f, "bucket"))
            how.append(f"shown whole as {bucket}" if bucket else "shown whole")
        if _get(f, "holdings_status") == "looked_through":
            how.append("its listed top holdings counted as positions")
        phrases.append(f"{sym} {w} ({'; '.join(how)})")
    line = None
    if phrases:
        partial = _get(lt, "status") == "partial"
        line = (
            "Funds: " + ", ".join(phrases)
            + (". At least one fund's makeup was not read for this answer; it counts as one "
               "position." if partial else "")
        )
    overlap: List[str] = []
    for o in (_get(lt, "overlap") or [])[:_MAX_OVERLAP]:
        sym = _ticker(_get(o, "ticker"))
        d, v, t = (_pct(_get(o, k)) for k in ("direct_pct", "via_funds_pct", "total_pct"))
        if sym and d and v and t:
            overlap.append(
                f"{sym} {d} directly + {v} through funds = {t}"
                + (" (at least)" if _get(o, "lower_bound") is True else "")
            )
    return line, overlap


def _facts_from_insights(resp: Any, facts: PortfolioFacts) -> None:
    scored: List[Tuple[float, str, Optional[str], Optional[str]]] = []
    not_counted: List[Tuple[str, str]] = []
    dropped = 0
    for h in _get(resp, "holdings") or []:
        status = _get(h, "status")
        sym = _ticker(_get(h, "ticker"))
        if sym is None:
            if status == "scored":
                dropped += 1
            continue
        if status == "scored":
            w = _finite(_get(h, "weight"))
            if w is None or w < 0.0 or w > 100.05:
                dropped += 1
                continue
            scored.append((w, sym, _label(_get(h, "sector")), _label(_get(h, "size"))))
        else:
            reason = _STATUS_REASON.get(status if isinstance(status, str) else "", "not counted")
            not_counted.append((sym, reason))
    scored.sort(key=lambda r: (-r[0], r[1]))
    facts.rows = [(s, _pct(w) or "", sec, size) for w, s, sec, size in scored]
    facts.row_weights = [w for w, *_ in scored]
    # The scored weights are shares of the whole: their rounded sum lies within the rounding
    # of 100. Anything else (a dropped row, a duplicate, a service change) and only the
    # tail's own sum bounds it.
    facts.weights_complete = (
        dropped == 0 and bool(scored)
        and abs(math.fsum(facts.row_weights) - 100.0)
        <= len(scored) * _ROUNDING_HALF_STEP + _FLOAT_SLACK
    )
    count = _get(resp, "holdings_count")
    facts.scored_count = len(scored) or (
        count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else 0
    )
    facts.not_counted = sorted(not_counted)
    facts.concentration = _concentration_text(_get(resp, "concentration"))
    facts.sectors = _alloc_list(_get(resp, "sector_allocations"), _MAX_SECTORS)
    facts.sector_rollup = _alloc_list(_get(resp, "sector_rollup"), _MAX_ROLLUP)
    facts.sizes = _alloc_list(_get(resp, "marketcap_allocations"), _MAX_SIZES)
    facts.funds_line, facts.overlap = _funds_text(_get(resp, "look_through"))
    facts.score_line, facts.effective_line = _score_text(resp)


async def _quality_mix(
    tickers: Sequence[str], budget: float,
) -> Tuple[Optional[List[Tuple[str, List[Tuple[str, List[str]]]]]], int, int]:
    """(per-dimension buckets, rated count, missed count) over ``tickers`` from the CACHE-ONLY
    peeks, inside ``budget`` seconds. A miss reads "Not rated or not loaded" — honest for a
    fund, a coin, a cold cache and a slow read alike. Never raises."""
    tools = _quality_tools()
    if tools is None or not tickers or budget <= 0:
        return None, 0, 0
    peekers, rating_of, bucket_of, dimensions, bucket_labels = tools
    sem = asyncio.Semaphore(QUALITY_PEEK_CONCURRENCY)
    results: Dict[Tuple[str, str], int] = {}
    errors = 0

    async def one(dim: str, sym: str) -> None:
        nonlocal errors
        peek = peekers.get(dim)
        if peek is None:
            return
        async with sem:
            try:
                snap = await peek(sym)
            except Exception:  # noqa: BLE001 — counted, logged once below
                errors += 1
                return
        if snap is not None:
            results[(dim, sym)] = rating_of(snap)

    jobs = [asyncio.ensure_future(one(dim, sym)) for dim, _ in dimensions for sym in tickers]
    done, pending = await asyncio.wait(jobs, timeout=budget)
    for job in pending:
        # Cache reads only (no build): abandoning one costs nothing upstream.
        job.cancel()
    for job in done:
        if not job.cancelled() and job.exception() is not None:
            errors += 1  # a rating that could not be read off the snapshot
    out: List[Tuple[str, List[Tuple[str, List[str]]]]] = []
    rated = 0
    for dim, dim_label in dimensions:
        groups: Dict[str, List[str]] = {}
        for sym in tickers:
            r = results.get((dim, sym))
            key = bucket_of(r) if isinstance(r, int) else "not_rated"
            if key != "not_rated":
                rated += 1
            groups.setdefault(key, []).append(sym)
        buckets: List[Tuple[str, List[str]]] = []
        for key, label in bucket_labels.items():
            if groups.get(key):
                shown = "Not rated or not loaded" if key == "not_rated" else label
                buckets.append((shown, groups[key]))
        out.append((_label(dim_label) or dim, buckets))
    missed = len(jobs) - len(results)
    if missed:
        # ONE line per build (never one per miss): a miss is ordinary (a fund, a cold cache).
        logger.info(
            "CHAT_PORTFOLIO_GROUNDING quality peeks: %d of %d read, %d late, %d failed",
            len(results), len(jobs), len(pending), errors,
        )
    return out, rated, missed


async def build_portfolio_facts(
    user_id: str, portfolio_id: str, rows: Sequence[Mapping[str, Any]],
    *, started: Optional[float] = None,
) -> Optional[PortfolioFacts]:
    """The facts for one owned portfolio (``rows`` = its entered rows, already read). None
    when the insights computation failed for a reason other than a pricing outage — the turn
    is then ungrounded rather than wrong."""
    started = time.monotonic() if started is None else started
    tickers, _bad = _entered_tickers(rows)
    facts = PortfolioFacts(as_of=_as_of_text(), status=STATUS_EMPTY,
                           entered_count=len(rows), entered_tickers=tickers)
    if not rows:
        return facts
    try:
        resp = await _compute_insights(user_id, portfolio_id)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        if not _is_pricing_outage(e):
            _log_failure("insights", user_id, portfolio_id, e)
            return None
        facts.status = STATUS_PRICING_OUTAGE
        facts.fund_read_outage = _is_fund_read_outage(e)
        resp = None
    if facts.status != STATUS_PRICING_OUTAGE:
        if resp is None:
            facts.status = STATUS_TOO_FEW
        else:
            facts.status = STATUS_SCORED
            _facts_from_insights(resp, facts)
            top = [r[0] for r in facts.rows[:QUALITY_MAX_TICKERS]]
            left = _BUILD_DEADLINE_SECONDS - (time.monotonic() - started)
            budget = min(QUALITY_PEEK_BUDGET_SECONDS, left)
            if budget >= 0.1:
                facts.quality, _, _ = await _quality_mix(top, budget)
                facts.quality_considered = len(top) if facts.quality is not None else 0
    try:
        facts.earnings, facts.earnings_unknown_days = _read_earnings_window(tickers)
        facts.earnings_read = True
    except Exception as e:  # noqa: BLE001 — earnings stay "Not known"
        logger.warning(
            "CHAT_PORTFOLIO_GROUNDING earnings window unreadable (%s at %s) portfolio=%s — "
            "the block says Not known", type(e).__name__, _failure_site(e), portfolio_id,
        )
        facts.earnings, facts.earnings_unknown_days, facts.earnings_read = [], EARNINGS_DAYS, False
    return facts


# ── Rendering (pure) ─────────────────────────────────────────────────────────────────

_HEADER = (
    PORTFOLIO_DATA_LABEL
    + " (built by Caydex from the holdings the user entered; each weight is the holding's "
    "share of the portfolio's entered value; as of {as_of} ET). Dollar amounts, share counts "
    "and the portfolio's name are not shared with Cay AI."
)


def _earnings_line(f: PortfolioFacts) -> str:
    head = f"Earnings dates in the next {EARNINGS_DAYS} days (ET): "
    if not f.earnings_read:
        return head + "Not known."
    shown = f.earnings[:_MAX_EARNINGS_ROWS]
    listed = ", ".join(f"{t} {d}" for t, d in shown)
    more = len(f.earnings) - len(shown)
    if more > 0:
        listed += f", and {more} more"
    if f.earnings and f.earnings_unknown_days:
        # The listed dates are true; a day that was not read (or read too long ago) may hold
        # more — so the list is a lower bound, never "these are all".
        return head + listed + ". Any others in this window: Not known."
    if f.earnings:
        return head + listed + "."
    if f.earnings_unknown_days:
        return head + "Not known."
    return head + "none of these holdings is listed."


def _quality_line(f: PortfolioFacts, with_lists: bool) -> Optional[str]:
    if not f.quality:
        return None
    dims: List[str] = []
    for dim_label, buckets in f.quality:
        parts = []
        for label, syms in buckets:
            parts.append(f"{label}: {', '.join(syms)}" if with_lists
                         else f"{label} {len(syms)}")
        if parts:
            dims.append(f"{dim_label} — " + "; ".join(parts))
    if not dims:
        return None
    return (
        f"Caydex quality ratings (1-5 company ratings, the largest {f.quality_considered} "
        f"holdings): " + ". ".join(dims) + "."
    )


def _floor_tenth(x: float) -> float:
    return math.floor(x * 10.0 + _FLOAT_SLACK) / 10.0


def _ceil_tenth(x: float) -> float:
    return math.ceil(x * 10.0 - _FLOAT_SLACK) / 10.0


def _rest_line(f: PortfolioFacts, rows_cap: int) -> Optional[str]:
    """The holdings past the shown rows, their combined share BOUNDED — never a sum of the
    carried (rounded) weights read as exact: each is off by up to 0.05, so 100 dust holdings
    of 0.04% would sum to "0%", and 275 of 0.33% to 82.5% for a true 91.7%.

    Two bounds, both certain, intersected: the tail's own carried weights ± 0.05 each, and —
    when the scored weights are the whole (`weights_complete`) — 100 minus the SHOWN rows'
    carried weights ± 0.05 each. The range is widened outward to 0.1 steps, so it always
    holds the true share. One holding → its carried weight as is. Bounds that cannot be
    trusted → the count alone, never a figure. Pure; never raises."""
    rest = f.rows[rows_cap:]
    n = len(rest)
    if n == 0:
        return None
    weights = f.row_weights
    if len(weights) != len(f.rows):
        return f"- {n} more holdings"
    tail = weights[rows_cap:]
    if n == 1:
        p = _pct(tail[0])
        return "- 1 more holding" + (f", {p}" if p else "")
    half = _ROUNDING_HALF_STEP
    s_tail = math.fsum(tail)
    lo, hi = s_tail - n * half, s_tail + n * half
    if f.weights_complete:
        shown = weights[:rows_cap]
        by_rest = 100.0 - math.fsum(shown)
        lo = max(lo, by_rest - len(shown) * half)
        hi = min(hi, by_rest + len(shown) * half)
    lo_t = hi_t = None
    if math.isfinite(lo) and math.isfinite(hi):  # before the clamps: max/min hide a NaN
        lo, hi = max(0.0, lo), min(100.0, hi)
        if lo <= hi:
            lo_t, hi_t = _pct(_floor_tenth(lo)), _pct(_ceil_tenth(hi))
    if lo_t is None or hi_t is None:
        # Unreachable while the weights are shares of 100 (`weights_complete` checks it):
        # say how many, never a number that may be wrong.
        logger.warning(
            "CHAT_PORTFOLIO_GROUNDING tail share not bounded (holdings=%d shown=%d) — "
            "the block gives the count only", len(f.rows), rows_cap,
        )
        return f"- {n} more holdings"
    if lo_t == hi_t:
        return f"- {n} more holdings, together {lo_t}"
    return f"- {n} more holdings, together between {lo_t} and {hi_t}"


# Each line of the block carries a DROP RANK for the last fit step (`_fit_lines`). 0 = never
# dropped: the header, the counts, the score, the effective holdings and the earnings line —
# two starter chips ask about the score and the earnings dates, and an absent earnings line
# would let the model read "no dates" where the truth is "Not known". Their builders cap them
# (6 bars of a 40-char label and a 160-char detail; 20 earnings rows of a ≤ 16-char symbol),
# so together they always fit (`test_the_pinned_lines_always_fit_together`). The higher the
# rank, the earlier the line goes: the optional variable-length detail first (fund overlap,
# funds, the smaller-sectors rollup, the not-counted list), then the quality ratings, then
# company size, sectors, concentration, and the holdings rows last, as one unit with their
# "N more holdings" line (a row list without it would read as every holding).
_RANK_PINNED = 0
_RANK_ROWS = 1
_RANK_CONCENTRATION = 2
_RANK_SECTORS = 3
_RANK_SIZES = 4
_RANK_QUALITY = 5
_RANK_NOT_COUNTED = 6
_RANK_ROLLUP = 7
_RANK_FUNDS = 8
_RANK_OVERLAP = 9

# Ends a block that lost lines in the last fit step, so a missing line reads as unknown,
# never as "none".
TRIMMED_NOTE = (
    "Some detail was left out to keep this short; anything not shown here is not known."
)


def _render_lines(f: PortfolioFacts, rows_cap: int, quality_lists: bool) -> List[Tuple[str, int]]:
    """The block's lines in reading order, each with its drop rank (see `_RANK_PINNED`)."""
    lines: List[Tuple[str, int]] = [(_HEADER.format(as_of=f.as_of), _RANK_PINNED)]
    tickers = ", ".join(f.entered_tickers[:60]) + (
        f", and {len(f.entered_tickers) - 60} more" if len(f.entered_tickers) > 60 else "")
    if f.status == STATUS_EMPTY:
        lines.append(("This portfolio has no holdings entered.", _RANK_PINNED))
        return lines
    if f.status == STATUS_PRICING_OUTAGE:
        if f.fund_read_outage:
            lines.append((
                "A held fund's makeup could not be read just now, so the weights, sectors "
                "and the diversification score are not available for this answer.",
                _RANK_PINNED,
            ))
        else:
            lines.append((
                "Prices could not be read just now, so the weights, sectors and the "
                "diversification score are not available for this answer.", _RANK_PINNED,
            ))
        lines.append((f"Tickers entered ({len(f.entered_tickers)}): {tickers}.", _RANK_PINNED))
        lines.append((_earnings_line(f), _RANK_PINNED))
        return lines
    if f.status == STATUS_TOO_FEW:
        # The insights service answers None when fewer than two separate positions are
        # PRICED: no amount AND no shares, or shares with no price (an index, a commodity),
        # or one fund FMP has no breakdown for (a pending or failed fund read is the outage
        # branch above, not this one) — the line must be true for each.
        lines.append((
            "Fewer than two separate holdings could be valued (an amount entered, or shares "
            "with a price), so Caydex computes no weights or score for this portfolio.",
            _RANK_PINNED,
        ))
        lines.append((f"Tickers entered ({len(f.entered_tickers)}): {tickers}.", _RANK_PINNED))
        lines.append((_earnings_line(f), _RANK_PINNED))
        return lines

    lines.append((f"Holdings counted: {f.scored_count} of {f.entered_count} entered.",
                  _RANK_PINNED))
    rows = [" · ".join(x for x in (f"- {sym} {w}", sector, size) if x)
            for sym, w, sector, size in f.rows[:rows_cap]]
    rest_line = _rest_line(f, rows_cap)
    if rest_line:
        rows.append(rest_line)
    if rows:
        # One unit: the rows never lose their "N more holdings" line to a cut.
        lines.append(("\n".join(rows), _RANK_ROWS))
    if f.not_counted:
        shown = f.not_counted[:_MAX_NOT_COUNTED]
        extra = len(f.not_counted) - len(shown)
        lines.append((
            "Not counted: " + ", ".join(f"{t} ({why})" for t, why in shown)
            + (f", and {extra} more" if extra > 0 else ""), _RANK_NOT_COUNTED,
        ))
    if f.concentration:
        lines.append((f"Concentration: {f.concentration}.", _RANK_CONCENTRATION))
    if f.sectors:
        lines.append(("Sectors: " + ", ".join(f.sectors) + ".", _RANK_SECTORS))
    if f.sector_rollup:
        lines.append(("Inside the smaller-sectors slice: " + ", ".join(f.sector_rollup) + ".",
                      _RANK_ROLLUP))
    if f.sizes:
        lines.append(("Company size: " + ", ".join(f.sizes) + ".", _RANK_SIZES))
    if f.funds_line:
        lines.append((f.funds_line, _RANK_FUNDS))
    if f.overlap:
        lines.append(("Held directly and through funds: " + "; ".join(f.overlap) + ".",
                      _RANK_OVERLAP))
    if f.score_line:
        lines.append((f.score_line + ".", _RANK_PINNED))
    if f.effective_line:
        lines.append((f.effective_line + ".", _RANK_PINNED))
    lines.append((_earnings_line(f), _RANK_PINNED))
    q = _quality_line(f, quality_lists)
    if q:
        lines.append((q, _RANK_QUALITY))
    return lines


def _render(f: PortfolioFacts, rows_cap: int, quality_lists: bool) -> str:
    return "\n".join(text for text, _ in _render_lines(f, rows_cap, quality_lists))


def _hard_cap(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    nl = cut.rfind("\n")
    if nl > limit // 2:
        cut = cut[:nl]
    return cut.rstrip() + "…"


def _joined_len(lines: Sequence[Tuple[str, int]], extra: Sequence[str] = ()) -> int:
    parts = [t for t, _ in lines] + list(extra)
    return sum(len(p) for p in parts) + max(len(parts) - 1, 0)


def _fit_lines(lines: List[Tuple[str, int]], limit: int) -> str:
    """The last fit step: drop WHOLE lines, the highest rank first (the later of two equal
    ranks first), until the rest plus `TRIMMED_NOTE` fits. A pinned line (rank 0) is never
    dropped and never cut. Pure; never raises."""
    if _joined_len(lines) <= limit:
        return "\n".join(t for t, _ in lines)
    kept = list(lines)
    while _joined_len(kept, (TRIMMED_NOTE,)) > limit:
        droppable = [i for i, (_, rank) in enumerate(kept) if rank != _RANK_PINNED]
        if not droppable:
            break
        kept.pop(max(droppable, key=lambda i: (kept[i][1], i)))
    text = "\n".join([t for t, _ in kept] + [TRIMMED_NOTE])
    if len(text) > limit:
        # Unreachable while the pinned lines' builders keep their caps
        # (`test_the_pinned_lines_always_fit_together`): say so, then cut as before.
        logger.warning(
            "CHAT_PORTFOLIO_GROUNDING pinned lines over the cap (%d > %d chars) — "
            "cut at a line boundary", len(text), limit,
        )
        return _hard_cap(text, limit)
    return text


def render_portfolio_block(facts: PortfolioFacts) -> str:
    """The block, ≤ `BLOCK_MAX_CHARS`. Fit order: holdings rows 25 → 15 → 10, then the
    quality lists become counts, then whole lines are dropped by rank (`_fit_lines`: the
    optional variable-length detail first; the score, effective-holdings and earnings lines
    never)."""
    for rows_cap in _ROW_STEPS:
        text = _render(facts, rows_cap, quality_lists=True)
        if len(text) <= BLOCK_MAX_CHARS:
            return text
    return _fit_lines(_render_lines(facts, _ROW_STEPS[-1], quality_lists=False),
                      BLOCK_MAX_CHARS)


# ── Memo + in-flight ─────────────────────────────────────────────────────────────────

_MemoKey = Tuple[str, str, str]
# key → (stored at, block, meta, stats)
_MEMO: Dict[_MemoKey, Tuple[float, str, Dict[str, Any], Dict[str, Any]]] = {}
_INFLIGHT: Dict[_MemoKey, "asyncio.Task[Any]"] = {}


def _memo_get(key: _MemoKey) -> Optional[Tuple[str, Dict[str, Any], Dict[str, Any]]]:
    hit = _MEMO.get(key)
    if hit is None:
        return None
    if time.monotonic() - hit[0] >= MEMO_TTL_SECONDS:
        _MEMO.pop(key, None)
        return None
    return hit[1], dict(hit[2]), dict(hit[3])


def _memo_put(key: _MemoKey, block: str, meta: Dict[str, Any], stats: Dict[str, Any]) -> None:
    now = time.monotonic()
    for k in [k for k, v in _MEMO.items() if now - v[0] >= MEMO_TTL_SECONDS]:
        _MEMO.pop(k, None)
    while len(_MEMO) >= MEMO_MAX_ENTRIES:
        oldest = min(_MEMO, key=lambda k: _MEMO[k][0])
        _MEMO.pop(oldest, None)
    _MEMO[key] = (now, block, dict(meta), dict(stats))


def _clear_memo_for_tests() -> None:
    _MEMO.clear()
    _INFLIGHT.clear()


async def _build_and_memo(
    key: _MemoKey, user_id: str, portfolio_id: str, rows: Sequence[Mapping[str, Any]],
    fingerprint: str,
) -> Optional[Tuple[str, Dict[str, Any], Dict[str, Any]]]:
    started = time.monotonic()
    facts = await build_portfolio_facts(user_id, portfolio_id, rows, started=started)
    if facts is None:
        return None
    block = render_portfolio_block(facts)
    meta: Dict[str, Any] = {
        "portfolio_grounded": True,
        "portfolio_id": portfolio_id,
        "portfolio_fingerprint": fingerprint,
        "portfolio_pricing_degraded": facts.status == STATUS_PRICING_OUTAGE,
        "portfolio_status": facts.status,
        # For the monitor-only advice scan (`find_portfolio_advice(held=...)`), never logged.
        "portfolio_held": tuple(facts.entered_tickers),
        "portfolio_as_of": facts.as_of,
    }
    rated = sum(
        len(syms) for _, buckets in (facts.quality or []) for label, syms in buckets
        if label != "Not rated or not loaded"
    )
    stats: Dict[str, Any] = {
        "status": facts.status,
        "entered": facts.entered_count,
        "scored": facts.scored_count,
        "chars": len(block),
        "quality_rated": rated,
        "earnings_listed": len(facts.earnings),
        "earnings_unknown_days": facts.earnings_unknown_days,
        "build_ms": round((time.monotonic() - started) * 1000.0),
    }
    if facts.status != STATUS_PRICING_OUTAGE:
        # A degraded block is never kept: the next turn retries the prices at once.
        _memo_put(key, block, meta, stats)
    return block, meta, stats


async def _build_shared(
    key: _MemoKey, user_id: str, portfolio_id: str, rows: Sequence[Mapping[str, Any]],
    fingerprint: str,
) -> Optional[Tuple[str, Dict[str, Any], Dict[str, Any]]]:
    """One build per key at a time; joiners wait on the leader through `asyncio.shield`, so a
    caller that gives up (the resolver's ceiling) never cancels the shared build."""
    task = _INFLIGHT.get(key)
    if task is None:
        task = asyncio.ensure_future(_build_and_memo(key, user_id, portfolio_id, rows, fingerprint))
        _INFLIGHT[key] = task

        def _done(t: "asyncio.Task[Any]", k: _MemoKey = key) -> None:
            if _INFLIGHT.get(k) is t:
                _INFLIGHT.pop(k, None)
            if not t.cancelled() and t.exception() is not None:
                _log_failure("build", k[0], k[1], t.exception())

        task.add_done_callback(_done)
    try:
        result = await asyncio.shield(task)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — logged once by `_done`
        return None
    if result is None:
        return None
    block, meta, stats = result
    return block, dict(meta), dict(stats)


# ── The read + the resolver entry point ─────────────────────────────────────────────

async def _read_owned_entries(user_id: str, portfolio_id: str) -> Optional[List[Dict[str, Any]]]:
    """The portfolio's entered rows when the caller owns it, else None (deleted or someone
    else's). Ownership is read on EVERY turn, memo or not. Raises on a datastore error."""
    sb = _supabase()
    owner_q = (sb.table("portfolios").select("id")
               .eq("id", portfolio_id).eq("user_id", user_id).limit(1))
    items_q = (sb.table("portfolio_items").select("ticker,shares,market_value")
               .eq("portfolio_id", portfolio_id).limit(MAX_ENTERED_ROWS))
    owner, items = await asyncio.gather(_exec(owner_q), _exec(items_q), return_exceptions=True)
    for got in (owner, items):
        if isinstance(got, BaseException):
            raise got
    owned = getattr(owner, "data", None)
    if not isinstance(owned, list) or not owned:
        return None
    data = getattr(items, "data", None)
    if not isinstance(data, list):
        raise TypeError("portfolio_items read returned no row list")
    rows = [r for r in data if isinstance(r, Mapping)]
    if len(data) >= MAX_ENTERED_ROWS:
        logger.warning("CHAT_PORTFOLIO_GROUNDING portfolio=%s has %d+ rows — read capped",
                       portfolio_id, MAX_ENTERED_ROWS)
    return rows


async def resolve_portfolio_grounding(
    reference_id: Any, *, user_id: Any, meta: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """The PORTFOLIO DATA block for this turn, or None (the chat is then ungrounded). Called
    by `ChatContextResolver._resolve_portfolio` only. Never raises.

    Gates first, with NO read before them (`_turn_refusal`): the switch, a UUID reference, the
    endpoint's grant for this user + portfolio, chat_service's acknowledgement, the consent.
    Then the ownership + entered-rows read (every turn), the memo (same user, portfolio and
    entered holdings; ≤ `MEMO_TTL_SECONDS`), else one shared build. ``meta`` receives the
    `portfolio_*` keys (counts, flags, the held tickers for the advice monitor)."""
    started = time.monotonic()
    pid = canonical_portfolio_id(reference_id)
    uid = _clean_user_id(user_id)
    refusal = _turn_refusal(uid, pid)
    if refusal is not None:
        log = logger.info if refusal in ("switch_off",) else logger.warning
        log("CHAT_PORTFOLIO_GROUNDING_SKIPPED reason=%s user=%s portfolio=%s",
            refusal, (uid or "-")[:64], pid or "-")
        return None
    if uid is None or pid is None:  # `_turn_refusal` already refused these; narrows the types
        return None
    try:
        rows = await _read_owned_entries(uid, pid)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        _log_failure("read", uid, pid, e)
        return None
    if rows is None:
        logger.info("CHAT_PORTFOLIO_GROUNDING_SKIPPED reason=not_owned user=%s portfolio=%s",
                    uid[:64], pid)
        return None
    fingerprint = holdings_fingerprint(rows)
    key: _MemoKey = (uid, pid, fingerprint)
    memo = "hit"
    got = _memo_get(key)
    if got is None:
        memo = "miss"
        got = await _build_shared(key, uid, pid, rows, fingerprint)
        if got is None:
            return None
    block, block_meta, stats = got
    if meta is not None:
        meta.update(block_meta)
    logger.info(
        "CHAT_PORTFOLIO_GROUNDING status=%s memo=%s user=%s portfolio=%s entered=%s scored=%s "
        "chars=%s quality_rated=%s earnings_listed=%s earnings_unknown_days=%s build_ms=%s "
        "ms=%.0f",
        stats.get("status"), memo, uid[:64], pid, stats.get("entered"), stats.get("scored"),
        stats.get("chars"), stats.get("quality_rated"), stats.get("earnings_listed"),
        stats.get("earnings_unknown_days"), stats.get("build_ms"),
        (time.monotonic() - started) * 1000.0,
    )
    return block


__all__ = [
    "BLOCK_MAX_CHARS",
    "CONSENT_USER_MESSAGE",
    "DISABLED_USER_MESSAGE",
    "EARNINGS_DAYS",
    "EARNINGS_STALE_TTL_MULTIPLE",
    "ERROR_CODE_CONSENT",
    "ERROR_CODE_DISABLED",
    "ERROR_CODE_INVALID",
    "INVALID_REFERENCE_USER_MESSAGE",
    "MEMO_TTL_SECONDS",
    "NewPortfolioSession",
    "OVERRIDE_USER_MESSAGE",
    "PORTFOLIO_CHIP_LABEL",
    "PORTFOLIO_CONTEXT_TYPE",
    "PORTFOLIO_FOLLOWUP_CHIPS",
    "PORTFOLIO_SESSION_TYPE",
    "PORTFOLIO_SOURCE_LABEL",
    "PORTFOLIO_STARTER_QUESTIONS",
    "PORTFOLIO_TURN_POLICY",
    "PortfolioFacts",
    "PortfolioTurnDecision",
    "PortfolioTurnPolicy",
    "authorize_portfolio_turn",
    "build_portfolio_facts",
    "canonical_portfolio_id",
    "holdings_fingerprint",
    "is_portfolio_context",
    "portfolio_chat_available",
    "portfolio_chat_enabled",
    "portfolio_followup_chips",
    "portfolio_turn_policy",
    "prepare_new_session_context",
    "render_portfolio_block",
    "resolve_portfolio_grounding",
    "scan_portfolio_answer",
]
