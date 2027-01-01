"""Which companies' market cap FMP builds on too few shares, and the whole count (2026-12-25).

The rule is pure and lives in ``app/utils/share_classes.py``. This service puts one company's
question to it, reads the answer out of the company's own filing, and remembers it:

  1. In memory: one verdict per symbol, loaded from the table below (`load`, at boot).
  2. Supabase ``public.share_class_cache`` (migration 226), one row per symbol. COUNTS only, never
     a price or a cap. Without the table everything works from memory.
  3. SEC EDGAR: the newest 10-Q / 10-K / 20-F / 40-F and its cover page (``R1.htm``), two small
     reads. Only when FMP's count looks old, the earlier cover counts: one more read for a company
     with one class, the covers of the year before (three or four) for one with several.

SEC is asked only when the newest statement has more shares than FMP's count (`count_looks_short`,
about one company in nine), once per company and quarter. FMP is never asked for a count: each one
comes out of a row the caller already holds. A class that trades under its own ticker is valued at
that ticker's price, which the price service nearly always has in memory (`_class_prices`).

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
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import (
    Any, Callable, Dict, FrozenSet, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple,
)

from app.database import get_supabase
from app.integrations.sec_edgar import (
    SECEdgarClient,
    SECEdgarDocumentTooLargeException,
    SECException,
    get_sec_edgar_client,
    normalize_accession,
    normalize_cik,
    user_agent_configured,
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
#: Raise it whenever `share_classes.judge` can answer differently, and name in `_ASKED_AGAIN` the
#: reasons of older rows that it may now answer another way. Those rows are ignored; the others
#: stay, or every list shows FMP's count again until somebody opens the company's page.
#: 2 (2026-12-28): an old count is also shown for a company with several classes.
#: 3 (2026-12-30): the listed class is also known when only the page's part about the company names it.
RULE_VERSION = 3
_CLASS_NOT_KNOWN = frozenset({"no_class_matches", "two_classes_match"})
_ASKED_AGAIN: Dict[int, FrozenSet[str]] = {1: _CLASS_NOT_KNOWN, 2: _CLASS_NOT_KNOWN}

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

#: How long a page waits for the filing. A cold verdict takes two SEC reads, well under a second.
CHECK_WAIT_SECONDS = 3.0
_LOAD_WAIT_SECONDS = 10.0
_RETRY_SECONDS = 600.0
_MAX_RECORDS = 20_000

_COVER_DOCUMENT = "R1.htm"
_COVER_MAX_BYTES = 1_000_000  # they are ~60 KB
_COVER_FORMS = frozenset({"10-Q", "10-K", "10-QT", "10-KT", "20-F", "40-F"})
#: Covers read to see how a company's count moved over the year: one per quarter, and one spare.
_MAX_EARLIER_COVERS = 5
_COUNT_TAG = "EntityCommonStockSharesOutstanding"


def _still_answers(row: Mapping[str, Any]) -> bool:
    """Whether today's rules give the stored row's answer."""
    version = row.get("rule_version")
    return version == RULE_VERSION or (
        version in _ASKED_AGAIN and row.get("reason") not in _ASKED_AGAIN[version])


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

    def answers(
        self, listed: float, statement: float, period_end: Optional[date], now: datetime,
    ) -> bool:
        """True when this verdict still speaks for the company, so nothing need be read."""
        age = now - self.checked_at
        if not -_CLOCK_SKEW <= age < FRESH_FOR:
            return False
        if age < _ASK_AGAIN_AFTER:
            return True
        moved = abs(statement / self.statement - 1) > _SAME_COUNT
        if self.whole is None:
            return not moved and abs(listed / self.listed - 1) <= _SAME_COUNT
        dated = period_end is not None and self.period_end is not None
        newer = period_end > self.period_end if dated else moved
        return not newer and self.whole.describes(listed)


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
    found = []
    for accession, form, filed in zip(*columns):
        if form not in _COVER_FORMS:
            continue
        acc, day = normalize_accession(accession), iso_day(filed)
        if acc is not None and day is not None:
            found.append(_Filing(acc, form, day))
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
            whole = WholeCount(listed=listed, classes=classes, known=row["known"] is True)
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
    # A "whole" count no larger than FMP's is not one: it would lower a cap.
    return record if whole is None or whole.total > listed else None


# ── Service ────────────────────────────────────────────────────────────


class CompanySharesService:
    def __init__(
        self, *, client: Optional[SECEdgarClient] = None, supabase: Any = None, prices: Any = None,
    ) -> None:
        # All three resolved lazily: building the singleton must never touch SEC or Supabase.
        self._client = client
        self._supabase = supabase
        self._price_service = prices
        self._records: Dict[str, _Record] = {}
        self._inflight: Dict[str, "asyncio.Task[Optional[_Record]]"] = {}
        self._retry_at: Dict[str, float] = {}
        self._loaded = False
        self._loading: Optional["asyncio.Task[None]"] = None
        self._load_again_at = 0.0
        self._pending_writes: Set["asyncio.Future[None]"] = set()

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
        cik: Any = None,
        wait: float = CHECK_WAIT_SECONDS,
    ) -> CompanyRows:
        """One company's profile (or quote), ratios-ttm and key-metrics-ttm rows with the whole
        company's cap in all three, after asking the filing when their count looks short.

        ``statements``: the quarterly income statements. Without them the statement's count is read
        out of the trailing-year rows. Never raises; the same objects when FMP's figures stand."""
        try:
            raw = as_sent(profile)
            statement, period_end, filed_by = newest_statement(statements)
            if statement is None:
                statement, period_end = statement_count_from_ttm(ratios, key_metrics), None
            whole, settled = await self.check(
                symbol,
                listed=row_count(raw),
                statement=statement,
                period_end=period_end,
                cik=cik or filed_by or (raw.get("cik") if isinstance(raw, Mapping) else None),
                wait=wait,
            )
            if whole is None:
                return CompanyRows(raw, ratios, key_metrics, settled)
            rows = whole_company_rows(
                whole, await self._class_prices(whole),
                profile=raw, ratios=ratios, key_metrics=key_metrics,
            )
            return CompanyRows(*rows, settled)
        except Exception as exc:  # noqa: BLE001 — one figure, never the page
            logger.exception("[share-classes] sym=%s step=company_rows: %s: %s",
                             symbol, type(exc).__name__, exc)
            return CompanyRows(profile, ratios, key_metrics, False)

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
        cik: Any = None,
        wait: float = CHECK_WAIT_SECONDS,
    ) -> Tuple[Optional[WholeCount], bool]:
        """(the whole count that ``listed`` leaves shares out of, settled). None: FMP's figure
        stands, for good when ``settled``, else only until the filing can be read."""
        sym = _symbol(symbol)
        if not sym or not user_agent_configured():
            return None, True
        if listed is None:
            return self.peek(sym), True  # a row without a price: what is remembered must do
        if statement is None:
            return self._remembered(sym, listed), True
        record = self._records.get(sym)
        if not count_looks_short(listed, statement):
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
        if record is not None and record.answers(listed, statement, period_end, _utcnow()):
            return self._remembered(sym, listed), True

        filer = normalize_cik(cik)
        if filer is None:
            return self._remembered(sym, listed), True  # not an SEC filer: nothing to read
        if time.monotonic() >= self._retry_at.get(sym, 0.0):
            task = self._look_up(sym, filer, listed, statement, period_end)
            # `wait` never cancels: a caller that gives up leaves the read running.
            done, _ = await asyncio.wait({task}, timeout=wait)
            if not done:
                logger.warning("[share-classes] sym=%s not read within %.0f s — the read goes on",
                               sym, wait)
            elif not task.cancelled() and task.exception() is None and task.result() is not None:
                whole = task.result().whole
                return (whole if whole is not None and whole.describes(listed) else None), True
        older = self._remembered(sym, listed)
        return older, older is not None

    def _remembered(self, sym: str, listed: float) -> Optional[WholeCount]:
        whole = self.peek(sym)
        return whole if whole is not None and whole.describes(listed) else None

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

    # ── the read ──

    def _look_up(
        self, sym: str, cik: str, listed: float, statement: float, period_end: Optional[date],
    ) -> "asyncio.Task[Optional[_Record]]":
        """The one read in flight for ``sym``, shared by every caller."""
        task = self._inflight.get(sym)
        if task is not None and task.get_loop() is asyncio.get_running_loop():
            return task
        task = asyncio.ensure_future(self._read(sym, cik, listed, statement, period_end))
        self._inflight[sym] = task

        def _done(finished: "asyncio.Task[Optional[_Record]]") -> None:
            if self._inflight.get(sym) is finished:
                self._inflight.pop(sym, None)
            if not finished.cancelled() and finished.exception() is not None:  # marks it retrieved
                logger.error("[share-classes] sym=%s read raised %r", sym, finished.exception())

        task.add_done_callback(_done)
        return task

    async def _read(
        self, sym: str, cik: str, listed: float, statement: float, period_end: Optional[date],
    ) -> Optional[_Record]:
        """The verdict: the table's when it covers these counts, else the filing's. None when
        neither could be read."""
        if not self._loaded:
            await self.load()
            stored = self._records.get(sym)
            if stored is not None and stored.answers(listed, statement, period_end, _utcnow()):
                return stored
        try:
            verdict, filing = await self._judge_filing(sym, cik, listed, statement)
        except Exception as exc:  # noqa: BLE001 — FMP's figure stands; tried again later
            self._retry_at[sym] = time.monotonic() + _RETRY_SECONDS
            log = logger.warning if isinstance(exc, SECException) else logger.exception
            log("[share-classes] sym=%s CIK%s: the filing could not be read (%s: %s) — next try "
                "in %.0f min", sym, cik, type(exc).__name__, exc, _RETRY_SECONDS / 60)
            return None
        self._retry_at.pop(sym, None)
        record = _Record(
            sym, listed, statement, verdict.reason, _utcnow(), whole=verdict.whole,
            period_end=period_end, cik=cik,
            accession=filing.accession if filing else None, form=filing.form if filing else None,
        )
        whole = verdict.whole
        log = logger.warning if whole is not None and not whole.known else logger.info
        log("[share-classes] sym=%s %s: FMP counts %.0f, the statement %.0f, every class %s (%s %s)",
            sym, verdict.reason, listed, statement, "%.0f" % whole.total if whole else "—",
            record.form, record.accession)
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
        self, sym: str, cik: str, listed: float, statement: float,
    ) -> Tuple[Verdict, Optional[_Filing]]:
        page, filing, filings = await self._newest_page(cik)
        if filing is None:
            return Verdict(None, "no_filing"), None
        verdict = judge(sym, listed=listed, statement=statement, page=page, form=filing.form)
        if verdict.reason != "too_few_covers" or page is None:
            return verdict, filing
        if not cover_is_recent(page, _utcnow().date()):
            return Verdict(None, "cover_too_old"), filing
        if len(page.classes) == 1:
            history = _earlier_counts(
                await self._sec().get_company_concept(cik, _COUNT_TAG, taxonomy="dei"))
        else:
            history = await self._earlier_totals(cik, page, filings[filings.index(filing) + 1:])
        return judge(sym, listed=listed, statement=statement, page=page, form=filing.form,
                     earlier=history), filing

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
