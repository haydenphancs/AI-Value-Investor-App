"""Plan money-story sample videos from figures the app already has. Reads only; posts nothing, spends nothing.

    cd backend && PYTHONPATH=. ./venv/bin/python scripts/marketing_story_samples.py <plan.json> [--count 10] [--skip COST,MCD]
    cd backend && HF_HUB_OFFLINE=1 PYTHONPATH=. ./venv_marketing/bin/python -m marketing.story_video <plan.json> <logos> <out>

One read of `revenue_breakdown_cache` (no FMP, no AI). Two steps because the voice lives in the worker's environment.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

NAMES = {
    "AAPL": "Apple", "MSFT": "Microsoft", "AMZN": "Amazon", "GOOGL": "Alphabet", "META": "Meta", "NVDA": "NVIDIA",
    "COST": "Costco", "WMT": "Walmart", "KO": "Coca-Cola", "PEP": "PepsiCo", "MCD": "McDonald's", "NKE": "Nike",
    "SBUX": "Starbucks", "DIS": "Disney", "NFLX": "Netflix", "PG": "Procter & Gamble", "TSLA": "Tesla",
    "HD": "Home Depot", "TGT": "Target",
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("plan", type=Path)
    ap.add_argument("--count", type=int, default=10)
    ap.add_argument("--max-uses", type=int, default=2, help="videos one company may appear in")
    ap.add_argument("--skip", default="", help="comma-separated symbols shown lately")
    a = ap.parse_args()
    logging.disable(logging.CRITICAL)      # no request line, no key, ever reaches the terminal
    from app.database import get_supabase
    from app.services.marketing import money_stories as M
    from app.services.marketing.company_news_rules import MONEY_MAP_SEED

    rows = (get_supabase().table("revenue_breakdown_cache").select("ticker,response_json")
            .in_("ticker", list(MONEY_MAP_SEED)).execute().data) or []
    facts = []
    for r in rows:
        bd = r.get("response_json")
        bd = json.loads(bd) if isinstance(bd, str) else bd
        got = M.from_breakdown(r["ticker"], NAMES.get(r["ticker"], r["ticker"].title()), bd or {})
        if isinstance(got, M.CompanyMoney):
            facts.append(got)
        else:
            print(f"skip {r['ticker']}: {got.reason}")
    stories, refused = M.rank(facts, used={x for x in a.skip.split(",") if x})
    for x in refused:
        print(f"skip {x.symbols[0]}: {x.reason}")
    picked = M.line_up(stories, a.count, max_uses=a.max_uses)
    a.plan.write_text(json.dumps([s.spec for s in picked], ensure_ascii=False, indent=1))
    for i, s in enumerate(picked, 1):
        print(f"{i:2d}. {s.score:5.1f} {s.kind:10s} {' / '.join(s.symbols)}: {s.spec['lines'][0]['text']}")
    return 0 if len(picked) == a.count else 1


if __name__ == "__main__":
    sys.exit(main())
