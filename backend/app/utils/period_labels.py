"""Shared fiscal-statement quarter display labels.

Single source of truth for the ``"Q4 '26"`` labels shown on report charts that
are built from FMP financial statements (Capital Allocation, EPS Track Record,
Growth, Profit Power, the Fundamentals drill-down). Uses the company's FISCAL
year so off-calendar fiscal companies (Oracle FY ends May, Apple Sep, Microsoft
Jun) stay chronologically monotonic — a calendar-year label would sort fiscal
``"Q1 '26"`` (ends Aug 2025) *before* the prior fiscal ``"Q4 '26"`` (ends May
2025), which is the EPS-track-record scrambling bug this replaces.

NOT used by the Institutions / 13F chart (``holders_service``) — that
intentionally counts CALENDAR quarters and lags ~45 days (see
``latest_filed_13f_quarter`` at the bottom of this module, the single source of
truth for that selection) — nor by
``sector_benchmark_service``, whose calendar labels are storage keys (and the
``_match_period`` calendar join keys in growth/profit-power services), not
display strings.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple


def extract_year(record: Dict[str, Any]) -> str:
    """Calendar year as a string, preferring FMP's ``calendarYear`` then the
    period-end ``date``. Returns ``""`` when neither is usable."""
    cal_year = record.get("calendarYear")
    if cal_year:
        return str(cal_year)
    date_str = record.get("date") or ""
    return date_str[:4] if len(date_str) >= 4 else ""


def quarterly_period_label(
    record: Dict[str, Any], use_fiscal_year: bool = True
) -> str:
    """Display label for a fiscal-statement quarter, e.g. ``"Q4 '26"``.

    With ``use_fiscal_year`` (the default) and FMP's ``fiscalYear`` present, pairs
    the fiscal quarter with the FISCAL year — keeping off-calendar companies
    chronologically monotonic. Falls back to the calendar year of the period-end
    date when ``fiscalYear`` is absent. No ``"FY"`` marker — the apostrophe form
    is used app-wide.
    """
    period = record.get("period", "") or ""
    if use_fiscal_year and record.get("fiscalYear"):
        year = str(record.get("fiscalYear"))
    else:
        year = extract_year(record)
    yy = year[-2:] if len(year) >= 4 else year
    return f"{period} '{yy}"


# ── Fiscal-year keys for ANNUAL rows and off-calendar detection ─────────────────

# A period END on Jan 1-7 belongs to the PRIOR fiscal year: 52/53-week filers whose
# year ends on the Saturday nearest Dec 31 (Cadence, Snap-on, Kellanova) close FY2025
# on 2026-01-03. Keying such a row on ``date[:4]`` labelled FY2025 "2026", left 2025
# empty and duplicated a year elsewhere (FY2021 ends 2022-01-01, FY2022 2022-12-31).
_YEAR_END_SPILL_DAYS = 7


def _parse_iso_date(value: Any) -> Optional[datetime]:
    try:
        return datetime.strptime(str(value or "")[:10], "%Y-%m-%d")
    except (ValueError, TypeError):
        return None


# An annual row that ends fewer than 350 days after another row is a fiscal-year-end
# TRANSITION stub (e.g. six months), not a full year — the bound growth_service's YoY
# pairing uses (`_YOY_MIN_DAYS`).
FULL_YEAR_MIN_DAYS = 350


def _filed_key(row: Dict[str, Any]) -> Tuple[str, str]:
    """When a statement row was filed: ``(filingDate[:10], acceptedDate)``, blanks lowest."""
    return (str(row.get("filingDate") or "")[:10], str(row.get("acceptedDate") or ""))


def newest_filing_per_date(rows: Iterable[Any]) -> List[Dict[str, Any]]:
    """ONE statement row per period end (2026-12-21): FMP can send an original and its
    amendment (a 10-Q/A) for the same ``date``. The newest filing wins (``filingDate``, then
    ``acceptedDate``); a tie — no filing dates at all included — keeps the row FMP lists
    first. Undated rows and the kept rows stay in their given order; non-dict items are
    dropped. Shared by Earnings, Growth and Profit Power (and the glitch check in
    `app.utils.margins`) so every card reads the same row of a quarter. Pure."""
    kept: List[Dict[str, Any]] = []
    slot: Dict[str, int] = {}
    for row in rows if isinstance(rows, (list, tuple)) else []:
        if not isinstance(row, dict):
            continue
        day = str(row.get("date") or "")[:10]
        if not day:
            kept.append(row)
            continue
        if day not in slot:
            slot[day] = len(kept)
            kept.append(row)
        elif _filed_key(row) > _filed_key(kept[slot[day]]):
            kept[slot[day]] = row
    return kept


def preferred_annual_row(
    same_year: List[Dict[str, Any]], all_rows: Iterable[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Of the annual statement rows that share ONE fiscal-year label, the one a chart shows
    (2026-12-21): a dated row beats an undated one; then a full year beats a fiscal-year-end
    transition stub (a row ending under ``FULL_YEAR_MIN_DAYS`` after any row of
    ``all_rows`` — a six-month stub is no year's figure); then the latest-dated; then the
    first given (FMP lists a same-date restatement first). Shared by the Growth chart
    (`growth_service`) and the Growth card's loss check (`card_verdict`), so the two read
    the same row. None for an empty list. Pure."""
    rows = [rec for rec in same_year if isinstance(rec, dict)]
    if not rows:
        return None
    ends = [
        end for rec in all_rows
        if isinstance(rec, dict) and (end := _parse_iso_date(rec.get("date"))) is not None
    ]

    def _key(item: Tuple[int, Dict[str, Any]]) -> Tuple[bool, bool, datetime, int]:
        idx, rec = item
        end = _parse_iso_date(rec.get("date"))
        if end is None:
            return (False, True, datetime.min, -idx)
        stub = any(0 < (end - other).days < FULL_YEAR_MIN_DAYS for other in ends)
        return (True, not stub, end, -idx)

    return max(enumerate(rows), key=_key)[1]


