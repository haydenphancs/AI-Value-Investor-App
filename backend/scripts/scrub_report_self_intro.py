"""One-off repair: drop a leading "Yes, I'm Cay AI, an AI system by Caydex." from stored reports.

Why (2026-12-07): the identity rule rides in every persona system prompt, and the model sometimes
answered it unasked at the start of a report narrative (RKLB's Future Forecast Insight opened with
it). New reports are fixed in `narrative_prompts._post_process` (`_strip_self_intro`). This script
applies the SAME strip to reports already stored:

  - `research_reports.ticker_report_data` (completed rows) and `research_reports.executive_summary`
  - `ticker_report_cache.ticker_report_data`

Every string anywhere inside a report is checked, but only an OPENING self-introduction is changed
(the same regex as new reports). A string that was NOTHING but an introduction is left as it is
and listed, never blanked. A PDF already rendered is not regenerated.

Each write is fenced: a `research_reports` row only while its `completed_at` is unchanged, a cache
row only while its `cached_at` is unchanged. A row rewritten meanwhile is skipped, not overwritten.

Usage (from backend/, with backend/.env sourced):
    ./venv/bin/python scripts/scrub_report_self_intro.py            # dry run: counts + samples
    ./venv/bin/python scripts/scrub_report_self_intro.py --apply    # write the changes
"""

from __future__ import annotations

import argparse
import copy
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.agents.narrative_prompts import _SELF_INTRO, _strip_self_intro  # noqa: E402

logger = logging.getLogger("scrub_report_self_intro")

PAGE = 100


def scrub(node: Any, path: str = "") -> Tuple[Any, List[Tuple[str, str, str]], List[str]]:
    """Return (scrubbed copy, [(path, before, after)], [paths left because intro-only])."""
    changes: List[Tuple[str, str, str]] = []
    intro_only: List[str] = []

    def walk(value: Any, where: str) -> Any:
        if isinstance(value, str):
            if not _SELF_INTRO.match(value):
                return value
            after = _strip_self_intro(value)
            if not after.strip():
                intro_only.append(where)
                return value
            changes.append((where, value, after))
            return after
        if isinstance(value, dict):
            return {k: walk(v, f"{where}.{k}" if where else str(k)) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v, f"{where}[{i}]") for i, v in enumerate(value)]
        return value

    return walk(copy.deepcopy(node), path), changes, intro_only


def _pages(sb: Any, table: str, columns: str, order: str, completed_only: bool):
    start = 0
    while True:
        q = sb.table(table).select(columns)
        if completed_only:
            q = q.eq("status", "completed")
        rows = q.order(order).range(start, start + PAGE - 1).execute().data or []
        yield from rows
        if len(rows) < PAGE:
            return
        start += PAGE


def run(apply: bool) -> int:
    from app.database import get_supabase

    sb = get_supabase()
    stats: Dict[str, int] = {"rows_scanned": 0, "rows_changed": 0, "strings_changed": 0,
                             "written": 0, "skipped_moved": 0, "write_failed": 0,
                             "intro_only_left": 0, "with_pdf": 0}
    samples: List[str] = []

    def report(label: str, changes, intro_only) -> None:
        stats["strings_changed"] += len(changes)
        stats["intro_only_left"] += len(intro_only)
        for where in intro_only:
            logger.warning(f"{label} {where}: text is ONLY an introduction — left as is")
        for where, before, after in changes:
            if len(samples) < 200:
                samples.append(f"{label} {where}\n    before: {before[:110]!r}\n    after:  {after[:110]!r}")

    # ── research_reports ────────────────────────────────────────────────────
    for row in _pages(sb, "research_reports",
                      "id,ticker,investor_persona,completed_at,executive_summary,ticker_report_data,pdf_path",
                      "created_at", completed_only=True):
        stats["rows_scanned"] += 1
        label = f"research_reports {row['id']} {row.get('ticker')}/{row.get('investor_persona')}"
        new_data, ch1, io1 = scrub(row.get("ticker_report_data"), "ticker_report_data")
        new_summary, ch2, io2 = scrub(row.get("executive_summary"), "executive_summary")
        report(label, ch1 + ch2, io1 + io2)
        if not (ch1 or ch2):
            continue
        stats["rows_changed"] += 1
        if row.get("pdf_path"):
            stats["with_pdf"] += 1
        if not apply:
            continue
        patch: Dict[str, Any] = {}
        if ch1:
            patch["ticker_report_data"] = new_data
        if ch2:
            patch["executive_summary"] = new_summary
        try:
            q = sb.table("research_reports").update(patch).eq("id", row["id"])
            q = q.eq("completed_at", row["completed_at"]) if row.get("completed_at") else q.is_("completed_at", "null")
            res = q.execute()
            if res.data:
                stats["written"] += 1
            else:
                stats["skipped_moved"] += 1
                logger.warning(f"{label}: row changed since it was read — skipped")
        except Exception as e:
            stats["write_failed"] += 1
            logger.error(f"{label}: write failed — {type(e).__name__}: {e}")

    # ── ticker_report_cache ─────────────────────────────────────────────────
    for row in _pages(sb, "ticker_report_cache", "ticker,persona,cached_at,ticker_report_data",
                      "cached_at", completed_only=False):
        stats["rows_scanned"] += 1
        label = f"ticker_report_cache {row.get('ticker')}/{row.get('persona')}"
        new_data, ch, io = scrub(row.get("ticker_report_data"), "ticker_report_data")
        report(label, ch, io)
        if not ch:
            continue
        stats["rows_changed"] += 1
        if not apply:
            continue
        try:
            res = (sb.table("ticker_report_cache").update({"ticker_report_data": new_data})
                   .eq("ticker", row["ticker"]).eq("persona", row["persona"])
                   .eq("cached_at", row["cached_at"]).execute())
            if res.data:
                stats["written"] += 1
            else:
                stats["skipped_moved"] += 1
                logger.warning(f"{label}: row changed since it was read — skipped")
        except Exception as e:
            stats["write_failed"] += 1
            logger.error(f"{label}: write failed — {type(e).__name__}: {e}")

    print("\nSAMPLES:" if samples else "\nSAMPLES: none")
    for s in samples:
        print("  " + s)
    print(f"\n{'APPLIED' if apply else 'DRY RUN (nothing written)'}: {stats}")
    return 1 if stats["write_failed"] else 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    args = parser.parse_args(argv)
    from app.log_redaction import SecretRedactingFilter

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for handler in logging.getLogger().handlers:
        handler.addFilter(SecretRedactingFilter())
    for noisy in ("httpx", "httpcore", "hpack"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # `_strip_self_intro` warns once per hit for live reports; this script reports hits itself.
    logging.getLogger("app.services.agents.narrative_prompts").setLevel(logging.ERROR)
    return run(apply=args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
