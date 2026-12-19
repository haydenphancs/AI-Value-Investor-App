"""The sample Portfolio Insights answers for the App Store picture (owner, 2026-12-18).

The companies and amounts are invented; the RESULTS are not typed by hand: they come from the
server's own scoring functions, so the picture shows what the app would really say about this
portfolio. Writes them into StoreScreenshotFixtures.swift between the two markers. No network.

    ./venv/bin/python scripts/store_shot_insights.py
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.schemas.tracking import (  # noqa: E402
    PortfolioHoldingResponse, PortfolioInsightsResponse, PortfolioQualityResponse,
)
from app.services import portfolio_insights_service as service  # noqa: E402

FIXTURES = (Path(__file__).resolve().parents[2]
            / "frontend/ios/ios/Core/Utilities/StoreScreenshotFixtures.swift")
BEGIN = "    // BEGIN GENERATED (backend/scripts/store_shot_insights.py)\n"
END = "    // END GENERATED\n"
NOW = "@NOW@"  # the app puts the moment of the capture here

# ticker, name, sector, dollars, market cap, then the five 1-5 Snapshot ratings in
# RADAR_AXES order; chosen so Growth reads High and Price Soft (owner, 2026-12-19). Every ticker is on the checked fictional list in
# tests/test_ios_store_screenshot_mode_debug_only.py.
HOLDINGS = [
    ("NRWD", "Northwind Robotics", "Technology", 9_200, 2.84e11, (4, 5, 2, 4, 3)),
    ("BRVX", "Brivex Biotech", "Healthcare", 6_100, 4.1e10, (3, 5, 2, 4, 4)),
    ("KLRO", "Kalero Foods", "Consumer Defensive", 5_400, 6.2e10, (4, 4, 3, 4, 3)),
    ("SKVR", "Skyvera Aerospace", "Industrials", 4_800, 8.8e10, (4, 5, 2, 3, 3)),
    ("BLNX", "Bellnex Telecom", "Communication Services", 3_600, 2.9e10, (3, 4, 3, 3, 2)),
    ("DRVA", "Dravia Materials", "Basic Materials", 2_900, 7.4e9, (3, 4, 2, 4, 3)),
    ("GLNT", "Glennet Retail", "Consumer Cyclical", 2_300, 5.1e9, (3, 4, 2, 3, 4)),
]


def answers() -> tuple:
    """(insights, quality), each validated against the schema the endpoint answers with."""
    rows = [PortfolioHoldingResponse(id=t, ticker=t, company_name=n, market_value=v, sector=s,
                                     market_cap=cap) for t, n, s, v, cap, _ in HOLDINGS]
    total = sum(r.market_value for r in rows)
    read = service._PortfolioRead(holdings=rows, statuses={r.ticker: service.STATUS_SCORED for r in rows})
    insights = service.PortfolioInsightsService._with_statuses(
        service.score_holdings(rows, funds={}), read, {})
    ratings = {(key, t): marks[i] for t, *_, marks in HOLDINGS
               for i, (key, _label) in enumerate(service.RADAR_AXES)}
    axes, rated = service._radar_axes([(r.ticker, r.market_value / total) for r in rows], ratings)
    quality = PortfolioQualityResponse(
        computed_at=NOW, considered=len(rows), scored=len(rows), considered_value_pct=100.0,
        dimensions=[], axes=axes, radar_rated_value_pct=rated)
    body = insights.model_dump(mode="json", exclude_none=True) | {"computed_at": NOW}
    body.pop("look_through", None)  # no fund in this portfolio
    PortfolioInsightsResponse.model_validate(body)
    return body, quality.model_dump(mode="json")


def block() -> str:
    insights, quality = answers()
    out = [BEGIN, "    static let insightsHoldings: [StoreShotHolding] = [\n"]
    for i, (t, name, sector, dollars, cap, _) in enumerate(HOLDINGS):
        out.append(f'        StoreShotHolding(symbol: "{t}", name: "{name}", price: {42.0 + 17.5 * i}, '
                   f'changePercent: {round(0.9 - 0.2 * i, 2)},\n'
                   f'                         marketCap: {cap:.3g}, sector: "{sector}", value: {float(dollars)}),\n')
    out.append("    ]\n")
    for name, body in (("insightsAnswer", insights), ("qualityAnswer", quality)):
        out.append(f'    private static let {name}: String = #"{json.dumps(body, separators=(",", ":"))}"#\n')
    return "".join(out) + END


def main() -> None:
    source = FIXTURES.read_text(encoding="utf-8")
    new, count = re.subn(re.escape(BEGIN) + ".*?" + re.escape(END), lambda _: block(), source, flags=re.S)
    if count != 1:
        raise SystemExit("markers not found exactly once")
    FIXTURES.write_text(new, encoding="utf-8")
    body, _ = answers()
    print(f"score {body['score']} · {body['message']} · {body['sector_count']} sectors")


if __name__ == "__main__":
    main()
