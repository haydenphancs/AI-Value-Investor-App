"""
Caydex Home dashboard schemas — aggregated response for the redesigned
`HomeDashboardView`.

Single-response design: one `GET /home/dashboard` call returns everything the
dashboard renders, built top-to-bottom. Today that is the market-status header
plus the "Market Pulse" strip; scanners / signals / themes will be added to
this same response later.

Field names are snake_case. The Swift frontend decodes via explicit
`CodingKeys` (the iOS `APIClient` deliberately does NOT use
`.convertFromSnakeCase`), so the wire contract is the literal snake_case below.

Values are RAW numbers — the iOS repository formats them into the display
strings the views consume (price text, signed percent, green/red), mirroring
how the mock repository built those strings.
"""

from pydantic import BaseModel, Field, PrivateAttr
from typing import List, Literal, Optional, Tuple

from app.schemas.trillion_club import TrillionClubGroupResponse


class MarketPulseItemResponse(BaseModel):
    """One tile in the Market Pulse strip (an index, crypto, or commodity)."""

    symbol: str                 # e.g. "^GSPC", "BTCUSD", "GCUSD"
    name: str                   # display name, e.g. "S&P 500"
    type: str                   # "index" | "crypto" | "commodity" | "stock" | "etf"
    price: float                # latest quote price (raw)
    change_percent: float       # today's % change (raw; iOS derives sign/colour)
    # Was today's change actually MEASURED? `change_percent` is a shipped non-Optional
    # float (iOS decodes a plain `Double`), so an unknown move still travels as 0.0 —
    # which the strip painted as a GREEN "+0.00%", a tile asserting flat-and-up. This is
    # the three-state companion the builder's own note called for. Default True so any
    # other producer keeps the old meaning; `_fetch_pulse_item` sets it explicitly.
    change_known: bool = True
    # Prior trading day's close — the iOS sparkline draws a dashed reference line
    # here and colours the line green ABOVE / red BELOW it (same as the Holdings
    # cards). Null when FMP didn't return a previous close.
    previous_close: Optional[float] = None
    # Latest-session INTRADAY closes, OLDEST-first (ascending in time), so the
    # dashed previous-close reference is meaningful (mirrors the holdings-card
    # 1D sparkline). May be empty if the session series was unavailable.
    spark: List[float]
    # Where `spark` sits inside this asset's own session, as fractions of the
    # tile's width — the series' ONLY time axis. iOS draws it between
    # `width * spark_from` and `width * spark_to` and leaves the rest blank, so a
    # 10:15 tile reads as a morning instead of as a finished day. The window is
    # 09:30–16:00 ET for equities/indices and 00:00–24:00 for the 24/7 assets, so
    # a Bitcoin tile and an S&P tile fill different fractions at the same instant.
    #
    # Defaults are full width = the exact pre-span behaviour, so an un-updated
    # branch (e.g. the Your Watchlist tiles, which ship `spark=[]` on purpose)
    # loses nothing.
    spark_from: float = 0.0
    spark_to: float = 1.0
    # The newest pre-market / after-hours print (`tracking_service.extended_fields`, the
    # Assets rows' own rule), outside the regular session only, for the ETF tiles (never
    # the crypto tile: it trades round the clock; never a Your Watchlist tile). `price`
    # stays the regular-session price; `extended_change_percent` is the print's move FROM
    # it. `extended_session` is "pre_market" | "after_hours". All three set together, or
    # all None; older clients ignore them.
    extended_price: Optional[float] = None
    extended_change_percent: Optional[float] = None
    extended_session: Optional[str] = None
    # The after-hours trading of the session `spark` shows, drawn GRAY after the line —
    # the Assets rows' tail (`schemas/tracking.py`). `extended_regular_share` is the
    # regular session's share of the open→end-of-after-hours axis (≈ 0.619) and the tail
    # ends at `extended_span_to`. All three or none ([] / None / None), and only beside a
    # print (`extended_change_percent` set). `spark_from` / `spark_to` keep their meaning.
    extended_sparkline: List[float] = Field(default_factory=list)
    extended_regular_share: Optional[float] = None
    extended_span_to: Optional[float] = None
    # The night session's newest print (21:00-04:00 ET) while it is the newest trade, and its
    # move FROM `price`. Both or neither; the `extended_*` fields keep their own meaning beside
    # it. None unless `OVERNIGHT_SESSION_ENABLED`. Older clients ignore them.
    overnight_price: Optional[float] = None
    overnight_change_percent: Optional[float] = None
    # The "Delisted" label (`app/schemas/listing_status.py`), set only on a Your Watchlist
    # tile: all four together for a CONFIRMED delisting, else all None (every Market Pulse
    # index tile is None). Optional and last — a required key here would blank the whole
    # Home dashboard on a shipped build.
    listing_status: Optional[Literal["delisted"]] = None
    delisted_date: Optional[str] = None       # "YYYY-MM-DD" (US Eastern calendar)
    delisted_exchange: Optional[str] = None   # "NASDAQ"; None when FMP's row names none
    last_trade_date: Optional[str] = None     # "YYYY-MM-DD", newest session with volume > 0


