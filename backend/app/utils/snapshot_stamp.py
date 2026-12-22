"""`computed_at` for an Overview snapshot card that COPIES an upstream build (D3, 2026-12-21).

The Snapshots header ("Updated on MM/dd/yyyy ET": iOS `TickerDetailSnapshotsSection` takes the
OLDEST card stamp, date only, in ET) means DATA AGE. Three cards copy a build another service
made earlier: Financial Health copies a Health Check build, Growth a GrowthService build,
Insiders & Ownership a Holders build. Each upstream build can be up to 24 h old (72 h for a
stale-served holders row), and the card's own `snapshot_cache` row lives 24 h on top. Stamping
the card's build instant called that data today's, so these three stamp the upstream build's
``as_of`` instead. Profitability and valuation read FMP at build time and keep
`snapshot_build_time()`.

`snapshot_data_time` never raises, and always returns the `SNAPSHOT_TIME_FORMAT` string
(``"YYYY-MM-DDTHH:MM:SSZ"``) that iOS `parseComputedAt` reads. When the upstream stamp cannot
be trusted it stamps NOW, the card's build time:

- missing (None, or an empty string): INFO, since nothing failed;
- unreadable (not an ISO-8601 string or a datetime, or out of range), a DATE with no time
  ("2026-12-20" would read as midnight UTC, which is the evening before in ET), or before
  `EARLIEST_PLAUSIBLE_DATA_TIME` (iOS drops such a stamp anyway): WARNING;
- in the FUTURE (writer clock skew or a hand-edited row): the 24 h freshness checks reject
  only an age above 24 h, so a negative age reaches this point. A future date would claim
  fresher data than exists, and chat's "card computed" note prints each card's stamp as it
  is. WARNING past `FUTURE_SKEW_WARN_SECONDS`, DEBUG below it.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Optional

from app.schemas.stock_overview import snapshot_build_time
from app.services._stale_while_revalidate import parse_cached_at

logger = logging.getLogger(__name__)

#: Older than this is not a real build of ours. It mirrors iOS
#: `SnapshotItem.earliestPlausibleComputedAt` (2020-01-01Z), which drops such a stamp. On Linux,
#: `strftime("%Y")` also writes a year below 1000 without zero padding, which no ISO parser reads.
EARLIEST_PLAUSIBLE_DATA_TIME = datetime(2020, 1, 1, tzinfo=timezone.utc)

#: A future stamp this far ahead or less is ordinary clock jitter. It is still stamped now,
#: but logged at DEBUG, not WARNING.
FUTURE_SKEW_WARN_SECONDS = 60.0

#: Longest repr a log line quotes. A malformed cell can hold anything.
_REPR_MAX = 80


def _short_repr(value: Any) -> str:
    try:
        text = repr(value)
    except Exception as exc:  # noqa: BLE001 — a hostile __repr__ must not break the log line
        return f"<unrepresentable: {type(exc).__name__}>"
    return text if len(text) <= _REPR_MAX else text[: _REPR_MAX - 3] + "..."


def _is_date_only(text: str) -> bool:
    """True for an ISO-8601 DATE with no time ("2026-12-20", "20261220"). `fromisoformat`
    reads one as midnight, which is no build time of ours."""
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def snapshot_data_time(
    as_of: Any, *, ticker: str, card: str, now: Optional[datetime] = None,
) -> str:
    """`computed_at` for a card built from an upstream build stamped ``as_of``.

    ``as_of`` is the upstream response's ``as_of``: an ISO-8601 string (`iso_utc`) or a
    `datetime`, where a naive value is read as UTC. The result is that instant, truncated to the
    second, in the format `snapshot_build_time` writes. ``now`` (default: this instant, a naive
    value read as UTC) is used instead when ``as_of`` is missing, unreadable, a date with no
    time, implausibly old or later than ``now``. ``ticker`` and ``card`` only label the log
    line. Never raises.
    """
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment.astimezone(timezone.utc)

    raw = as_of.strip() if isinstance(as_of, str) else as_of
    if raw is None or raw == "":
        logger.info(
            "[snapshot-data-age] ticker=%s card=%s: the upstream build carries no as_of — "
            "stamped with the card's build time", ticker, card,
        )
        return snapshot_build_time(moment)

    try:
        built = None if isinstance(raw, str) and _is_date_only(raw) else parse_cached_at(raw)
    except (ValueError, OverflowError) as exc:
        # parse_cached_at catches the ValueError of a malformed string itself. Moving an
        # extreme offset to UTC ("9999-12-31T23:00:00-05:00") raises OverflowError, which it
        # does not catch.
        logger.warning(
            "[snapshot-data-age] ticker=%s card=%s: upstream as_of %s is out of range "
            "(%s: %s) — stamped with the card's build time",
            ticker, card, _short_repr(as_of), type(exc).__name__, exc,
        )
        return snapshot_build_time(moment)

    if built is None or built < EARLIEST_PLAUSIBLE_DATA_TIME:
        logger.warning(
            "[snapshot-data-age] ticker=%s card=%s: upstream as_of %s (%s) is unreadable, a "
            "date with no time, or before %s — stamped with the card's build time",
            ticker, card, _short_repr(as_of), type(as_of).__name__,
            EARLIEST_PLAUSIBLE_DATA_TIME.date().isoformat(),
        )
        return snapshot_build_time(moment)

    if built > moment:
        ahead = (built - moment).total_seconds()
        log = logger.warning if ahead > FUTURE_SKEW_WARN_SECONDS else logger.debug
        log(
            "[snapshot-data-age] ticker=%s card=%s: upstream as_of %s is %.0f s in the future "
            "(writer clock skew or a hand-edited row) — stamped with the card's build time",
            ticker, card, _short_repr(as_of), ahead,
        )
        return snapshot_build_time(moment)

    return snapshot_build_time(built)
