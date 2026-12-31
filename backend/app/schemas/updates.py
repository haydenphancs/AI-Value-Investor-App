"""
Pydantic schemas for the iOS Updates screen (`UpdatesView`).

Contract notes that iOS depends on — change these and the app fails to decode:

* Dates are ISO-8601 **strings** without fractional seconds. Swift's
  ``JSONDecoder.dateDecodingStrategy = .iso8601`` rejects fractional seconds, and
  ``APIClient`` deliberately does NOT use ``.convertFromSnakeCase`` (every DTO
  declares explicit ``CodingKeys``), so field names here must stay snake_case.
* ``sentiment`` on the **card** is Capitalized (``Bullish``/``Bearish``/
  ``Neutral``) to match the iOS ``MarketSentiment`` enum, while ``sentiment`` on
  an **article** is lowercase (``bullish``/``bearish``/``neutral``) to match the
  existing ``ticker_news_cache`` contract that five other screens already decode.
  The two domains are genuinely different types on the iOS side; do not unify
  them without changing both.
* ``sentiment`` on an article is **Optional**. A not-yet-enriched article has no
  sentiment, and defaulting it to "neutral" would render a confident-looking
  badge that no model produced.
"""

from typing import List, Optional

from pydantic import BaseModel, Field


# ── Filter tabs ───────────────────────────────────────────────────────

class UpdatesTabResponse(BaseModel):
    """One pill in the Updates tab bar."""

    # 'AAPL', or the reserved '__MARKET__' scope key.
    scope: str
    # What the pill renders ("Market", "AAPL").
    title: str
    company_name: Optional[str] = None
    # Session change, PERCENT (e.g. -2.14). None when the quote is unavailable —
    # iOS hides the change label rather than rendering a fabricated 0.0%.
    change_percent: Optional[float] = None
    logo_url: Optional[str] = None
    is_market_tab: bool = False
    # True when the caller's PLAN is hiding this ticker's feed.
    #
    # Locked tickers are still SENT, because they are the user's own watchlist symbols and
    # the plan gates the aggregated news feed, not the right to see or manage your own
    # list. The tab strip renders only the unlocked ones (plus one "+N more" chip); the
    # Manage-Assets sheet renders all of them, so a Free user can still remove the tickers
    # they own and the add-duplicate guard still recognises them. Feeding that sheet the
    # gated list instead made 19 of a 20-ticker group unreachable and turned re-adding one
    # into a 409 for a ticker the user could not see.
    is_locked: bool = False
    # The ticker's asset class in the app's wire vocabulary (stock / etf / index / commodity /
    # crypto), from the watchlist row when it names a specific class, else from the symbol.
    # None on the Market tab. iOS uses it to declare a FUND to "Ask Cay AI" ("SPY|ETF"),
    # which no symbol rule can recognise.
    asset_type: Optional[str] = None
    # SORT KEYS, never displayed. iOS orders the chip strip with the Tracking tab's "Sort By"
    # choice (Price / Market Cap among them), so each pill carries the two numbers the strip
    # cannot otherwise sort on — read from the same quote as `change_percent`, no extra call.
    # None when the quote is missing or the number is non-finite; market cap also when it is
    # not positive (the Tracking feed's rule), so both screens order a missing one alike.
    price: Optional[float] = None
    market_cap: Optional[float] = None
    # SORT KEY, never displayed, beside the two above: when the ticker was starred
    # (`watchlist_items.added_at`), for the "Date Added" sort — the same value and the same
    # UTC "YYYY-MM-DDTHH:MM:SS.mmmZ" shape as the Tracking feed's `added_at`
    # (`utils.iso_dates.iso_utc_millis`), so both screens order a ticker alike. None on the
    # Market tab, and when the row has none or it is unreadable (sorted as unknown, last).
    added_at: Optional[str] = None


