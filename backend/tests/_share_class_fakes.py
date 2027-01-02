"""Stand-ins for SEC EDGAR, the table, the price service and FMP, for the share-class suites.

Not a test module. `cover_html` writes a cover page in SEC's own markup (compare
``fixtures/share_classes/UPS.htm``, a genuine one); `install` puts a real `CompanySharesService`
on these stand-ins behind `get_company_shares_service`, so every reader in the app uses it.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.config import settings
from app.services import company_shares_service as css

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "share_classes"
NOW = datetime(2026, 12, 23, 20, tzinfo=timezone.utc)

CLASS_A = ("Class A common stock", "us-gaap_CommonClassAMember")
CLASS_B = ("Class B common stock", "us-gaap_CommonClassBMember")


def genuine_page(symbol: str) -> str:
    return (FIXTURES / f"{symbol}.htm").read_text(encoding="utf-8")


def recorded(name: str = "recorded_2026_12_23") -> Dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _row(definition: str, label: str, cells: Sequence[str]) -> str:
    link = (f"<a class=\"a\" href=\"javascript:void(0);\" onclick=\"Show.showAR( this, "
            f"'defref_{definition}', window );\">{escape(label)}</a>")
    values = "".join(
        f'<td class="{"nump" if c else "text"}">{escape(c) or "&#160;"}<span></span>\n</td>\n'
        for c in cells)
    return f'<tr class="re">\n<td class="pl" valign="top">{link}</td>\n{values}</tr>\n'


def cover_html(
    classes: Sequence[Tuple[Any, ...]],
    *,
    symbol: Optional[str] = None,
    security: Optional[str] = None,
    dates: Sequence[str] = ("Sep. 30, 2026", "Oct. 15, 2026"),
    title: str = "Cover - shares",
    axis: str = "us-gaap_StatementClassOfStockAxis",
) -> str:
    """``classes``: ((label, member), count[, ticker]); a label of None is the company itself.
    A count is a number, or the exact text to print; it goes in the last column. ``security`` and
    ``symbol`` stand above every class: how a company with one listed class names it (UPS.htm)."""
    blank = [""] * (len(dates) - 1)
    body = _row("dei_DocumentType", "Document Type", ["10-Q", *blank])
    if security:
        body += _row("dei_Security12bTitle", "Title of 12(b) Security", [security, *blank])
    if symbol:
        body += _row("dei_TradingSymbol", "Trading Symbol", [symbol, *blank])
    for (label, member), count, *ticker in classes:
        if label is not None:
            body += _row(f"{axis}={member}", label, ["", *blank])
        if ticker and ticker[0]:
            body += _row("dei_TradingSymbol", "Trading Symbol", [ticker[0], *blank])
        text = count if isinstance(count, str) else f"{count:,.0f}"
        body += _row("dei_EntityCommonStockSharesOutstanding",
                     "Entity Common Stock, Shares Outstanding", [*blank, text])
    heads = "".join(f'<th class="th"><div>{d}</div></th>\n' for d in dates)
    return (f'<html><body><table class="report" border="0" id="id2">\n<tr>\n'
            f'<th class="tl" rowspan="2"><div><strong>{title}<br></strong></div></th>\n'
            f'<th class="th">9 Months Ended</th>\n</tr>\n<tr>\n{heads}</tr>\n{body}</table>'
            f'<div class="report">hidden definitions</div></body></html>')


def two_classes(a: float, b: float, *, symbol: str = "TWO", **kwargs: Any) -> str:
    return cover_html([(CLASS_A, a), (CLASS_B, b)], symbol=symbol, **kwargs)


def one_class(shares: float, *, symbol: str = "ONE", **kwargs: Any) -> str:
    return cover_html([((None, ""), shares)], symbol=symbol, **kwargs)


class FakeSec:
    """`SECEdgarClient`'s three reads. ``pages``: the answer per accession, newest filing first; a
    raised one is an exception. ``report``: the newest filing's own document (``report.htm``).
    ``gate``: an event every read waits for."""

    def __init__(self, *pages: Any, form: str = "10-Q", history: Sequence[Tuple[str, float]] = (),
                 filed: str = "2026-11-05", fail: Optional[BaseException] = None,
                 gate: Optional[asyncio.Event] = None, report: Any = None) -> None:
        self.pages, self.form, self.history, self.filed = list(pages), form, history, filed
        self.fail, self.gate, self.report = fail, gate, report
        self.calls: List[Tuple[str, ...]] = []

    async def _answer(self, *call: str) -> None:
        self.calls.append(call)
        if self.gate is not None:
            await self.gate.wait()
        if self.fail is not None:
            raise self.fail

    async def get_submissions(self, cik: str) -> Dict[str, Any]:
        await self._answer("submissions", cik)
        # A press release is newer than every quarterly report, as it nearly always is.
        accessions = ["0009999999-26-000900"] + [
            f"0009999999-26-0001{i:02d}" for i in range(len(self.pages))]
        return {"filings": {"recent": {
            "accessionNumber": accessions,
            "form": ["8-K"] + [self.form] * len(self.pages),
            "primaryDocument": ["news.htm"] + ["report.htm"] * len(self.pages),
            "filingDate": ["2026-12-01"] + [
                (datetime.fromisoformat(self.filed) - timedelta(days=90 * i)).date().isoformat()
                for i in range(len(self.pages))],
        }}}

    async def get_filing_document(
        self, cik: str, accession: str, document: str, *, max_bytes: Optional[int] = None,
        start_only: bool = False,
    ) -> Optional[str]:
        # A cover page is small and read whole, a report can have any length.
        assert start_only is (document != "R1.htm") and (max_bytes is None) is start_only
        await self._answer("report" if start_only else "page", cik, accession, document)
        page = self.report if start_only else self.pages[int(accession[-2:])]
        if isinstance(page, BaseException):
            raise page
        return page

    async def get_company_concept(
        self, cik: str, tag: str, *, taxonomy: str = "us-gaap",
    ) -> Dict[str, Any]:
        await self._answer("history", cik, tag, taxonomy)
        return {"units": {"shares": [
            {"end": day, "val": count, "form": "10-Q"} for day, count in self.history]}}

    def kinds(self) -> List[str]:
        return [call[0] for call in self.calls]


class FakeTable:
    """`share_class_cache` behind the Supabase client's chained calls, filters honoured."""

    def __init__(self, rows: Sequence[Dict[str, Any]] = (), *, fail: bool = False) -> None:
        self.rows: Dict[str, Dict[str, Any]] = {r["symbol"]: dict(r) for r in rows}
        self.fail = fail
        self.reads = 0

    def table(self, name: str) -> "_Query":
        assert name == "share_class_cache"
        return _Query(self)


