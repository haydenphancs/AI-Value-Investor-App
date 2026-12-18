"""
US Market Hours Utility
Determines whether US equity markets are in an active trading session.
"""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

# US market holidays for 2025-2026 (NYSE/NASDAQ closed)
US_MARKET_HOLIDAYS = {
    # 2025
    (2025, 1, 1),   # New Year's Day
    (2025, 1, 20),  # MLK Day
    (2025, 2, 17),  # Presidents' Day
    (2025, 4, 18),  # Good Friday
    (2025, 5, 26),  # Memorial Day
    (2025, 6, 19),  # Juneteenth
    (2025, 7, 4),   # Independence Day
    (2025, 9, 1),   # Labor Day
    (2025, 11, 27), # Thanksgiving
    (2025, 12, 25), # Christmas
    # 2026
    (2026, 1, 1),   # New Year's Day
    (2026, 1, 19),  # MLK Day
    (2026, 2, 16),  # Presidents' Day
    (2026, 4, 3),   # Good Friday
    (2026, 5, 25),  # Memorial Day
    (2026, 6, 19),  # Juneteenth
    (2026, 7, 3),   # Independence Day (observed)
    (2026, 9, 7),   # Labor Day
    (2026, 11, 26), # Thanksgiving
    (2026, 12, 25), # Christmas
    # 2027 — extend forward so the calendar does not silently expire at the end
    # of 2026 and report a CLOSED holiday as an active session (a false-active
    # would let the insight sweeper spend Gemini budget on a shut market).
    (2027, 1, 1),   # New Year's Day
    (2027, 1, 18),  # MLK Day
    (2027, 2, 15),  # Presidents' Day
    (2027, 3, 26),  # Good Friday
    (2027, 5, 31),  # Memorial Day
    (2027, 6, 18),  # Juneteenth (observed — Jun 19 is a Saturday)
    (2027, 7, 5),   # Independence Day (observed — Jul 4 is a Sunday)
    (2027, 9, 6),   # Labor Day
    (2027, 11, 25), # Thanksgiving
    (2027, 12, 24), # Christmas (observed — Dec 25 is a Saturday)
    # 2028 — from NYSE's published calendar (nyse.com/markets/hours-calendars, read
    # 2026-09-24). NO New Year's Day closure: Jan 1, 2028 is a Saturday and NYSE does not
    # close on Friday Dec 31, 2027 (year-end). The Trillion Club membership rule reads
    # these through last_completed_close(); tests/test_trillion_club_rules.py fails once
    # the table covers less than 12 months ahead — add the next year's dates then.
    (2028, 1, 17),  # MLK Day
    (2028, 2, 21),  # Presidents' Day
    (2028, 4, 14),  # Good Friday
    (2028, 5, 29),  # Memorial Day
    (2028, 6, 19),  # Juneteenth
    (2028, 7, 4),   # Independence Day
    (2028, 9, 4),   # Labor Day
    (2028, 11, 23), # Thanksgiving
    (2028, 12, 25), # Christmas
}

# Half-days: NYSE/NASDAQ close at 13:00 ET (day after Thanksgiving, Christmas
# Eve when it is a trading day, July 3 when the 4th is a weekday). Without this
# the fixed 16:00 close reports 13:00-16:00 ET as REGULAR and 16:00-20:00 as
# AFTERHOURS on these days, so is_market_active() is True while the tape is shut
# — and the insight sweeper burns budget + mislabels the card's freshness.
US_MARKET_EARLY_CLOSES = {
    # 2025
    (2025, 7, 3),    # Independence Day eve
    (2025, 11, 28),  # Day after Thanksgiving
    (2025, 12, 24),  # Christmas Eve
    # 2026
    (2026, 11, 27),  # Day after Thanksgiving
    (2026, 12, 24),  # Christmas Eve
    # 2027
    (2027, 11, 26),  # Day after Thanksgiving
    # 2028 (NYSE's published calendar; Christmas Eve is a Sunday, so no half-day for it)
    (2028, 7, 3),    # Independence Day eve
    (2028, 11, 24),  # Day after Thanksgiving
}