def annual_fiscal_year(record: Dict[str, Any]) -> str:
    """Fiscal-year key for an ANNUAL statement row, e.g. ``"2025"``.

    Prefers FMP's ``fiscalYear`` (``/stable`` no longer ships ``calendarYear``);
    otherwise the year of ``date - 7 days`` so a Jan 1-7 year end counts as the
    prior year. The same spill rule also corrects a ``fiscalYear`` that merely
    repeats the end-date year of a Jan 1-7 close. Returns ``""`` when unusable.
    """
    end = _parse_iso_date(record.get("date"))
    fy_raw = str(record.get("fiscalYear") or "").strip()
    if len(fy_raw) == 4 and fy_raw.isdigit():
        if (
            end is not None
            and end.month == 1
            and end.day <= _YEAR_END_SPILL_DAYS
            and int(fy_raw) == end.year
        ):
            return str(end.year - 1)
        return fy_raw
    if end is None:
        return _valid_year(extract_year(record))
    return str((end - timedelta(days=_YEAR_END_SPILL_DAYS)).year)


def _valid_year(value: str) -> str:
    """``value`` if it is a 4-digit year, else ``""`` — ``extract_year`` slices
    ``date[:4]`` unvalidated, so a malformed date would otherwise label a bar "not-"."""
    return value if len(value) == 4 and value.isdigit() else ""


def annual_benchmark_key(record: Dict[str, Any]) -> str:
    """JOIN key for an ANNUAL row against the stored sector/industry benchmarks.

    The producer keys every peer's annual value on the calendar year of its period
    end. Joining on ``fiscalYear`` instead puts a start-year-named fiscal year (Home
    Depot's FY2025 ends 2026-02-01) one year BEHIND its same-calendar retail peers;
    joining on the raw ``date[:4]`` puts a Jan 1-7 year end (Cadence FY2025 ends
    2026-01-03) one year AHEAD of its December peers. The year of ``date - 7 days``
    is right for both. Display labels use ``annual_fiscal_year``; only the join uses
    this.
    """
    end = _parse_iso_date(record.get("date"))
    if end is None:
        return _valid_year(extract_year(record))
    return str((end - timedelta(days=_YEAR_END_SPILL_DAYS)).year)


