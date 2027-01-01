"""
Pydantic schemas for the Holders endpoint.

JSON keys use snake_case (matching the codebase convention).
Swift Codable DTOs map snake_case → camelCase via CodingKeys.
"""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


# ── Shareholder Breakdown ────────────────────────────────────────

class InstitutionalHolderSchema(BaseModel):
    """Individual institutional holder (legacy top holders list)."""
    name: str
    shares_held: float = Field(0.0)
    percent_ownership: float = Field(0.0)
    change_percent: Optional[float] = None


class TopInstitutionSchema(BaseModel):
    """Top institutional owner for the Top 10 sheet."""
    rank: int
    name: str
    category: str = "Asset Management"
    value_in_billions: float = Field(0.0)
    percent_ownership: float = Field(0.0)


class TopInsiderSchema(BaseModel):
    """Top insider owner for the Top 10 sheet."""
    rank: int
    name: str
    title: str = "Officer"
    value_in_millions: float = Field(0.0)
    percent_ownership: float = Field(0.0)


class Top10OwnersSchema(BaseModel):
    """Combined top 10 institutions and insiders."""
    institutions: List[TopInstitutionSchema] = []
    insiders: List[TopInsiderSchema] = []


class ShareholderBreakdownSchema(BaseModel):
    """Ownership distribution pie chart data."""
    insiders_percent: float = Field(0.0)
    institutions_percent: float = Field(0.0)
    public_other_percent: float = Field(0.0)
    # An implausible 13F aggregate (>100%, or >100% beside a near-zero insider block —
    # AAPL read 100.0% / Public 0.0% on 2026-09-03) is UNKNOWN, not clamped. The floats
    # above stay non-Optional because shipped builds decode a plain Double; this is the
    # `pe_known` companion-flag pattern: `institutions_unknown=True` ⇒ the two floats are
    # 0.0 placeholders and iOS renders "—". `institutions_source` names which rung of
    # the fallback chain produced the figure (summary / recomputed / last_quarter /
    # top_holders_sum / unknown) so a wrong number can be traced from the payload.
    institutions_unknown: bool = False
    institutions_source: Optional[str] = None
    # (2026-12-21) The insider stake had nothing to read: no shares-float row (empty, or a fetch
    # that failed), or since 2026-12-31 one that cannot be right (`free_float`, NuScale's old
    # count). `insiders_percent` 0.0 is then a PLACEHOLDER, not "no insider stake". Additive, with
    # a default (never required on the wire): apps after 1.05 and the Overview's ownership card
    # print "—" for it, 1.05 prints the 0.0.
    insiders_unknown: bool = False
    top_holders: List[InstitutionalHolderSchema] = []
    top_10_owners: Top10OwnersSchema = Top10OwnersSchema()


# ── Smart Money Flow (placeholder for now) ───────────────────────

class DailyPricePointSchema(BaseModel):
    """Daily stock price for detailed smart money price chart."""
    date: str
    price: float = 0.0


class StockPriceDataPointSchema(BaseModel):
    """Monthly stock price for smart money chart."""
    month: str
    price: float = 0.0


class SmartMoneyFlowDataPointSchema(BaseModel):
    """Buy/sell volume per period (monthly for insider/congress, quarterly for hedge funds).

    A hedge-fund quarter carries its NET on one side and 0 on the other (2026-12-28): 13F shows
    positions at the quarter's end, never what was bought and sold in between."""
    month: str  # "MM/YYYY" for monthly, "Q1\n'24" for quarterly
    buy_volume: float = Field(0.0)
    sell_volume: float = Field(0.0)
    has_activity: bool = True
    # Real 13F signal for the hedge-fund (Institutions) chart: the net share
    # change and the real counts of institutions that added vs trimmed. These
    # come straight from the positions-summary (no estimation). Optional so the
    # insider/congress tabs — which don't populate them — still validate, and so
    # legacy persisted reports decode. No counts in a quarter with a stock split: every
    # holder's share number multiplied, so nearly all of them read as "added".
    net_flow: Optional[float] = None
    buyers_count: Optional[int] = None
    sellers_count: Optional[int] = None