SESSION_CLOSED = "closed"
SESSION_PREMARKET = "premarket"
SESSION_REGULAR = "regular"
SESSION_AFTERHOURS = "afterhours"

# Minute-of-day boundaries, ET.
_PREMARKET_START = 4 * 60        # 04:00
_REGULAR_OPEN = 9 * 60 + 30      # 09:30
_REGULAR_CLOSE = 16 * 60         # 16:00
_EARLY_CLOSE = 13 * 60           # 13:00 (half-day close)
_AFTERHOURS_END = 20 * 60        # 20:00


def session_phase(now: datetime | None = None) -> str:
    """Which part of the trading day it is, in ET.

    ``is_market_active()`` collapses pre-market, regular and after-hours into a
    single boolean, which is the right granularity for "should the sweeper run
    at all". It is the wrong granularity for spending a *daily* budget: the
    sweeper wakes at 04:00 ET and news flows continuously, so a busy scope
    exhausted its whole per-scope allowance in pre-market and was frozen for the
    entire 09:30-16:00 session — observed live, ``__MARKET__`` last generated at
    05:49 ET with ``regen_count_today = 6/6``.

    ``now`` is injectable so callers and tests stay clock-independent.
    """
    if now is None:
        now = datetime.now(ET)
    elif now.tzinfo is None:
        # A naive datetime has no offset, and `astimezone()` would read it as
        # LOCAL time — UTC on Railway, America/Denver on the dev machine. The
        # same input would then resolve to different sessions in different
        # environments. Every caller here means UTC, so say so explicitly.
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(ET)

    if now.weekday() >= 5:
        return SESSION_CLOSED
    ymd = (now.year, now.month, now.day)
    if ymd in US_MARKET_HOLIDAYS:
        return SESSION_CLOSED

    minute_of_day = now.hour * 60 + now.minute
    if minute_of_day < _PREMARKET_START or minute_of_day >= _AFTERHOURS_END:
        return SESSION_CLOSED
    # Half-day: pre-market and the 09:30-13:00 regular session run as normal, but
    # the market shuts at 13:00 ET — there is no 13:00-16:00 regular block and no
    # after-hours. Anything at/after 13:00 is CLOSED.
    if ymd in US_MARKET_EARLY_CLOSES and minute_of_day >= _EARLY_CLOSE:
        return SESSION_CLOSED
    if minute_of_day < _REGULAR_OPEN:
        return SESSION_PREMARKET
    if minute_of_day < _REGULAR_CLOSE:
        return SESSION_REGULAR
    return SESSION_AFTERHOURS


def is_market_active(now: datetime | None = None) -> bool:
    """
    Check if US equity markets are in an active trading session.

    Returns True during:
    - Pre-market:  4:00 AM – 9:30 AM ET
    - Regular:     9:30 AM – 4:00 PM ET
    - After-hours: 4:00 PM – 8:00 PM ET

    Returns False during overnight (8 PM – 4 AM ET), weekends, and holidays.

    Defined as the complement of :data:`SESSION_CLOSED` rather than as a second
    copy of the boundary arithmetic. The two helpers gate the same sweeper — one
    decides whether it runs, the other how it spends — so a drift between them
    would let it run in a phase the budget gate believes is closed.

    ``now`` is injectable for tests; production calls it with no argument.
    """
    return session_phase(now) != SESSION_CLOSED


# ── Which SESSION a set of numbers describes ──────────────────────────
#
# `session_phase` answers "what is happening right now". That is a different
# question from "which trading day do these numbers belong to", and conflating
# them is what let a Friday snapshot render on Monday with no label: the phase
# on Monday morning is `premarket`, so a phase-only reading calls Friday's close
# "pre-market" and says nothing about the date.
#
# The date is the honest anchor. It lets a client re-derive "Fri close" at RENDER
# time, days later, without anyone having to keep a staleness flag true.


def _close_minute(d: date) -> int:
    """Minute-of-day the tape shuts on ``d`` — 13:00 ET on a half-day, else 16:00."""
    return (
        _EARLY_CLOSE
        if (d.year, d.month, d.day) in US_MARKET_EARLY_CLOSES
        else _REGULAR_CLOSE
    )


