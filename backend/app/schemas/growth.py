"""
Pydantic response schemas for the Growth section.
Matches the SwiftUI GrowthSectionData / GrowthDataPoint structs.
"""

from typing import Dict, List, Optional
from pydantic import BaseModel, Field


class GrowthDataPointSchema(BaseModel):
    period: str                              # "2021" or "Q1'21"
    value: float                             # absolute value (eps or revenue)
    yoy_change_percent: Optional[float] = None  # Year-over-Year growth % (None when prev is 0 or missing)
    sector_average_yoy: Optional[float] = None   # sector peers' median YoY %
    sector_average_qoq: Optional[float] = None   # sector peers' median QoQ % (quarterly only)
    # True on a QUARTERLY point that covers six months (2026-12-21): a half-year filer (BHP)
    # reaches FMP's quarterly statements as "quarters" six months apart. Such a point carries
    # no peer value (the medians are three-month quarters) and no YoY against a three-month
    # row. None everywhere else. Additive: shipped iOS builds ignore the key.
    covers_six_months: Optional[bool] = None


# The series only Ask Cay AI reads (2026-11-14). No chart draws them, so the iOS `/growth` route
# (`response_model_exclude`) and the report's frozen `growth_chart` leave them out (~25 KB raw
# per payload at 16 years + 80 quarters); GrowthService still builds them for the chat tool.
GROWTH_CHAT_ONLY_SERIES: frozenset = frozenset({
    "operating_cash_flow_annual", "operating_cash_flow_quarterly",
    "capital_expenditure_annual", "capital_expenditure_quarterly",
})


class GrowthResponse(BaseModel):
    symbol: str
    # The profile's FMP industry, for the Growth card's `score_excluded_rows`. None on a failed
    # profile leg. Optional: the app does not read it.
    industry: Optional[str] = None
    # The ONE ISO code the charted statement rows are filed in ("TWD"), or None when unknown
    # or mixed (2026-12-21). The figures are as reported, never converted; the app captions a
    # non-USD code. Additive: shipped iOS builds ignore the key.
    reporting_currency: Optional[str] = None
    # 2026-12-22: True when the charted rows are in TWO currencies (a company that changed its
    # reporting currency; `reporting_currency` is then None): the app captions "Figures in two
    # currencies", never one code, and chat never names one currency for every year. False:
    # one code, or none. None: a payload or a frozen report built before the field.
    currency_mixed: Optional[bool] = None
    eps_annual: List[GrowthDataPointSchema]
    eps_quarterly: List[GrowthDataPointSchema]
    revenue_annual: List[GrowthDataPointSchema]
    revenue_quarterly: List[GrowthDataPointSchema]
    net_income_annual: List[GrowthDataPointSchema] = []
    net_income_quarterly: List[GrowthDataPointSchema] = []
    operating_profit_annual: List[GrowthDataPointSchema] = []
    operating_profit_quarterly: List[GrowthDataPointSchema] = []
    free_cash_flow_annual: List[GrowthDataPointSchema] = []
    free_cash_flow_quarterly: List[GrowthDataPointSchema] = []
    # CHAT-ONLY (2026-11-14, owner decision "Yes, add capex"): Ask Cay AI's financials tool
    # reads them; no chart draws them, they never carry a peer median (`sector_average_yoy`
    # is always None) and have no `peer_group_levels` key. Capital expenditure is the cash
    # SPENT, a POSITIVE amount (the statement files it negative), so its YoY is the change in
    # spending. Additive: iOS `GrowthResponseDTO` (StockRepository.swift) decodes through
    # explicit CodingKeys and ignores them; the report's frozen `growth_chart` leaves them out.
    operating_cash_flow_annual: List[GrowthDataPointSchema] = Field(default_factory=list)
    operating_cash_flow_quarterly: List[GrowthDataPointSchema] = Field(default_factory=list)
    capital_expenditure_annual: List[GrowthDataPointSchema] = Field(default_factory=list)
    capital_expenditure_quarterly: List[GrowthDataPointSchema] = Field(default_factory=list)
    # Series hidden because they mean nothing for THIS company — "free_cash_flow" and
    # "operating_cash_flow" for a bank, insurer, lender or broker (`score_excluded_rows`), whose
    # cash flows swing with deposits, loans and claims. Empty otherwise. Chat says "not
    # meaningful for this company", never "missing" (owner decision 2026-11-14 "Hide, say why").
    series_not_meaningful: List[str] = Field(default_factory=list)
    # The FMP legs that failed in THIS build ("quarterly_income", "profile", ...). Empty
    # for a complete build. Reflects the value actually served — a Tier-1 hit or an
    # in-flight join reports the degradation of the build it hands out — so a client
    # with its own long-lived cache (iOS StockRepository) can refuse to keep a partial
    # build. Additive: shipped iOS builds ignore the key.
    degraded: List[str] = Field(default_factory=list)
    # When THIS payload was built (ISO-8601, UTC): the 24 h row's `cached_at` for a row the
    # server served from its Supabase tier — including a stale-while-revalidate serve, which
    # can be days old (`services/_stale_while_revalidate.py`) — or the build's own time for a
    # fresh build. Additive and Optional: shipped iOS builds ignore it; a later build stamps
    # its device cache with it instead of trusting the receive time.
    as_of: Optional[str] = None
    # Which peer group each series' dashed line comes from: "industry" | "sector", keyed
    # by series name (eps_annual, revenue_quarterly, ..., fcf_quarterly). Only series
    # whose line is actually drawn carry a key; absent means "no peer line" (iOS then
    # keeps its neutral "Sector" wording). The benchmark lookup falls back industry →
    # sector PER CELL, so one ticker-wide level would mislabel some selections.
    peer_group_levels: Dict[str, str] = Field(default_factory=dict)