class SmartMoneyFlowSummarySchema(BaseModel):
    """Summary of smart money activity.

    `total_*` are in the BARS' unit — millions of SHARES for the Insider and Institutions
    tabs, dollars for Congress (the STOCK Act discloses ranges, never share counts).

    `*_usd_millions` are populated for the INSIDER tab only and are the VERDICT: the
    badge's value, sign and colour, and `is_positive`, all derive from the dollar net so
    this card cannot contradict `TickerReportView`, whose `_build_insider_sections` has
    always judged insider sentiment on net dollar value. The bars stay share-denominated
    because Form 4 reports exact share counts and a row with no price would silently
    vanish from a dollar chart.

    Optional with a `None` default so an older client simply ignores them and keeps the
    previous share-denominated badge — no forced app update.
    """
    total_net_flow: float = Field(0.0)
    total_buy: float = Field(0.0)
    total_sell: float = Field(0.0)
    is_positive: bool = True
    period_description: str = "12-Month"
    net_flow_usd_millions: Optional[float] = None
    total_buy_usd_millions: Optional[float] = None
    total_sell_usd_millions: Optional[float] = None
    # True when a dollar total above includes a trade valued at its close because the filing
    # showed no price: a reader marks it "~", never a filed figure. Optional, as above.
    usd_estimated: Optional[bool] = None


class SmartMoneyDataSchema(BaseModel):
    """Complete smart money data for one tab (Insider / Institutions / Congress).

    NAMING: the "Institutions" tab carries FMP 13F "hedge fund" data — the code
    says "hedge fund", the iOS label is "Institutions" (SmartMoneyTab.hedgeFunds).
    """
    tab: str
    price_data: List[StockPriceDataPointSchema] = []
    daily_prices: List[DailyPricePointSchema] = []
    flow_data: List[SmartMoneyFlowDataPointSchema] = []
    summary: SmartMoneyFlowSummarySchema = SmartMoneyFlowSummarySchema()
    # True when this tab's source fetch FAILED for this build (only the Insider tab sets
    # it, 2026-10-03): the zero bars are a placeholder, not "no activity". Optional, so
    # older builds and cached rows decode it as absent.
    unavailable: Optional[bool] = None


# ── Recent Activities ────────────────────────────────────────────

class RecentActivitiesFlowSummarySchema(BaseModel):
    """Summary of institutional flow for a quarter.

    `in_flow` / `out_flow` are what app versions up to 1.05 draw. Over all filers only the net is
    known, so one of the two carries it and the other is 0. The current app reads the fields
    below them; all are Optional or defaulted (2026-12-28)."""
    period_description: str = ""
    quarter_description: str = ""
    in_flow_in_billions: float = Field(0.0)
    out_flow_in_billions: float = Field(0.0)
    # Net change in shares held over the quarter, at the quarter-end price. None = not known.
    net_flow_in_billions: Optional[float] = None
    # Institutions that opened or added to a position / that trimmed or closed one. None =
    # not known (no counts, or a stock split in the quarter made them meaningless).
    institutions_added: Optional[int] = None
    institutions_trimmed: Optional[int] = None
    # The total over all filers could not be read: the figures above add up only the
    # institutions of `institutional_activities`.
    listed_holders_only: bool = False


class InstitutionalActivitySchema(BaseModel):
    """A single recent institutional trading activity."""
    institution_name: str
    category: str = "Asset Management"
    date: str  # ISO date string "yyyy-MM-dd"
    change_in_millions: float = Field(0.0)
    change_percent: float = Field(0.0)
    total_held_in_billions: float = Field(0.0)
    # True when this is a brand-new position (prev quarter held 0). FMP reports
    # such rows as "+100%", which reads like "doubled" — the iOS side renders
    # this flag as "New" instead.
    is_new_position: bool = False


class InsiderActivitySummarySchema(BaseModel):
    """Summary of insider trading activity."""
    period_description: str = "Last 12 Months"
    informative_buys_in_millions: float = Field(0.0)
    informative_sells_in_millions: float = Field(0.0)
    num_buyers: int = 0
    num_sellers: int = 0