def calendar_quarter_of(date_value: Any) -> Optional[int]:
    """Calendar quarter (1-4) a period END falls in, treating an end on day 1-7 of a
    month as the previous month (52/53-week quarter ends spill a few days over)."""
    end = _parse_iso_date(date_value)
    if end is None:
        return None
    if end.day <= _YEAR_END_SPILL_DAYS:
        end = end - timedelta(days=_YEAR_END_SPILL_DAYS)
    return (end.month - 1) // 3 + 1


# ── Calendar-quarter JOIN keys for the quarterly sector/industry benchmarks ─────
#
# The stored quarterly benchmarks (period_type ``calendar_quarter`` in
# `sector_benchmarks`) pool every company by the CALENDAR quarter its period ENDS in,
# and every consumer joins a company's quarter to that key. The fiscal ``period``
# ("Q1".."Q4") is deliberately ignored: Microsoft's fiscal Q1 is Jul-Sep, Apple's is
# Oct-Dec, and Nvidia's Q4 ends in late January, so "fiscal quarter + calendar year"
# (the old key) put their quarters next to peers' quarters 3-10 months away.

def calendar_quarter_key(date_value: Any) -> Optional[Tuple[int, int]]:
    """``(calendar year, calendar quarter)`` of a period END, or None when the date is
    unusable. Same 1-7-day spill rule as :func:`calendar_quarter_of`, applied to the YEAR
    too: a 52/53-week Q4 that closes on 2026-01-03 is calendar Q4 2025."""
    end = _parse_iso_date(date_value)
    if end is None:
        return None
    if end.day <= _YEAR_END_SPILL_DAYS:
        end = end - timedelta(days=_YEAR_END_SPILL_DAYS)
    return end.year, (end.month - 1) // 3 + 1


def previous_calendar_quarter(key: Tuple[int, int]) -> Tuple[int, int]:
    """The calendar quarter immediately before ``key`` (Q1 2026 → Q4 2025)."""
    year, quarter = key
    return (year - 1, 4) if quarter == 1 else (year, quarter - 1)


def format_calendar_quarter(key: Tuple[int, int]) -> str:
    """``(2025, 3)`` → ``"Q3'25"`` — the stored ``period_label`` of a calendar-quarter
    benchmark row (same spelling as the legacy fiscal-keyed rows, so the label parsers
    and chronological sort keys keep working; the period_type tells the two apart)."""
    year, quarter = key
    return f"Q{quarter}'{year % 100:02d}"


def calendar_quarter_label(record: Any) -> str:
    """Calendar-quarter benchmark join key for one QUARTERLY statement row, from its
    period-end ``date`` only (``"Q3'25"``). Returns ``""`` when the row has no usable
    date — the caller must skip it rather than invent a key."""
    if not isinstance(record, dict):
        return ""
    key = calendar_quarter_key(record.get("date"))
    return format_calendar_quarter(key) if key is not None else ""


# ── Reporting completeness of a stored benchmark period ──────────────────────────
#
# A peer median is only a fair comparison once (nearly) every company in the group has
# reported the period. Benchmark rows are keyed by the period a company's statement ENDS
# in, so right after a period closes its cell holds only the early, off-calendar filers:
# on 2026-10-04 the "2026" annual cells held 6-27% of each group (Software-Infrastructure
# EPS growth 85% from 21 of 77 companies, against 18.8% for the full 2025 cohort). 75 days
# clears the 40/45-day 10-Q and the 60/75-day large-filer 10-K deadlines. The producer
# does not write a period before this (industry_benchmark_service) and the readers do not
# serve a row computed before it (sector_benchmark_lookup), so a row written early by any
# path never reaches a screen. Owner decision 2026-10-07: an incomplete period shows no
# peer value at all, never an earlier period's median.
BENCHMARK_REPORTING_LAG_DAYS = 75

_CALENDAR_QUARTER_LABEL_RE = re.compile(r"^Q([1-4])'(\d{2})$")
_ANNUAL_LABEL_RE = re.compile(r"^(\d{4})$")