class UpdatesTabsResponse(BaseModel):
    tabs: List[UpdatesTabResponse] = Field(default_factory=list)
    # The name of the active group the ticker pills came from (migration 126), so this
    # strip, Home's watchlist section and the Tracking tab all say the same word. None
    # when the user has no active group and the pills fell back to the master watchlist.
    group_name: Optional[str] = None
    # How many of the group's tickers the caller's PLAN is hiding. 0 for everyone who
    # can see their whole group. iOS renders a single "+N more" upsell chip from this,
    # so the number the user is shown comes from the code that enforced it.
    locked_count: int = 0
    # The plan that would reveal them ('pro' | 'premium'), or None when nothing is
    # locked or the caller is already on the top tier. Sent so the client does not carry
    # its own copy of the tier ladder.
    tier_required: Optional[str] = None


# ── AI Insights card ──────────────────────────────────────────────────

class PriceMoveResponse(BaseModel):
    """The retired "why did it move" block. Never populated: it was a Google Search
    grounded answer, retired 2026-10-02, and the feed serves ``price_move: None``.
    The model stays so the response shape (and its schema-parity test) is unchanged
    for the iOS decoder, which keeps the field Optional and no longer renders it.
    """

    # 'Notable' | 'Unusual' | 'Extreme' (the volatility tier that triggered it).
    tier: str
    # Session change, PERCENT. None when unavailable — iOS hides the number.
    change_percent: Optional[float] = None
    # 2-4 word catalyst label ("Earnings Beat", "Analyst Downgrade"), or None.
    catalyst_tag: Optional[str] = None
    reason: str


class SourceRefResponse(BaseModel):
    """One source story an Insights card was built from. These are the LITERAL
    corpus inputs (article headline + publisher url), not a model claim."""

    title: str
    # Publisher link; may be empty when the source has no url (still nameable,
    # just not tappable). iOS builds a URL only when non-empty.
    url: str
    # The outlet NAME as the news feed reported it ("CNBC Television"), never the
    # hosting domain. None on cards stored before this field existed — iOS then
    # falls back to the URL host, which is what it always did.
    #
    # It exists because the host is a bad label for broadcast news: FMP links TV
    # segments to their YouTube upload, so a third of the market feed cited
    # "youtube.com" while the row was really Bloomberg or CNBC Television.
    publisher: Optional[str] = None


class AIInsightCardResponse(BaseModel):
    """The AI roll-up card at the top of the Updates screen."""

    scope: str
    headline: str
    bullets: List[str] = Field(default_factory=list)
    # 'Bullish' | 'Bearish' | 'Neutral'
    sentiment: str = "Neutral"
    # Provenance shown in the badge — just the window, e.g. "24h". The endpoint
    # OVERWRITES this with the window `select_recent_corpus` actually chose, so the
    # live values are "24h" (at least MIN_CORPUS_ARTICLES stories in the last day),
    # "48h" (a thin day widened to yesterday), or "72h"/"96h" (the market was shut
    # long enough to explain the gap, or the card itself is that old). The "· AI
    # Summary" suffix was dropped: the ✨ Insights label and the AI-styled badge
    # already signal AI.
    #
    # The default below is what the endpoint also starts from when the scope's own
    # subject corpus has aged out: an unknown window, NOT the standard case, and NOT
    # the widest one now that the ceiling is MAX_WINDOW_HOURS=96 — it stays "48h"
    # because under-claiming a lookback is the safe direction when we do not know it.
    badge: str = "48h"
    article_count: int = 0
    generated_at: Optional[str] = None
    # Stories on this first page that came out after `generated_at` (news about this
    # scope only, each headline once). From 1 on, the app's footer no longer says "up to
    # date"; from 3 on it says "newer stories below". None on the headline list and when the card's
    # time is unknown; builds up to 1.05 ignore it.
    newer_stories: Optional[int] = None
    # True once past the soft-expiry window — iOS labels the card as catching up
    # rather than silently presenting old commentary as current.
    is_stale: bool = False
    # True when this is a placeholder and a real AI card is being produced;
    # iOS re-polls a couple of times, then stops.
    refreshing: bool = False
    # False for the deterministic headline-list fallback. iOS uses this to
    # decide whether to show the AI badge at all — never claim AI authorship
    # for text no model wrote.
    ai_generated: bool = True
    # Which materiality branch produced this card. Analytics/debugging; iOS ignores it.
    trigger_reason: Optional[str] = None
    # Always None: the grounded "why did it move" block was retired 2026-10-02 (see
    # PriceMoveResponse). Kept for the iOS decoder.
    price_move: Optional[PriceMoveResponse] = None
    # The source stories this summary was built from — tapping the card opens a
    # screen listing them, each tappable to the publisher. None/absent on older
    # cards (pre-migration-092) until their next regeneration.
    sources: Optional[List[SourceRefResponse]] = None


