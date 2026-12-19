"""Which stored ``whale_trades`` rows are NEWS, and which only look new.

``whale_trades.created_at`` is when a row was first STORED. Two things store an old trade
late, and every reader that treats "recently stored" as "recently disclosed" (the Whales
Bought/Sold card, the smart-money push) then announces it as new:

* **a re-derivation** — a fix or an upstream correction adds a row to a trade group that was
  stored (and announced) weeks ago. Judged by the row's age against its OWN GROUP's
  (`is_late_backfill_row`), never against a reader's cursor: a group is written a moment
  before its trades, so a held cursor would lose a genuine filing for good.
* **a re-date** — FMP moves one congressional disclosure by a day (the Senate's
  ``disclosureDate``, the House's ``transactionDate``) and the same trade arrives under a new
  key. The writer pins those to the stored dates (`_whale_congress.plan_congress_sync`);
  `drop_redated_repeats` / `collapse_redated_twins` are the readers' guard for rows stored
  before that. Members DO make the same trade on consecutive days inside one filing, so a
  twin is only ever matched one-to-one and only against an EARLIER ingestion.

Pure functions: no I/O, never raise on a malformed row — a row that cannot be judged is KEPT.
"""

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

#: A row stored this long after its group is a backfill. Wide enough for a group whose
#: trades failed and were repaired by one of the next nightly sweeps.
LATE_BACKFILL_DAYS = 3
#: Rows of one bulk upsert share a stamp; two ingestions are at least this far apart.
SAME_INGESTION_SECONDS = 120


def stamp_of(value: Any) -> Optional[datetime]:
    """A stored timestamp as an aware datetime, else None. Never raises."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def iso_day(value: Any) -> Optional[date]:
    """``YYYY-MM-DD…`` → a date, else None. Never raises."""
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _group_of(row: Mapping[str, Any]) -> Mapping[str, Any]:
    group = row.get("whale_trade_groups")
    if isinstance(group, list):     # PostgREST returns a list for an unresolved one-to-many
        group = group[0] if group else None
    return group if isinstance(group, Mapping) else {}


def is_late_backfill_row(row: Any, *, max_gap_days: float = LATE_BACKFILL_DAYS) -> bool:
    """True when the row was stored more than ``max_gap_days`` after its trade group.

    Expects the PostgREST embed ``whale_trade_groups(created_at, …)`` on the row. A missing
    embed or an unreadable stamp on either side is not evidence of a backfill → False."""
    if not isinstance(row, Mapping):
        return False
    stored = stamp_of(row.get("created_at"))
    grouped = stamp_of(_group_of(row).get("created_at"))
    if stored is None or grouped is None:
        return False
    return stored - grouped > timedelta(days=max_gap_days)


def _twin_key(row: Mapping[str, Any]) -> Tuple[str, str, str, str]:
    return (
        str(row.get("whale_id") or ""),
        str(row.get("ticker") or "").strip().upper(),
        str(row.get("action") or ""),
        str(row.get("amount_range") or ""),
    )


def _is_congress(row: Mapping[str, Any]) -> bool:
    return bool(row.get("amount_range"))


def _within_a_day(a: Any, b: Any) -> bool:
    da, db = iso_day(a), iso_day(b)
    if da is None or db is None:
        return False
    return abs((da - db).days) <= 1


def _is_redated_twin(new: Mapping[str, Any], old: Mapping[str, Any]) -> bool:
    """``new`` repeats ``old``: stored by a LATER ingestion, both dates within a day, and at
    least one of them moved (an identical pair is a duplicate read, also a repeat)."""
    stored_new, stored_old = stamp_of(new.get("created_at")), stamp_of(old.get("created_at"))
    if stored_new is None or stored_old is None:
        return False
    if (stored_new - stored_old).total_seconds() <= SAME_INGESTION_SECONDS:
        return False
    return (
        _within_a_day(new.get("date"), old.get("date"))
        and _within_a_day(new.get("disclosure_date"), old.get("disclosure_date"))
    )


def _distance(a: Mapping[str, Any], b: Mapping[str, Any]) -> int:
    total = 0
    for field in ("date", "disclosure_date"):
        da, db = iso_day(a.get(field)), iso_day(b.get(field))
        total += abs((da - db).days) if da and db else 9
    return total


def drop_redated_repeats(
    fresh: Iterable[Mapping[str, Any]], earlier: Iterable[Mapping[str, Any]],
) -> List[Mapping[str, Any]]:
    """``fresh`` without the congress rows that only re-date one of the ``earlier`` rows.

    Same whale, ticker, action and amount range, ``date`` and ``disclosure_date`` each within
    one day, and ``earlier`` stored by an earlier ingestion. Matched ONE-TO-ONE, closest first,
    so two real lots against one stored row drop only one. 13F rows (no ``amount_range``) and
    rows with an unreadable date or stamp are always kept; order is preserved."""
    fresh_rows = list(fresh)
    pool: Dict[Tuple[str, str, str, str], List[Mapping[str, Any]]] = {}
    fresh_ids = {r.get("id") for r in fresh_rows if isinstance(r, Mapping) and r.get("id")}
    for row in earlier:
        if isinstance(row, Mapping) and _is_congress(row) and row.get("id") not in fresh_ids:
            pool.setdefault(_twin_key(row), []).append(row)

    out: List[Mapping[str, Any]] = []
    for row in fresh_rows:
        if not isinstance(row, Mapping) or not _is_congress(row):
            out.append(row)
            continue
        candidates = pool.get(_twin_key(row)) or []
        matches = [c for c in candidates if _is_redated_twin(row, c)]
        if not matches:
            out.append(row)
            continue
        best = min(matches, key=lambda c: _distance(row, c))
        candidates.remove(best)
    return out


def collapse_redated_twins(
    rows: Iterable[Mapping[str, Any]], *, at_most: Optional[int] = None,
    within_group: bool = False,
) -> List[Mapping[str, Any]]:
    """One row per real trade from a mixed read: every row that re-dates an EARLIER-stored row
    of the same list is dropped (the earlier one is kept). Order is preserved.

    ``at_most``: drop no more than this many, the closest pairs first, for a caller that knows
    how many rows are surplus. ``within_group``: compare rows of one ``trade_group_id`` only.
    Two filings a day apart can hold the same trade for real, and one row cannot tell which."""
    all_rows = list(rows)
    far = datetime.max.replace(tzinfo=timezone.utc)
    order = sorted(
        (i for i, r in enumerate(all_rows) if isinstance(r, Mapping) and _is_congress(r)),
        key=lambda i: (stamp_of(all_rows[i].get("created_at")) or far, i),
    )
    kept: Dict[Tuple[str, ...], List[Mapping[str, Any]]] = {}
    claimed: set = set()
    dropped: Dict[int, int] = {}                        # index → distance from its twin
    for i in order:
        row = all_rows[i]
        group = str(row.get("trade_group_id") or "") if within_group else ""
        bucket = kept.setdefault((*_twin_key(row), group), [])
        matches = [k for k in bucket if id(k) not in claimed and _is_redated_twin(row, k)]
        if matches:
            best = min(matches, key=lambda c: _distance(row, c))
            claimed.add(id(best))
            dropped[i] = _distance(row, best)
            continue
        bucket.append(row)
    if at_most is not None and len(dropped) > at_most:
        dropped = dict(sorted(dropped.items(), key=lambda p: (p[1], p[0]))[:max(at_most, 0)])
    return [r for i, r in enumerate(all_rows) if i not in dropped]
