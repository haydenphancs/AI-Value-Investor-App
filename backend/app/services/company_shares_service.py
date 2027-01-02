"""Which companies' market cap FMP builds on the wrong share count, and the right one (2026-12-25).

The rules are pure: ``app/utils/share_classes.py`` (a class left out, an old count) and, for a
foreign company whose US share stands for some number of ordinary ones,
``app/utils/depositary_shares.py`` (2027-01-01). This service puts one company's question to them,
reads the answer out of the company's own filing, and remembers it:

  1. In memory: one verdict per symbol, loaded from the table below (`load`, at boot).
  2. Supabase ``public.share_class_cache`` (migration 226), one row per symbol. COUNTS only, never
     a price or a cap. Without the table everything works from memory.
  3. SEC EDGAR: the newest 10-Q / 10-K / 20-F / 40-F and its cover page (``R1.htm``), two small
     reads. Only when FMP's count looks old, the earlier cover counts: one more read for a company
     with one class, the covers of the year before (three or four) for one with several. Only when
     the cover names a depositary share without saying what it stands for, the first page of the
     report itself.

SEC is asked when the newest statement has more shares than FMP's count (`count_looks_short`,
about one company in nine), and about every foreign company (`may_be_ads`): its statement can have
FMP's own fault, and its count can be too high. Once per company and quarter, or month.

FMP is hardly asked for a count: each one comes out of a row the caller already holds. Only about a
foreign company: its newest quarterly statement, when the verdict hangs on it and the caller has
none, or the one of the filing's own quarter (one request each), and before a repair its price
history (two requests), to rule out a split since the filing. A class that trades under its own
ticker is valued at that ticker's price, which the price service nearly always has in memory
(`_class_prices`).

Two kinds of reader:

* a page or a report that holds a statement calls `company_rows`, which waits a few seconds at
  most. A slower read goes on without the caller and is kept for the next one;
* a list or a quote calls `quote_row`, which only looks in memory.

A read that fails removes no figure: the last verdict is used while it still describes FMP's row,
otherwise FMP's own figure stands, ``settled`` is False and the failure is logged.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from functools import partial
from typing import (
    Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple,
)

from app.database import get_supabase
from app.integrations.fmp import FMPException, get_fmp_client
from app.integrations.sec_edgar import (
    SECEdgarClient,
    SECEdgarDocumentTooLargeException,
    SECException,
    get_sec_edgar_client,
    normalize_accession,
    normalize_cik,
    user_agent_configured,
)
from app.services.corporate_actions_service import corporate_actions_source, window_for_range
from app.utils.depositary_shares import (
    CONVERTED_TWICE,
    NO_COUNT_THEN,
    NO_STATEMENT,
    RATIO_CHANGED,
    RATIO_CHANGES,
    US_SHARE_REPAIRS,
    RatioChange,
    ads_titles,
    changed_since,
    judge_us_shares,
    may_be_ads,
    one_for_one,
    ratio_in_document,
    ratio_of_today,
    shares_per_ads,
    statement_is_recent,
)
from app.utils.market_cap_currency import currencies_differ, rough_rate, trading_currency
from app.utils.share_count_units import (
    Counts, OwnCount, levels_on_show, reports_wanted, us_share_factors,
)
from app.utils.share_classes import (
    OLD_COUNT_WINDOW,
    CountedClass,
    CoverPage,
    Verdict,
    WholeCount,
    as_sent,
    count_looks_short,
    cover_is_recent,
    iso_day,
    judge,
    newest_statement,
    parse_cover_page,
    row_count,
    statement_count_from_ttm,
    whole_company_rows,
    whole_quote_row,
)

logger = logging.getLogger(__name__)

__all__ = ["CompanyRows", "CompanySharesService", "get_company_shares_service"]

_TABLE = "share_class_cache"
_PAGE_ROWS = 1000  # PostgREST's own cap on one answer
#: Raise it whenever a rule can answer differently. An older row that says "FMP's figure stands" is
#: then ignored, and the company asked about again. One with another count stays as long as today's
#: rules give it, or every list shows FMP's count again until somebody opens the company's page.
#: 2 (2026-12-28): an old count is also shown for a company with several classes.
#: 3 (2026-12-30): the listed class is also known when only the page's part about the company names it.
#: 4 (2027-01-01): the US shares of a foreign company (`depositary_shares`).
#: 5 (2027-01-01): what one of them stands for can have changed since the filing (`RATIO_CHANGES`).
RULE_VERSION = 5

#: A verdict is asked again after this long, or as soon as a newer statement is in hand...
FRESH_FOR = timedelta(days=30)
#: ...and is still used this long when it cannot be, while it describes the count FMP sends.
USABLE_FOR = timedelta(days=200)
_CLOCK_SKEW = timedelta(minutes=5)
#: "FMP's figure stands" holds for the counts it was given. A move past this asks again...
_SAME_COUNT = 0.015
#: ...but never the same day: while FMP catches up with a new quarter, two readers can hold two
#: statements, and each would ask again after the other.
_ASK_AGAIN_AFTER = timedelta(days=1)

#: How long a page waits for the filing, from the moment its read began: a page with several cards
#: on the market cap waits once. A cold verdict takes two SEC reads, well under a second.
CHECK_WAIT_SECONDS = 3.0
_LOAD_WAIT_SECONDS = 10.0
#: ...and for a company's older reports (`share_factors`): up to five covers for Sumitomo Mitsui, and their
#: first pages, side by side at SEC's pace.
REPORTS_WAIT_SECONDS = 6.0
_RETRY_SECONDS = 600.0
_MAX_RECORDS = 20_000

_COVER_DOCUMENT = "R1.htm"
_COVER_MAX_BYTES = 1_000_000  # they are ~60 KB
_COVER_FORMS = frozenset({"10-Q", "10-K", "10-QT", "10-KT", "20-F", "40-F"})
#: Covers read to see how a company's count moved over the year: one per quarter, and one spare.
_MAX_EARLIER_COVERS = 5
_COUNT_TAG = "EntityCommonStockSharesOutstanding"
#: Two years of FMP's quarterly statements, for the one of a cover's own quarter.
_QUARTERS, _SAME_QUARTER = 8, timedelta(days=46)
#: `share_factors`: more levels on show than this are a company in real motion, whose reports would be
#: read for nothing.
_MAX_LEVELS = 5
#: The verdict of a filing that lists the US share as the ordinary share itself.
_NOT_AN_ADS = "not_an_ads"


def _still_answers(row: Mapping[str, Any]) -> bool:
    """Whether today's rules give the stored row's answer."""
    version = row.get("rule_version")
    return version == RULE_VERSION or (
        version in range(1, RULE_VERSION) and row.get("classes") is not None)


class _NotRead(Exception):
    """Something a verdict needs could not be had just now."""


class CompanyRows(NamedTuple):
    """One company's FMP rows, on every share class. ``settled`` False: the filing could not be
    read in time, so FMP's figures stand for now and the caller must not keep the build as final."""

    profile: Any
    ratios: Any
    key_metrics: Any
    settled: bool