# ── Daily Scanners ─────────────────────────────────────────────────────
# Three ranked-leaderboard cards: Top Movers (gainers/losers), Heavy Traffic
# (relative volume), Skeptical Money (short interest). The backend sends only
# the ranked DATA rows + raw numbers; the iOS repository supplies the fixed
# per-card chrome (title/icon/accent/badge/CTA) and formats the strings.


class ScannerRowResponse(BaseModel):
    """One ranked row in a scanner leaderboard (raw numbers; iOS formats)."""

    rank: int                                       # 1-based, assigned by the service
    symbol: str
    name: str
    price: float
    change_percent: float                           # signed; movers=primary, volume=secondary
    market_cap: Optional[float] = None              # raw; iOS shows "$x · 45.2B Cap" next to price
    volume_multiple: Optional[float] = None         # RVOL (volume/avg), Heavy Traffic only
    short_percent_of_float: Optional[float] = None  # Skeptical Money only
    spark: List[float] = []                         # latest-session intraday; rank-1 only, else []
    spark_from: float = 0.0                         # session span of `spark` — see MarketPulseItemResponse
    spark_to: float = 1.0


class ScannerGroupResponse(BaseModel):
    """One scanner card. Movers uses gainers+losers (toggle); the others use entries."""

    kind: str                                       # "movers" | "volume" | "shorts"
    gainers: List[ScannerRowResponse] = []          # movers only
    losers: List[ScannerRowResponse] = []           # movers only
    entries: List[ScannerRowResponse] = []          # volume / shorts
    # Card-level "as of" date (ISO YYYY-MM-DD) — SHORTS only. Short interest is a
    # bi-monthly FINRA settlement figure, not a live daily number; iOS renders this
    # as the "As of Jun 15" subtitle so the cadence is honest. Null for
    # movers/volume (and for shorts when no shown row carries a settlement date).
    as_of_date: Optional[str] = None


class ScannerGroupsResponse(BaseModel):
    """The three Daily Scanner cards. A null group → iOS omits that card."""

    movers: Optional[ScannerGroupResponse] = None
    volume: Optional[ScannerGroupResponse] = None
    shorts: Optional[ScannerGroupResponse] = None


# ── App-Exclusive Signals ──────────────────────────────────────────────
# Four "signals you won't find on free trackers" cards: Congressional Buys
# (most-bought on Capitol Hill), Whale Accumulation (13F funds adding), Earnings
# Shockers (biggest beats/misses) and CEO Buys (chief executives' open-market
# purchases of their own stock, 2026-09-23). Same contract as the scanners: the
# backend sends only the ranked DATA rows + raw numbers; the iOS repository
# supplies the fixed per-card chrome (title/icon/accent/subtitle) and formats
# the display strings.


class SignalRowResponse(BaseModel):
    """One ranked leader row in a signal card (raw numbers; iOS formats).

    ``value`` is polymorphic by the enclosing group's ``kind`` (a single wire
    field keeps the contract simple — the card already dispatches on kind):
      • congress → distinct-member count (how many members bought this ticker)
      • whale    → distinct-fund count (how many 13F funds are adding; deduped by CIK)
      • earnings → SIGNED EPS surprise % (beat is +, miss is −)
      • ceo      → total USD bought (Σ shares × reported price) by the company's
                   CEO(s): Form 4 open-market common-stock purchases FILED in the
                   last 30 days
    """

    rank: int                       # 1-based, assigned by the service
    symbol: str
    name: str = ""                  # company/display name; "" when the source lacks it
    value: float                    # meaning depends on kind (see class docstring)