# Closures LEARNED from the data, not the table: an unscheduled closure (a national day of
# mourning, a weather closure) is a weekday the holiday table does not know. The close
# ingest's bellwether probe sees it as "not a US session" and registers it here, so the
# next session's `previous_trading_day` steps over it instead of judging every stored
# close one day stale — which blanked every day change app-wide until the next ingest.
# Process-local; the daily ingest walk repopulates it after a restart.
_OBSERVED_CLOSURES: set = set()


def register_market_closure(d: date) -> None:
    """Record a weekday on which the US tape did not open (learned by the ingest)."""
    if d.weekday() < 5:
        _OBSERVED_CLOSURES.add((d.year, d.month, d.day))


def is_trading_day(d: date) -> bool:
    """True when the tape opens at all on ``d``. Half-days ARE trading days."""
    if d.weekday() >= 5:
        return False
    key = (d.year, d.month, d.day)
    return key not in US_MARKET_HOLIDAYS and key not in _OBSERVED_CLOSURES


def previous_trading_day(d: date) -> date:
    """The most recent trading day strictly before ``d``.

    Bounded rather than a `while True`: the longest US market closure in modern
    history is four consecutive sessions, so ten calendar days cannot be exhausted
    by a real calendar. An unbounded loop here would hang a request on a malformed
    holiday table instead of returning a slightly wrong date, and a widget that
    hangs is worse than a widget that is a day off.
    """
    probe = d - timedelta(days=1)
    for _ in range(10):
        if is_trading_day(probe):
            return probe
        probe -= timedelta(days=1)
    return probe


def next_trading_day(d: date) -> date:
    """The first trading day strictly after ``d``. Bounded as `previous_trading_day` is,
    for the same reason."""
    probe = d + timedelta(days=1)
    for _ in range(10):
        if is_trading_day(probe):
            return probe
        probe += timedelta(days=1)
    return probe


def last_completed_close(now: datetime | None = None) -> datetime:
    """UTC instant of the most recent regular-session close that has ALREADY happened.

    Answers "when did the tape last finish a session", which is a different and
    more useful question than "is it a weekday". Counting calendar weekend days
    is the intuitive rule and it is wrong: 48 hours back from a Tuesday afternoon
    lands on a Sunday in a perfectly ordinary week, so a weekend-counting rule
    fires on days the market never closed at all.

    Half-days are honoured via ``_close_minute`` — on Christmas Eve the session
    that completed at 13:00 ET is the one being described, and calling it 16:00
    would place the close three hours in the future.

    ``now`` is injectable so callers and tests stay clock-independent. A naive
    value is read as UTC for the same reason ``session_phase`` does:
    ``astimezone()`` would read it as LOCAL, and the identical input would then
    resolve differently on Railway than on a dev machine.
    """
    if now is None:
        now = datetime.now(ET)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    et_now = now.astimezone(ET)

    d = et_now.date()
    minute_of_day = et_now.hour * 60 + et_now.minute
    if not (is_trading_day(d) and minute_of_day >= _close_minute(d)):
        # Today has not closed yet (or never opens) — the last completed session
        # is the previous trading day's.
        d = previous_trading_day(d)

    close_minute = _close_minute(d)
    close_et = datetime(
        d.year, d.month, d.day, close_minute // 60, close_minute % 60, tzinfo=ET
    )
    return close_et.astimezone(timezone.utc)


def session_trading_date(now: datetime | None = None) -> date:
    """The ET calendar date of the session the current numbers describe.

    Not "today". At 03:00 ET on a Tuesday the freshest quotes available are
    Monday's close, and calling them Tuesday's is the lie this function exists to
    prevent.

        premarket / regular / afterhours  -> today (the session is live or just was)
        closed, and today's close already happened -> today
        anything else                     -> the previous trading day

    "Today's close already happened" is minute-of-day past the close, which is
    13:00 on a half-day. That matters: on the Friday after Thanksgiving at 14:00 ET
    `session_phase` returns `closed`, but the session did happen and the numbers
    are that Friday's.
    """
    if now is None:
        now = datetime.now(ET)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(ET)
    today = now.date()

    if session_phase(now) != SESSION_CLOSED:
        return today

    if is_trading_day(today) and (now.hour * 60 + now.minute) >= _close_minute(today):
        return today

    return previous_trading_day(today)