class _Filing(NamedTuple):
    accession: str
    form: str
    filed: date
    document: Optional[str] = None  # the report itself
    period: Optional[date] = None   # the last day of the quarter or year it reports on


@dataclass(frozen=True)
class _Asked:
    """What one reader holds about a company. ``statement`` without a ``period_end`` was read out
    of FMP's trailing rows. ``foreign``: its US share may be a depositary one."""

    listed: float
    statement: Optional[float]
    period_end: Optional[date]
    foreign: bool = False

    @property
    def looks_short(self) -> bool:
        return count_looks_short(self.listed, self.statement)


@dataclass(frozen=True)
class _Record:
    """One verdict and the counts it was reached on. ``whole`` None: FMP's figure stands."""

    symbol: str
    listed: float
    statement: float
    reason: str
    checked_at: datetime
    whole: Optional[WholeCount] = None
    period_end: Optional[date] = None
    cik: Optional[str] = None
    accession: Optional[str] = None
    form: Optional[str] = None

    def usable(self, now: datetime) -> bool:
        return -_CLOCK_SKEW <= now - self.checked_at < USABLE_FOR

    def answers(self, asked: _Asked, now: datetime) -> bool:
        """True when this verdict still speaks for the company, so nothing need be read."""
        age = now - self.checked_at
        return -_CLOCK_SKEW <= age < FRESH_FOR and (age < _ASK_AGAIN_AFTER or self.covers(asked))

    def covers(self, asked: _Asked) -> bool:
        """True when the counts it was reached on are those of ``asked``, or newer ones. Where what a US share
        stands for has changed FMP can count by another number since. That is looked into once: it is the
        correction, mostly, or one more change."""
        if self.whole is None:
            same = abs(asked.listed / self.listed - 1) <= _SAME_COUNT
        else:
            same = self.whole.stands_for(asked.listed) and (
                self.whole.unit(asked.listed) == self.whole.unit(self.listed))
        dated = asked.period_end is not None and self.period_end is not None
        if asked.foreign:
            # Readers with a statement and without one ask about the same verdict: one newer than its
            # own, or the first there is, is a reason to look again.
            return same and (asked.period_end is None or (
                self.period_end is not None and asked.period_end <= self.period_end))
        moved = abs(asked.statement / self.statement - 1) > _SAME_COUNT
        newer = asked.period_end > self.period_end if dated and self.whole is not None else moved
        return same and not newer


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _symbol(value: Any) -> str:
    return value.strip().upper() if isinstance(value, str) else ""


# ── Reading SEC's answers ──────────────────────────────────────────────


