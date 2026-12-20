"""
Emerging Frontiers theme-detail schema — the per-theme drill-down served by
``GET /api/v1/home/themes/{slug}`` and decoded by the iOS `ThemeDetailView`.

Reached by tapping a theme card on Home. Shows the theme's hero (title / subtitle
/ image) plus its live constituent companies. RAW numbers on the wire
(price / change_percent / market_cap) — the iOS DTO formats them into the display
strings the view consumes (price text, signed percent + green/red, "N.NB Cap").

The theme's constituent tickers live in the `trending_themes` Supabase row
(editable → NO app release); this endpoint resolves them to live quotes.
"""

from pydantic import BaseModel, PrivateAttr
from typing import FrozenSet, List, Optional

#: News items one theme page shows, for every plan.
THEME_NEWS_LIMIT = 8


class ThemeConstituentResponse(BaseModel):
    """One company in a theme's constituent list (raw numbers; iOS formats)."""

    ticker: str
    company_name: str = ""                   # "" when the quote lacks a name → iOS shows the ticker
    price: Optional[float] = None            # latest quote price
    change_percent: Optional[float] = None   # today's % change (signed; iOS colours)
    market_cap: Optional[float] = None        # raw; drives the sort + optional "N.NB Cap"
    # How central the theme is to this company, from the monthly rotation's scoring:
    # "pure_play" (the theme is its main business) | "diversified" (a material part of a
    # broader business) | None (not reviewed yet / unknown).
    role: Optional[str] = None
    # Joined (or came back) in the most recent monthly review.
    is_new: Optional[bool] = None


class ThemeChangeResponse(BaseModel):
    """One change from the most recent monthly review — "What changed this month".

    `reason` is a FIXED template about relevance or eligibility (never a price move), from
    `services/theme_rotation/reasons.py`. The app shows "Not a recommendation" beside it.
    """

    ticker: str
    company_name: str = ""
    action: str                                # "added" | "returned" | "removed"
    reason: str = ""


class ThemePeriodReturnResponse(BaseModel):
    """Theme vs benchmark over one period; either side may be null (coverage too thin)."""

    period: str                                # "1M" | "YTD" | "1Y"
    theme: Optional[float] = None              # fraction, 0.042 = +4.2%
    benchmark: Optional[float] = None


class ThemePerformanceResponse(BaseModel):
    """Equal-weight performance of the theme's CURRENT stocks vs an S&P 500 ETF.

    Current-stock basis (not a tradable index with its own history): today's list, looked
    back. The app labels it so, and never as a track record of past picks.
    """

    as_of: Optional[str] = None                # ISO date of the last close used
    benchmark_label: str = "S&P 500 ETF"
    periods: List[ThemePeriodReturnResponse] = []
    # Normalised 1-year series (first point = 100) for the chart; may be empty.
    theme_series: List[float] = []
    # ISO dates of the series' first, middle and last point → the three month labels under
    # the chart. Empty when unknown (the app then draws no labels).
    chart_dates: List[str] = []
    benchmark_series: List[float] = []


class ThemeInsightResponse(BaseModel):
    """The dated "Why it's moving" summary (generated once per theme after the close)."""

    as_of: Optional[str] = None                # ISO date the text was written for
    headline: str = ""
    summary: str = ""
    tickers: List[str] = []                    # the constituents it cites


class ThemeNewsItemResponse(BaseModel):
    title: str
    source: str = ""
    url: Optional[str] = None
    published_at: Optional[str] = None
    ticker: Optional[str] = None


class ThemeDetailResponse(BaseModel):
    """Full theme drill-down: hero header + ranked constituents.

    ``constituents`` is ordered largest-market-cap first. An empty list (an FMP
    hiccup, or a theme with no tickers) → iOS shows an honest empty state under
    the hero, which still renders from the row's title/subtitle/image. For a locked
    (Free) caller it holds only the first companies of that order — see ``is_locked``.
    """

    slug: str
    title: str                       # the "Next-Wave" name → hero title
    subtitle: str = ""               # editorial tagline → hero subtitle
    image_url: Optional[str] = None  # hero image (public Supabase Storage URL); nullable → accent fallback
    accent_hex: str                  # fallback hero gradient / accent
    constituents: List[ThemeConstituentResponse] = []
    # The theme's average day change over the WHOLE list and the trading day it is about: the
    # Home card's number, for the badge on its "What's moving today" card.
    change_percent: Optional[float] = None
    change_date: Optional[str] = None
    # ── Monthly rotation + daily insights (migration 174); all optional, all additive ──
    updated_on: Optional[str] = None                     # last monthly review → "Updated Oct 1"
    changes: List[ThemeChangeResponse] = []              # that review's added/returned/removed
    performance: Optional[ThemePerformanceResponse] = None
    insight: Optional[ThemeInsightResponse] = None
    news: List[ThemeNewsItemResponse] = []
    # ── Plan gate (`entitlements.theme_companies_unlocked`, 2026-10-04) ──
    # A locked (Free) caller is sent the first THEME_FREE_COMPANY_LIMIT companies plus COUNTS
    # of what was withheld; iOS draws one blurred stand-in row per withheld company from the
    # count alone. The withheld companies are never serialised for a locked caller (see
    # `services/theme_detail_redaction.py`) — the blur is cosmetic on top of a server-side
    # redaction, not the gate itself.
    #
    # All four are DEFAULTED so an already-shipped build, which knows none of them, decodes
    # this response unchanged (it simply shows the shorter list).
    is_locked: bool = False                  # True for every locked-tier caller
    tier_required: Optional[str] = None      # "pro" when locked, else None
    locked_constituents_count: int = 0       # companies withheld (0 → no blurred rows)
    locked_changes_count: int = 0            # "What changed this month" rows withheld

    # NOT serialised (a pydantic private attribute): the theme's members whose quote did not
    # resolve in THIS build — `_build_constituents` drops them, so they are in no list and the
    # Free prose gate cannot check their names; it fails closed while any are missing
    # (`theme_detail_redaction._prose_is_safe`, adversarial review 2026-10-07). Set by
    # `HomeDashboardService._build_theme_detail`; empty everywhere else.
    _unresolved_members: FrozenSet[str] = PrivateAttr(default_factory=frozenset)
    # NOT serialised: every news item this build read. `news` is its first eight; the Free
    # redaction picks the first eight about a company it shows from here.
    _news_pool: List[ThemeNewsItemResponse] = PrivateAttr(default_factory=list)
    # NOT serialised: when the build started (epoch s) — the age of its prices, kept apart
    # from the cache stamp, which is moved back for a page that must expire early.
    _built_at: Optional[float] = PrivateAttr(default=None)