def last_regular_session(now: datetime | None = None) -> date:
    """The ET date of the most recent REGULAR session that has opened.

    `session_trading_date` flips to today at 04:00 ET, but until the 09:30 bell
    the last regular session is still the previous trading day's — the one the
    pre-market prints are measured against. Every other phase agrees with
    `session_trading_date`. Same rule `stock_overview_service.session_ohl_for`
    applies inline to pick the session its open/high/low describe.
    """
    if now is None:
        # One clock reading for both questions, so they cannot straddle 09:30.
        now = datetime.now(ET)
    session = session_trading_date(now)
    if session_phase(now) == SESSION_PREMARKET:
        return previous_trading_day(session)
    return session


# ── The night session (21:00-04:00 ET) ────────────────────────────────
#
# US stocks trade overnight since 2026-12-06: 21:00 → 04:00 ET, only into a trading day, so
# Sunday to Thursday nights and never the night before a holiday. Trades from 21:00 to
# midnight already carry the NEXT day's trade date. Deliberately NOT a `session_phase`
# value: some forty callers (sweeper, price alerts, budgets, caches) read "closed" as
# "nothing official moves", which stays true — the official close is still 16:00.

NIGHT_OPEN_MINUTE = 21 * 60     # 21:00, the evening before the trade date
NIGHT_CLOSE_MINUTE = 4 * 60     # 04:00 on the trade date, when pre-market starts


def night_trade_date(day: date, minute: int) -> date | None:
    """The trade date of the night session that the ET wall clock ``day`` + ``minute``
    falls in, or None (daytime, 20:00-21:00, or a night that leads into no trading day)."""
    if minute >= NIGHT_OPEN_MINUTE:
        candidate = day + timedelta(days=1)
    elif minute < NIGHT_CLOSE_MINUTE:
        candidate = day
    else:
        return None
    return candidate if is_trading_day(candidate) else None


def night_session_trade_date(now: datetime | None = None) -> date | None:
    """The trade date of the night session trading right now, or None when none is."""
    if now is None:
        now = datetime.now(ET)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(ET)
    return night_trade_date(now.date(), now.hour * 60 + now.minute)


def latest_night_trade_date(now: datetime | None = None) -> date:
    """The trade date of the newest night session that has STARTED: tonight's once it is
    21:00 ET, else the one that led into the session the current numbers describe."""
    if now is None:
        now = datetime.now(ET)
    return night_session_trade_date(now) or session_trading_date(now)


# ── FMP timestamp normalisation ───────────────────────────────────────


def to_utc_instant(value: object) -> datetime | None:
    """Parse an FMP / cached timestamp into an aware UTC datetime, or None.

    FMP sends a NAIVE wall clock in America/New_York — verified live: at 09:17 ET
    (13:17 UTC) the newest `publishedDate` values read "09:09:00" and "09:00:22".
    Read as UTC they are hours in the past, which is exactly what happened: rows
    landed in `timestamptz` columns backdated by the ET offset, and every window
    built on them (the sentiment 24h bucket, the Updates freshness windows) shifted.

    The offset is NOT a constant — 4h in EDT, 5h in EST — so this attaches the real
    zone rather than subtracting a fixed number. A value that already carries an
    offset is one of OUR writes and is only converted, never re-interpreted, which
    makes the function idempotent and safe to apply to mixed-provenance lists.
    """
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ET)
        return dt.astimezone(timezone.utc)
    # OverflowError: "9999-12-31 23:00:00" parses, but moving it to UTC leaves the
    # datetime range — one such upstream value aborted a whole batch of labels.
    except (ValueError, OverflowError):
        return None