def _cover_filings(submissions: Any) -> List[_Filing]:
    """The filings whose cover page counts the shares, newest first."""
    filings = submissions.get("filings") if isinstance(submissions, Mapping) else None
    recent = filings.get("recent") if isinstance(filings, Mapping) else None
    columns = [recent.get(k) for k in ("accessionNumber", "form", "filingDate")] \
        if isinstance(recent, Mapping) else []
    if not columns or any(not isinstance(c, list) for c in columns):
        return []
    documents, periods = (
        column if isinstance(column, list) and len(column) == len(columns[0])
        else [None] * len(columns[0])
        for column in (recent.get("primaryDocument"), recent.get("reportDate")))
    found = []
    for accession, form, filed, document, period in zip(*columns, documents, periods):
        if form not in _COVER_FORMS:
            continue
        acc, day = normalize_accession(accession), iso_day(filed)
        if acc is not None and day is not None:
            found.append(_Filing(acc, form, day, document if isinstance(document, str) else None,
                                 iso_day(period)))
    return sorted(found, key=lambda f: f.filed, reverse=True)


def _earlier_counts(concept: Any) -> List[Tuple[date, float]]:
    """SEC's history of one company's cover counts, as (date, count). SEC keeps one only for a
    company with a single class of stock."""
    units = concept.get("units") if isinstance(concept, Mapping) else None
    rows = units.get("shares") if isinstance(units, Mapping) else None
    counts: Dict[date, float] = {}
    for row in rows if isinstance(rows, list) else ():
        day = iso_day(row.get("end")) if isinstance(row, Mapping) else None
        value = row.get("val") if isinstance(row, Mapping) else None
        if (day is not None and row.get("form") in _COVER_FORMS
                and isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0):
            counts[day] = float(value)
    return sorted(counts.items())


# ── Rows of the table ──────────────────────────────────────────────────


def _to_row(record: _Record) -> Dict[str, Any]:
    whole = record.whole
    return {
        "symbol": record.symbol,
        "cik": record.cik,
        "accession": record.accession,
        "form": record.form,
        "reason": record.reason,
        "listed_shares": record.listed,
        "statement_shares": record.statement,
        "period_end": record.period_end.isoformat() if record.period_end else None,
        "classes": None if whole is None else [
            {"shares": c.shares, "matched": c.matched, "symbol": c.symbol} for c in whole.classes
        ],
        "known": whole is None or whole.known,
        "rule_version": RULE_VERSION,
        "checked_at": record.checked_at.isoformat(),
    }