class SignalGroupResponse(BaseModel):
    """One signal card: ranked drill-down entries. The headline (top ticker +
    its stat) is ``entries[0]`` — iOS derives it, mirroring ScannerGroupResponse."""

    kind: str                                   # "congress" | "whale" | "earnings" | "ceo"
    entries: List[SignalRowResponse] = []
    # Card-level "as of" context (honest cadence — these sources are NOT live):
    #   • congress → latest DISCLOSURE date in the window (filings lag 30–45d)
    #   • whale    → whales.last_hydrated_at (quarterly 13F basis)
    #   • earnings → latest report date in the window
    #   • ceo      → latest Form 4 FILING date among the qualifying buys
    as_of_date: Optional[str] = None

    # ── Tier gate (see services/entitlements.signals_unlocked) ────────────────
    # When locked, `entries` holds ONE entry whose `symbol` is masked and whose
    # `value` is intact: iOS renders the stat ("3 members disclosed buys") and blurs the
    # mask. The real tickers are never serialised for a locked caller — the blur
    # is cosmetic on top of a server-side redaction, not the gate itself.
    #
    # All three are DEFAULTED so an already-shipped iOS build, which knows none of
    # them, decodes this response unchanged.
    is_locked: bool = False
    tier_required: Optional[str] = None          # "pro" when locked, else None
    locked_count: int = 0                        # entries withheld (0 when unlocked)


class SignalsGroupResponse(BaseModel):
    """The App-Exclusive Signal cards. A null group → iOS omits that card.

    Additive-only: every group is Optional and defaulted, so an iOS build that predates
    a card decodes the payload unchanged and simply never shows it. `ceo` is named for
    what it holds (CEO purchases), which leaves `insider` free for a later all-insiders
    card without renaming a shipped wire field.
    """

    congress: Optional[SignalGroupResponse] = None
    whale: Optional[SignalGroupResponse] = None
    earnings: Optional[SignalGroupResponse] = None
    ceo: Optional[SignalGroupResponse] = None


# ── Emerging Frontiers (server-driven "Trending Themes") ───────────────
# Editorial megatrend cards curated in the `trending_themes` Supabase table, so
# editors add/remove cards or change tickers/images with NO app release. Each
# card shows only the "Next-Wave" title + a stock count + a live % change; the
# backend computes count (len of the theme's tickers) and change_percent (avg
# daily % over the resolvable tickers, one FMP fan-out). The theme's `category`
# and `tickers` are NOT on the wire — they organize/drive the metrics only.


class TrendingThemeResponse(BaseModel):
    """One Emerging Frontiers card (raw numbers; iOS formats + colours)."""

    slug: str                               # stable id, e.g. "silicon-rush"
    title: str                              # the "Next-Wave" name shown on the card
    # The row's `subtitle` (the detail hero's line), stripped; null when absent or blank. Sent
    # with the card so the detail screen can paint its hero at once from the tapped card.
    # Optional + defaulted: an older app ignores it, an older backend omits it.
    subtitle: Optional[str] = None
    image_url: Optional[str] = None         # public Supabase Storage URL; null → iOS accent-gradient fallback
    accent_hex: str                         # card accent (e.g. "22D3EE"); editable in the DB
    ticker_count: int                       # len(configured tickers) — stable, editorial
    # Avg daily % over the RESOLVABLE tickers (those FMP returned a quote for).
    # Null when zero resolvable → iOS hides the % badge (still shows "N stocks").
    change_percent: Optional[float] = None
    # The trading day `change_percent` describes (ISO) → the badge says "today", or "Fri" on a
    # weekend and before the open. Null with a null change.
    change_date: Optional[str] = None
    # ── Monthly rotation + daily insights (migration 174). All optional and null until the
    # first published rotation / insights run, so an older app and an un-migrated
    # database both keep working. ──
    # ISO date the monthly rotation last reviewed this list → "Updated Oct 1".
    updated_on: Optional[str] = None
    # Replaced slots in that review (0 is honest: reviewed, nothing better found).
    change_count: Optional[int] = None
    # Equal-weight 1-month return of the CURRENT stocks, as a fraction (0.042 = +4.2%).
    return_1m: Optional[float] = None
    # Normalised 1-month index (first point = 100) for the card's small trend line.
    spark_1m: Optional[List[float]] = None