# ── Detail-screen market-status wire contract ─────────────────────────
#
# The stock / ETF / index detail services each shipped their OWN copy of the
# session arithmetic, derived from weekday + hour only. All three therefore
# reported "open" at 11:00 ET on Thanksgiving, and kept reporting "open" until
# 16:00 on the half-days that shut at 13:00 — this module already knew both
# facts, and `home_dashboard_service` already delegated here.
#
# The wire strings are a CONTRACT with three iOS switches and deliberately differ
# from the SESSION_* constants above (`regular` -> `open`, `premarket` ->
# `pre_market`, `afterhours` -> `after_hours`). Mapping them in exactly one place
# is the point: a silent mismatch here degrades to an unrecognised status on the
# client, which is the failure mode this indirection exists to prevent.
_PHASE_TO_WIRE_STATUS: dict[str, str] = {
    SESSION_PREMARKET: "pre_market",
    SESSION_REGULAR: "open",
    SESSION_AFTERHOURS: "after_hours",
    SESSION_CLOSED: "closed",
}

# The four wire values, exported so a test can assert the mapping is total
# without re-typing the strings it is meant to be checking.
WIRE_STATUS_PRE_MARKET = "pre_market"
WIRE_STATUS_OPEN = "open"
WIRE_STATUS_AFTER_HOURS = "after_hours"
WIRE_STATUS_CLOSED = "closed"


def market_status_fields(now: datetime | None = None) -> dict[str, str | None]:
    """The `{status, date, time, timezone}` payload the detail screens render.

    Returned as a plain dict rather than a Pydantic model on purpose: `MarketStatusResponse`
    is declared separately in `schemas/index.py` and `schemas/etf.py`, and a utils module
    must not import the schema layer. Each service does `MarketStatusResponse(**fields)`.

    When the market is CLOSED the payload names the **last real close**, not "today at
    16:00". The old copies stamped `now.date()` at a hardcoded 16:00, so on a Saturday they
    announced a Saturday close that never happened, and on the Friday after Thanksgiving
    they reported 16:00 for a tape that shut at 13:00. `session_trading_date()` and
    `_close_minute()` already answer both questions.

    ``now`` is injectable so callers and tests stay clock-independent.
    """
    if now is None:
        now = datetime.now(ET)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(ET)

    phase = session_phase(now)
    status = _PHASE_TO_WIRE_STATUS[phase]

    if status != WIRE_STATUS_CLOSED:
        # Live session: the client shows a live badge and never reads the other three.
        return {"status": status, "date": None, "time": None, "timezone": None}

    close_day = session_trading_date(now)
    close_min = _close_minute(close_day)
    # Build the instant ON the close date, not on `now` — the UTC offset and the
    # EST/EDT abbreviation belong to THAT day. Stamping a November close with
    # August's EDT is exactly the class of bug this replaces.
    close_et = datetime(
        close_day.year, close_day.month, close_day.day,
        close_min // 60, close_min % 60, tzinfo=ET,
    )
    hour12 = close_et.hour % 12 or 12
    meridiem = "AM" if close_et.hour < 12 else "PM"
    return {
        "status": WIRE_STATUS_CLOSED,
        "date": close_et.isoformat(),
        "time": f"{hour12}:{close_et.minute:02d} {meridiem}",
        "timezone": close_et.tzname() or "ET",
    }


def session_label(now: datetime | None = None) -> str:
    """One short sentence naming the session, true at ``now``.

    Deterministic and built server-side so the wording lives in one place — the
    same posture as the widget's `cause.detail` and `basket.text`. Clients may
    DOWNGRADE it as it ages (a "Live" label stops being true within minutes) but
    never compose their own.
    """
    if now is None:
        now = datetime.now(ET)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(ET)

    phase = session_phase(now)
    if phase == SESSION_CLOSED:
        # Name the DAY, because that is the only thing still true tomorrow.
        return f"{session_trading_date(now).strftime('%a')} close"

    # `%-I` is glibc/BSD-only and silently differs on other libcs; do it by hand.
    hour12 = now.hour % 12 or 12
    meridiem = "AM" if now.hour < 12 else "PM"
    clock = f"{hour12}:{now.minute:02d} {meridiem} ET"

    if phase == SESSION_PREMARKET:
        return f"Pre-market {clock}"
    if phase == SESSION_AFTERHOURS:
        return f"After hours {clock}"
    return f"Live {clock}"