def benchmark_period_end(period_type: str, label: Any) -> Optional[date]:
    """Last day of the period a stored benchmark row names, or None when the label is
    not a key of that period type.

    ``annual`` "2026" → 2026-12-31 (rows are keyed by ``annual_benchmark_key``, so a
    52/53-week year ending Jan 1-7 2027 is in "2026" too). ``calendar_quarter`` "Q3'26"
    → 2026-09-30. Two-digit quarter years are 2000s: the producer never stores a quarter
    that ended before 2000 (its label would be ambiguous)."""
    if not isinstance(label, str):
        return None
    text = label.strip()
    if period_type == "annual":
        m = _ANNUAL_LABEL_RE.match(text)
        return date(int(m.group(1)), 12, 31) if m else None
    if period_type == "calendar_quarter":
        m = _CALENDAR_QUARTER_LABEL_RE.match(text)
        if m is None:
            return None
        month, day = _QUARTER_END_DAY[int(m.group(1))]
        return date(2000 + int(m.group(2)), month, day)
    return None


def benchmark_period_complete(period_type: str, label: Any, as_of: date) -> Optional[bool]:
    """True when the period a benchmark row names had ended at least
    ``BENCHMARK_REPORTING_LAG_DAYS`` before ``as_of`` (a run day, or the day a stored
    row was computed); False when it had not; None for a label that names no period of
    that type (the caller decides — never guess)."""
    end = benchmark_period_end(period_type, label)
    if end is None:
        return None
    return (as_of - end).days >= BENCHMARK_REPORTING_LAG_DAYS


# ── 13F filing-lag-aware calendar quarter ─────────────────────────────────────

# SEC Rule 13f-1: an institution's 13F-HR for a calendar quarter is due 45 days
# after that quarter ENDS. Picking the quarter that merely ended most recently
# therefore reads a PARTIALLY-FILED aggregate from FMP's
# `institutional-ownership/*` endpoints.
#
# That is not a rounding error. On 2026-07-23 (Q2'26 deadline ~Aug 14) AAPL's
# Q2'26 positions-summary held 1,760 of 6,347 filers, so the 4,587 funds that had
# simply not filed yet were counted as `closedPositions` and produced
# `numberOf13FsharesChange = -9,108,611,538`. The Recent Activities card rendered
# "$434.0B in / $3058.5B out" — a fabricated ~$3 trillion institutional exodus.
_13F_FILING_LAG_DAYS = 45

_QUARTER_END_DAY = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}


def latest_filed_13f_quarter(
    now: Optional[datetime] = None,
    lag_days: int = _13F_FILING_LAG_DAYS,
) -> Tuple[int, int]:
    """Return ``(year, quarter)`` of the most recent calendar quarter whose 13F
    filing deadline has already passed — i.e. the newest quarter FMP can report
    a COMPLETE institutional aggregate for.

    Examples (default 45-day lag):
      2026-01-10 → (2025, 3)   Q4'25 ended Dec 31, due ~Feb 14 — not yet filed
      2026-02-20 → (2025, 4)   Q4'25 deadline has passed
      2026-07-23 → (2026, 1)   Q2'26 ends Jun 30, due ~Aug 14 — not yet filed
      2026-08-20 → (2026, 2)   Q2'26 deadline has passed
    """
    now = now or datetime.now(timezone.utc)
    ref = now - timedelta(days=lag_days)

    quarter = (ref.month - 1) // 3 + 1
    year = ref.year

    # `ref` normally sits INSIDE a quarter that has not ended yet, so the newest
    # settled quarter is the previous one. Only when `ref` lands on/after the
    # quarter's own end date does that quarter itself qualify.
    if (ref.month, ref.day) < _QUARTER_END_DAY[quarter]:
        quarter -= 1
        if quarter == 0:
            quarter = 4
            year -= 1
    return year, quarter


_FILING_PERIOD_RE = re.compile(r"^(\d{4})-Q([1-4])$")


def filing_period_display(period: str) -> str:
    """``"2026-Q2"`` → ``"Q2 2026"``. Anything else → ``""``.

    Used to date-stamp the Whale Profile's 13F portfolio tile, so the reader can
    see that a figure captioned "13F Equity Portfolio" is a quarter-end snapshot
    up to ~4.5 months old rather than a live balance.

    ⚠️ The strict regex is load-bearing, not defensive habit. Congressional
    snapshots write their period as ``YYYY-MM`` (``now.strftime("%Y-%m")``), and
    a looser parse would render one of those as a 13F quarter — inventing a
    filing that does not exist for a politician who never files a 13F. Returning
    "" makes the caller omit the stamp, which is the honest outcome.
    """
    match = _FILING_PERIOD_RE.match(str(period or "").strip())
    if not match:
        return ""
    return f"Q{match.group(2)} {match.group(1)}"