class _Query:
    def __init__(self, table: FakeTable) -> None:
        self._table = table
        self._row: Optional[Dict[str, Any]] = None
        self._tests: List[Any] = []
        self._order = ""
        self._range = (0, 999)

    def upsert(self, row: Dict[str, Any], *, on_conflict: str) -> "_Query":
        assert on_conflict == "symbol"
        self._row = json.loads(json.dumps(row, allow_nan=False))
        return self

    def select(self, columns: str) -> "_Query":
        return self

    def eq(self, key: str, value: Any) -> "_Query":
        self._tests.append(lambda r: r[key] == value)
        return self

    def gte(self, key: str, value: Any) -> "_Query":
        self._tests.append(lambda r: r[key] >= value)
        return self

    def order(self, key: str) -> "_Query":
        self._order = key
        return self

    def range(self, first: int, last: int) -> "_Query":
        self._range = (first, last)
        return self

    def execute(self) -> Any:
        if self._table.fail:
            raise RuntimeError("relation \"public.share_class_cache\" does not exist")
        if self._row is not None:
            self._table.rows[self._row["symbol"]] = self._row
            return type("Answer", (), {"data": [self._row]})
        self._table.reads += 1
        rows = [r for r in self._table.rows.values() if all(test(r) for test in self._tests)]
        rows.sort(key=lambda r: r[self._order])
        first, last = self._range
        # PostgREST's own cap: a bigger range still answers 1,000 rows.
        return type("Answer", (), {"data": rows[first: min(last, first + 999) + 1]})


class FakePrices:
    """What the service asks the price service for: another ticker's price."""

    def __init__(self, **cached: float) -> None:
        self.cached = cached
        self.live: Dict[str, float] = {}
        self.asked: List[Tuple[str, ...]] = []

    def cached_price(self, symbol: str) -> Optional[float]:
        return self.cached.get(symbol)

    async def get_quotes(self, symbols: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        self.asked.append(tuple(symbols))
        return {s: {"symbol": s, "price": self.live[s]} for s in symbols if s in self.live}


class FakeFmp:
    """The one FMP read of the share count service: the newest quarterly statement."""

    def __init__(self, rows: Any = (), *, fail: Optional[BaseException] = None) -> None:
        self.rows, self.fail = rows, fail
        self.asked: List[Tuple[Any, ...]] = []

    async def get_income_statement(
        self, symbol: str, period: str = "annual", limit: int = 5,
    ) -> Any:
        self.asked.append((symbol, period, limit))
        if self.fail is not None:
            raise self.fail
        return self.rows


#: A share price without a split: (day, close as traded, close on today's share count).
NO_SPLIT = tuple((f"{year}-{month:02d}-15", 100.0, 100.0)
                 for year in (2025, 2026) for month in range(1, 13))


class FakeActions:
    """The corporate actions service's price history. ``closes`` None: it could not be read."""

    def __init__(self, closes: Any = NO_SPLIT) -> None:
        self.closes = closes
        self.asked: List[Tuple[str, str, str]] = []

    async def get_daily_basis_or_none(self, symbol: str, from_date: str, to_date: str) -> Any:
        self.asked.append((symbol, from_date, to_date))
        return None if self.closes is None else list(self.closes)


class Clock:
    """The service's wall clock, moved by hand."""

    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def install(
    monkeypatch: Any, *pages: Any, sec: Optional[FakeSec] = None,
    table: Optional[FakeTable] = None, prices: Optional[FakePrices] = None,
    clock: Optional[Clock] = None, fmp: Optional[FakeFmp] = None,
    actions: Optional[FakeActions] = None, **sec_kwargs: Any,
) -> css.CompanySharesService:
    """A real service on stand-ins, switched on, behind `get_company_shares_service`."""
    monkeypatch.setattr(settings, "SEC_EDGAR_USER_AGENT", "test-agent test@example.com")
    monkeypatch.setattr(css, "_utcnow", clock or Clock())
    service = css.CompanySharesService(
        client=sec or FakeSec(*pages, **sec_kwargs),
        supabase=table if table is not None else FakeTable(),
        prices=prices or FakePrices(),
        fmp=fmp or FakeFmp(),
        corporate_actions=actions or FakeActions(),
    )
    monkeypatch.setattr(css, "_service", service)
    return service


def statement(count: float, end: str = "2026-09-30", **fields: Any) -> List[Dict[str, Any]]:
    return [{"date": end, "weightedAverageShsOut": count, **fields}]


async def settled_writes(service: css.CompanySharesService) -> None:
    while service._pending_writes:
        await asyncio.gather(*service._pending_writes, return_exceptions=True)
        await asyncio.sleep(0)