class ThemesGroupResponse(BaseModel):
    """The Emerging Frontiers list. Empty list → iOS hides the whole section."""

    themes: List[TrendingThemeResponse] = []

    # NOT serialised; read by `HomeDashboardService`'s cache. Why this build is kept only
    # briefly (None = good), the exact lists it was built on, and when its prices were read (a
    # degraded build's CACHE stamp is moved back to shorten its life, so that is not its age).
    _degraded: Optional[str] = PrivateAttr(default=None)
    _baskets: Tuple[Tuple[str, Tuple[str, ...]], ...] = PrivateAttr(default=())
    _built_at: Optional[float] = PrivateAttr(default=None)


class HomeDashboardResponse(BaseModel):
    """Top-level aggregated payload for the Caydex Home dashboard.

    The sections served: the market-status header + Market Pulse strip, Daily
    Scanners, App-Exclusive Signals, Emerging Frontiers themes, the caller's own
    watchlist strip, and Trillion-Dollar Club Bets. Each section defaults empty so a
    failed sub-build degrades that section only (the iOS views hide an empty section
    rather than erroring the whole screen).
    """

    market_status_text: str     # "Markets Open" | "Markets Closed" | "Pre-Market" | "After Hours"
    market_is_open: bool
    pulse: List[MarketPulseItemResponse]
    # Additive + defaulted so old clients ignore it and a failed scanner build
    # still returns a valid response with all-null groups.
    scanners: ScannerGroupsResponse = ScannerGroupsResponse()
    # Additive + defaulted (same rationale): a failed signals build degrades to
    # all-null groups; old clients ignore the field.
    signals: SignalsGroupResponse = SignalsGroupResponse()
    # Additive + defaulted (same rationale): a failed/absent themes build
    # degrades to an empty list; old clients ignore the field.
    themes: ThemesGroupResponse = ThemesGroupResponse()
    # The signed-in / per-install user's own watchlist, newest-added first. THE ONLY
    # user-scoped section on this screen — everything above is identical for every
    # caller, which is why a day-1 user and a 40-ticker power user used to see a
    # byte-identical Home.
    #
    # Optional + defaulted so already-shipped builds keep decoding, and so an empty
    # watchlist is represented honestly (iOS hides the section rather than rendering a
    # header over nothing). Reuses MarketPulseItemResponse because it is exactly the
    # right shape and iOS already decodes it — `spark` is empty here, as the pulse
    # tiles already permit, since per-ticker intraday series would cost one call each.
    watchlist: List[MarketPulseItemResponse] = []
    # The heading the strip renders under: the user's ACTIVE GROUP name (migration 126), so
    # renaming "Holdings" → "Tech" on Tracking retitles this section too. Server-supplied
    # because the group name is server state; the label used to be a hardcoded Swift literal,
    # which is precisely why the two screens could disagree.
    #
    # Defaulted rather than Optional so an already-shipped client that ignores the field and a
    # user with no active group both land on the exact string this section always showed.
    watchlist_title: str = "Your Watchlist"
    # True when `watchlist_title` names a real GROUP the user owns, rather than the generic
    # fallback label. It is the only way the client can tell an EMPTY GROUP ("Crypto", just
    # created, no tickers yet) from a user with no tickers at all — the two are both an
    # empty `watchlist`, and iOS hides the section entirely for the second. Without this,
    # creating a list made the whole Home strip vanish with nothing to explain it.
    watchlist_is_group: bool = False
    # Trillion-Dollar Club Bets (2026-09-24): what the $1T companies own in other companies.
    # Additive + defaulted like every section above: empty when the feature flag is off,
    # the data is unreadable, or membership has not been refreshed for over a week — and
    # iOS hides an empty section. Same for every caller (the Pro depth is on the detail).
    trillion_club: TrillionClubGroupResponse = TrillionClubGroupResponse()