# ── Fiscal-year wording for the Future Forecast timeline (PDF) ────────────────
# Mirrors iOS `FiscalYearLabel` (Models/TickerReportModels.swift). The Earnings Timeline's
# columns are FISCAL years, so Planet Labs' "2027" (Feb 2026 – Jan 2027) read as a calendar
# year still a quarter away while it was the year in progress. A company whose year does not
# end in December gets "FY2027" and its months; a December filer keeps the bare year.
_MONTHS_SHORT = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
                 "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MONTHS_LONG = ("January", "February", "March", "April", "May", "June",
                "July", "August", "September", "October", "November", "December")


def nominal_fiscal_year_end(period_end: Any) -> Optional[Tuple[int, int]]:
    """``(year, month)`` a fiscal year is NAMED for ending in. A 52/53-week year closing in a
    month's first week counts as the month before, as the companies describe it (the
    `_YEAR_END_SPILL_DAYS` rule): Home Depot's 2026-02-01 is a January year end, a December
    filer's 2022-01-01 is December. None when the ``yyyy-MM-dd`` prefix is unusable."""
    end = _parse_iso_date(period_end)
    if end is None:
        return None
    if end.day > _YEAR_END_SPILL_DAYS:
        return end.year, end.month
    return (end.year - 1, 12) if end.month == 1 else (end.year, end.month - 1)


def is_off_calendar_fiscal_year(period_ends: Iterable[Any]) -> bool:
    """True when every column has a usable period end and the LATEST one (a company that moved
    its year end is described by its current one) is not a December year end. A timeline
    without period ends (older reports, the curated projections) → False: bare years."""
    ends = [nominal_fiscal_year_end(p) for p in period_ends]
    if not ends or any(e is None for e in ends):
        return False
    return ends[-1][1] != 12


def fiscal_year_months(period_end: Any, previous_period_end: Any = None) -> Optional[str]:
    """``"Feb 2026 – Jan 2027"``. The year opens the month after the previous column's end when
    that is 1-12 months earlier (a year-end change's short transition year reads as its real
    months), else 12 months back (the first column, or a gap year). None when unusable."""
    end = nominal_fiscal_year_end(period_end)
    if end is None:
        return None
    end_index = end[0] * 12 + (end[1] - 1)
    start_index = end_index - 11
    prev = nominal_fiscal_year_end(previous_period_end)
    if prev is not None:
        prev_index = prev[0] * 12 + (prev[1] - 1)
        if 1 <= end_index - prev_index <= 12:
            start_index = prev_index + 1
    end_text = f"{_MONTHS_SHORT[end[1] - 1]} {end[0]}"
    if start_index == end_index:
        return end_text
    return f"{_MONTHS_SHORT[start_index % 12]} {start_index // 12} – {end_text}"


def fiscal_year_note(timeline: List[Dict[str, Any]]) -> Optional[str]:
    """The caption under the Future Forecast timeline for an off-calendar filer, anchored on
    the year in progress (the first forecast column, else the latest column): "Fiscal years end
    in January: FY2027 runs Feb 2026 – Jan 2027." None for December filers and timelines
    without period ends."""
    rows = [r for r in (timeline or []) if isinstance(r, dict)]
    if not is_off_calendar_fiscal_year(r.get("period_end") for r in rows):
        return None
    i = next((k for k, r in enumerate(rows) if r.get("is_forecast")), len(rows) - 1)
    year = str(rows[i].get("period") or "").strip()
    months = fiscal_year_months(
        rows[i].get("period_end"), rows[i - 1].get("period_end") if i > 0 else None
    )
    latest = nominal_fiscal_year_end(rows[-1].get("period_end"))
    if not (len(year) == 4 and year.isdigit()) or months is None or latest is None:
        return None
    return f"Fiscal years end in {_MONTHS_LONG[latest[1] - 1]}: FY{year} runs {months}."