# ── Articles ──────────────────────────────────────────────────────────

class UpdatesArticleResponse(BaseModel):
    """One row in the Live News timeline.

    Mirrors ``news_cache_service._format_single_row`` so the same cached rows
    serve both this screen and the ticker-detail news tab.
    """

    id: str
    headline: str
    summary: Optional[str] = None
    summary_bullets: List[str] = Field(default_factory=list)
    # lowercase bullish|bearish|neutral, or None when not yet AI-enriched
    sentiment: Optional[str] = None
    sentiment_confidence: int = 0
    source_name: Optional[str] = None
    source_logo_url: Optional[str] = None
    published_at: Optional[str] = None
    thumbnail_url: Optional[str] = None
    article_url: Optional[str] = None
    related_tickers: List[str] = Field(default_factory=list)
    ai_processed: bool = False


class UpdatesFeedResponse(BaseModel):
    """One tab's worth of content: timeline + insight card, in a single call."""

    scope: str
    articles: List[UpdatesArticleResponse] = Field(default_factory=list)
    insight: Optional[AIInsightCardResponse] = None
    cached: bool = False
    cache_age_seconds: Optional[int] = None
    # Where this page started, echoed back so a client that fired two scroll
    # requests can tell which response it is looking at.
    offset: int = 0
    # Whether another page exists. Derived from "this page came back full",
    # NOT from a COUNT: an exact count costs a second scan of the same rows on
    # every page, and the only decision it feeds is "try one more page". A full
    # last page yields one extra request that returns empty — cheap and
    # self-correcting. Defaults False so an older client that ignores the field
    # simply never paginates.
    has_more: bool = False


# ── Enrichment ────────────────────────────────────────────────────────

class EnrichUpdatesNewsRequest(BaseModel):
    scope: str
    article_ids: List[str] = Field(default_factory=list)


class EnrichUpdatesNewsResponse(BaseModel):
    scope: str
    articles: List[UpdatesArticleResponse] = Field(default_factory=list)


# ── News-sentiment timeline (migration 180) ───────────────────────────

class SentimentTrendDayResponse(BaseModel):
    """One ET day of headlines Cay AI scored for the scope.

    Only days with at least one scored headline are sent — a missing day means
    "nothing scored", which the chart must not draw as a flat zero.
    """

    # ET calendar day, "YYYY-MM-DD".
    date: str
    bullish: int = 0
    bearish: int = 0
    neutral: int = 0
    total: int = 0
    # (bullish − bearish) / total as a whole percent, −100…100.
    net_score: int = 0
    # True for every ET day a late label can still land on: from open_since(now) (the ET day
    # of now − 96 h, i.e. today and the ~4 days before) through today. Shown "(so far)".
    is_partial: bool = False


class SentimentTrendResponse(BaseModel):
    scope: str
    # The window asked for: 7, 30 or 90.
    days: int
    # Oldest first.
    series: List[SentimentTrendDayResponse] = Field(default_factory=list)
    # The OLDEST ET day this scope has a label still in the log, "YYYY-MM-DD" (the log keeps
    # RETENTION_DAYS = 120): the day scoring began until the history reaches that edge, then
    # just the oldest day on file. The app's "since <date>" ("120+ days" at the edge). None
    # before the first label.
    tracking_since: Optional[str] = None
    # The scope's 90-day backfill: "building" (the app shows "Building 90-day history…" and
    # re-checks), "ready", or None (Market feed, unsupported symbol, backfill switched off).
    history_status: Optional[str] = None