class InsiderActivitySchema(BaseModel):
    """A single recent insider trading activity."""
    name: str
    title: str = "Officer"
    date: str  # ISO date string "yyyy-MM-dd"
    change_in_millions: float = Field(0.0)
    transaction_type: str = "Uninformative Sell"
    price_at_transaction: float = Field(0.0)
    # True when the price is the trade-date close because the filing showed none. Optional.
    price_estimated: Optional[bool] = None
    # The day it was filed, for the totals after a split (`restated_share_count`). Never sent.
    filed: Optional[str] = Field(default=None, exclude=True)


class InsiderActivitiesDataSchema(BaseModel):
    """Insider activities with summary."""
    summary: InsiderActivitySummarySchema = InsiderActivitySummarySchema()
    activities: List[InsiderActivitySchema] = []
    # True when the insider fetch FAILED for this build: an empty list is then not "no
    # insider transactions" (iOS says the trades couldn't be loaded). Optional.
    unavailable: Optional[bool] = None


class CongressActivitySummarySchema(BaseModel):
    """Summary of congressional trading activity."""
    period_description: str = "Last 12 Months"
    total_buys_in_millions: float = Field(0.0)
    total_sells_in_millions: float = Field(0.0)
    num_buyers: int = 0
    num_sellers: int = 0
    # The first trade day these totals count ("yyyy-MM-dd", inclusive). The ticker report lists
    # the rows behind the totals from a payload that can be a day old, so it filters on THIS day
    # and never on its own clock. Additive and Optional (2026-12-27): shipped iOS builds ignore
    # it; None = a payload built before the field, whose totals counted whole calendar months.
    window_start: Optional[str] = None


class CongressActivitySchema(BaseModel):
    """A single recent congressional trading activity."""
    name: str                                      # "Pelosi, Nancy"
    role: str = "Representative"                   # "Senator (KY)" or "Representative (TX-11)"
    date: str                                      # ISO date string "yyyy-MM-dd"
    change_in_millions: float = Field(0.0)         # midpoint of range, signed
    amount_range: str = ""                         # raw range "$1,001 - $15,000"
    # The range's maximum in millions, for the apps' "By Value" order ONLY: a trade older than
    # the summary's window carries a millionth of it, so the counted trades come first
    # (`HoldersService._after_the_counted`). Show `amount_range`, never this.
    amount_range_max_millions: float = Field(0.0)
    owner: str = "Self"                            # "Self", "Spouse", "Joint"
    transaction_type: str = "Purchase"             # "Purchase" or "Sale"
    price_at_transaction: float = Field(0.0)
    # When the report was FILED (a periodic transaction report may come up to 45 days after
    # the trade `date`). Additive and Optional (2026-10-08): shipped builds ignore the key;
    # Ask Cay AI's ownership tool states it ("disclosed on …").
    disclosure_date: Optional[str] = None


class CongressActivitiesDataSchema(BaseModel):
    """Congress activities with summary."""
    summary: CongressActivitySummarySchema = CongressActivitySummarySchema()
    activities: List[CongressActivitySchema] = []


class RecentActivitiesSchema(BaseModel):
    """Combined recent activities data."""
    institutional_flow_summary: RecentActivitiesFlowSummarySchema = (
        RecentActivitiesFlowSummarySchema()
    )
    institutional_activities: List[InstitutionalActivitySchema] = []
    insider_activities: InsiderActivitiesDataSchema = InsiderActivitiesDataSchema()
    congress_activities: CongressActivitiesDataSchema = CongressActivitiesDataSchema()


# ── Chat-only ownership detail (never on the wire) ──────────────
#
# Ask Cay AI's `check_ownership_filings` tool (2026-10-05) reads these from the Holders build:
# what each insider HOLDS after their latest Form 4 transactions (`_insider_holdings`), and
# which 13F quarter the institutional figures describe. iOS decodes none of it — the field
# that carries it is excluded from serialization (see `HoldersResponse.ownership_detail`).


