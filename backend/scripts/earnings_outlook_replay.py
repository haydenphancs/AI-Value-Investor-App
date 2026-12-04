"""Replay the Outlook table's reader over real earnings releases. READ-ONLY.

Why (owner 2026-12-03, "Yes, switch + replay"): the guide table (`guidance_rows`, migration 217)
stays behind `EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED` (off) until every row it would show has been
checked against its release. This runs the production reader on each company's newest 8-K Item
2.02 earnings release and on the release before it, exactly as the watcher does (index ->
EX-99.1 -> `_release_text` -> one Gemini call with the production prompt and schema ->
`verify_extraction` -> `outlook_change` / `outlook_payload`), and writes what it found.

It writes NOTHING to the database and sends nothing: SEC reads (public, paced by the shared
client) and Gemini calls (about $0.0085 each, two per company at most) only. Output goes to
`--out` (a folder; created): `replay.json` (one entry per company: the figures, the rows the
table would show with their tags, the rows the model offered and each one's evidence) and one
`<SYM>_<accession>.txt` per release read (the release text the checks read), for a hand check.

Usage (from backend/, with backend/.env holding SEC_EDGAR_USER_AGENT and the Gemini key):
    ./venv/bin/python -m scripts.earnings_outlook_replay --out /path/to/folder
    ./venv/bin/python -m scripts.earnings_outlook_replay --out DIR --tickers CRM,NVDA --days 120
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.log_redaction import SecretRedactingFilter  # noqa: E402

logger = logging.getLogger("earnings_outlook_replay")

#: Companies that print a numeric outlook in their release, plus a few that print none (their
#: answer must be no row at all). Most reported in the season before 2026-12-03.
DEFAULT_TICKERS = (
    "CRM", "NVDA", "SNOW", "WDAY", "ADSK", "INTU", "PANW", "ZS", "MRVL", "OKTA", "HPQ", "AMAT",
    "KLAC", "QCOM", "AMD", "ANET", "CSCO", "NTAP", "DDOG", "NET", "HUBS", "TTD", "ABNB", "TXN",
    "INTC", "AMZN", "META", "LLY", "ABBV", "LOW", "TGT", "WMT", "MCHP", "GE",
    # print no numeric outlook in the release (the check: no row)
    "AAPL", "GOOGL", "JPM",
)


def configure_logging() -> None:
    """INFO to the console, every line scrubbed of secrets, httpx's per-request lines silenced
    (as app/main.py and scripts/recompute_industry_benchmarks.py do)."""
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, SecretRedactingFilter) for f in handler.filters):
            handler.addFilter(SecretRedactingFilter())
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def newest_release(data: Any, today: date, days: int) -> Optional[Any]:
    """The newest 8-K carrying Item 2.02 filed within `days` before `today`, as a
    `ResultsFiling`; None when there is none."""
    from app.services import earnings_filing_service as efs

    recent = ((data or {}).get("filings") or {}).get("recent") or {}
    keys = ("accessionNumber", "filingDate", "form", "items", "primaryDocument",
            "acceptanceDateTime")
    cols = [recent.get(k) or [] for k in keys]
    if len({len(c) for c in cols}) != 1:
        return None
    best = None
    for acc, filed, form, items, doc, accepted in zip(*cols):
        if form != "8-K" or "2.02" not in str(items or ""):
            continue
        try:
            day = date.fromisoformat(str(filed))
        except ValueError:
            continue
        if not (today - timedelta(days=days) <= day <= today):
            continue
        if best is None or day > best.filing_date:
            best = efs.ResultsFiling(accession=str(acc), filing_date=day,
                                     accepted_at=efs._parse_accepted(accepted),
                                     primary_document=str(doc or ""))
    return best


async def read_release(sec: Any, gemini: Any, symbol: str, cik: str, filing: Any, *,
                       out_dir: str, tag: str) -> Dict[str, Any]:
    """One release through the production reader. Returns a JSON-able dict; never raises."""
    from app.config import settings
    from app.integrations.gemini import _is_clean_finish
    from app.services import earnings_filing_service as efs

    acc = filing.accession
    entry: Dict[str, Any] = {"accession": acc, "filing_date": filing.filing_date.isoformat()}
    try:
        index_html = await sec.get_filing_document(cik, acc, f"{acc}-index.htm")
        document = efs.find_ex99_document(index_html)
        if document is None:
            entry["error"] = "no EX-99.1 in the index"
            return entry
        raw = await sec.get_filing_document(cik, acc, document)
        release = efs._release_text(raw or "", document)
        if not release:
            entry["error"] = "empty release"
            return entry
        folder = acc.replace("-", "")
        entry["url"] = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{folder}/"
                        f"{document}")
        path = os.path.join(out_dir, f"{symbol}_{acc}.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(release)
        entry["release_file"] = path
        text = release[:efs._EXTRACT_TEXT_CHARS]
        entry["release_chars"], entry["cut"] = len(release), len(release) > len(text)
        answer = await gemini.generate_json(
            efs.build_prompt(symbol, filing.filing_date, text),
            system_instruction=efs._SYSTEM,
            model_name=settings.EARNINGS_LIVE_EXTRACT_MODEL,
            response_schema=efs.EXTRACTION_SCHEMA,
            thinking_budget=0,
            temperature=0,
            usage_tag=tag,
            cache=False,
        )
        finish = answer.get("finish_reason") if isinstance(answer, dict) else None
        if not _is_clean_finish(finish):
            entry["error"] = f"answer cut (finish={finish})"
            return entry
        parsed = efs.unwrap_json(answer)
        offered = parsed.get("guidance_rows") if isinstance(parsed, dict) else None
        entry["offered_rows"] = offered if isinstance(offered, list) else None
        figures, reasons = efs.verify_extraction(
            parsed, text, accession=acc, accepted_at=filing.accepted_at, url=entry["url"],
            release_text=release, symbol=symbol)
        entry["reasons"] = reasons
        entry["figures"] = None if figures is None else {
            "fiscal_period": figures.fiscal_period, "revenue": figures.revenue,
            "eps_adjusted": figures.eps_adjusted, "eps_gaap": figures.eps_gaap,
            "guidance": figures.guidance,
            "guidance_rows": [asdict(r) for r in figures.guidance_rows or ()],
        }
        entry["_figures"] = figures
    except Exception as e:  # a replay keeps going; the entry says why
        logger.warning("replay sym=%s acc=%s failed (%s: %s)", symbol, acc,
                       type(e).__name__, e, exc_info=True)
        entry["error"] = f"{type(e).__name__}: {e}"
    return entry


async def replay_one(sec: Any, gemini: Any, symbol: str, cik: str, today: date, days: int,
                     out_dir: str) -> Dict[str, Any]:
    from app.services import earnings_filing_service as efs
    from app.services import earnings_live_service as els

    result: Dict[str, Any] = {"symbol": symbol, "cik": cik}
    data = await sec.get_submissions(cik)
    current = newest_release(data, today, days)
    if current is None:
        result["error"] = f"no 8-K Item 2.02 in the last {days} days"
        return result
    now = await read_release(sec, gemini, symbol, cik, current, out_dir=out_dir,
                             tag="earnings_outlook_replay")
    figures = now.pop("_figures", None)
    result["current"] = now
    if figures is None:
        return result
    prior_rows: Tuple[Any, ...] = ()
    prior_acc: Optional[str] = None
    if efs.wants_prior(figures):
        reach = efs.prior_release_max_days(efs.fiscal_quarter_of(figures.fiscal_period))
        prior = efs.find_prior_release(data, current.filing_date, symbol=symbol,
                                       not_accession=current.accession, max_days=reach)
        if prior is None:
            result["prior"] = {"error": f"no results release 45-{reach} days before"}
            prior_acc = efs.PRIOR_ACCESSION_NONE
        else:
            before = await read_release(sec, gemini, symbol, cik, prior, out_dir=out_dir,
                                        tag="earnings_outlook_replay_prior")
            prior_figures = before.pop("_figures", None)
            result["prior"] = before
            if prior_figures is not None:
                prior_rows = tuple(r for r in prior_figures.guidance_rows or () if r.banded)
                prior_acc = prior.accession
    with_prior = replace(figures, prior_guidance_rows=prior_rows, prior_accession=prior_acc)
    eps = els.LiveMetric(estimate=None, actual=figures.eps_adjusted,
                         basis=els.BASIS_ADJUSTED if figures.eps_adjusted is not None else None)
    revenue = els.LiveMetric(estimate=None, actual=figures.revenue)
    result["table"] = els.outlook_payload(symbol, current.filing_date, with_prior, None,
                                          eps=eps, revenue=revenue)
    return result


async def main(args: argparse.Namespace) -> int:
    from app.integrations.gemini import get_gemini_client
    from app.integrations.sec_edgar import get_sec_edgar_client

    os.makedirs(args.out, exist_ok=True)
    sec, gemini = get_sec_edgar_client(), get_gemini_client()
    tickers = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
    table = await sec.get_company_tickers() or {}
    ciks = {str(v.get("ticker", "")).upper(): str(v.get("cik_str", "")).zfill(10)
            for v in table.values() if isinstance(v, dict)}
    today = date.today()
    results: List[Dict[str, Any]] = []
    for symbol in tickers:
        cik = ciks.get(symbol)
        if not cik:
            results.append({"symbol": symbol, "error": "no CIK in SEC's ticker table"})
            continue
        logger.info("replay %s (cik %s)", symbol, cik)
        try:
            results.append(await replay_one(sec, gemini, symbol, cik, today, args.days, args.out))
        except Exception as e:
            logger.warning("replay sym=%s failed (%s: %s)", symbol, type(e).__name__, e,
                           exc_info=True)
            results.append({"symbol": symbol, "error": f"{type(e).__name__}: {e}"})
    path = os.path.join(args.out, "replay.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"ran_on": datetime.now().isoformat(timespec="seconds"), "results": results},
                  fh, indent=2, default=str)
    shown = sum(len(r.get("table") or []) for r in results)
    logger.info("replay done: %d companies, %d table rows, written to %s", len(results), shown,
                path)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Read-only replay of the earnings Outlook table reader over real releases "
                    "(SEC + Gemini reads; nothing written to the database).")
    parser.add_argument("--out", required=True, help="output folder (created)")
    parser.add_argument("--tickers", default=",".join(DEFAULT_TICKERS),
                        help="comma-separated tickers (default: a built-in list of 37)")
    parser.add_argument("--days", type=int, default=100,
                        help="look back this many days for the newest release (default 100)")
    parsed = parser.parse_args()
    configure_logging()
    raise SystemExit(asyncio.run(main(parsed)))