def _from_row(row: Any) -> Optional[_Record]:
    """A stored row, or None when any part of it is unusable: a half-read verdict is no verdict."""
    try:
        checked = datetime.fromisoformat(str(row["checked_at"]).replace("Z", "+00:00"))
        listed, statement = float(row["listed_shares"]), float(row["statement_shares"])
        whole = None
        if row["classes"] is not None:
            classes = tuple(
                CountedClass(float(c["shares"]), c["matched"] is True, c["symbol"] or None)
                for c in row["classes"]
            )
            change = RATIO_CHANGES[_symbol(row["symbol"])] if row["reason"] == RATIO_CHANGED else None
            whole = WholeCount(
                listed=listed, classes=classes, known=row["known"] is True,
                us_shares=row["reason"] in US_SHARE_REPAIRS,
                eps_off=row["reason"] in (CONVERTED_TWICE, RATIO_CHANGED),
                changed=change and (change.before, change.since))
        record = _Record(
            symbol=_symbol(row["symbol"]),
            listed=listed,
            statement=statement,
            reason=str(row["reason"]),
            checked_at=checked if checked.tzinfo else checked.replace(tzinfo=timezone.utc),
            whole=whole,
            period_end=iso_day(row.get("period_end")),
            cik=row.get("cik"),
            accession=row.get("accession"),
            form=row.get("form"),
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    counts = [listed, statement, *(c.shares for c in whole.classes)] if whole else [listed, statement]
    if not record.symbol or not all(0 < n < float("inf") for n in counts):
        return None
    # A "whole" count no larger than FMP's is not one: it would lower a cap. Only a count of US
    # shares may do that.
    return record if whole is None or whole.us_shares or whole.total > listed else None


# ── Service ────────────────────────────────────────────────────────────


class CompanySharesService:
    def __init__(
        self, *, client: Optional[SECEdgarClient] = None, supabase: Any = None, prices: Any = None,
        fmp: Any = None, corporate_actions: Any = None,
    ) -> None:
        # All resolved lazily: building the singleton must never touch SEC or Supabase.
        self._client = client
        self._supabase = supabase
        self._price_service = prices
        self._fmp = fmp
        self.corporate_actions = corporate_actions  # see `corporate_actions_source`
        self._records: Dict[str, _Record] = {}
        self._listed_last: Dict[str, float] = {}    # FMP's count when each was last asked about
        self._inflight: Dict[str, "asyncio.Task[Optional[_Record]]"] = {}
        self._reading_since: Dict[str, float] = {}
        # Kept apart for the readers that hold a dated statement: what FMP would not say to the
        # others, they bring along.
        self._retry_at: Dict[Tuple[str, bool], float] = {}
        self._loaded = False
        self._loading: Optional["asyncio.Task[None]"] = None
        self._load_again_at = 0.0
        self._pending_writes: Set["asyncio.Future[None]"] = set()
        # By ticker and accession number. A filed report never changes.
        self._own_counts: Dict[Tuple[str, str], OwnCount] = {}
        self._report_reads: Set["asyncio.Task[Optional[Dict[date, OwnCount]]]"] = set()
        self._told: Dict[str, date] = {}  # the day it was last logged that multiples are left out

    def _sec(self) -> SECEdgarClient:
        return self._client if self._client is not None else get_sec_edgar_client()

    def _db(self) -> Any:
        return self._supabase if self._supabase is not None else get_supabase()

    def _prices(self) -> Any:
        if self._price_service is not None:
            return self._price_service
        # Imported here: price_service imports this module.
        from app.services.price_service import get_price_service

        return get_price_service()

    # ── readers ──

    def peek(self, symbol: Any) -> Optional[WholeCount]:
        """What is remembered about ``symbol``: its whole count, or None when FMP's figure stands
        or nobody has asked yet. No I/O."""
        record = self._records.get(_symbol(symbol))
        if record is None or record.whole is None or not record.usable(_utcnow()):
            return None
        return record.whole

    def last_count(self, symbol: Any) -> Optional[float]:
        """The shares ``symbol``'s market cap stood on when somebody last asked: the filing's own where
        FMP's are wrong, else FMP's. None when nobody has asked yet. No I/O."""
        sym = _symbol(symbol)
        record = self._records.get(sym)
        # Not the verdict's own count: FMP's can have moved since, and the verdict stands for a day.
        listed = self._listed_last.get(sym)
        if listed is None and record is not None and record.usable(_utcnow()):
            listed = record.listed
        whole = None if listed is None else self._remembered(sym, listed)
        return listed if whole is None else whole.total

    def count_key(self, symbol: Any) -> str:
        """Belongs in the memory key of every answer built on the market cap: it changes once the
        filing has given another count, so that an answer from before is not handed out with it."""
        whole = self.peek(symbol)
        return "" if whole is None else f":{whole.total:.0f}"

    def quote_row(self, row: Any, symbol: Any = None) -> Any:
        """``row`` (a quote, a profile, a screener row) with the whole company's cap, from memory
        only. The same object when FMP's figure stands."""
        if not isinstance(row, Mapping):
            return row
        whole = self.peek(symbol or row.get("symbol"))
        if whole is None:
            return row
        return whole_quote_row(row, whole, self._prices().cached_price)

    async def company_rows(
        self,
        symbol: Any,
        *,
        profile: Any,
        ratios: Any = None,
        key_metrics: Any = None,
        statements: Any = None,
        company: Any = None,
        reported: Any = None,
        cik: Any = None,
        wait: float = CHECK_WAIT_SECONDS,
    ) -> CompanyRows:
        """One company's profile (or quote), ratios-ttm and key-metrics-ttm rows with the whole
        company's cap in all three, after asking the filing when their count looks short, and
        about a foreign company whatever it looks like.

        ``statements``: the quarterly income statements. Without them the statement's count is read
        out of the trailing-year rows. ``company``: FMP's profile, when ``profile`` is a quote: a
        quote names no country, and not always a currency. ``reported``: any statement rows, which
        name the currency of the trailing-year rows, from a caller without ``statements``. Never
        raises; the same objects when FMP's figures stand."""
        try:
            raw = as_sent(profile)
            statement, period_end, filed_by = newest_statement(statements)
            if statement is None:
                statement, period_end = statement_count_from_ttm(ratios, key_metrics), None
            known_ciks = [row.get("cik") for row in (raw, company) if isinstance(row, Mapping)]
            whole, settled = await self.check(
                symbol,
                listed=row_count(raw),
                statement=statement,
                period_end=period_end,
                foreign=may_be_ads(raw, company),
                cik=cik or filed_by or next(filter(None, known_ciks), None),
                wait=wait,
            )
            if whole is None:
                return CompanyRows(raw, ratios, key_metrics, settled)
            stated = statements or reported
            priced = raw if trading_currency(raw) is not None else company     # a live quote names none
            rows = whole_company_rows(
                whole, await self._class_prices(whole),
                profile=raw, ratios=ratios, key_metrics=key_metrics,
                same_money=not currencies_differ(priced, stated), rate=rough_rate(priced, stated),
            )
            self._log_left_out(_symbol(symbol), (ratios, rows[1]), (key_metrics, rows[2]))
            return CompanyRows(*rows, settled)
        except Exception as exc:  # noqa: BLE001 — one figure, never the page
            logger.exception("[share-classes] sym=%s step=company_rows: %s: %s",
                             symbol, type(exc).__name__, exc)
            return CompanyRows(profile, ratios, key_metrics, False)

    def _log_left_out(self, sym: str, *pairs: Tuple[Any, Any]) -> None:
        """Says why a screen shows "—" where FMP sent a figure. Once a day: a quote asks every few seconds."""
        gone = sorted({
            key for before, after in pairs if isinstance(before, Mapping) and after is not before
            for key, value in before.items() if value is not None and after.get(key) is None})
        today = _utcnow().date()
        if gone and self._told.get(sym) != today:
            self._told[sym] = today
            logger.warning("[share-classes] sym=%s left out, because the right market value is not known, or "
                           "not which shares FMP's trailing rows count: %s", sym, ", ".join(gone))

    async def _class_prices(self, whole: WholeCount) -> Callable[[str], Optional[float]]:
        """The price of each class that trades under its own ticker."""
        siblings = [c.symbol for c in whole.classes if c.symbol]
        prices = {s: self._prices().cached_price(s) for s in siblings}
        missing = [s for s, price in prices.items() if price is None]
        if missing:
            quotes = await self._prices().get_quotes(missing)
            prices.update({s: (quotes.get(s) or {}).get("price") for s in missing})
        return prices.get

    async def check(
        self,
        symbol: Any,
        *,
        listed: Optional[float],
        statement: Optional[float],
        period_end: Optional[date] = None,
        foreign: bool = False,
        cik: Any = None,
        wait: float = CHECK_WAIT_SECONDS,
    ) -> Tuple[Optional[WholeCount], bool]:
        """(the count that takes the place of ``listed``, settled). None: FMP's figure stands, for
        good when ``settled``, else only until the filing can be read.

        ``foreign``: the US share may be a depositary one. Then the filing is asked whatever the
        statement says, and also without one: FMP's own statement can have the same fault."""
        sym = _symbol(symbol)
        if not sym or not user_agent_configured():
            return None, True
        if listed is None:
            return self.peek(sym), True  # a row without a price: what is remembered must do
        self._listed_last[sym] = listed
        record = self._records.get(sym)
        asked = _Asked(listed, statement, period_end,
                       foreign or (record is not None and record.reason in US_SHARE_REPAIRS))
        if statement is None and not asked.foreign:
            return self._remembered(sym, listed), True
        if not asked.looks_short and not asked.foreign:
            older = self._remembered(sym, listed)
            if older is None:
                return None, True
            if period_end is None or (record.period_end is not None
                                      and period_end <= record.period_end):
                return older, True  # no newer statement than the verdict's own: that one stands
            # The newest statement now agrees with FMP: the old verdict is over, also for the
            # lists that only look in memory.
            self._keep(_Record(sym, listed, statement, "statement_agrees", _utcnow(),
                               period_end=period_end, cik=record.cik))
            return None, True
        if record is not None and record.answers(asked, _utcnow()):
            return self._remembered(sym, listed), True

        filer = normalize_cik(cik)
        if filer is None:
            return self._remembered(sym, listed), True  # not an SEC filer: nothing to read
        if time.monotonic() >= self._retry_at.get((sym, period_end is None), 0.0):
            task = self._look_up(sym, filer, asked)
            # `wait` never cancels: a caller that gives up leaves the read running.
            left = wait - (time.monotonic() - self._reading_since[sym])
            done, _ = await asyncio.wait({task}, timeout=max(0.0, left))
            if not done:
                logger.warning("[share-classes] sym=%s not read within %.0f s — the read goes on",
                               sym, wait)
            elif not task.cancelled() and task.exception() is None and task.result() is not None:
                whole = task.result().whole
                return (whole if whole is not None and whole.stands_for(listed) else None), True
        older, record = self._remembered(sym, listed), self._records.get(sym)
        return older, older is not None or (
            record is not None and record.usable(_utcnow()) and record.covers(asked))

    def _remembered(self, sym: str, listed: float) -> Optional[WholeCount]:
        whole = self.peek(sym)
        return whole if whole is not None and whole.stands_for(listed) else None

    async def newest_cover(
        self, symbol: Any, cik: Any, *, wait: float = CHECK_WAIT_SECONDS,
    ) -> Tuple[Optional[CoverPage], bool]:
        """(the newest cover page that counts this company's shares, settled). ``settled`` False: it
        could not be read in time. No verdict is made of it and nothing is remembered: for a caller
        that asks about few companies and keeps its own answer (the Holders tab, once a day)."""
        filer = normalize_cik(cik)
        if filer is None or not user_agent_configured():
            return None, True
        try:
            page, _, _ = await asyncio.wait_for(self._newest_page(filer), wait)
            return page, True
        except Exception as exc:  # noqa: BLE001 — one figure, never the page
            log = logger.warning if isinstance(
                exc, (SECException, asyncio.TimeoutError)) else logger.exception
            log("[share-classes] sym=%s CIK%s: the cover page could not be read (%s: %s)",
                symbol, filer, type(exc).__name__, exc)
            return None, False

    async def share_factors(
        self, symbol: Any, *, company: Sequence[Any], cik: Any, series: Sequence[Counts],
        wait: float = REPORTS_WAIT_SECONDS,
    ) -> Tuple[List[Dict[date, Optional[float]]], bool]:
        """(for each of ``series``, the share counts of FMP's statements by day: what the count of a day
        is multiplied by to count US shares, None where nobody can tell; settled). ``company``: its FMP
        rows.

        A day stays as FMP sent it unless the company's own reports prove that the series count
        different shares (`share_count_units`). They are only asked about a foreign company whose count
        makes a step. ``settled`` False: they could not be read in time. That read goes on without the
        caller, and what it finds is there for the next one."""
        nothing: List[Dict[date, Optional[float]]] = [{} for _ in series]
        sym, filer = _symbol(symbol), normalize_cik(cik)
        if filer is None or not user_agent_configured() or not may_be_ads(*company):
            return nothing, True
        record = self._records.get(sym)
        if record is not None and record.reason == _NOT_AN_ADS:
            return nothing, True
        if not 1 < max(len(levels_on_show(counts)) for counts in series) <= _MAX_LEVELS:
            return nothing, True
        task = asyncio.ensure_future(self._read_reports(sym, filer, series))
        self._report_reads.add(task)
        task.add_done_callback(self._report_reads.discard)
        done, _ = await asyncio.wait({task}, timeout=wait)
        if not done:
            logger.warning("[share-units] sym=%s its reports were not read within %.0f s — the read "
                           "goes on", sym, wait)
        told = task.result() if done and not task.cancelled() else None
        return (us_share_factors(series, told), True) if told is not None else (nothing, False)

    async def _read_reports(
        self, sym: str, cik: str, series: Sequence[Counts],
    ) -> Optional[Dict[date, OwnCount]]:
        """What the company's reports say about its shares, those that can tell about ``series``, each by
        the last day of the quarter or year it is on; None when SEC did not answer."""
        try:
            filings = {filing.period: filing
                       for filing in _cover_filings(await self._sec().get_submissions(cik))
                       if filing.period is not None}
            filed = {day: filing.filed for day, filing in filings.items()}
            wanted = sorted(set().union(*(reports_wanted(counts, filed) for counts in series)))
            told = await asyncio.gather(*(self._own_count(sym, cik, filings[day]) for day in wanted))
        except Exception as exc:  # noqa: BLE001 — the counts stay as FMP sent them, for now
            log = logger.warning if isinstance(exc, SECException) else logger.exception
            log("[share-units] sym=%s CIK%s: its reports could not be read (%s: %s)",
                sym, cik, type(exc).__name__, exc)
            return None
        return {day: own for day, own in zip(wanted, told) if own is not None}

    async def _own_count(self, sym: str, cik: str, filing: _Filing) -> Optional[OwnCount]:
        """What one report says about the company's shares; None when it does not tell."""
        key = (sym, filing.accession)
        if key not in self._own_counts:
            page = await self._cover(cik, filing)
            titles = ads_titles(page, sym)
            ratio = await self._shares_per_ads(cik, filing, titles) if titles else None
            if page is None or page.as_of is None or page.ordinary is None or ratio is None:
                return None
            self._own_counts[key] = OwnCount(page.as_of, page.ordinary, ratio)
            if len(self._own_counts) > _MAX_RECORDS:
                self._own_counts.pop(next(iter(self._own_counts)))
        return self._own_counts[key]

    # ── the read ──

    def _look_up(
        self, sym: str, cik: str, asked: _Asked,
    ) -> "asyncio.Task[Optional[_Record]]":
        """The one read in flight for ``sym``, shared by every caller."""
        task = self._inflight.get(sym)
        if task is not None and task.get_loop() is asyncio.get_running_loop():
            return task
        task = asyncio.ensure_future(self._read(sym, cik, asked))
        self._inflight[sym], self._reading_since[sym] = task, time.monotonic()

        def _done(finished: "asyncio.Task[Optional[_Record]]") -> None:
            if self._inflight.get(sym) is finished:
                del self._inflight[sym], self._reading_since[sym]
            if not finished.cancelled() and finished.exception() is not None:  # marks it retrieved
                logger.error("[share-classes] sym=%s read raised %r", sym, finished.exception())

        task.add_done_callback(_done)
        return task

    async def _read(self, sym: str, cik: str, asked: _Asked) -> Optional[_Record]:
        """The verdict: the table's when it covers these counts, else the filing's. None when
        neither could be read."""
        if not self._loaded:
            await self.load()
            stored = self._records.get(sym)
            if stored is not None and stored.answers(asked, _utcnow()):
                return stored
        try:
            verdict, filing, asked = await self._judge_filing(sym, cik, asked)
        except Exception as exc:  # noqa: BLE001 — FMP's figure stands; tried again later
            self._retry_at[sym, asked.period_end is None] = time.monotonic() + _RETRY_SECONDS
            log = logger.warning if isinstance(
                exc, (SECException, FMPException, _NotRead)) else logger.exception
            log("[share-classes] sym=%s CIK%s: the filing could not be read (%s: %s) — next try "
                "in %.0f min", sym, cik, type(exc).__name__, exc, _RETRY_SECONDS / 60)
            return None
        for undated in (True, False):
            self._retry_at.pop((sym, undated), None)
        record = _Record(
            # Nobody has a statement of some foreign companies; the table wants a count.
            sym, asked.listed, asked.statement or asked.listed, verdict.reason, _utcnow(),
            whole=verdict.whole, period_end=asked.period_end, cik=cik,
            accession=filing.accession if filing else None, form=filing.form if filing else None,
        )
        whole = verdict.whole
        log = logger.warning if whole is not None and not whole.known else logger.info
        log("[share-classes] sym=%s %s: FMP counts %.0f, the statement %s, the filing %s (%s %s)",
            sym, verdict.reason, asked.listed, "%.0f" % asked.statement if asked.statement else "—",
            "%.0f" % whole.total if whole else "—", record.form, record.accession)
        self._keep(record)
        return record

    async def _newest_page(
        self, cik: str,
    ) -> Tuple[Optional[CoverPage], Optional[_Filing], List[_Filing]]:
        """(the newest cover page, its filing, every filing that has one)."""
        filings = _cover_filings(await self._sec().get_submissions(cik))
        page, filing = None, None
        # The page of a filing made minutes ago may not be out yet: the one before has the same
        # classes.
        for filing in filings[:2]:
            page = await self._cover(cik, filing)
            if page is not None:
                break
        return page, filing, filings

    async def _judge_filing(
        self, sym: str, cik: str, asked: _Asked,
    ) -> Tuple[Verdict, Optional[_Filing], _Asked]:
        """(the verdict, the filing it rests on, ``asked`` with the statement it rests on)."""
        page, filing, filings = await self._newest_page(cik)
        if filing is None:
            return Verdict(None, "no_filing"), None, asked
        if page is None:
            return Verdict(None, "no_cover_page"), filing, asked
        titles = ads_titles(page, sym)
        printed = await self._shares_per_ads(cik, filing, titles) if titles else None
        ratio, change = ratio_of_today(sym, printed, page.as_of)
        if ratio is None or one_for_one(ratio):
            # What the page counts is what trades in the US, as far as anyone can tell.
            if asked.foreign:
                asked = await self._with_statement(sym, asked)
            verdict = (await self._judge_classes(sym, cik, asked, page, filing, filings)
                       if asked.looks_short
                       else Verdict(None, "no_ads_ratio" if titles else _NOT_AN_ADS))
            if ratio is None or verdict.whole is not None:
                return verdict, filing, asked
        verdict, asked = await self._judge_us_shares(sym, asked, page, ratio, change)
        return verdict, filing, asked

    async def _judge_classes(
        self, sym: str, cik: str, asked: _Asked, page: CoverPage, filing: _Filing,
        filings: Sequence[_Filing],
    ) -> Verdict:
        """`share_classes.judge`, with the earlier covers when the verdict hangs on them."""
        listed, statement = asked.listed, asked.statement
        verdict = judge(sym, listed=listed, statement=statement, page=page, form=filing.form)
        if verdict.reason != "too_few_covers":
            return verdict
        if not cover_is_recent(page, _utcnow().date()):
            return Verdict(None, "cover_too_old")
        if len(page.classes) == 1:
            history = _earlier_counts(
                await self._sec().get_company_concept(cik, _COUNT_TAG, taxonomy="dei"))
        else:
            history = await self._earlier_totals(cik, page, filings[filings.index(filing) + 1:])
        return judge(sym, listed=listed, statement=statement, page=page, form=filing.form,
                     earlier=history)

    async def _judge_us_shares(
        self, sym: str, asked: _Asked, page: CoverPage, ratio: float, change: Optional[RatioChange],
    ) -> Tuple[Verdict, _Asked]:
        """`depositary_shares.judge_us_shares`, and that the ADS was not split since the cover, or
        since somebody looked its new ratio up."""
        today = _utcnow().date()
        rule = partial(judge_us_shares, listed=asked.listed, page=page, ratio=ratio, today=today,
                       change=change)
        verdict = rule()
        if verdict.reason == NO_COUNT_THEN:
            rule = partial(rule, then=await self._count_of_quarter(sym, page.as_of) or 0.0)
            verdict = rule()
        if verdict.reason == NO_STATEMENT:
            asked = await self._with_statement(sym, asked)
            if statement_is_recent(asked.period_end, today):
                verdict = rule(statement=asked.statement)
        if verdict.whole is not None:
            since = page.as_of if change is None else change.looked_up
            closes = await corporate_actions_source(self).get_daily_basis_or_none(
                sym, *window_for_range(since.isoformat(), today.isoformat()))
            if closes is None:
                raise _NotRead("the price history")
            changed = changed_since(since, closes)
            if changed is not False:
                verdict = Verdict(None, "split_since_cover" if changed else "no_price_history")
        return verdict, asked

    async def _with_statement(self, sym: str, asked: _Asked) -> _Asked:
        """``asked`` with the newest quarterly count, read from FMP when the caller had none. An
        undated one, out of the trailing-year rows, must not settle a foreign company's verdict
        for the readers that do hold the statement."""
        if asked.period_end is not None:
            return asked
        fmp = self._fmp if self._fmp is not None else get_fmp_client()
        statement, period_end, _ = newest_statement(
            await fmp.get_income_statement(sym, period="quarter", limit=1))
        if statement is None:
            return asked
        return replace(asked, statement=statement, period_end=period_end)

    async def _count_of_quarter(self, sym: str, day: date) -> Optional[float]:
        """FMP's count in its statement of the quarter that ended about ``day``."""
        fmp = self._fmp if self._fmp is not None else get_fmp_client()
        rows = await fmp.get_income_statement(sym, period="quarter", limit=_QUARTERS)
        counts = [(abs(end - day), count) for count, end, _ in (
            newest_statement([row]) for row in rows or ()) if count is not None and end is not None]
        away, count = min(counts, default=(timedelta.max, None))
        return count if away <= _SAME_QUARTER else None

    async def _shares_per_ads(
        self, cik: str, filing: _Filing, titles: Sequence[str],
    ) -> Optional[float]:
        """The ordinary shares one ADS stands for: by its title on the cover, else by the first
        page of the report itself."""
        printed = {shares_per_ads(title) for title in titles}
        ratio = printed.pop() if len(printed) == 1 else None
        if ratio is not None or not filing.document:
            return ratio
        try:
            report = await self._sec().get_filing_document(
                cik, filing.accession, filing.document, start_only=True)
        except ValueError:  # a file name the client does not ask for
            return None
        return await asyncio.to_thread(ratio_in_document, report) if report else None

    async def _cover(self, cik: str, filing: _Filing) -> Optional[CoverPage]:
        """A filing's cover page, or None when it has none that can be read."""
        try:
            html = await self._sec().get_filing_document(
                cik, filing.accession, _COVER_DOCUMENT, max_bytes=_COVER_MAX_BYTES)
        except SECEdgarDocumentTooLargeException:
            return None
        return await asyncio.to_thread(parse_cover_page, html)

    async def _earlier_totals(
        self, cik: str, page: CoverPage, older: Sequence[_Filing],
    ) -> List[Tuple[date, float]]:
        """Every class together on each cover of the year before ``page``, as (date, count);
        ``older`` newest first. SEC keeps no history of a company with several classes, so the
        pages themselves are read. One that lists fewer or more classes (none, when its counts
        cannot be read) is not compared."""
        since = page.as_of - OLD_COUNT_WINDOW if page.as_of is not None else date.max
        totals: List[Tuple[date, float]] = []
        for filing in older[:_MAX_EARLIER_COVERS]:
            if filing.filed < since:
                break
            cover = await self._cover(cik, filing)
            if (cover is not None and cover.as_of is not None
                    and len(cover.classes) == len(page.classes)):
                totals.append((cover.as_of, sum(c.shares for c in cover.classes)))
        return totals

    # ── memory and table ──

    def _keep(self, record: _Record) -> None:
        self._records.pop(record.symbol, None)
        self._records[record.symbol] = record
        while len(self._records) > _MAX_RECORDS:
            self._records.pop(next(iter(self._records)))
        write = asyncio.get_running_loop().run_in_executor(None, self._write_safe, _to_row(record))
        self._pending_writes.add(write)
        write.add_done_callback(self._pending_writes.discard)

    def _write_safe(self, row: Dict[str, Any]) -> None:
        try:
            self._db().table(_TABLE).upsert(row, on_conflict="symbol").execute()
        except Exception as exc:  # noqa: BLE001 — best effort: memory still holds it
            logger.warning("[share-classes] sym=%s step=write: %s: %s — kept in memory only (is "
                           "migration 226 applied?)", row["symbol"], type(exc).__name__, exc)

    async def load(self) -> None:
        """Read the stored verdicts into memory, once per process. Never raises: after a failure
        FMP's figures stand, and a later check tries again."""
        if self._loaded or not user_agent_configured() or time.monotonic() < self._load_again_at:
            return
        task = self._loading
        if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
            task = self._loading = asyncio.ensure_future(self._load_rows())
        done, _ = await asyncio.wait({task}, timeout=_LOAD_WAIT_SECONDS)
        if not done:
            logger.warning("[share-classes] step=load: not read within %.0f s — it goes on",
                           _LOAD_WAIT_SECONDS)

    async def _load_rows(self) -> None:
        try:
            rows = await asyncio.to_thread(self._read_table)
        except Exception as exc:  # noqa: BLE001
            self._load_again_at = time.monotonic() + _RETRY_SECONDS
            logger.warning("[share-classes] step=load: %s: %s — FMP's figures stand until a later "
                           "read (is migration 226 applied?)", type(exc).__name__, exc)
            return
        records = [_from_row(row) for row in rows]
        for record in records:
            if record is not None:
                self._records.setdefault(record.symbol, record)  # one reached meanwhile is newer
        self._loaded = True
        unusable = sum(record is None for record in records)
        log = logger.warning if unusable else logger.info
        log("[share-classes] loaded %d verdicts, %d of them a repair or left out; %d unusable rows",
            len(records) - unusable, sum(bool(r and r.whole) for r in records), unusable)

    def _read_table(self) -> List[Dict[str, Any]]:
        since = (_utcnow() - USABLE_FOR).isoformat()
        rows: List[Dict[str, Any]] = []
        while True:
            page = (
                self._db().table(_TABLE).select("*").gte("checked_at", since)
                .order("symbol").range(len(rows), len(rows) + _PAGE_ROWS - 1).execute()
            ).data or []
            rows.extend(page)
            if len(page) < _PAGE_ROWS or len(rows) >= _MAX_RECORDS:
                return [row for row in rows if _still_answers(row)]


_service: Optional[CompanySharesService] = None


def get_company_shares_service() -> CompanySharesService:
    global _service
    if _service is None:
        _service = CompanySharesService()
    return _service