class InsiderHoldingSchema(BaseModel):
    """One reported balance: the shares held right AFTER a Form 4 transaction."""
    security: str = "Shares"                      # the filing's line, e.g. "Class A Common Stock"
    held: str = "direct"                          # "direct" | "indirect" (a trust, family, entity)
    shares: Optional[float] = None                # None ⇔ ambiguous: see `possible_shares`
    possible_shares: Optional[List[float]] = None  # the same-day balances the day may have ended on
    as_of: str = ""                               # the transaction date that produced the balance
    filed: Optional[str] = None
    # The filing's market price over that day's split-adjusted close, None without one: whether a
    # balance filed after a split counts old or new shares (`restated_share_count`).
    price_to_close: Optional[float] = None
    # A balance last reported before the line's newest indirect transaction: a separate
    # holding that has not traded since, OR an older figure for a listed one. Never summed.
    reported_earlier: bool = False
    # A later transaction (this date) on the line reported no usable balance.
    changed_after: Optional[str] = None
    # Set (≥ 2) when that many lines that day ended on exactly this balance and nothing shows
    # they are separate holdings: one entry, which may stand for more than one holding of
    # this size (review F2, 2026-10-07).
    same_balance_lines: Optional[int] = None


class InsiderTradeSchema(BaseModel):
    """The person's newest day of transactions, one entry per (code, direction)."""
    transaction_type: str = ""                    # FMP code, e.g. "S-Sale", "M-Exempt"
    acquired: Optional[bool] = None
    shares: Optional[float] = None
    average_price: Optional[float] = None


class InsiderOwnerSchema(BaseModel):
    name: str
    role: str = "Insider"
    # The filing's raw role string ("director, officer: VP Sales"), for the one insider roster
    # (`roster_from_holdings`, 2026-10-08). Optional: chat never prints it.
    type_of_owner: Optional[str] = None
    latest_transaction_date: str = ""
    latest_filing_date: Optional[str] = None
    latest_trades: List[InsiderTradeSchema] = []
    holdings: List[InsiderHoldingSchema] = []
    # Entries a line's cap left out: indirect holdings, direct lots, earlier direct figures.
    holdings_not_shown: int = 0


class InsiderHoldingsSchema(BaseModel):
    # False when the insider fetch lost pages: the balances shown are the newest in what
    # arrived (a person's newest rows come first), but people may be missing.
    complete: bool = True
    # The oldest filing date among the rows read: a holding with no reported transaction
    # since then is not visible here.
    covers_filings_since: Optional[str] = None
    insiders: List[InsiderOwnerSchema] = []
    insiders_not_shown: int = 0
    # Everyone left out is NAMED, so a question about them is answered "not loaded", never
    # "no filing of theirs was found" (review finding 7, 2026-10-07).
    insiders_not_shown_names: List[str] = []
    # People whose newest filing (on any of their rows) is over two years older than the
    # newest filing anyone made (most likely no longer insiders) — left out, counted, named.
    inactive_not_shown: int = 0
    inactive_not_shown_names: List[str] = []


