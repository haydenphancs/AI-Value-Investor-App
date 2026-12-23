"""
Sentiment Analysis Service — aggregates FMP news articles and price
momentum to compute a 0-100 mood score.

Data sources:
  1. news/stock (raw news articles from FMP)
  2. quote (price momentum for real-time signal)
  3. ticker_news_cache (Supabase — accumulated articles with sentiment)

Articles are scored using keyword-based classification on title + text,
persisted to Supabase for rolling 24h/7d window accuracy, and combined
with price momentum for the final mood score.

Social mentions are derived from news article mention counts (FMP's
social-sentiments endpoints were removed from the stable API).
"""

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

import math

from app.database import get_supabase
from app.utils.market_hours import to_utc_instant
from app.integrations.fmp import FMPClient, get_fmp_client
from app.schemas.sentiment import (
    MarketMoodLevel,
    SentimentAnalysisResponse,
)
from app.services.coingecko_adapter import crypto_base_symbol
from app.services.social_mentions_service import get_social_mentions_service

logger = logging.getLogger(__name__)


def _finite(value: Any) -> Optional[float]:
    """A finite float, or None.

    `except (TypeError, ValueError)` does NOT catch a NaN — `float("NaN")` succeeds — and a
    NaN then defeats every downstream guard too, because all comparisons against it are
    False. That is how a NaN close reached `round(nan)` (a ValueError, so a 500) instead of
    degrading to "unknown".
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None

# `ticker_news_cache` is owned by NewsCacheService; borrow ITS ttl so the two writers cannot
# drift. A longer value here silently freezes the News tab (see `_persist_articles`).
from app.services.news_cache_service import CACHE_TTL_HOURS as _NEWS_CACHE_TTL_HOURS
from app.config import settings
from app.services.asset_class import uses_coingecko_price
from app.services.price_service import price_source

_NEWS_CACHE_TTL = timedelta(hours=_NEWS_CACHE_TTL_HOURS)

# ── In-memory cache (same pattern as analyst_service) ─────────────

_cache: Dict[str, Tuple[float, Any]] = {}
_CACHE_TTL = 900  # 15 minutes

# How often to re-fetch from FMP and refresh the DB cache
_DB_REFRESH_TTL = 14400  # 4 hours

# The 7-day window the "Last 7D" toggle reads. A cached article set is only a HIT when it
# reaches this far back (see `_load_from_db`).
_NEWS_WINDOW_DAYS = 7
# FMP caps a news page at 250 rows whatever `limit` says (measured 2026-09-21: limit=1000
# returned 250). Two pages cover ~12 days of ETH-grade coverage; the cap bounds the cost.
_NEWS_PAGE_SIZE = 250
_NEWS_MAX_PAGES = 2
# How long a ticker's OWN 14-day fetch counts as done (`_own_fetch_at`, the coverage
# rule) and its STORED window counts as fresh (`_own_stored_at`, the freshness rule).
# Matches the `cached_at` freshness rule, so the three cannot disagree.
_OWN_FETCH_TTL = _DB_REFRESH_TTL
# Hard cap, for the reason `_CACHE_MAX_ENTRIES` exists above: the memo lives on the
# process-wide singleton and `_fetched_own_window` only READS a stamp, so nothing ever
# removes an expired one — every ticker ever viewed would stay for the life of the process.
_OWN_FETCH_MAX_ENTRIES = 1024
# PostgREST's silent row cap: a read this long was cut, so only its own span is complete.
_DB_ROW_CAP = 1000
# How far short of two windows the set may fall and still count as covering them: the DB
# read itself is cut at exactly 14 days, so its oldest row is always a little younger.
_COVERAGE_TOLERANCE = timedelta(hours=12)


class _CoveredArticles(list):
    """A list of articles plus the instant since which it is COMPLETE (None = unknown).

    Counts over a span the set does not reach read as zero coverage: a busy ticker's
    "previous 7 days" was simply never loaded, and its news looked like a surge."""

    def __init__(self, articles=(), covered_since: Optional[datetime] = None):
        super().__init__(articles)
        self.covered_since = covered_since


class SentimentReading(SentimentAnalysisResponse):
    """The service's reading: the wire response plus whether each news CHANGE was measured.

    False = the earlier window was not loaded (or held nothing to divide by), and the
    change travels as 0.0 because shipped apps decode a plain number. Read by chat."""

    news_change_known: bool = True
    news_change_7d_known: bool = True
    # False = no news, social or price signal in that window: the 50 / "neutral" is a placeholder.
    mood_known: bool = True
    mood_7d_known: bool = True


def _oldest_instant(articles: List[Dict[str, Any]]) -> Optional[datetime]:
    instants = (
        to_utc_instant(a.get("publishedDate") or a.get("published_at") or "")
        for a in articles if isinstance(a, dict)
    )
    return min((i for i in instants if i is not None), default=None)


def _looks_like_timestamp(value: Any) -> bool:
    """True when `value` is a string Postgres will accept for a `timestamptz`.

    Deliberately permissive — it only has to reject the shapes that abort a batch
    upsert (empty string, whitespace, a non-string). FMP dates arrive as
    "2026-01-15 09:30:00" or ISO-8601; both start with a 4-digit year.
    """
    if not isinstance(value, str):
        return False
    v = value.strip()
    return len(v) >= 8 and v[:4].isdigit()


def _cache_get(key: str, ttl: float = _CACHE_TTL) -> Optional[Any]:
    entry = _cache.get(key)
    if entry is None:
        return None
    ts, value = entry
    if time.time() - ts > ttl:
        del _cache[key]
        return None
    return value


# Hard cap on the in-memory tier. Without it this dict grew with the number of DISTINCT
# keys ever requested and was never pruned: `_cache_get` only deletes an entry when that
# SAME key is read again after expiry, so a ticker fetched once and never revisited stayed
# resident for the life of the process. Across ~17 services on a long-lived Railway
# container that is a slow leak whose only resolution is an OOM restart — which drops every
# in-flight report with it. Bounded LRU-ish: evict from the head (least recently WRITTEN).
_CACHE_MAX_ENTRIES = 1024


def _cache_set(key: str, value: Any):
    _cache.pop(key, None)
    _cache[key] = (time.time(), value)
    if len(_cache) > _CACHE_MAX_ENTRIES:
        for _old in list(_cache.keys())[: len(_cache) - _CACHE_MAX_ENTRIES]:
            _cache.pop(_old, None)


# ── Keyword-based sentiment classifier ───────────────────────────

_BULLISH_KEYWORDS: Set[str] = {
    # Price action
    "surge", "surges", "surging", "soar", "soars", "soaring",
    "rally", "rallies", "rallying", "jump", "jumps", "jumping",
    "gain", "gains", "gaining", "rise", "rises", "rising",
    "climb", "climbs", "climbing", "rebound", "rebounds",
    "breakout", "highs", "record", "unstoppable",
    # Analyst/rating
    "upgrade", "upgrades", "upgraded", "outperform", "buy",
    "overweight", "bullish", "top-pick", "conviction",
    # Fundamentals
    "beat", "beats", "beating", "exceed", "exceeds", "exceeded",
    "strong", "robust", "growth", "profit", "profitable",
    "revenue", "earnings", "dividend", "innovation",
    # Sentiment
    "optimistic", "optimism", "upside", "positive", "boom",
    "booming", "momentum", "attractive", "opportunity",
    # Institutional
    "acquires", "acquired", "raises", "increases", "adds",
    "accumulates", "accumulating", "buys", "buying",
}

_BEARISH_KEYWORDS: Set[str] = {
    # Price action
    "crash", "crashes", "crashing", "plunge", "plunges", "plunging",
    "drop", "drops", "dropping", "fall", "falls", "falling",
    "decline", "declines", "declining", "tumble", "tumbles",
    "sinking", "slump", "slumps", "slumping", "lows",
    # Analyst/rating
    "downgrade", "downgrades", "downgraded", "sell", "bearish",
    "underweight", "underperform", "reduce", "reduced",
    # Fundamentals
    "loss", "losses", "losing", "miss", "misses", "missed",
    "weak", "weakness", "disappointing", "disappoints",
    "layoff", "layoffs", "restructuring",
    # Sentiment
    "risk", "risks", "risky", "concern", "concerns",
    "fears", "fear", "worried", "warning", "warns", "crisis",
    "recession", "negative", "uncertainty", "trouble", "troubled",
    # Institutional
    "decreases", "reduces", "sells", "sold", "dumps",
    "divests", "divesting", "trims", "trimming",
    # Economic
    "cut", "cuts", "slash", "slashes", "tariff", "tariffs",
}


def _classify_headline(text: str) -> str:
    """
    Simple keyword-based sentiment classification.
    Returns 'positive', 'negative', or 'neutral'.
    """
    if not text:
        return "neutral"
    words = set(text.lower().split())
    bull_count = len(words & _BULLISH_KEYWORDS)
    bear_count = len(words & _BEARISH_KEYWORDS)
    if bull_count > bear_count:
        return "positive"
    elif bear_count > bull_count:
        return "negative"
    return "neutral"


def _sentiment_label_to_db(classification: str) -> str:
    """Map keyword classification to DB enum: bullish/bearish/neutral."""
    if classification == "positive":
        return "bullish"
    if classification == "negative":
        return "bearish"
    return "neutral"


# ── Service ───────────────────────────────────────────────────────

class SentimentService:

    def __init__(self):
        self.fmp: FMPClient = get_fmp_client()
        self.supabase = get_supabase()
        # ticker → monotonic stamp of the last time THIS service pulled its own 14-day
        # window. See `_load_from_db`: coverage alone cannot be the rule, because the
        # fetch is capped at `_NEWS_MAX_PAGES` and a busy ticker's newest 500 articles
        # do not reach back 7 days — the set would be judged "truncated" forever and
        # every uncached request would refetch.
        self._own_fetch_at: Dict[str, float] = {}
        # ticker → monotonic stamp of the last time THIS service's fetched window was
        # really STORED (the merge upsert succeeded), or the feed answered with nothing new
        # so the stored rows are already current. The FRESHNESS rule reads this one, never
        # the fetch memo above: that is stamped before the fire-and-forget persist, and a
        # lost write (or a reader that lands before the write) must not pass the old rows
        # off as fresh for 4 h. Same bound, same TTL.
        self._own_stored_at: Dict[str, float] = {}
        # ticker → (monotonic stamp, instant since which that window is complete), set once
        # the fetched window is actually stored. Same reasons, same bound.
        self._own_coverage: Dict[str, Tuple[float, datetime]] = {}

    def _own_fetch_map(self) -> Dict[str, float]:
        """The memo, created on demand.

        `setdefault` rather than a plain attribute read because this service is built with
        `__new__` in a dozen test doubles (and `__init__` reaches for the FMP client and
        Supabase, which the hermetic suite forbids). A missing attribute inside
        `_fetch_news`'s try/except would be swallowed as a FETCH FAILURE — the marker that
        suppresses caching — so the memo must never be able to raise.
        """
        return self.__dict__.setdefault("_own_fetch_at", {})

    def _note_own_fetch(self, ticker: str) -> None:
        memo = self._own_fetch_map()
        memo.pop(ticker.upper(), None)          # re-insert so the order is by recency
        memo[ticker.upper()] = time.monotonic()
        if len(memo) > _OWN_FETCH_MAX_ENTRIES:
            for stale in list(memo)[: len(memo) - _OWN_FETCH_MAX_ENTRIES]:
                memo.pop(stale, None)

    def _fetched_own_window(self, ticker: str) -> bool:
        stamp = self._own_fetch_map().get(ticker.upper())
        return stamp is not None and (time.monotonic() - stamp) < _OWN_FETCH_TTL

    def _note_own_store(self, ticker: str) -> None:
        """Our fetched window is in the table now (see `_own_stored_at`). Runs on the
        persist thread too, so it never raises and evicts over a list copy."""
        memo = self.__dict__.setdefault("_own_stored_at", {})
        memo.pop(ticker.upper(), None)          # re-insert so the order is by recency
        memo[ticker.upper()] = time.monotonic()
        for stale in list(memo)[: max(0, len(memo) - _OWN_FETCH_MAX_ENTRIES)]:
            memo.pop(stale, None)

    def _stored_own_window(self, ticker: str) -> bool:
        stamp = self.__dict__.get("_own_stored_at", {}).get(ticker.upper())
        return stamp is not None and (time.monotonic() - stamp) < _OWN_FETCH_TTL

    def _note_own_coverage(self, ticker: str, covered_since: datetime) -> None:
        memo = self.__dict__.setdefault("_own_coverage", {})
        memo.pop(ticker.upper(), None)
        memo[ticker.upper()] = (time.monotonic(), covered_since)
        # A list copy: this runs on the persist thread while requests read the map.
        for stale in list(memo)[: max(0, len(memo) - _OWN_FETCH_MAX_ENTRIES)]:
            memo.pop(stale, None)

    def _own_coverage_since(self, ticker: str) -> Optional[datetime]:
        entry = self.__dict__.get("_own_coverage", {}).get(ticker.upper())
        if entry is None or (time.monotonic() - entry[0]) >= _OWN_FETCH_TTL:
            return None
        return entry[1]

    @classmethod
    def _news_change(
        cls, articles: List[Dict[str, Any]], current: int, previous: int, hours: int,
    ) -> Tuple[float, bool]:
        """``(percent change, measured)`` against the window before this one.

        Unmeasured → ``(0.0, False)``: the loaded set does not reach back two windows, or
        the earlier window held nothing (a percentage over zero does not exist)."""
        covered = getattr(articles, "covered_since", None) or _oldest_instant(articles)
        needed = datetime.now(timezone.utc) - timedelta(hours=hours * 2)
        reaches = covered is not None and covered <= needed + (
            _COVERAGE_TOLERANCE if hours > 24 else timedelta(0)
        )
        if not reaches or (previous == 0 and current > 0):
            return 0.0, False
        return cls._pct_change(float(current), float(previous)), True

    async def get_sentiment(
        self, ticker: str, social_ticker: Optional[str] = None,
        is_crypto: bool = False,
    ) -> SentimentAnalysisResponse:
        ticker = (ticker or "").strip().upper()
        if not ticker:
            # Refused at the door. `_fetch_news("")` reaches `fmp.get_stock_news` with no
            # `symbols` filter, and FMP answers THAT with its default Apple feed — ~1,000
            # Apple rows persisted under `ticker=""` and read back as some other company's
            # mood. A blank ticker is a caller bug, never a market-wide request.
            raise ValueError("sentiment requires a ticker")
        # For crypto: FMP uses "ETHUSD"; the endpoints hand over the bare base ("ETH") as
        # `social_ticker`, and the social service applies ApeWisdom's own key for a coin
        # ("ETH.X") from `is_crypto` — see `social_mentions_service.apewisdom_key`. A crypto
        # caller that passes only the pair gets the ONE pair→base strip here (`USDT` before
        # `USD`, and never on a base that merely ends in USD — `TUSD` stays `TUSD`); the
        # social service never strips, so the strip happens exactly once on every path.
        if social_ticker:
            social_key = social_ticker.upper()
        elif is_crypto:
            social_key = crypto_base_symbol(ticker)
        else:
            social_key = ticker
        # `is_crypto` is REQUEST state and is threaded down as a parameter. It used to be
        # stashed on `self` — and `get_sentiment_service()` returns a process-wide
        # SINGLETON, so a concurrent request overwrote it between the write here and the
        # read in `_fetch_news`. There are real awaits in between (`_get_articles` does
        # `await asyncio.to_thread(self._load_from_db, ...)`, a genuine thread hop), so
        # the interleaving is ordinary, not exotic: a crypto request flips the flag and a
        # stock request in flight then fetches `/news/crypto?symbols=AAPL`, which returns
        # ZERO articles — the Analysis tab renders a price-only sentiment with all three
        # bullish/bearish/neutral counts at 0.

        cached = _cache_get(f"sentiment:{ticker}")
        if cached is not None:
            return cached

        social_svc = get_social_mentions_service()

        # Wrap social calls with a timeout. ApeWisdom cold cache can
        # take 60+ seconds (paginated fetch with delays), so allow enough
        # time for the initial cache build. Subsequent calls are instant.
        async def _social_24h():
            return await asyncio.wait_for(
                social_svc.get_mentions_24h(social_key, is_crypto=is_crypto), timeout=45
            )

        async def _social_7d():
            return await asyncio.wait_for(
                social_svc.get_mentions_7d(social_key, is_crypto=is_crypto), timeout=45
            )

        # Parallel fetch: news + price + historical + social (24h + 7d)
        results = await asyncio.gather(
            self._get_articles(ticker, is_crypto=is_crypto),
            self._fetch_price_data(ticker),
            self._fetch_historical_prices(ticker),
            _social_24h(),
            _social_7d(),
            return_exceptions=True,
        )

        articles = results[0] if not isinstance(results[0], Exception) else []
        # Was the news arm MEASURED? False when the feed FAILED (an `EmptyAfterFailure`
        # from `_get_articles`, or the fetch raised): its 0 articles / 0-0-0 counts are
        # then an outage, not a quiet week, and the reading must not be cached.
        news_known = (
            not isinstance(results[0], Exception)
            and not getattr(articles, "fetch_failed", False)
        )
        price_data = results[1] if not isinstance(results[1], Exception) else {}
        hist_prices = results[2] if not isinstance(results[2], Exception) else []
        # A timeout / exception is an UNKNOWN count, never a measured zero.
        social_24h = results[3] if not isinstance(results[3], Exception) else (0, 0, False)
        social_7d = results[4] if not isinstance(results[4], Exception) else (0, 0, False)

        for i, name in enumerate(["articles", "price", "historical", "social_24h", "social_7d"]):
            if isinstance(results[i], Exception):
                logger.warning(f"Sentiment fetch '{name}' failed for {ticker}: {results[i]}")

        social_cur_24h, social_prev_24h, social_known_24h = social_24h
        social_cur_7d, social_prev_7d, social_known_7d = social_7d

        logger.info(
            f"Sentiment data for {ticker}: "
            f"articles={len(articles)}, "
            f"social_24h={social_cur_24h}, social_7d={social_cur_7d}"
        )

        # ── Price momentum scores ─────────────────────────────
        price_score_24h = self._compute_price_sentiment(price_data)
        price_score_7d = self._compute_price_sentiment_7d(hist_prices)
        # Did the price arm actually MEASURE anything? Both helpers now answer None for an
        # unusable input, so this is read from the SCORES rather than inferred from the
        # inputs. The old `bool(price_data) or bool(hist_prices)` was true for a payload
        # that was non-empty but unusable — a quote with no change field, a one-row history
        # — and it was also a single flag across BOTH windows, so a present 24h quote made
        # the 7-day arm look measured when it had no history at all.
        has_price_data = price_score_24h is not None or price_score_7d is not None

        # ── 24-hour window ────────────────────────────────────────
        (news_score_24h, news_cur_24h, news_prev_24h,
         news_bull_24h, news_bear_24h, news_neut_24h) = (
            self._compute_news_score(articles, hours=24)
        )
        social_score_24h = self._compute_social_buzz_score(
            social_cur_24h, social_prev_24h
        )

        has_news_24h = news_cur_24h > 0
        has_social_24h = social_cur_24h > 0
        combined_24h = self._combine_scores(
            news_score_24h, social_score_24h,
            has_social_24h, has_news_24h, price_score_24h,
        )

        # ── 7-day window ──────────────────────────────────────────
        (news_score_7d, news_cur_7d, news_prev_7d,
         news_bull_7d, news_bear_7d, news_neut_7d) = (
            self._compute_news_score(articles, hours=168)
        )
        social_score_7d = self._compute_social_buzz_score(
            social_cur_7d, social_prev_7d
        )

        has_news_7d = news_cur_7d > 0
        has_social_7d = social_cur_7d > 0
        combined_7d = self._combine_scores(
            news_score_7d, social_score_7d,
            has_social_7d, has_news_7d, price_score_7d,
        )

        logger.info(
            f"Sentiment scores for {ticker} — "
            f"price_24h={price_score_24h} price_7d={price_score_7d} | "
            f"24h: news={news_score_24h}({news_cur_24h} articles) "
            f"social={social_score_24h}({social_cur_24h} mentions) "
            f"combined={combined_24h} | "
            f"7d: news={news_score_7d}({news_cur_7d} articles) "
            f"social={social_score_7d}({social_cur_7d} mentions) "
            f"combined={combined_7d}"
        )

        news_change_24h, news_change_24h_known = self._news_change(
            articles, news_cur_24h, news_prev_24h, 24)
        news_change_7d, news_change_7d_known = self._news_change(
            articles, news_cur_7d, news_prev_7d, 168)
        if not (news_change_24h_known and news_change_7d_known):
            logger.info(
                "Sentiment for %s: news change unmeasured (24h known=%s, 7d known=%s) — "
                "the loaded articles do not reach the earlier window",
                ticker, news_change_24h_known, news_change_7d_known,
            )

        response = SentimentAnalysisResponse(
            symbol=ticker,
            # 24h
            mood_score=combined_24h,
            last_24h_mood=self._score_to_mood(combined_24h),
            social_mentions=float(social_cur_24h),
            social_mentions_change=self._pct_change(
                float(social_cur_24h), float(social_prev_24h)
            ),
            social_mentions_known=bool(social_known_24h),
            news_known=bool(news_known),
            news_articles=news_cur_24h,
            news_articles_change=news_change_24h,
            news_bullish=news_bull_24h,
            news_bearish=news_bear_24h,
            news_neutral=news_neut_24h,
            # 7d
            mood_score_7d=combined_7d,
            last_7d_mood=self._score_to_mood(combined_7d),
            social_mentions_7d=float(social_cur_7d),
            social_mentions_change_7d=self._pct_change(
                float(social_cur_7d), float(social_prev_7d)
            ),
            social_mentions_7d_known=bool(social_known_7d),
            news_articles_7d=news_cur_7d,
            news_articles_change_7d=news_change_7d,
            news_bullish_7d=news_bull_7d,
            news_bearish_7d=news_bear_7d,
            news_neutral_7d=news_neut_7d,
            social_data_available=has_social_24h or has_social_7d,
        )
        response = SentimentReading(
            **response.model_dump(),
            news_change_known=news_change_24h_known,
            news_change_7d_known=news_change_7d_known,
            mood_known=bool(has_news_24h or has_social_24h or price_score_24h is not None),
            mood_7d_known=bool(has_news_7d or has_social_7d or price_score_7d is not None),
        )

        # ⚠️ REFUSE TO CACHE A TOTAL FAILURE. If no arm produced a signal, every score
        # above is the neutral sentinel 50, and `_score_to_mood(50)` renders a confident
        # "Neutral" — a fabricated fact, not an absence. Caching it makes that fabrication
        # STICKY for the full TTL, so a 60-second CoinGecko rate-limit becomes 15 minutes
        # of wrong sentiment on every crypto screen.
        #
        # This is the "a cached failure is byte-identical to a real empty answer" trap: no
        # TTL can fix it, the WRITER has to refuse. Returning uncached means the next
        # request retries.
        if not (has_news_24h or has_social_24h or has_news_7d or has_social_7d
                or has_price_data):
            logger.warning(
                "Sentiment for %s had NO usable signal (news/social/price all empty) — "
                "returning a neutral reading UNCACHED so the next request retries",
                ticker,
            )
            return response

        # Same refusal for a PARTIAL failure on the news arm. A measured price arm used
        # to be enough to cache the whole reading, so one FMP `news/stock` outage on a
        # ticker with no `ticker_news_cache` rows pinned "0 articles, ▲0 =0 ▼0" for the
        # full 15 min TTL — a fabricated quiet week, not a degraded answer.
        if not news_known:
            logger.warning(
                "Sentiment for %s: news arm FAILED (%s) — returning the reading UNCACHED "
                "so the next request retries the feed",
                ticker, getattr(articles, "reason", "fetch raised") or "fetch failed",
            )
            return response

        _cache_set(f"sentiment:{ticker}", response)
        return response

    # ── Article pipeline (DB-backed) ─────────────────────────────

    async def _get_articles(
        self, ticker: str, is_crypto: bool = False
    ) -> List[Dict[str, Any]]:
        """
        Get articles from DB cache, refreshing from FMP if stale.

        Returns articles in a unified format with publishedDate and
        sentiment fields suitable for scoring.
        """
        # Check if DB has fresh enough articles for this ticker
        db_articles = await asyncio.to_thread(
            self._load_from_db, ticker
        )

        if db_articles is not None:
            logger.info(
                f"Sentiment DB cache HIT for {ticker}: "
                f"{len(db_articles)} articles"
            )
            return db_articles

        # DB is stale or empty — fetch from FMP
        logger.info(f"Sentiment DB cache MISS for {ticker} — fetching FMP")
        fmp_articles = await self._fetch_news(ticker, is_crypto=is_crypto)

        if not fmp_articles:
            if not getattr(fmp_articles, "fetch_failed", False):
                # A MEASURED empty feed: FMP has nothing new, so the stored rows are as
                # current as they can be — fresh for the stamp's TTL. Without this, a
                # ticker with old stored rows and a quiet feed would refetch on every
                # request past the 15-minute result cache. A FAILED feed never stamps:
                # the next request must retry it.
                self._note_own_store(ticker)
            # Try loading stale DB data as fallback
            stale = await asyncio.to_thread(
                self._load_from_db, ticker, stale_ok=True
            )
            if stale:
                logger.info(
                    f"Using stale DB articles for {ticker}: {len(stale)}"
                )
                if (getattr(fmp_articles, "fetch_failed", False)
                        and isinstance(stale, _CoveredArticles)):
                    # The newest stories are missing, so no change is measurable.
                    stale.covered_since = datetime.now(timezone.utc)
                return stale
            # No stale rows either. A FAILED feed keeps its marker, so `get_sentiment` reads
            # the count as UNKNOWN and refuses to cache it; a measured empty one is zero.
            return fmp_articles

        # Persist to DB in background (fire-and-forget)
        asyncio.get_running_loop().run_in_executor(
            None, self._persist_articles, ticker, fmp_articles
        )

        return fmp_articles

    def _load_from_db(
        self, ticker: str, stale_ok: bool = False,
    ) -> Optional[List[Dict[str, Any]]]:
        """Load cached articles from Supabase ticker_news_cache."""
        try:
            cutoff = (
                datetime.now(timezone.utc) - timedelta(days=14)
            ).isoformat()

            result = (
                self.supabase.table("ticker_news_cache")
                .select(
                    "headline, summary, sentiment, "
                    "sentiment_confidence, published_at, "
                    "source_name, cached_at"
                )
                .eq("ticker", ticker)
                .gte("published_at", cutoff)
                .order("published_at", desc=True)
                .execute()
            )

            if not result.data:
                return None

            # Check freshness. FRESH = this process STORED the ticker's own 14-day window
            # within the 4 h TTL (`_stored_own_window`: the merge upsert succeeded, or the
            # feed had nothing new); otherwise the newest `cached_at` within 4 h. The
            # stored stamp comes FIRST because `_persist_articles` no longer re-stamps
            # `cached_at` on rows that already exist (the Updates sweeper reads it as a
            # story's arrival): for a thin ticker whose refetch brought no new story,
            # max(cached_at) stays old after our own fetch, and judged on it alone every
            # request past the 15-minute result cache would refetch two FMP pages, forever.
            # ⚠️ Never the FETCH memo here (`_fetched_own_window`, coverage rule only): it
            # is stamped before the fire-and-forget persist, so a lost write — or a reader
            # that lands before the write — would pass the OLD rows off as fresh for 4 h
            # and cache a confident "0 articles". The stamp is per process, so a restart
            # costs one extra fetch — the max(cached_at) fallback below.
            if not stale_ok:
                latest_cached = "" if self._stored_own_window(ticker) else max(
                    (r.get("cached_at") or "") for r in result.data
                )
                if latest_cached:
                    cached_dt = datetime.fromisoformat(
                        latest_cached.replace("Z", "+00:00")
                    )
                    age = datetime.now(timezone.utc) - cached_dt
                    if age > timedelta(seconds=_DB_REFRESH_TTL):
                        logger.info(
                            f"DB cache STALE for {ticker} "
                            f"(age={age})"
                        )
                        return None
                # Fresh is not the same as COMPLETE. `NewsCacheService` (News tab, Updates
                # sweeper) writes its own 50-row page into this table every few hours — the
                # chat tool writes 8 — and `cleanup_expired_cache` prunes anything older
                # than 6 h, so for a heavily covered ticker the table held ~50 rows all
                # younger than a day, `cached_at` was always fresh, this method never
                # fetched its own 14-day set, and the 24h and 7d windows scored the SAME
                # articles ("Last 7D" changed nothing; ETH: 58 rows, oldest 16.8 h).
                #
                # ⚠️ Coverage alone CANNOT be the rule. `_fetch_news` is capped at
                # `_NEWS_MAX_PAGES` × `_NEWS_PAGE_SIZE` = 500 rows, and a ticker publishing
                # ~190 articles a day (BTC, measured) spans only ~2.6 days in 500 — so its
                # own freshly-persisted set would be judged "truncated" too, and every
                # request past the 15-min result cache would refetch, forever. The second
                # clause is therefore "and we have not already pulled our own window for
                # this ticker recently": FMP has no more to give until that memo expires.
                oldest = min(
                    (to_utc_instant(r.get("published_at") or "") for r in result.data
                     if to_utc_instant(r.get("published_at") or "") is not None),
                    default=None,
                )
                window_start = datetime.now(timezone.utc) - timedelta(days=_NEWS_WINDOW_DAYS)
                covers_window = oldest is not None and oldest <= window_start
                if not covers_window and not self._fetched_own_window(ticker):
                    oldest_age_h = (
                        (datetime.now(timezone.utc) - oldest).total_seconds() / 3600
                        if oldest is not None else None
                    )
                    logger.info(
                        "DB cache TRUNCATED for %s: %d rows, oldest %s h old — a cached "
                        "page, not the %d-day window; fetching",
                        ticker, len(result.data),
                        f"{oldest_age_h:.1f}" if oldest_age_h is not None else "?",
                        _NEWS_WINDOW_DAYS,
                    )
                    return None

            # Convert DB rows to article-like dicts for scoring
            articles = []
            for row in result.data:
                articles.append({
                    "title": row.get("headline") or "",
                    "text": row.get("summary") or "",
                    "publishedDate": row.get("published_at") or "",
                    "sentiment": row.get("sentiment") or "",
                    "site": row.get("source_name") or "",
                })
            # Our own stored window knows how far back it is complete; any other set is
            # trusted only as far as its oldest story.
            since = self._own_coverage_since(ticker)
            if since is None or len(result.data) >= _DB_ROW_CAP:
                since = _oldest_instant(articles)
            return _CoveredArticles(articles, since)

        except Exception as e:
            logger.warning(
                f"DB article load failed for {ticker}: {e}"
            )
            return None

    def _persist_articles(
        self, ticker: str, articles: List[Dict[str, Any]]
    ):
        """Upsert FMP articles into ticker_news_cache.

        ⚠️ `ticker_news_cache` is OWNED BY `NewsCacheService`, which runs a 6-hour TTL and
        fills `sentiment` / `sentiment_confidence` from Gemini. This method writes the same
        rows — same table, same `(ticker, external_id)` conflict key, `external_id` being the
        article URL in both — so it used to do two destructive things on every sentiment
        request:

          1. Stamp `expires_at` **14 days** out. `NewsCacheService._get_cached` gates
             freshness solely on `.gte("expires_at", now)`, so those rows read as fresh for a
             fortnight and the News tab simply STOPPED refreshing for that ticker.
          2. Overwrite the Gemini-derived `sentiment` with a keyword classifier's guess —
             destroying AI enrichment the user's credits paid for, and replacing it with
             something materially worse.

        Both are fixed by matching the owner's TTL and not touching the AI columns. The
        keyword classification is still computed for THIS response; it is just never
        persisted over the owner's data.
        """
        now = datetime.now(timezone.utc)
        # Match NewsCacheService's 6-hour TTL. Anything longer freezes the News tab.
        expires = (now + _NEWS_CACHE_TTL).isoformat()
        rows = []
        sources: List[Dict[str, Any]] = []   # the raw article behind each row
        # In-batch dedup on the conflict key. FMP regularly returns the same article
        # URL twice in one response, and `.upsert(rows, on_conflict="ticker,external_id")`
        # then hits Postgres 21000 — "ON CONFLICT DO UPDATE command cannot affect row a
        # second time" — which aborts the ENTIRE batch, not just the duplicate. The
        # owner of this table (NewsCacheService) was given exactly this guard; this
        # second writer never was, so its whole contribution was silently lost.
        seen_external_ids: set = set()
        # The OWNER's identity for an article (`url[:500]` here, since a row without a url is
        # skipped). Writing the full URL made a >500-char link a SECOND cache row beside the
        # owner's truncated one: both were enriched (billed twice) and both logged to the
        # news-tone chart under different keys, so the article counted twice.
        from app.services.news_cache_service import article_external_id

        for i, a in enumerate(articles):
            url = a.get("url") or ""
            title = a.get("title") or ""
            text = a.get("text") or ""
            published = a.get("publishedDate") or ""

            if not url or not title:
                continue
            external_id = article_external_id(a, i)
            if external_id in seen_external_ids:
                continue
            seen_external_ids.add(external_id)
            # `published_at` is timestamptz. An article with no/garbage publishedDate
            # sent "" and Postgres rejected the whole batch with 22007 (invalid input
            # syntax). Drop the value, keep the row — the column is nullable and the
            # article is still worth caching.
            # Normalised to a true UTC instant, not just validated. FMP's
            # publishedDate is a NAIVE America/New_York wall clock, and this column
            # is `timestamptz`: writing the raw string made Postgres apply the
            # session zone (UTC) and backdate every row by the ET offset. This
            # writer shares `(ticker, external_id)` with NewsCacheService, so the
            # two must interpret the wall clock identically or the same article's
            # timestamp depends on who wrote it last.
            _published_dt = to_utc_instant(published)
            published = _published_dt.isoformat() if _published_dt is not None else None

            # Score sentiment using keyword classifier
            combined = f"{title} {text[:300]}"
            classification = _classify_headline(combined)
            sentiment_db = _sentiment_label_to_db(classification)
            confidence = 60 if classification != "neutral" else 40

            sources.append(a)
            rows.append({
                "ticker": ticker,
                "external_id": external_id,  # the owner's key (url, capped at 500)
                "headline": title[:500],
                "summary": (text or "")[:2000],
                # `sentiment` / `sentiment_confidence` are DELIBERATELY NOT WRITTEN.
                # NewsCacheService fills them from Gemini and the user's credits paid for
                # that; overwriting them with `_classify_headline`'s keyword guess destroyed
                # the enrichment and replaced it with something materially worse. The
                # classification above is still used for THIS response.
                # PUBLISHER-FIRST, matching `NewsCacheService._build_and_cache_rows`,
                # which owns this table. Both writers upsert on the same
                # `(ticker, external_id)` key, so a disagreement here does not
                # merely differ — it CLOBBERS. This used to be `site`-first, and
                # production held the same outlet under both spellings
                # ("The Motley Fool" and "fool.com", "CNBC Television" and
                # "youtube.com") depending on which writer touched the row last,
                # with the domain form winning because this path ran later.
                "source_name": a.get("publisher") or a.get("site") or a.get("source") or "",
                "published_at": published,  # None when unparseable — see above
                "thumbnail_url": a.get("image") or "",
                "article_url": url,
                # `cached_at` is DELIBERATELY NOT in the merge row: it is a FIRST-WRITE
                # stamp, set only by the create-only pre-pass below (and by the column's
                # `now()` default if the merge creates the row). The Updates sweeper reads
                # max(published_at, cached_at) as a story's ARRIVAL (`_newest_arrival`), so
                # re-stamping every existing row of this ticker on a sentiment refresh made
                # week-old stories look like they had just landed and broke held move
                # cards for nothing. `NewsCacheService` never re-stamps it either
                # (`_first_write_columns`). This service's own 4-hour freshness rule reads
                # its STORED stamp first for the same reason — see `_load_from_db`.
                # `expires_at` stays in the merge row, reviving a FETCHED row that had
                # expired (review #4, 2026-12-21, weighed): without it this write creates
                # older rows live below an expired newer one, a hole every News-tab reader
                # skips until the newest page lapses. A revival lands mid-list — a reader
                # mid-walk may see one story twice — the same trade the Market feed makes.
                "expires_at": expires,
            })

        if not rows:
            return

        # A NEW row gets its ticker chips here, or never: the merge below must leave
        # `related_tickers` out (it would strip the tickers the model added to a row that
        # exists), so a row it creates takes the column's empty default. Create-only —
        # which is also why `cached_at` is set HERE and only here (`ignore_duplicates`
        # never touches an existing row).
        from app.services.news_cache_service import NewsCacheService
        first_seen = now.isoformat()
        try:
            self.supabase.table("ticker_news_cache").upsert(
                [
                    {
                        **row,
                        "related_tickers": NewsCacheService._parse_tickers(raw, ticker),
                        "cached_at": first_seen,
                    }
                    for row, raw in zip(rows, sources)
                ],
                on_conflict="ticker,external_id",
                ignore_duplicates=True,
                returning="minimal",
            ).execute()
        except Exception as e:
            logger.warning(
                "Sentiment create-only news pre-pass failed for %s: %s: %s — new rows may "
                "have empty related_tickers", ticker, type(e).__name__, e,
            )

        try:
            # Batch upsert (Supabase handles UNIQUE constraint)
            self.supabase.table("ticker_news_cache").upsert(
                rows, on_conflict="ticker,external_id"
            ).execute()
            logger.info(
                f"Persisted {len(rows)} articles for {ticker} "
                f"to ticker_news_cache"
            )
            self._renew_news_group(ticker, rows, expires)
            # Only HERE, after the write landed: the freshness rule trusts this stamp
            # (`_load_from_db`), so a failed merge leaves it unset and the next read
            # past the result cache falls back to max(cached_at) and refetches.
            self._note_own_store(ticker)
            since = getattr(articles, "covered_since", None)
            if since is not None:
                self._note_own_coverage(ticker, since)
        except Exception as e:
            logger.warning(
                "Article persist failed for %s: %s: %s — the window is not marked stored, "
                "so freshness falls back to max(cached_at)", ticker, type(e).__name__, e,
            )

    def _renew_news_group(self, ticker: str, rows: List[Dict[str, Any]], expires: str) -> None:
        """Renew every LIVE row of the ticker published at or after this write's oldest
        instant to this write's expiry, as the news owner's newest-page writes do
        (`NewsCacheService._build_and_cache_rows`).

        Why (review #4, 2026-12-21): the news pager's offsets assume no row expires before
        an older one, and FMP stamps batches to the same second. A same-second neighbour
        this write did not send kept its old expiry and lapsed first; written back later,
        it sat at a place a reader had already counted past. Live rows only: an expired
        row this write did not fetch is never revived mid-list (the merge revives only the
        rows it fetched). Never shortened, never a row dated over 2 h ahead, no column but
        `expires_at`. Best-effort: a failure is logged, the next write retries it."""
        from app.services.news_cache_service import NewsCacheService

        now = datetime.now(timezone.utc)
        future_limit = now + timedelta(hours=NewsCacheService._MARKET_FUTURE_SKEW_HOURS)
        dated = [
            t for t in (to_utc_instant(r.get("published_at")) for r in rows)
            if t is not None and t <= future_limit
        ]
        if not dated:
            return
        try:
            (
                self.supabase.table("ticker_news_cache")
                .update({"expires_at": expires}, returning="minimal")
                .eq("ticker", ticker)
                .gte("published_at", min(dated).isoformat())
                .lte("published_at", future_limit.isoformat())
                .gte("expires_at", now.isoformat())
                .lt("expires_at", expires)
                .execute()
            )
        except Exception as e:
            logger.warning(
                "Sentiment news expiry renewal failed for %s: %s: %s — a same-second group "
                "or a newer row may expire before this write's rows; the next write renews "
                "them", ticker, type(e).__name__, e,
            )

    # ── Data fetching ─────────────────────────────────────────────

    async def _fetch_news(
        self, ticker: str, is_crypto: bool = False
    ) -> List[Dict[str, Any]]:
        """
        Fetch news articles from FMP for the last 14 days.

        Returns raw (unfiltered) articles. Filtering by ticker
        is done after all parallel fetches complete so we can
        use the company name from the price/quote data.

        Both asset classes get the same 14-day window and up to `_NEWS_MAX_PAGES` pages.
        The crypto branch used to ask for `limit=1000` with NO window — FMP capped that at
        the newest 250 rows whatever their age, so a coin's "7 days" was however far back
        250 articles reached (under a day for ETH/BTC). Page 1 is only requested when page
        0 came back full AND still younger than the window; a page-1 failure keeps page 0.
        """
        try:
            now = datetime.now(timezone.utc)
            from_date = (now - timedelta(days=14)).strftime("%Y-%m-%d")
            to_date = now.strftime("%Y-%m-%d")
            window_start = now - timedelta(days=14)

            async def _page(page: int):
                if is_crypto:
                    return await self.fmp.get_crypto_news(
                        ticker=ticker, limit=_NEWS_PAGE_SIZE, page=page,
                        from_date=from_date, to_date=to_date,
                    )
                return await self.fmp.get_stock_news(
                    ticker=ticker, limit=_NEWS_PAGE_SIZE, page=page,
                    from_date=from_date, to_date=to_date,
                )

            articles = await _page(0)
            if not getattr(articles, "fetch_failed", False):
                # Our own window has been pulled for this ticker — the COVERAGE rule in
                # `_load_from_db` (FMP has no more to give a busy ticker until it expires).
                # Stamped on the FETCH, not on the persist, so a lost upsert cannot re-arm
                # the truncated-set refetch loop. Freshness never reads it: that is the
                # stored stamp (`_note_own_store`), set only once the write landed.
                self._note_own_fetch(ticker)
            if getattr(articles, "fetch_failed", False):
                # Keep the marker. `articles if articles else []` rebuilt a PLAIN `[]`
                # from an `EmptyAfterFailure`, so a 503'd feed scored as a measured
                # "0 articles, ▲0 =0 ▼0" — and, because the price arm was measured, the
                # whole reading was CACHED for 15 min (see `get_sentiment`).
                return articles
            articles = list(articles) if articles else []
            # A short page ends the feed: everything in the window was returned.
            complete = len(articles) < _NEWS_PAGE_SIZE

            for page in range(1, _NEWS_MAX_PAGES):
                last = articles[-_NEWS_PAGE_SIZE:] if articles else []
                if len(last) < _NEWS_PAGE_SIZE:
                    break                       # the previous page was not full: done
                oldest = min(
                    (to_utc_instant(a.get("publishedDate") or "") for a in last
                     if to_utc_instant(a.get("publishedDate") or "") is not None),
                    default=None,
                )
                if oldest is not None and oldest <= window_start:
                    complete = True
                    break                       # already reaches the window
                try:
                    more = await _page(page)
                except Exception as e:
                    logger.warning(
                        "FMP news page %d failed for %s, keeping %d rows: %s: %s",
                        page, ticker, len(articles), type(e).__name__, e,
                    )
                    break
                if getattr(more, "fetch_failed", False):
                    break
                complete = len(more or []) < _NEWS_PAGE_SIZE
                if not more:
                    break
                articles.extend(more)
            return _CoveredArticles(
                articles, window_start if complete else _oldest_instant(articles)
            )
        except Exception as e:
            # A RAISE is a failed fetch too: `get_stock_news` re-raises rate-limit and
            # auth errors (the plan-wide minute budget being exhausted is routine) rather
            # than degrading them, and a plain `[]` here laundered that into a measured
            # "0 articles" — cached 15 min, with the price arm — exactly the outage the
            # marker exists to keep out of the cache (W2 regress-C-1).
            logger.warning(
                f"FMP news fetch failed for {ticker}: {e}"
            )
            from app.integrations.fmp import EmptyAfterFailure
            return EmptyAfterFailure(f"{type(e).__name__}: {e}"[:200])

    async def _fetch_price_data(
        self, ticker: str
    ) -> Dict[str, Any]:
        """Fetch real-time quote for price momentum scoring."""
        try:
            return await price_source(self).get_quote(ticker)
        except Exception as e:
            logger.warning(f"Price data fetch failed for {ticker}: {e}")
            return {}

    async def _fetch_historical_prices(
        self, ticker: str
    ) -> List[Dict[str, Any]]:
        """Fetch ~10 days of historical prices for 7-day return calc.

        ⚠️ A degraded return here is NOT harmless. `_compute_price_sentiment_7d` maps an
        empty list to **50**, which the UI renders as a confident "Neutral" — a
        fabricated fact rather than a missing one. FMP 402s every crypto pair, so before
        the source gate below every coin's momentum arm silently reported neutral.
        """
        try:
            now = datetime.now(timezone.utc)
            from_date = (now - timedelta(days=12)).strftime("%Y-%m-%d")
            to_date = now.strftime("%Y-%m-%d")

            # ── Source gate ───────────────────────────────────────────────────────
            # The FMP branch is preserved verbatim and reachable via
            # `CRYPTO_PRICE_SOURCE=fmp`; nothing here is deleted.
            if (
                uses_coingecko_price(ticker)
                and str(settings.CRYPTO_PRICE_SOURCE or "").lower() != "fmp"
            ):
                from app.services.coingecko_adapter import crypto_base_symbol
                from app.services.crypto_service import get_crypto_service

                # Shared memo / dedup / negative-cache rules — see technical_analysis_service.
                hist = list(await get_crypto_service()._cg_history(crypto_base_symbol(ticker), 12))
                hist.sort(key=lambda p: p.get("date") or "")
                return hist

            raw = await self.fmp.get_historical_prices(ticker, from_date, to_date)
            if isinstance(raw, dict):
                hist = raw.get("historical", [])
            elif isinstance(raw, list):
                hist = raw
            else:
                hist = []
            hist.sort(key=lambda p: p.get("date") or "")
            return hist
        except Exception as e:
            logger.warning(f"Historical prices fetch failed for {ticker}: {e}")
            return []

    @staticmethod
    def _compute_price_sentiment_7d(hist_prices: List[Dict]) -> Optional[int]:
        """
        Derive a 0-100 sentiment score from 7-day price momentum.

        Computes the % change from ~7 days ago to latest close,
        then maps it the same way as daily: -5% → ~15, 0% → 50, +5% → ~85.

        🔴 Returns **None**, not 50, when the window cannot be measured. 50 is the exact
        middle of the scale, so `_score_to_mood(50)` renders a confident "Neutral" — and an
        unmeasurable price arm then carried 30-45% of the combined weight while asserting
        a fact. `_fetch_historical_prices`' own docstring has flagged this since the crypto
        gate went in; this is the other half of that fix, and it applies to equities too
        (FMP returns a short or empty series for recent listings and thin names).
        """
        if not hist_prices or len(hist_prices) < 2:
            return None

        latest_close = _finite(
            hist_prices[-1].get("close") or hist_prices[-1].get("adjClose")
        )
        # Find the price closest to 7 days ago
        target_idx = max(0, len(hist_prices) - 8)  # ~7 trading days back
        start_close = _finite(
            hist_prices[target_idx].get("close")
            or hist_prices[target_idx].get("adjClose")
        )

        # `is None` rather than truthiness, and finite-checked above: a NaN close defeats
        # BOTH `not x` and `x == 0` (every comparison against NaN is False), so it reached
        # `round(nan)` — a ValueError, i.e. a 500 rather than a degraded reading.
        if latest_close is None or start_close is None or start_close == 0:
            return None

        pct_change_7d = ((latest_close - start_close) / start_close) * 100
        # Use same mapping as daily but with gentler scaling (7d moves are larger)
        # -10% → ~15, -5% → ~32, 0% → 50, +5% → ~68, +10% → ~85
        scaled = 50 + (pct_change_7d * 3.5)
        return max(0, min(100, round(scaled)))

    # ── Social buzz scoring ─────────────────────────────────────

    @staticmethod
    def _compute_social_buzz_score(
        current: int, previous: int
    ) -> int:
        """
        Map Reddit mention count to a 0-100 buzz score.

        Uses logarithmic scale so both small and large tickers
        get meaningful scores:
          0 mentions → 30 (low buzz is slightly bearish)
          1-5 → 40, 5-20 → 50, 20-100 → 60-70,
          100-500 → 70-80, 500+ → 80-90

        Adjusted by trend: rising mentions boost +5, falling -5.
        """
        if current <= 0:
            return 30

        # Log scale: log2(mentions) mapped to 30-90 range
        # log2(1)=0, log2(5)≈2.3, log2(20)≈4.3, log2(100)≈6.6,
        # log2(500)≈9, log2(1000)≈10
        log_val = math.log2(current + 1)  # +1 to avoid log(0)
        # Map 0-10 log range to 35-85 score range
        base_score = 35 + (log_val / 10.0) * 50
        base_score = max(30, min(85, base_score))

        # Trend adjustment
        if previous > 0:
            if current > previous:
                base_score += 5
            elif current < previous:
                base_score -= 5

        return max(0, min(100, round(base_score)))

    # ── News scoring ─────────────────────────────────────────────

    def _compute_news_score(
        self, articles: List[Dict], hours: int
    ) -> Tuple[int, int, int, int, int, int]:
        """
        Returns (score_0_100, current_article_count, previous_article_count,
                 bullish_count, bearish_count, neutral_count).

        Scores each article using keyword classification on title + text.
        Classifies articles: score > 60 = bullish, < 40 = bearish, else neutral.
        """
        now = datetime.now(timezone.utc)
        # Compare INSTANTS, not strings. Two independent defects lived here:
        #
        #  1. FMP's publishedDate is a naive America/New_York wall clock while both
        #     cutoffs are UTC, so every article was effectively shifted by the ET
        #     offset (4h in EDT, 5h in EST). The densest hours of the prior session
        #     fell into "previous", so `news_articles` under-counted and
        #     `news_articles_change` was biased negative — a "24h" window that was
        #     really ~20h. An earlier fix addressed only ' ' vs 'T' and could not
        #     have caught this.
        #  2. `articles` is MIXED provenance — raw FMP rows carry `publishedDate`
        #     (naive ET) while rows read back from Supabase carry `published_at`
        #     (offset-aware UTC). No single string canonicalisation can order both;
        #     parsing each to a UTC instant is the only correct comparison.
        #
        # `to_utc_instant` is idempotent on already-aware values, so it is safe
        # across both shapes. An unparseable date sorts out of every window rather
        # than silently landing in "current".
        current_cutoff = now - timedelta(hours=hours)
        previous_cutoff = now - timedelta(hours=hours * 2)

        def _pub_instant(a: Dict) -> Optional[datetime]:
            return to_utc_instant(a.get("publishedDate") or a.get("published_at") or "")

        current, previous = [], []
        for a in articles:
            dt = _pub_instant(a)
            if dt is None:
                continue
            if dt >= current_cutoff:
                current.append(a)
            elif dt >= previous_cutoff:
                previous.append(a)

        logger.info(
            f"News scoring (hours={hours}): "
            f"total_fetched={len(articles)}, current={len(current)}, "
            f"previous={len(previous)}"
        )

        if not current:
            return 50, 0, len(previous), 0, 0, 0

        # Score every article and classify sentiment
        scores: List[float] = []
        bullish = 0
        bearish = 0
        neutral = 0
        for a in current:
            score = self._resolve_article_sentiment(a)
            scores.append(score)
            if score > 60:
                bullish += 1
            elif score < 40:
                bearish += 1
            else:
                neutral += 1

        avg_score = sum(scores) / len(scores)
        final = max(0, min(100, round(avg_score)))
        return final, len(current), len(previous), bullish, bearish, neutral

    @staticmethod
    def _resolve_article_sentiment(article: Dict) -> float:
        """
        Resolve sentiment for a single article. Returns 0-100 float.

        Priority:
          1. sentiment string label from DB cache -> fixed score
          2. keyword classification on title + text -> moderate score
        """
        # Tier 1: sentiment label (from DB cache or RSS feed)
        sent_label = (article.get("sentiment") or "").lower().strip()
        if sent_label in ("positive", "bullish"):
            return 80.0
        if sent_label in ("negative", "bearish"):
            return 20.0
        if sent_label == "neutral":
            return 50.0

        # Tier 2: keyword-based classification on title + text
        title = article.get("title") or article.get("headline") or ""
        text = article.get("text") or article.get("summary") or ""
        combined = f"{title} {text[:300]}"
        classification = _classify_headline(combined)

        if classification == "positive":
            return 75.0
        if classification == "negative":
            return 25.0
        return 50.0

    # ── Price momentum scoring ──────────────────────────────────

    @staticmethod
    def _compute_price_sentiment(price_data: Dict) -> Optional[int]:
        """
        Derive a 0-100 sentiment score from price momentum.

        Uses changesPercentage (daily % change) as the primary signal.
        Maps roughly: -5% or worse → ~15, 0% → 50, +5% or better → ~85.

        🔴 Returns **None** when there is no quote. The old docstring said "Always
        available since FMP's quote endpoint works per-ticker" — that stopped being true
        when entitlement enforcement began 402ing whole symbol classes, and the `return 50`
        it justified is a fabricated "Neutral" rather than an absence.
        """
        if not price_data:
            return None

        pct_change = _finite(
            price_data.get("changePercentage")
            if price_data.get("changePercentage") is not None
            else price_data.get("changesPercentage")
        )
        # An absent change is unknown, NOT a flat day: `or 0` mapped both to exactly 50.
        if pct_change is None:
            return None

        # Map % change to 0-100 using a sigmoid-like curve
        # Clamp to reasonable range and scale
        # -5% → ~15, -2% → ~35, 0% → 50, +2% → ~65, +5% → ~85
        scaled = 50 + (pct_change * 7)
        return max(0, min(100, round(scaled)))

    # ── Helpers ──────────────────────────────────────────────────

    @staticmethod
    def _combine_scores(
        news_score: int,
        social_score: int,
        has_social: bool,
        has_news: bool,
        price_score: Optional[int] = None,
    ) -> int:
        """
        Combine sentiment signals with adaptive weighting.

        All 3 available: 40% news + 30% social + 30% price
        News + price only: 55% news + 45% price
        Social + price only: 55% social + 45% price
        Price only: 100% price

        With the price arm UNMEASURABLE (`price_score is None`) the remaining arms are
        renormalised rather than blended against the neutral sentinel. Passing 50 in place
        of "unknown" gave a fabricated Neutral 30-45% of the vote and pulled every real
        reading toward the middle — the direction that most often flips a Bullish/Bearish
        verdict to Neutral, which is the one the UI treats as a fact.

        The price-PRESENT weights are unchanged on purpose: 55/45 is not a renormalisation
        of 40/30/30, so deriving them would silently move every existing score.
        """
        if price_score is None:
            if has_news and has_social:
                # 40 : 30 renormalised over the two that remain.
                return max(0, min(100, round(
                    news_score * (0.40 / 0.70) + social_score * (0.30 / 0.70)
                )))
            if has_news:
                return max(0, min(100, round(news_score)))
            if has_social:
                return max(0, min(100, round(social_score)))
            # Nothing measured at all. 50 is the only value left, and the caller REFUSES TO
            # CACHE this response precisely so the fabrication cannot become sticky.
            return 50
        if has_news and has_social:
            return max(0, min(100, round(
                news_score * 0.40
                + social_score * 0.30
                + price_score * 0.30
            )))
        if has_news:
            return max(0, min(100, round(
                news_score * 0.55 + price_score * 0.45
            )))
        if has_social:
            return max(0, min(100, round(
                social_score * 0.55 + price_score * 0.45
            )))
        return price_score

    @staticmethod
    def _score_to_mood(score: int) -> MarketMoodLevel:
        if score <= 30:
            return MarketMoodLevel.BEARISH
        if score <= 70:
            return MarketMoodLevel.NEUTRAL
        return MarketMoodLevel.BULLISH

    @staticmethod
    def _pct_change(current: float, previous: float) -> float:
        if previous == 0:
            return 100.0 if current > 0 else 0.0
        return round(((current - previous) / previous) * 100, 1)


# ── Singleton ─────────────────────────────────────────────────────

_service: Optional[SentimentService] = None


def get_sentiment_service() -> SentimentService:
    global _service
    if _service is None:
        _service = SentimentService()
    return _service