class OwnershipDetailSchema(BaseModel):
    # None when the insider rows could not be read (or attributed to this issuer): the chat
    # tool says "unavailable", never "no insider holds anything".
    insider_holdings: Optional[InsiderHoldingsSchema] = None
    # The stock splits found ({"date", "numerator", "denominator"}). The balances above stand as
    # filed: one from before a split is in old shares (`_insider_holdings.in_todays_shares`).
    share_splits: List[Dict[str, Any]] = []
    institutions_quarter: Optional[str] = None    # e.g. "Q2 2026" — the 13F data quarter
    # When the build read the filings (ISO-8601 UTC). The Holders row is cached up to 24 h,
    # so the chat tool states it, and re-reads when a newer filing exists (finding 3).
    built_at: Optional[str] = None
    # The newest filing date among the insider rows read, and the identities of the rows
    # filed on it (`holders_service._insider_row_identity`; empty when there were too many):
    # what `HoldersService.newer_insider_filing` compares a one-page probe against.
    newest_filed: Optional[str] = None
    newest_filed_ids: List[str] = []
    # The ONE float figure the chat tool states (2026-10-08): the shares-float row this build
    # already fetched, which `shareholder_breakdown.insiders_percent` (100 − free float) is
    # computed from too — so the float, the shares outstanding and the insiders' share in one
    # answer never come from two reads taken at different times. None = not reported (never 0).
    float_shares: Optional[float] = None
    outstanding_shares: Optional[float] = None
    free_float_percent: Optional[float] = None
    float_as_of: Optional[str] = None
    # The company's own share count at the build (`free_float.company_count`), which the float
    # figures above are checked against before the chat tool states them.
    company_shares: Optional[float] = None
    # What the insiders' percentages of this build are a share of, in the shares of `share_splits`
    # since the 13F day (`percent_base_day`). The report divides by it too: its own quote can already
    # stand on the other side of a split. None when the company's count was not known.
    percent_base: Optional[float] = None
    percent_base_day: Optional[str] = None
    # Does that count hold every share class (`_insider_holdings.every_class_counted`)? Somebody's two
    # classes are added only when True. None: nobody listed holds two, or nobody could ask.
    every_class_counted: Optional[bool] = None
    # The company's shares of that 13F day as FMP counts them (`holders_service._filed_count`), which
    # no later split changes: it tells whether a float row still counts the shares from before one
    # (`short_interest_basis.on_one_share_basis`).
    filed_count: Optional[float] = None
    # A split of the last weeks cannot be ruled out: no price history, or the price stepped by more
    # than a tenth and no split can be named for it (a 5-for-4, a spin-off). Short interest is then a
    # percentage only where the share counts agree.
    split_possible: bool = False
    # How many ordinary shares, which the filings and `percent_base` count, one US share of an ADR is
    # (`read_ads_ratio`): its price and `company_shares` are per US share. 1.0 at any other company,
    # None when an ADR's filings do not tell. `is_adr` None: no quote to say whether it is one.
    ads_ratio: Optional[float] = None
    is_adr: Optional[bool] = None
    # The splits of an ADR's US share, in the shape of `share_splits`. They change no insider's count:
    # a price filed before one does not tell the ratio. None: nobody could look for one, and the
    # company's figures do not rule one out.
    ads_splits: Optional[List[Dict[str, Any]]] = []


# ── Top-level response ───────────────────────────────────────────

class HoldersResponse(BaseModel):
    """
    Full holders response — maps to the iOS HoldersData struct.

    Includes shareholder breakdown, smart money flow (placeholder),
    and recent activities (live).
    """
    symbol: str
    shareholder_breakdown: ShareholderBreakdownSchema = ShareholderBreakdownSchema()
    insider_data: SmartMoneyDataSchema = SmartMoneyDataSchema(tab="Insider")
    hedge_funds_data: SmartMoneyDataSchema = SmartMoneyDataSchema(tab="Institutions")
    congress_data: SmartMoneyDataSchema = SmartMoneyDataSchema(tab="Congress")
    recent_activities: RecentActivitiesSchema = RecentActivitiesSchema()
    # Congress is Pro/Max (2026-09-17). For a Free caller the service substitutes EMPTY
    # but well-formed `congress_data` / `congress_activities` (the iOS DTO requires them
    # non-Optional, so they can never be null on the wire) and raises this pair so the
    # client renders the locked stub rather than "No congress activity data available".
    # Scoped names, not a bare `is_locked`: only one segment is withheld.
    congress_locked: bool = False
    congress_tier_required: Optional[str] = None
    # Chat-only (`check_ownership_filings`, 2026-10-05). EXCLUDED from serialization: the
    # Holders endpoint's JSON is unchanged for every app build, and `model_dump()` (the
    # report's collection cache) drops it too. `holders_service` writes it into the 24h
    # `holders_cache` row explicitly and reads it back through validation.
    ownership_detail: Optional[OwnershipDetailSchema] = Field(default=None, exclude=True)
    # The CRITICAL sources that failed building THIS payload (`holders_service._HoldersEntry`
    # — e.g. a failed ownership-summary call that would read "Institutions 0.0%"). `[]` for a
    # complete build, every Supabase hit included (only complete builds are persisted); None
    # only on a payload built before the field existed. A non-empty list means "show it, never
    # keep it": iOS skips its own cache for it. Additive and Optional: shipped builds ignore it.
    degraded: Optional[List[str]] = None
    # When THIS payload was built (ISO-8601, UTC): the 24 h row's `cached_at` for a row the
    # server served from its Supabase tier — including a stale-while-revalidate serve, which
    # can be days old (`services/_stale_while_revalidate.py`) — or the build's own time for a
    # fresh build. Additive and Optional: shipped iOS builds ignore it; a later build stamps
    # its device cache with it instead of trusting the receive time.
    as_of: Optional[str] = None
