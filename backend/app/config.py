"""
Application Configuration
Environment variables with Pydantic validation.
"""

from pathlib import Path
from typing import Literal, Optional
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from functools import lru_cache

# `backend/` — this file is `backend/app/config.py`.
_BACKEND_DIR = Path(__file__).resolve().parent.parent


#: The Gemini `thinking_level` values a *_THINKING_LEVEL setting may name (the encoder,
#: `integrations/gemini._thinking_fields`, sends one only to a model that accepts it).
GEMINI_THINKING_LEVELS = ("minimal", "low", "medium", "high")


class Settings(BaseSettings):
    # Application
    APP_NAME: str = "Caydex API"
    APP_VERSION: str = "2.0.0"
    DEBUG: bool = False
    ENVIRONMENT: str = "development"

    # Server
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    ALLOWED_ORIGINS: list[str] = ["*"]

    # Security
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    # 60 minutes, CAPPED (CC-10, 2026-11-26). The market-data routers gate on the token alone
    # (`get_current_user_id`, no users read), so an access token is the eviction window there: it
    # used to be 24 h, during which a deleted account, a reset password, a sign-out-all or a
    # revoked session kept reading FMP data. iOS refreshes a token before it expires (APIClient's
    # pre-flight), so a shorter life costs one refresh per hour of use, not a sign-in. A higher
    # value in the environment (`.env.example` long said 1440) is clamped with a WARNING rather
    # than failing the deploy — see `_cap_access_token_life`.
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    REFRESH_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7  # 7 days, sliding (each refresh renews it)

    # Server-side sessions (migration 214, SEC-3). A refresh token is single-use: presenting a
    # retired one again revokes its whole session (reuse detection) — unless it comes back within
    # this many seconds of its first use, when a sibling is issued instead. That covers a refresh
    # whose response was lost and is retried (APIClient's failover re-send, the restore loop) and
    # the app's restore and pre-flight refreshes racing on one token. 0 turns the grace off.
    REFRESH_TOKEN_REUSE_GRACE_SECONDS: int = Field(default=120, ge=0, le=600)
    # Successors one refresh token may have: its rotation plus grace re-issues. Past this, a
    # further presentation is reuse even inside the window (a loop replaying one token).
    REFRESH_TOKEN_MAX_CHILDREN: int = Field(default=3, ge=1, le=10)

    # Account deletion re-authentication (SEC-11). A request that carries a re-authentication
    # proof (`X-Caydex-Reauth`, minted by POST /auth/reauthenticate) is always checked. A request
    # WITHOUT one — every shipped build up to 1.03 — is accepted while this is False, so in-app
    # deletion keeps working there (App Review 5.1.1(v)); set it True once those builds are below
    # the minimum supported version. A session that signed in within
    # ACCOUNT_DELETE_RECENT_AUTH_SECONDS counts as re-authenticated either way.
    ACCOUNT_DELETE_REQUIRE_REAUTH: bool = False
    ACCOUNT_DELETE_RECENT_AUTH_SECONDS: int = Field(default=600, ge=60, le=3600)
    REAUTH_TOKEN_EXPIRE_SECONDS: int = Field(default=300, ge=60, le=900)

    @field_validator("ACCESS_TOKEN_EXPIRE_MINUTES", mode="after")
    @classmethod
    def _cap_access_token_life(cls, value: int) -> int:
        """At most 60 minutes, at least 5 (CC-10). Clamped with a WARNING, never a failed deploy:
        Railway may still carry the old `ACCESS_TOKEN_EXPIRE_MINUTES=1440` from `.env.example`, and
        refusing to boot over it would take the API down for a setting whose safe value is known.
        Below 5 every request would pre-flight a refresh."""
        import logging

        if value > 60:
            logging.getLogger(__name__).warning(
                "ACCESS_TOKEN_EXPIRE_MINUTES=%s is above the 60-minute cap (CC-10, 2026-11-26) — "
                "using 60. Remove the variable from the environment to silence this.", value)
            return 60
        if value < 5:
            logging.getLogger(__name__).warning(
                "ACCESS_TOKEN_EXPIRE_MINUTES=%s is below the 5-minute floor — using 5", value)
            return 5
        return value

    # Admin trigger token — when set, accepted via `X-Admin-Token` header
    # as an alternative to the email-based admin allowlist on admin
    # endpoints. Useful in dev for running scripted maintenance jobs
    # (sector_benchmarks recompute) without going through the auth flow.
    # Leave unset in production to force email-based auth.
    ADMIN_TOKEN: Optional[str] = None

    # Supabase
    SUPABASE_URL: str
    SUPABASE_SERVICE_ROLE_KEY: str
    SUPABASE_JWT_SECRET: Optional[str] = None
    SUPABASE_ANON_KEY: Optional[str] = None

    # Gemini AI
    GEMINI_API_KEY: str
    GEMINI_MODEL: str = "gemini-2.5-flash"
    GEMINI_MAX_TOKENS: int = 8192
    GEMINI_TEMPERATURE: float = 0.7
    GEMINI_CACHE_TTL: int = 3600  # seconds to cache API responses (saves quota)
    # Updates-screen Insights card model (news_insight_service.INSIGHT_MODEL).
    # None → gemini-2.5-flash-lite. It was read with getattr() but never declared,
    # so `extra="ignore"` dropped the variable and the override never worked. The
    # model id is part of every card's fingerprint: changing it re-keys every scope
    # (one controlled regeneration wave, bounded by the per-cycle and daily caps).
    INSIGHT_AI_MODEL: Optional[str] = None
    # The card writer for MOVE cards only (a big mover's card that explains the day's move,
    # 2026-11-27, `news_insight_service`). None → INSIGHT_AI_MODEL, so unset changes nothing. Not in
    # the fingerprint: a change applies from the next move card. Never a model switch by default.
    INSIGHT_JUMP_AI_MODEL: Optional[str] = None
    # The grounding judge for WEB-ONLY Insights cards (news_insight_service, 2026-11-13, owner:
    # "Add a grounding judge"): one call per web-only card (two with a conclusion repair's re-judge)
    # checks every claim against the 1-3
    # web pages it was written from, and the card is refused when the judge cannot answer. A
    # different, stronger model than the card writer on purpose. Not in the fingerprint. A retired
    # model fails EVERY web-only card closed (`web_only_judge: unavailable`) — documents/OWNER_TASKS.md.
    INSIGHT_WEB_ONLY_JUDGE_MODEL: str = "gemini-2.5-flash"

    # ── Per-feature models and thinking levels for the 2026-12-01 reroute ──
    # Google routes every gemini-2.5-flash request to gemini-3.5-flash-lite from 2026-12-01. These
    # settings let the owner's per-feature pick (measured 2026-11-16; documents/OWNER_TASKS.md, the
    # 2026-12-01 row) be a Railway variable change. EVERY DEFAULT KEEPS TODAY'S REQUEST: the model
    # defaults are the strings that used to be hard-coded, and a level of None sends no level.
    # A *_THINKING_LEVEL is minimal / low / medium / high (a typo fails the deploy). The encoder sends
    # it ONLY to a model that accepts it (gemini-3.5-flash-lite: all four; gemini-3.8-flash: low /
    # medium / high); on any other model "minimal" means off (budget 0 rules) and the others are
    # ignored, so the feature's thinking BUDGET applies (gemini-2.5-flash refuses every level).
    # Hard-coded until 2026-11-16 (etf_service / index_service / crypto_service `model_name=`):
    ETF_AI_MODEL: str = "gemini-2.5-flash"
    INDEX_AI_MODEL: str = "gemini-2.5-flash"
    CRYPTO_AI_MODEL: str = "gemini-2.5-flash"
    # The crypto snapshot sends no thinking budget (2.5-flash thinks dynamically); on 3.5-flash-lite
    # that is "minimal" = no thinking, and 9 of 15 measured snapshots then had a factual error.
    CRYPTO_AI_THINKING_LEVEL: Optional[str] = None
    # The marketing writer's Gemini call (writer_service.WRITER_MODEL; Claude first when
    # MARKETING_WRITER_PROVIDER=claude, this on any Claude failure). Read at import.
    MARKETING_WRITER_GEMINI_MODEL: str = "gemini-2.5-flash"
    # Report Stage A and the two post-assembly syntheses (core thesis, critical factors). None =
    # GEMINI_MODEL, the client default they used before. The synthesis level applies to both calls.
    REPORT_STAGE_A_MODEL: Optional[str] = None
    REPORT_SYNTHESIS_MODEL: Optional[str] = None
    REPORT_SYNTHESIS_THINKING_LEVEL: Optional[str] = None
    # The deep-research loop's `research_complete` asks for a "Brief summary" by default. True asks
    # for a 300-600-word memo instead: on 3.5-flash-lite the default gave ~470-char findings and a
    # Stage A that lost 4-12 to today's end to end; the memo gave 2,742 chars and parity (8-1-7).
    REPORT_AGENTIC_FINDINGS_MEMO: bool = False
    # Chat's flagship route (the cheap route never thinks). On a model that takes no level, low /
    # medium / high are ignored and CHAT_THINKING_BUDGET applies; "minimal" means off there
    # (budget 0 rules: 1 on gemini-2.5-flash).
    CHAT_THINKING_LEVEL: Optional[str] = None
    # The web-only Insights grounding judge (INSIGHT_WEB_ONLY_JUDGE_MODEL above).
    INSIGHT_WEB_ONLY_JUDGE_THINKING_LEVEL: Optional[str] = None
    # Theme insights (THEME_INSIGHTS_MODEL / THEME_INSIGHTS_THINKING_BUDGET below; budget 512 is 0
    # thought tokens on 3.5-flash-lite).
    THEME_INSIGHTS_THINKING_LEVEL: Optional[str] = None
    # The Learn weekly writer's Gemini path, and the topic step's call (LEARN_WRITER_MODEL), which
    # serves both the peg and the label. On 3.5-flash-lite without thinking the writer failed 3 of
    # 3 pieces (too short) and the peg copied bullet fragments; the label was valid at every level.
    LEARN_WRITER_THINKING_LEVEL: Optional[str] = None
    LEARN_TOPIC_THINKING_LEVEL: Optional[str] = None
    # The report's competitor list (2026-12-21, owner "10-K first, then AI";
    # services/competitor_map_service.py): Gemini reads the competition passages of the company's
    # latest annual report and lists the rivals it names, adding rivals from its own knowledge when
    # fewer than three check out. One call per company per 90 days (cached in
    # competitor_map_cache, migration 223). ENABLED=False → the old industry-peer list.
    COMPETITOR_MAP_ENABLED: bool = True
    COMPETITOR_MAP_MODEL: str = "gemini-3.8-flash"
    COMPETITOR_MAP_THINKING_LEVEL: Optional[str] = "low"
    # How long ONE report collection waits for a map that is not cached yet; the build goes on and
    # is stored for the next report. Capped well under the report's own deadline.
    COMPETITOR_MAP_TIMEOUT_SECONDS: float = Field(default=40.0, gt=0.0, le=110.0)

    @field_validator(
        "CRYPTO_AI_THINKING_LEVEL", "REPORT_SYNTHESIS_THINKING_LEVEL", "CHAT_THINKING_LEVEL",
        "INSIGHT_WEB_ONLY_JUDGE_THINKING_LEVEL", "THEME_INSIGHTS_THINKING_LEVEL",
        "LEARN_WRITER_THINKING_LEVEL", "LEARN_TOPIC_THINKING_LEVEL",
        "COMPETITOR_MAP_THINKING_LEVEL", mode="before",
    )
    @classmethod
    def _thinking_level(cls, value: object) -> Optional[str]:
        """Unset or blank → None (no level: today's request). Otherwise one of
        GEMINI_THINKING_LEVELS, case- and space-insensitive; anything else FAILS the deploy, because
        a silently ignored level would quietly change a feature's quality or cost."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(f"a thinking level must be text, got {value!r}")
        text = value.strip().lower()
        if not text:
            return None
        if text not in GEMINI_THINKING_LEVELS:
            raise ValueError(f"thinking level must be one of {', '.join(GEMINI_THINKING_LEVELS)}, "
                             f"got {value!r}")
        return text

    @field_validator("ETF_AI_MODEL", "INDEX_AI_MODEL", "CRYPTO_AI_MODEL",
                     "MARKETING_WRITER_GEMINI_MODEL", mode="before")
    @classmethod
    def _required_model(cls, value: object) -> object:
        """Trimmed (a Railway value with a stray space would reach the SDK as typed and 404). Unset
        or blank → "gemini-2.5-flash", the default: a blank must not silently become GEMINI_MODEL
        through `model_name or self.model_name`."""
        if value is None:
            return "gemini-2.5-flash"
        if isinstance(value, str):
            return value.strip() or "gemini-2.5-flash"
        return value

    @field_validator("COMPETITOR_MAP_MODEL", mode="before")
    @classmethod
    def _competitor_map_model(cls, value: object) -> object:
        """Trimmed; unset or blank → "gemini-3.8-flash", this setting's own default (the model the
        owner picked for Stage A, 2026-11-19), never GEMINI_MODEL by accident."""
        if value is None:
            return "gemini-3.8-flash"
        if isinstance(value, str):
            return value.strip() or "gemini-3.8-flash"
        return value

    @field_validator("EARNINGS_LIVE_EXTRACT_MODEL", mode="before")
    @classmethod
    def _extract_model(cls, value: object) -> object:
        """Trimmed like `_required_model` (a stray space reaches the SDK as typed and every release
        read 404s); unset or blank → "gemini-3.8-flash", this setting's own default (the owner's
        pick, 2026-11-19), never gemini-2.5-flash."""
        if value is None:
            return "gemini-3.8-flash"
        if isinstance(value, str):
            return value.strip() or "gemini-3.8-flash"
        return value

    @field_validator("REPORT_STAGE_A_MODEL", "REPORT_SYNTHESIS_MODEL", mode="before")
    @classmethod
    def _optional_model(cls, value: object) -> Optional[str]:
        """Unset or blank → None (GEMINI_MODEL, today's request)."""
        if isinstance(value, str) and not value.strip():
            return None
        return value.strip() if isinstance(value, str) else value

    # ── News features' switchable model (app/services/news_llm.py) ──
    # ONLY per-article sentiment + summary bullets and the sentiment backfill. Chat,
    # reports, the Insights card and the catalyst stay on Gemini whatever these say.
    # "gemini" (default) or "openai_compat" (DeepSeek, OpenAI, Qwen, Groq, OpenRouter …).
    # An unknown value or an incomplete openai_compat setup falls back to Gemini, logged.
    NEWS_LLM_PROVIDER: str = "gemini"
    # Scoped to the provider: on gemini a non-"gemini-" name (a leftover from a switch) falls
    # back to gemini-2.5-flash-lite, and openai_compat needs its own non-Gemini model name.
    NEWS_LLM_MODEL: str = "gemini-2.5-flash-lite"
    NEWS_LLM_BASE_URL: Optional[str] = None        # e.g. https://api.deepseek.com
    NEWS_LLM_API_KEY: Optional[str] = None
    # "json_object" (valid JSON only; the shape is in the prompt) or "json_schema" (OpenAI).
    NEWS_LLM_JSON_MODE: str = "json_object"
    # A JSON object merged into every openai_compat request, e.g. DeepSeek
    # {"thinking": {"type": "disabled"}} or OpenAI {"reasoning_effort": "minimal"}.
    NEWS_LLM_EXTRA_BODY: Optional[str] = None
    # openai_compat only: the output cap (Gemini's GEMINI_MAX_TOKENS on the default path) and
    # the field it is sent in — OpenAI's reasoning models refuse "max_tokens" and want
    # "max_completion_tokens".
    NEWS_LLM_MAX_TOKENS: int = 8192
    NEWS_LLM_MAX_TOKENS_FIELD: str = "max_tokens"
    # False for OpenAI reasoning models (gpt-5, o-series): they refuse any temperature but
    # their default, so the enrichment's temperature 0 (news_cache_service.
    # ENRICHMENT_TEMPERATURE, sent by the live feed AND the backfill) would 400 on every
    # batch. The calibration must then PASS at the model's default temperature.
    NEWS_LLM_SEND_TEMPERATURE: bool = True
    # openai_compat only: a TOTAL deadline per call (httpx's timeout bounds each read, and a
    # busy provider can hold a request open with keep-alive lines). Not retried when hit.
    NEWS_LLM_REQUEST_TIMEOUT_SECONDS: float = 120.0

    # ── Claude as a SECOND provider (app/services/llm_provider.py, 2026-10-30) ──
    # Owner: "it will not replace anything ... a second option like a fall back option". Four
    # roles only — the marketing writer and judge, the Learn weekly writer and judge (its support
    # checks included). Everything else stays on Gemini whatever these say. Per role "gemini"
    # (default: byte-identical to before) or "claude" (Claude first; any Claude failure, refusal,
    # timeout or used-up credits falls back to the same call on Gemini). Unknown → gemini + ERROR.
    # No key → every role is gemini. WEB service only: the media worker never holds this key.
    # The key also serves the marketing per-post art's brief and check (MARKETING_ART_*, below; 2026-11-15) —
    # Claude with NO fallback, through llm_provider.ClaudeOnly, never a role: these switches do not touch it.
    # Every Claude setting is CAYDEX_-prefixed on purpose: Claude Code sessions export CLAUDE_EFFORT,
    # ANTHROPIC_BASE_URL (and may export ANTHROPIC_API_KEY), so the plain names would silently steer a
    # local preview or calibration run (review 2026-10-30: CLAUDE_EFFORT=xhigh in this very shell).
    CAYDEX_ANTHROPIC_API_KEY: Optional[str] = None
    MARKETING_WRITER_PROVIDER: str = "gemini"
    MARKETING_JUDGE_PROVIDER: str = "gemini"
    LEARN_WRITER_PROVIDER: str = "gemini"
    LEARN_JUDGE_PROVIDER: str = "gemini"
    # Writer and judge are different models on purpose (a grader must not share the writer's
    # blind spots) — llm_provider refuses a judge model equal to the writer model, logged.
    CAYDEX_CLAUDE_WRITER_MODEL: str = "claude-sonnet-5-5"
    CAYDEX_CLAUDE_JUDGE_MODEL: str = "claude-opus-5-5"
    # low | medium | high | xhigh | max. Template prose and rubric grading: low is the cost floor.
    CAYDEX_CLAUDE_EFFORT: str = "low"
    CAYDEX_CLAUDE_MAX_TOKENS: int = Field(16000, ge=1024, le=32000)
    # A TOTAL deadline per Claude call. ONE attempt, never retried on Claude: a failure goes
    # straight to Gemini, so the marketing lease math adds exactly this once per model call. Capped
    # at 240 s: the lease (Gemini's worst call 572 s + this + the 60 s margin) must stay under the
    # worker's 15-minute poll session (marketing/main.py SCRIPT_POLL_BUDGET_SECONDS); a bad value
    # fails the deploy with the field named.
    CAYDEX_CLAUDE_REQUEST_TIMEOUT_SECONDS: float = Field(120.0, gt=0, le=240, allow_inf_nan=False)
    # After used-up credits, a 429 or an auth refusal, every role skips Claude for this long
    # (process-local). Used-up credits stay used up until the next billing cycle; an hour keeps
    # the retry cost to one failed call an hour. The marketing art makes no Claude call while it is
    # open, and opens it only on used-up credits or an auth refusal (never on a 429 or an overload).
    CAYDEX_CLAUDE_BREAKER_SECONDS: float = Field(3600.0, ge=0, le=86400, allow_inf_nan=False)

    # ── 90-day news-sentiment backfill (news_sentiment_backfill_service) ──
    # OFF by default: apply migration 181, deploy, run scripts/calibrate_sentiment_backfill.py,
    # then set true in Railway (documents/OWNER_TASKS.md §2).
    SENTIMENT_BACKFILL_ENABLED: bool = False
    SENTIMENT_BACKFILL_DAYS: int = 90
    # Model calls per ET day (one call = one batch of ≤25 articles through the LIVE enrichment
    # request, bullets included), a durable cross-instance cap. 3000 ≈ 75k articles ≈ $5/day
    # on flash-lite standard at worst, about half on Flex.
    SENTIMENT_BACKFILL_DAILY_CALLS: int = 3000
    # Gemini's 50%-off Flex tier, for the backfill ONLY (never chat, reports or live
    # summaries). Falls back to the standard tier once if Flex is busy.
    SENTIMENT_BACKFILL_FLEX: bool = True

    # Gemini "Grounding with Google Search" was RETIRED on 2026-10-02 (its terms: show a
    # grounded answer only to the user who asked, with Google's Search Suggestions, never
    # cached, modified or analysed). Its five features and their kill switches are gone —
    # PRICE_CATALYST_*, GEOPOLITICAL_*, INDUSTRY_OVERRIDE_AI_ENABLED,
    # COMPETITOR_INTEL_AI_ENABLED, MOAT_INTEL_AI_ENABLED, CHAT_WEB_SEARCH_*. A Railway
    # variable left with one of those names is ignored (`extra="ignore"`). The guard is
    # tests/test_no_google_search_grounding.py.

    # Financial Modeling Prep
    FMP_API_KEY: str
    FMP_BASE_URL: str = "https://financialmodelingprep.com/stable"

    # CoinGecko — the crypto price/history source (Basic plan: 300/min, 100K/month)
    COINGECKO_API_KEY: str = ""
    # Paid plans live on pro-api.coingecko.com; the Demo plan on api.coingecko.com. The
    # integration derives the auth header from this value (`CoinGeckoClient._auth_header`),
    # so changing plan is this one variable — never set a header separately.
    #
    # ⚠️ DEFAULTS TO THE PAID HOST ON PURPOSE. It used to default to `api.coingecko.com`,
    # and that default is a silent-failure machine: the demo host serves the public
    # endpoints ANONYMOUSLY with HTTP 200, so a deployment with no `COINGECKO_BASE_URL`
    # looked perfectly healthy while running on the free tier with the paid key ignored —
    # rate-limited to demo speed and capped at demo history. Verified 2026-09-08: our key
    # answers `/key` with `{"plan":"Basic",...}` on the pro host and error 10010 on the
    # demo one. A demo key needs the demo host set explicitly; the paid path is the default
    # because it is the one that fails LOUDLY when misconfigured.
    COINGECKO_BASE_URL: str = "https://pro-api.coingecko.com/api/v3"
    # Matches the Basic plan's published 300/min. This was 25 (a margin under the free
    # Demo plan's 30) — twelve times slower than what we pay for, and invisible because
    # the limiter just sleeps.
    COINGECKO_MAX_CALLS_PER_MINUTE: int = 300

    # ── Crypto data source ────────────────────────────────────────────────────────
    # FMP's crypto package is NOT on the Order Form, so every `…USD` pair 402s. Crypto
    # price + history therefore come from CoinGecko.
    #
    # This is a kill switch, not a migration flag: every FMP crypto call site is still
    # present and reachable by setting this to "fmp" — nothing was deleted, so buying the
    # package back is one environment variable. Same posture as `FMPClient`'s entitlement
    # manifest ("nothing is deleted, so buying a package later re-enables the feature").
    CRYPTO_PRICE_SOURCE: str = "coingecko"       # "coingecko" | "fmp"
    # CoinGecko Basic serves 2 years of history and answers HTTP 401 (error 10012) past
    # it. EVERY long-horizon crypto surface derives its reachability from this one number
    # — chart ranges, the 3Y/5Y/10Y/All-Time performance rows, the benchmark CAGR card.
    # Raise it to 10 if we ever move to the Analyst plan; do not scatter year literals.
    CRYPTO_HISTORY_YEARS: int = 2

    # FRED (Federal Reserve Economic Data) — free tier ~120 req/min.
    # Used to ground the Macro module in real CPI / Fed Funds / yield-curve
    # data. When unset, the FRED-backed risk factors silently degrade
    # rather than crash the report (see app/integrations/fred.py).
    FRED_API_KEY: str = ""
    FRED_BASE_URL: str = "https://api.stlouisfed.org/fred"

    # US Census Bureau Data API — used by industry_tam_service to fetch
    # NAICS-precise industry revenue (e.g., NAICS 5112 Software Publishers).
    # Required for every Census API request; sign up free at
    # https://api.census.gov/data/key_signup.html. When unset, the Census
    # tier of the TAM chain silently degrades and FRED becomes the primary
    # source (see app/services/industry_tam_service.py).
    CENSUS_API_KEY: str = ""
    CENSUS_BASE_URL: str = "https://api.census.gov/data"

    # USPTO PatentsView API key (Phase 3C) — used by ip_intel_service to
    # fetch patent counts that boost the Intangible Assets pillar for
    # tech / biotech / pharma tickers. Optional: when missing, the
    # integration silently no-ops and the patents driver simply doesn't
    # contribute. Register at https://search.patentsview.org/docs/
    USPTO_API_KEY: str = ""

    # SEC EDGAR XBRL API (app/integrations/sec_edgar.py) — the company's own filing facts,
    # used by sec_concept_service to verify the Signal of Confidence buyback figure (FMP's
    # commonStockRepurchased is sometimes employee tax withholding or a preferred
    # redemption). Public data, no key, but SEC's fair-access policy REQUIRES a declared
    # User-Agent of the form "Company contact@email" and caps a client at 10 requests/s.
    # A blank User-Agent turns the check OFF (the client raises SECConfigException before
    # any request). The value carries a contact address: never log it.
    SEC_EDGAR_BASE_URL: str = "https://data.sec.gov"
    SEC_EDGAR_USER_AGENT: str = ""
    SEC_EDGAR_MAX_RPS: float = Field(5.0, gt=0, le=10)

    # Vector/RAG
    EMBEDDING_DIMENSION: int = 1536
    VECTOR_SIMILARITY_THRESHOLD: float = 0.7
    RAG_TOP_K_RESULTS: int = 5

    # Research
    # DEEP_RESEARCH_TIMEOUT_SECONDS removed (2026-08-07): declared, settable, and read by
    # NOTHING. It was set to 30 on Railway while the live knob —
    # RESEARCH_PIPELINE_TIMEOUT_SECONDS below — ran at its 600s default, so the deploy
    # looked configured and was not. `extra="ignore"` means an existing .env keeps loading.
    # Hard ceiling on a single deep-research agent run (Stage A collect →
    # agentic rounds → Stage B narratives). research_service wraps
    # `agent.run` in asyncio.wait_for(this) so a hung pipeline raises
    # TimeoutError → the failure path refunds the user's credits instead of
    # leaving the report stranded in "processing" forever. A DEDICATED new
    # setting (NOT DEEP_RESEARCH_TIMEOUT_SECONDS above, which an existing .env
    # pins to 30s). Kept STRICTLY below the reconciliation sweep's 900s
    # stuck-threshold so a live worker always wins the refund race with a
    # clean, specific error.
    RESEARCH_PIPELINE_TIMEOUT_SECONDS: int = 600
    # Per-call timeout for individual Gemini SDK requests. The SDK's
    # default is unbounded — without this guard a hung network read
    # parks the whole report-generation task forever (seen as a card
    # stuck at "Deep research complete, synthesizing..." 55%). On
    # timeout, _call_with_timeout raises GeminiTimeoutError (a TimeoutError
    # SUBCLASS, so existing `except asyncio.TimeoutError` handlers are
    # unaffected), @async_retry gives it the OWN budget below, and the
    # caller's existing sentinel fallback returns instead of hanging.
    GEMINI_REQUEST_TIMEOUT_SECONDS: int = 90
    # Retries for a per-call Gemini TIMEOUT. Default 0 = do not retry.
    #
    # It previously fell through to @async_retry's GENERIC branch and WAS retried,
    # contradicting the docstrings: one hung call cost 90s + backoff + 90s ≈ 182s
    # against the 600s RESEARCH_PIPELINE_TIMEOUT_SECONDS ceiling, with ~15 parallel
    # Stage-B narratives per report. A read that stalled for a full 90s is a stuck
    # connection, not a blip, so the expected payoff of a retry is low and the
    # latency cost is high. Kept as a setting (not deleted) so the judgement is one
    # env var away — note pydantic-settings reads it at startup, so changing it on
    # Railway needs a RESTART, not just a redeploy.
    GEMINI_TIMEOUT_MAX_RETRIES: int = 0
    # Consecutive per-call timeouts (no success in between) before the integration
    # escalates from WARNING to a single ERROR. Individual timeouts are WARNING so
    # they stop paging Sentry; this is what keeps a SUSTAINED outage visible without
    # emitting one issue per call.
    GEMINI_TIMEOUT_ALERT_STREAK: int = 5

    # Bounded concurrency for research-report generation. A single user may
    # have at most MAX_CONCURRENT_REPORTS_PER_USER reports in flight
    # (pending/processing) at once — e.g. 4 personas on one ticker, or 1
    # persona on 4 tickers. Enforced pre-charge in the /research/generate
    # endpoint (no credits burned on rejection); iOS mirrors THIS CODE DEFAULT as
    # `ResearchViewModel.maxConcurrentGenerations` (pinned by
    # tests/test_ios_generate_button_cap_state.py — an env override on Railway
    # is NOT mirrored by the client) and disables Generate under an at-cap notice. MAX_CONCURRENT_AGENT_RUNS is the global
    # ceiling of the agent-run semaphore (`research_service._AGENT_SEMAPHORE`,
    # wired since 2026-06-17 — it pins total Gemini/FMP load to the API tier;
    # followers of a deduplicated same-(ticker, persona) run hold no slot).
    MAX_CONCURRENT_REPORTS_PER_USER: int = 4
    MAX_CONCURRENT_AGENT_RUNS: int = 8

    # Global admission backstop (fast-fail under overload). Beyond the per-user
    # cap, bound the TOTAL reports in flight (pending/processing) across ALL
    # users in the current close cycle. Over this, /research/generate fast-fails
    # pre-charge with 409 SYSTEM_BUSY ("try again shortly") instead of piling
    # unbounded agent runs onto the single event loop. The real pacing is
    # MAX_CONCURRENT_AGENT_RUNS (the semaphore); this just sheds load past a
    # safe backlog. Set 0 to disable the gate.
    MAX_GLOBAL_INFLIGHT_REPORTS: int = 150

    # ── GET /stocks/{ticker}/report admission ─────────────────────────────────
    # The synchronous direct path, which until now had NO per-caller limit and no
    # admission gate at all. A cache MISS there costs ~17 Gemini + ~20 FMP calls,
    # and the cache is keyed (ticker, persona) so looping tickers never hits it —
    # an unauthenticated loop could burn the whole upstream budget.
    #
    # Per-caller window (per-install for guests). A report is ~20x a chat turn, so
    # this sits far below CHAT_RATE_LIMIT_PER_MINUTE.
    REPORT_RATE_LIMIT_PER_MINUTE: int = 3
    # Global in-flight backstop for that endpoint. Unlike MAX_GLOBAL_INFLIGHT_REPORTS
    # (which counts DB rows for the fire-and-forget /research/generate path), the
    # direct path is synchronous, so a simple in-process counter IS the true
    # concurrency gauge. Over this → 409 SYSTEM_BUSY. Set 0 to disable.
    REPORT_GET_MAX_INFLIGHT: int = 24

    # ── Tracking feed / watchlist fan-out bounds (F15-3) ─────────────────────
    # `GET /tracking/assets` fans out one FMP call PER WATCHLIST TICKER for the
    # sparkline (`historical-chart/5min`, 2-min tier-1 cache) and one for the insider
    # alert (`insider-trading/search`, no cache until this landed). Nothing bounded the
    # watchlist and nothing bounded the fan-out, so one free account with 2,000 rows
    # polling the feed every 31 s cost ~4,000-6,000 FMP requests/min and rate-limited
    # every OTHER user's detail, Home and Tracking screens.
    #
    # Per-request cap on the tickers that get the per-ticker enrichment (sparkline +
    # insider). Rows past it are STILL in the feed — the iOS Assets tab purges any
    # portfolio ticker missing from the response, so dropping rows would delete the
    # user's own holdings — they just come back with an empty sparkline and no insider
    # alert. Bounds rows already in production, which a write cap alone cannot. <= 0
    # disables.
    TRACKING_FEED_MAX_TICKERS: int = 500
    # How long the Assets feed (`GET /tracking/assets`) waits for its slow parts — the
    # per-ticker sparkline / extended-hours / insider reads and the alert sections — before
    # it answers with what it has (owner 2026-12-21: "showing something out first"). Prices
    # never wait on this: the quotes are always awaited in full. A read still running at the
    # deadline keeps going in the background, the answer says `complete: false` (and is not
    # cached), and the app re-asks a few seconds later. A value past its refresh time is
    # re-read and waited for until the deadline; only a read still running then lets the row
    # keep its old value, within that value's session and bounds (tracking_service.py). 0 =
    # off: the feed waits for everything, exactly as before (the rollback switch).
    TRACKING_FEED_BUDGET_SECONDS: float = Field(default=0.8, ge=0.0, le=30.0)
    # The same wait for an app that never re-asks (below 1.06,
    # `client_app_version.TRACKING_FEED_REASK_MIN_APP_VERSION`): what is left out stays blank
    # on its screen until the next poll, so it waits longer for a fuller answer (owner,
    # 2026-12-24). Only the slowest reads are cut: most end within a second, and the 12-13 s
    # ones measured that week would hold every price back. Never shorter than the budget
    # above, and unused while that is 0. Capped well under the app's 30 s request timeout.
    # Set it to the budget above to turn it off.
    TRACKING_FEED_BUDGET_OLD_APP_SECONDS: float = Field(default=5.0, ge=0.0, le=20.0)
    # Per-user watchlist row cap, enforced on BOTH insert paths (`POST /watchlist` and
    # `POST /tracking/holdings`, which upserts the same table). Generous on purpose: the
    # paged reads support far larger lists, and the read-side cap above is the
    # load-bearing bound; this stops the row count itself being the attack surface
    # (each insert already costs one FMP profile call). <= 0 disables.
    WATCHLIST_MAX_ITEMS: int = 500

    # ── Portfolio Insights batch 2 (2026-12-10) ─────────────────────────────────────────────
    #
    # Fixed-scale breadth score (v2) + ETF look-through. Owner 2026-12-10: "Fixed-scale breadth
    # (Recommended)", "20 holdings / 6 sectors, 60/40 (Recommended)", ETF "Yes, look through
    # (Recommended)". True = live at deploy for every app version (the server sends the score
    # and its labels); False restores the v1 evenness score byte for byte and reads no fund.
    PORTFOLIO_SCORING_V2_ENABLED: bool = True
    # A holding entered as a DOLLAR AMOUNT follows the price from the moment it was typed (owner
    # 2026-12-18: "Build both parts"; `portfolio_live_amounts.py`, migration 221). False, or the
    # table missing = the amount exactly as typed, as before. Read per call.
    PORTFOLIO_LIVE_AMOUNTS_ENABLED: bool = True
    # The oldest fund composition (FMP etf/info + sector weightings + top holdings) look-through
    # accepts, in days. Sector weights move with quarterly rebalances; 0 = only the shared 12 h
    # bundle.
    PORTFOLIO_LOOKTHROUGH_MAX_AGE_DAYS: int = Field(7, ge=0, le=30)
    # Funds looked through per insights request (the largest by value first); the rest stay whole.
    PORTFOLIO_LOOKTHROUGH_MAX_FUNDS: int = Field(8, ge=0, le=25)
    #
    # Cay AI about a portfolio: the PORTFOLIO chat context and the weekly digest. Owner
    # 2026-12-10: "Build it, switched off until a lawyer OKs (Recommended)" — both stay False
    # until counsel has approved the feature and the new Privacy / Terms / consent text.
    PORTFOLIO_CHAT_ENABLED: bool = False
    PORTFOLIO_DIGEST_ENABLED: bool = False
    # The AI consent version whose screen discloses that a portfolio's holdings (tickers, %
    # weights, sectors — never dollar amounts, share counts or its name) are sent to the AI.
    # Owner 2026-12-10: "Re-ask the AI consent once, v4 (Recommended)". Never below 4.
    PORTFOLIO_AI_MIN_CONSENT_VERSION: int = Field(4, ge=4, le=999)
    # Weekly digest (owner 2026-12-10: "Pro/Max only"): the model, one overall deadline (kept
    # below the iOS request timeout, pinned by a test) and the weekly generation caps.
    PORTFOLIO_DIGEST_MODEL: str = "gemini-3.5-flash-lite"
    # The digest's grounding judge (owner 2026-12-13: "yes. i think we should"; "Same model,
    # Flash-Lite (Recommended)"): one more model call per digest reads every written line
    # beside the sources it was written from; a line it does not confirm is not shown, and no
    # readable verdict shows no written line. Off = the word checks alone (a rollback switch).
    PORTFOLIO_DIGEST_JUDGE_ENABLED: bool = True
    PORTFOLIO_DIGEST_JUDGE_MODEL: str = "gemini-3.5-flash-lite"
    PORTFOLIO_DIGEST_DEADLINE_SECONDS: float = Field(50.0, gt=0, le=55)
    PORTFOLIO_DIGEST_MAX_PER_PORTFOLIO_WEEK: int = Field(3, ge=1, le=50)
    PORTFOLIO_DIGEST_MAX_PER_USER_WEEK: int = Field(10, ge=1, le=200)
    # The consent version whose screen says the weekly summary is WRITTEN EACH SATURDAY while
    # Portfolio Insights is on (owner 2026-12-13: "New wording, ask once more (Recommended)").
    # The digest (its first write on open and the Saturday job) needs it; the portfolio CHAT
    # keeps PORTFOLIO_AI_MIN_CONSENT_VERSION. Never below 5 (`ai_consent` also never lets it
    # fall below the chat minimum).
    PORTFOLIO_DIGEST_MIN_CONSENT_VERSION: int = Field(5, ge=5, le=999)
    # The Saturday-morning job (owner 2026-12-13: "Saturday morning, no button (Recommended)";
    # "this will apply for the users who turn on the portfolio insights"): writes every
    # portfolio's summary for the accounts the app has recorded as Insights-on with the
    # permission above (`portfolio_digest_schedule`, migration 220). Off by default and also
    # off whenever PORTFOLIO_DIGEST_ENABLED is. CONCURRENCY = summaries written at once;
    # MAX_BUILDS = a spend ceiling per run (anything past it is logged, never silently dropped).
    PORTFOLIO_DIGEST_SCHEDULE_ENABLED: bool = False
    PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY: int = Field(2, ge=1, le=8)
    PORTFOLIO_DIGEST_SCHEDULE_MAX_BUILDS: int = Field(500, ge=1, le=20000)

    # Free AI reports per INSTALL per month for signed-out users (migration 106).
    # Guests can't be metered by user_credits — that table is FK-bound to
    # public.users and a per-install id has no users row — so they get their own
    # durable budget keyed off the X-Guest-Id-derived uuid.
    #
    # Deliberately BELOW the signed-in Free tier (50 credits = 2 reports/month) so
    # creating an account is an upgrade. It was previously unlimited, which made
    # signing in a strict downgrade and gave users no reason to register.
    # Set 0 to require sign-in for any report generation.
    GUEST_REPORT_MONTHLY_LIMIT: int = 1

    # Unified credit pricing (approved 2026-07-26; see migration 100 + the pricing
    # plan). One credit == one "Ask Cay AI" chat turn. A full report is ~20x a chat
    # turn by token/$ weight, so it costs 20 credits. Tier monthly allocations live
    # in the plan_credits DB table (free 50 / pro 1200 / premium="Max" 4000). These
    # constants are the per-ACTION debit amounts, charged against the monthly pool by
    # `_claim_chat_quota` (chat) and the two report doors.
    CHAT_CREDIT_COST: int = 1
    REPORT_CREDIT_COST: int = 20

    # ── In-app purchase (StoreKit 2 / App Store Server) ────────────────────────
    # Entitlement comes from Apple-signed transactions, verified locally against
    # Apple's certificate chain — the client is never trusted to say what it bought.
    IAP_BUNDLE_ID: str = "com.phan.caydex"
    # One of: "Production" | "Sandbox" | "Xcode" | "LocalTesting".
    #   Xcode / LocalTesting     → a StoreKit configuration file. Root-cert validation is
    #                              skipped by Apple's library, so local testing needs no certs.
    #   Sandbox / Production     → REQUIRES Apple's root certificates (see
    #                              IAP_ROOT_CERT_DIR) or verification fails closed.
    #
    # DEFAULTS TO PRODUCTION, and that default is a security control, not a convenience.
    # In XCODE / LOCAL_TESTING, Apple's library does NOT verify the signature at all —
    # `SignedDataVerifier._decode_signed_object` calls
    # `jwt.decode(signed_obj, options={"verify_signature": False})` and returns immediately.
    # So with a local environment configured, `POST /billing/verify` accepts ANY unsigned JWT
    # as a genuine Apple transaction: forge {"productId": "com.phan.caydex.max.monthly", ...},
    # post it, receive the Max tier and 4000 credits, for free, forever.
    #
    # This previously defaulted to "LocalTesting", so a deploy that simply forgot to set the
    # variable — it is an unchecked item on the launch checklist — would have shipped exactly
    # that. Defaulting to Production inverts the failure: an unconfigured deploy has no root
    # certificates, `_load_root_certificates` raises AppStoreNotConfigured, and the endpoint
    # returns 503 instead of granting free subscriptions. Local work sets IAP_ENVIRONMENT=Xcode
    # explicitly (see the launch checklist §6b), which is the correct place for that knowledge.
    IAP_ENVIRONMENT: str = "Production"
    # Numeric App Store app id (App Store Connect → App Information → Apple ID).
    # Required for Production verification; unknown until the ASC record exists.
    IAP_APP_APPLE_ID: Optional[int] = None
    # Directory holding Apple's PUBLIC root CA certificates (AppleRootCA-G3.cer etc.),
    # downloadable from https://www.apple.com/certificateauthority/. Not committed —
    # they are Apple infrastructure, not our secret, but also not ours to redistribute.
    IAP_ROOT_CERT_DIR: str = "certs/apple"

    # ── Associated domains (passkeys + Password AutoFill) ──────────────────────
    # Served by GET /.well-known/apple-app-site-association. NEITHER IS A SECRET: both ship
    # inside every copy of the app, and Apple has to be able to fetch them unauthenticated.
    # Settings rather than literals so a rename or a second bundle (staging) is a config change.
    APPLE_TEAM_ID: str = "WG697LVCS9"
    APPLE_BUNDLE_ID: str = "com.phan.caydex"

    # ── Sign in with Apple: token revocation (SOC-04, 2026-11-26) ──────────────
    # Account deletion revokes the user's Sign in with Apple grant (Apple's account-deletion
    # guidance). That needs Apple's REST API (`integrations/apple_id.py`), which authenticates
    # with an ES256 client_secret signed by a Sign in with Apple `.p8` key — a DIFFERENT key
    # from APNs' unless that key was created with both services ticked. Team id is
    # APPLE_TEAM_ID, client id is APPLE_BUNDLE_ID (the native app's identity tokens carry it as
    # `aud`). With either value unset the feature is OFF: `/auth/oauth` stores no Apple refresh
    # token and `DELETE /users/me` logs a WARNING that the grant was not revoked — sign-in and
    # deletion themselves are unaffected. Set the key to the `.p8` file's CONTENTS (a one-line
    # value with literal `\n` escapes is accepted). Owner task: OWNER_TASKS.md.
    APPLE_SIGN_IN_KEY_ID: Optional[str] = None
    APPLE_SIGN_IN_PRIVATE_KEY: Optional[str] = None
    # StoreKit product id → tier. The product ids must match App Store Connect exactly.
    # Kept in config rather than the DB so a typo can't silently grant the wrong tier.
    IAP_PRODUCT_PRO_MONTHLY: str = "com.phan.caydex.pro.monthly"
    IAP_PRODUCT_MAX_MONTHLY: str = "com.phan.caydex.max.monthly"
    # CONSUMABLE credit packs ("Buy Credits"). How many credits each pack grants lives in the
    # `credit_packs` DB table, NOT here — deliberately mirroring how tier allocations live in
    # `plan_credits` rather than in config. One source of truth per concern: config owns the
    # product IDENTITY (a typo must not silently map a purchase to the wrong product), the DB
    # owns the AMOUNT (tunable without a deploy).
    #
    # The prefix is what makes a product id *recognisable* as a pack before any DB lookup, so
    # an unmapped id still raises UnknownProduct instead of being silently treated as a tier.
    IAP_CREDIT_PACK_PREFIX: str = "com.phan.caydex.credits."
    # Hard ceiling on a single grant. `credit_packs.credits` is a DB value and this is the one
    # thing standing between a bad row (or a bad hand-edit in Studio) and an unbounded credit
    # mint on a verified purchase. Sized well above the largest real pack (1,200).
    IAP_MAX_PACK_CREDITS: int = 10_000
    # Accounts exempt from the Sandbox credit-pack cap (migration 224, owner 2026-12-21: "1 of
    # each pack/month"). App Review signs in to ONE shared demo account on every submission and is
    # told to buy every pack from it (`scripts/asc_review_resubmit.py`), so a second review in the
    # same ET month (a resubmission, or the next version) would be refused SANDBOX_PURCHASE_LIMIT
    # for each pack an earlier reviewer bought. Comma-separated `public.users` ids; spaces and
    # case are ignored, and an entry that is not a UUID is skipped with a WARNING. A listed
    # account's SANDBOX packs on a Production server are granted uncapped, each with a WARNING;
    # anyone signed in to it on a TestFlight build mints free credits, so list only the App Review
    # demo account. EMPTY BY DEFAULT = the cap applies to every account. It never touches a
    # Production purchase, a Sandbox-configured server or a refund, and it is never keyed on
    # `comp_tier` (TestFlight testers hold that too). Read at call time
    # (`iap_service.sandbox_pack_cap_exempt_user_ids`).
    IAP_SANDBOX_PACK_CAP_EXEMPT_USER_IDS: str = ""
    # No webhook shared secret: App Store Server Notifications V2 carry only `signedPayload` (a
    # JWS), so the webhook's control is Apple's verification of it and of the inner transaction
    # (billing.app_store_notifications). The old IAP_WEBHOOK_SHARED_SECRET field promised a check
    # nothing performed and was removed (IAP audit F24); a leftover variable is ignored.
    # MUST EQUAL App Store Connect → Subscriptions → Billing Grace Period (3, 16 or 28 days for
    # the monthly plans; with it Off, no row is ever in grace and this is inert). It bounds two
    # things in `iap_service`: the hold that keeps a grace_period row's tier while a same-period
    # delivery derives "expired" from the past end, and the expiry sweep's grace_period window
    # (this + 24 h). DEFAULTS TO 28, Apple's maximum, because the two errors are not symmetric:
    # set BELOW the real value, the sweep expires subscribers Apple is still serving; set above
    # it, an unpaid user keeps the tier longer only when GRACE_PERIOD_EXPIRED is lost, with no
    # credits granted (196 holds the balance), still well inside billing_retry's 60 days.
    # Bounded, so a bad value fails the deploy instead of silently moving either window.
    IAP_BILLING_GRACE_DAYS: int = Field(28, ge=3, le=28)

    # ── APNs push notifications (token-based auth via a .p8 key) ───────────────
    # All optional: with any unset, push is simply disabled (PushService.enabled
    # is False) and registration still records device tokens for later. NEVER
    # commit the .p8 — set APNS_AUTH_KEY to the key file's CONTENTS via env/secret.
    APNS_KEY_ID: Optional[str] = None          # 10-char Key ID from the .p8
    APNS_TEAM_ID: Optional[str] = None         # Apple Developer Team ID (WG697LVCS9)
    APNS_AUTH_KEY: Optional[str] = None        # PEM contents of the AuthKey_XXXX.p8
    APNS_BUNDLE_ID: str = "com.phan.caydex"    # apns-topic
    # "production" → api.push.apple.com ; "sandbox" → api.sandbox.push.apple.com
    # Fallback APNs host for a token whose OWN environment is unknown.
    #
    # `production`, not `sandbox`. A token carries its environment (`device_tokens.
    # environment`, set from the client's build configuration) and that always wins, so this
    # only applies to a row written before the client sent one — and every such row belongs
    # to a shipped TestFlight/App Store build, which is production. Defaulting to sandbox
    # routed those to the wrong host, where APNs answers 400 BadDeviceToken and the push is
    # silently lost.
    #
    # ⚠️ Also set this explicitly on Railway. The deployment overrides this default, so a
    # code change alone does not fix production.
    APNS_ENV: str = "production"

    # ── Home Screen widget: the Holdings grant + WidgetKit push (migration 216) ─────────────
    # Owner 2026-11-27: "Own key, 30-day life (Recommended)", "Yes, add push too", "Yes, issue it
    # in refresh (Recommended)". Every switch defaults OFF. Read at call time, but `settings` is an
    # lru_cache'd singleton, so changing one on Railway needs a RESTART.
    #
    # The grant switch gates the MINT inside POST /auth/refresh and the data route GET
    # /widget/holdings-mover (503 AUTH_UNAVAILABLE while off). It is never read by the key
    # dependency, so POST /widget/holdings-grant/revoke keeps working while it is off — a device
    # signing out must always be able to kill its key.
    WIDGET_HOLDINGS_GRANTS_ENABLED: bool = False
    # Content-free WidgetKit pushes from the insight sweeper (iOS 26+). PUT /widget/push-token
    # still STORES tokens while this is off.
    WIDGET_PUSH_ENABLED: bool = False
    # A device is woken at most this often, and at most WIDGET_PUSH_DAILY_CAP times per ET day
    # (both also checked against the grant row, so a restart does not reset them).
    WIDGET_PUSH_MIN_INTERVAL_SECONDS: int = Field(3600, ge=900, le=86400)
    WIDGET_PUSH_DAILY_CAP: int = Field(12, ge=1, le=48)
    # One sweeper pass spends at most this long waking widgets (`asyncio.wait_for`), sends at
    # most this many, paced at this rate; the rest stay pending for the next pass.
    WIDGET_PUSH_PASS_BUDGET_SECONDS: int = Field(20, ge=5, le=60)
    WIDGET_PUSH_MAX_SENDS_PER_PASS: int = Field(200, ge=10, le=2000)
    WIDGET_PUSH_SENDS_PER_SECOND: int = Field(20, ge=1, le=100)
    # The shared widget crypto board (owner: "Every 10 minutes (Recommended)"): at most one
    # CoinGecko refresh per WIDGET_CRYPTO_MAX_AGE_SECONDS for every extension build, at most
    # WIDGET_CRYPTO_BOARD_MAX_COINS coins (LRU), at most WIDGET_CRYPTO_BOARD_PER_USER admitted per
    # user. A coin off the board is "no price" on EXTENSION builds only; app builds are unchanged.
    WIDGET_CRYPTO_MAX_AGE_SECONDS: int = Field(600, ge=60, le=3600)
    WIDGET_CRYPTO_BOARD_MAX_COINS: int = Field(250, ge=1, le=1000)
    WIDGET_CRYPTO_BOARD_PER_USER: int = Field(20, ge=1, le=100)

    # Per-user daily ceiling on ALERTS, across every ticker.
    #
    # The dedup key is per (user, ticker, day), which stops the SAME alert repeating
    # but does nothing about VOLUME: in a market-wide selloff, ten watchlist tickers
    # each crossing the Unusual threshold means ten separate notifications in one
    # afternoon. That is the classic way an app teaches people to disable its
    # notifications — and once disabled, iOS never re-prompts.
    #
    # Deliberately low. A user who genuinely wants every move has the Updates tab;
    # push is for the handful worth an interruption.
    #
    # NOTE: this is now the WATCHLIST category's cap specifically, not a global one.
    # Per-category ceilings live in `notification_kinds.CATEGORY_DAILY_CAPS`; this knob
    # is threaded through `category_cap()` so an operator who had already tuned it keeps
    # the behaviour they configured instead of finding it silently inert. <= 0 disables.
    PUSH_MAX_ALERTS_PER_USER_PER_DAY: int = 3

    # ── Notification pipeline ─────────────────────────────────────────────────
    # Global dry run. Runs the ENTIRE dispatch pipeline — audience, child+master
    # preference, per-category cap, quiet hours, the dedup claim, the ledger/inbox row,
    # the badge count — and replaces ONLY the APNs POST with a log line and
    # push_state='dry_run'.
    #
    # Two jobs, both load-bearing:
    #   1. It makes every sender exercisable locally with no Apple configuration and no
    #      physical device, which is the only way "does this notification actually fire?"
    #      is answerable before shipping. The Simulator cannot reach APNs.
    #   2. It is the GLOBAL KILL SWITCH. One env var stops all pushes while leaving the
    #      in-app inbox fully working, so a misbehaving sender degrades instead of
    #      needing a rollback.
    PUSH_DRY_RUN: bool = False

    # The oldest App Store version the API still serves, e.g. "1.05" ("" = no minimum). Older apps
    # must update: 1.05 (19) and later show the "Update Caydex" screen, 1.0-1.04 show a message
    # where a screen fails to load (app/core/app_version_gate.py). ⚠️ Raise it only once that version
    # can be DOWNLOADED from the App Store, or everyone below it is locked out. Unreadable = off.
    MIN_SUPPORTED_APP_VERSION: str = ""

    # `main.py` skips EVERY background task when ENVIRONMENT == "development" (Railway
    # owns them), which means no notification sender can be exercised locally at all.
    # This spawns ONLY the notification loops in local dev, leaving the FMP-heavy
    # pre-warmers off so a laptop does not burn the quota.
    RUN_NOTIFICATION_JOBS_LOCALLY: bool = False

    # The second half of the local opt-in, and it is NOT redundant with PUSH_DRY_RUN.
    # Dry-run replaces only the APNs POST. Everything before it still runs against the
    # Supabase in backend/.env — which is PRODUCTION — and three of those steps are
    # CLAIMS on shared state: `claim_due_notifications` flips real users' due `deferred`
    # rows to `pending` and dry-run then stamps them `dry_run`, a terminal state Railway's
    # dispatcher never re-claims (those users never get the buzz); `claim_notification_job`
    # takes the once-per-ET-day earnings / smart-money claim and marks it done, so
    # Railway's sender is refused for the day; the price-alert loop persists
    # `is_active=False` on every fired one-shot rule BEFORE the (dry-run) push. A laptop
    # following the old "pair with PUSH_DRY_RUN=true" advice silently consumed
    # production's notification queue with nothing in Railway's logs. The lifespan now
    # refuses to spawn those three loops in local dev unless this flag asserts that
    # SUPABASE_URL points at a non-production project. It is an ASSERTION, not a switch:
    # setting it while .env still points at prod is the same defect with a signature.
    NOTIFICATION_JOBS_LOCALLY_DB_IS_NOT_PROD: bool = False

    # ET hour after which each daily sender may run. `_run_scheduled_notification_senders`
    # wakes hourly and skips a sender until the local ET hour reaches its value; the real
    # once-per-day guarantee comes from `claim_notification_job`.
    #
    # ⚠️ These three were REFERENCED by main.py but never DEFINED here, and `Settings` uses
    # `extra="ignore"`, so `settings.EARNINGS_NOTIFY_HOUR_ET` raised AttributeError. The
    # tuple that reads them is built BEFORE the `while True` and outside any try, so the
    # whole task died ~90s after every startup — meaning the earnings and smart-money
    # senders never ran at all, silently, with only a task-crash log to show for it.
    #
    # Values match what main.py's docstring already documented: earnings after the close,
    # smart money in the evening once Form 4s have landed.
    EARNINGS_NOTIFY_HOUR_ET: int = 16
    SMART_MONEY_NOTIFY_HOUR_ET: int = 18
    # An hour after smart money, deliberately: it derives from the same signals, so the
    # specific alert should land first and the per-category caps keep this from stacking.
    PROFILE_MATCH_NOTIFY_HOUR_ET: int = 19

    # How long a `notification_job_state.claim_at` may sit before another instance may
    # steal it. Sized well above the slowest sender (insider, ~200 FMP calls) so a slow
    # run is never stolen mid-flight, and low enough that a hard-killed instance frees
    # the job within a quarter hour.
    NOTIFICATION_JOB_STALE_SECONDS: int = 900

    # Quiet-hours flush cadence. Runs 24/7 (NOT gated on market hours — a European
    # user's 07:00 quiet-end is 01:00 ET, when the market sweeper is asleep).
    NOTIFICATION_DISPATCH_INTERVAL_SECONDS: int = 60
    # Rows handed out per flush cycle. Bounded so one instance cannot claim the whole
    # backlog while another idles.
    NOTIFICATION_DISPATCH_BATCH: int = 100
    # A notification deferred longer than this is marked `failed` and never sent.
    # A 14-hour-late "AAPL moved 8%" is misinformation, not a notification — the inbox
    # row survives, so the information is not lost, only the buzz.
    NOTIFICATION_MAX_DEFER_HOURS: int = 12

    # The US night session (21:00-04:00 ET, Sun-Thu nights; live since 2026-12-06): the
    # "Overnight" chip, header line and 24-hour chart. Off = exactly the behaviour before it
    # existed: the same FMP requests and no overnight values on the wire. On, the two
    # extended-hours readers ask `allSessions=true` instead of `extended=true` (one request
    # either way) and refresh every 5 minutes at night instead of every 15. Owner,
    # 2026-12-18: the licence needs no separate confirmation, our key answers the parameter.
    OVERNIGHT_SESSION_ENABLED: bool = False

    # Price alerts (migration 125). These four MUST be declared here, not left to a
    # Railway variable: `model_config` sets `extra="ignore"`, so an undeclared env var is
    # silently dropped and every read raises AttributeError. They were missing until
    # 2026-08-14, which killed `run_price_alert_loop` ~30s after every boot (the interval
    # read sits outside its `while True`) and 503'd all four /alerts/price routes.
    #
    # Evaluation cadence, gated on `session_phase() != "closed"` (04:00-20:00 ET). One
    # cycle is a single bulk quote call, so this is cheap; the loop floors it at 15s.
    PRICE_ALERT_INTERVAL_SECONDS: int = 60
    # Caps, surfaced to iOS on every list response (`PriceAlertListResponse`) so the UI
    # can disable the bell at the cap rather than fail the POST. Keep in step with the
    # schema defaults in `schemas/price_alerts.py` — iOS falls back to those before its
    # first successful fetch.
    PRICE_ALERT_MAX_PER_USER: int = 20
    PRICE_ALERT_MAX_PER_TICKER_PER_USER: int = 3
    # How far price must retreat past the threshold before a `repeat` rule re-arms,
    # as a fraction. Without a band, a price oscillating either side of the limit
    # notifies on every cycle. Matches `price_alert_engine.evaluate_alert`'s own default.
    PRICE_ALERT_REARM_PCT: float = 0.005

    # Live earnings results (owner request 2026-10-29) — `earnings_live_service`. The
    # Tracking card goes LIVE on report day, its sheet shows estimate vs actual the moment
    # each figure lands, and a push can go out when results land. Four switches, so each part
    # can be set without a deploy of the others:
    #   * EARNINGS_LIVE_ENABLED — the live state itself: the 60 s loop that refreshes the
    #     previous trading day through today, the card fields, `recent_earnings_alerts` and
    #     `GET /tracking/earnings/{ticker}/live`. Off = the card is as it was (estimates).
    #   * EARNINGS_LIVE_FILINGS_ENABLED — the fast path: the company's own 8-K Item 2.02
    #     press release read from SEC EDGAR and Gemini-extracted, every figure a verbatim
    #     quote. Inert while SEC_EDGAR_USER_AGENT is blank (the client refuses before I/O).
    #   * EARNINGS_LIVE_PUSH_ENABLED — the NEW `earnings_live` push ("Live Results" toggle).
    #     Ships OFF: 1.02 has no toggle for it, and `device_tokens` carries no app version
    #     to gate on, so it is switched on once the release with the toggle is installed.
    #   * EARNINGS_LIVE_RESULT_PUSH_ENABLED — the EXISTING `earnings_result` push ("Results
    #     & Surprises") sent the moment results land instead of at the next 16:00 ET run.
    #     Every shipped build has a toggle for that kind, and it still ships OFF (the owner,
    #     2026-11-05: "Keep it off at first"). Off, the daily 16:00 ET pass alone sends it, and
    #     that pass reads neither push switch (`earnings_sender`). What off costs, a wait for
    #     most reports and the buzz for a few, is in `earnings_live_sender`'s docstring.
    #   Neither push buzzes in the night of a user who never set Quiet Hours: the row is
    #   written at once and goes out at 07:00 on their clock (`night_hold_by_default`).
    EARNINGS_LIVE_ENABLED: bool = True
    EARNINGS_LIVE_FILINGS_ENABLED: bool = True
    EARNINGS_LIVE_PUSH_ENABLED: bool = False
    EARNINGS_LIVE_RESULT_PUSH_ENABLED: bool = False
    # Three levers on what came in on 2026-11-20, on by default, each off without touching the rest:
    #   * EARNINGS_LIVE_INBOX_CORRECTIONS_ENABLED — a push's inbox rows take the record's words,
    #     marked "Updated: ", once FMP contradicts what the push said (A RESULT FMP CHANGES in
    #     `earnings_live_sender`). Off = a row keeps the words its push went out with.
    #   * EARNINGS_LIVE_LATE_READS_ENABLED — the release of a report FMP completed first is still
    #     read once, for its outlook and its link (LATE READS in `earnings_filing_service`). Off =
    #     that report shows FMP's figures alone; the release-first figures are untouched.
    #   * EARNINGS_LIVE_REVENUE_CHECK_ENABLED — a Live Results push tells a revenue 25%+ off a
    #     $100M+ consensus with no beat or miss when its EPS does not bear it out
    #     (`earnings_live_sender._revenue_in_doubt`). Off = every revenue verdict goes out as FMP
    #     gives it; the card and the sheet are the same either way.
    EARNINGS_LIVE_INBOX_CORRECTIONS_ENABLED: bool = True
    EARNINGS_LIVE_LATE_READS_ENABLED: bool = True
    EARNINGS_LIVE_REVENUE_CHECK_ENABLED: bool = True
    # CATCH-UP READS (owner 2026-12-07: "Next morning (Recommended)"): a previous day's release
    # no read reached on its day (TOL, added to a watchlist at 22:29 ET, after EDGAR's day had
    # closed) is read once from 06:00 ET the next weekday, for its outlook and its link only —
    # no figure, no push (CATCH-UP READS in `earnings_filing_service`). Needs late reads on too.
    # Off = such a release is never read, as before. About a cent a release; read at call time.
    EARNINGS_LIVE_CATCH_UP_READS_ENABLED: bool = True
    # The Outlook as a table of guide figures (migration 217). ON since the replay over 37 real
    # releases found no wrong figure in 57 rows (owner 2026-12-03: "Turn it on"). `false` = the
    # Outlook shows the company's one sentence (`guidance`) exactly as before, the response's
    # `outlook` is None, and no previous release is read (no extra SEC call, no extra model
    # call). The guide rows are still read and stored with each release either way, so turning
    # it back on serves reports already read; read at call time.
    EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED: bool = True
    # Loop cadence, 15-300 s: anything else fails the deploy. The loop is cheap when nothing
    # reports (one memoised calendar read); the FMP and SEC cadences below are what cost
    # anything. Past 60 s the SEC watch loses its one-minute release windows. FMP is read only on
    # a tick, the first one at least 175 s after the last read in a release window, so this
    # number also sets the real gap of the "3 min" read: 60 s gives 180 s, 100 s gives 200 s,
    # 120 s gives 240 s, and anything from 175 s up is one read a tick.
    EARNINGS_LIVE_INTERVAL_SECONDS: int = Field(60, ge=15, le=300)
    # How many watched tickers' SEC filings are read at a time, most-watched first; the next
    # ticker takes a freed slot, so every watched ticker reporting today can be read, this many
    # at a time. SEC's limit is a rate, and SEC's limiter (SEC_EDGAR_MAX_RPS) and its 600 s
    # throttle circuit are SHARED with Learn, the buyback check and the Trillion stake finder,
    # so this stays small: 0-50, anything else fails the deploy. Calls are spaced 1 s apart, so
    # 50 already fills the loop's minute. 0 reads nothing from SEC. The day's ceiling is under
    # SEC LOAD in earnings_filing_service.py.
    EARNINGS_LIVE_SEC_MAX_SYMBOLS: int = Field(25, ge=0, le=50)
    # The model that reads a press release, at no thinking budget (0 goes on the wire as 0 to
    # gemini-3.8-flash): this is extraction, and every figure it returns is checked verbatim
    # against the text. gemini-3.8-flash since 2026-11-19 (owner: "3.8 Flash"), replayed on 34
    # stored real releases (verified revenue / adjusted EPS / GAAP EPS / outlook): the shipped
    # prompt 29/19/30/8 and 29/18/30/10 on two runs (3.x ignores temperature); before its
    # continuing-operations line (the run the owner chose on) 29/19/31/10. Against 2.5-flash
    # 28/18/29/12, 3.5-flash-lite 22/16/22/11, and 2.5-flash as Google serves it from 2026-12-01
    # 21/16/23/10. So the most figures but fewer outlooks (the one item FMP never fills in later),
    # and slower: a read's median 3.3-4.4 s (p90 6-10 s; 3 of 102 reads over 20 s, one 53 s) against
    # ~1.2-1.7 s, which a round reading one release after another adds up in a 4:05 PM burst. The
    # model step's deadline is GEMINI_REQUEST_TIMEOUT_SECONDS + 15 s. About $0.0085 a read ($0.002
    # for a short release to $0.016 for a long one), twice that from 2027-01-01.
    EARNINGS_LIVE_EXTRACT_MODEL: str = "gemini-3.8-flash"

    # Gemini quota (429) handling. Instead of skipping retries on a rate-limit
    # error, back off and retry a bounded number of times — paired with the
    # agent-run semaphore this recovers transient 429s rather than degrading a
    # report to sentinel narratives. A module-level circuit breaker opens after
    # GEMINI_QUOTA_CIRCUIT_THRESHOLD consecutive quota errors and fails fast for
    # GEMINI_QUOTA_CIRCUIT_COOLDOWN_SECONDS so a sustained outage stops hammering.
    GEMINI_QUOTA_MAX_RETRIES: int = 2
    GEMINI_QUOTA_RETRY_DELAY_SECONDS: float = 5.0
    GEMINI_QUOTA_CIRCUIT_THRESHOLD: int = 20
    GEMINI_QUOTA_CIRCUIT_COOLDOWN_SECONDS: float = 30.0

    # Stage-B context caching. The ~15 parallel narrative calls per report all
    # share the same big financial-evidence blob + persona system prompt. When
    # enabled, that shared prefix is uploaded ONCE to a Gemini CachedContent and
    # each call bills only its tiny per-field instruction plus the cached prefix
    # at the discounted read rate (~25% of input) — cutting per-report input
    # tokens materially (TPM is the binding constraint on Flash). Fail-safe: any
    # cache problem (below min-token size, SDK/quota error) silently falls back
    # to inline prompts, so report quality never degrades. Kill switch.
    GEMINI_CONTEXT_CACHE_ENABLED: bool = True
    GEMINI_CONTEXT_CACHE_TTL_MINUTES: int = 10

    # ── Report thinking budgets (SYSTEM_DESIGN_GUIDELINES 9b.7) ──────────────
    #
    # gemini-2.5-flash thinks by default, and those thought tokens bill at the
    # OUTPUT rate ($2.50/1M) while producing nothing the user reads. Nothing on
    # the report path ever set a budget, which is what pulled worst-case report
    # COGS from a documented $0.05-0.06 toward $0.09-0.15.
    #
    # MEASURED, not estimated — scripts/eval_report_thinking.py against the real
    # prompts (MSFT / warren_buffett, gemini-2.5-flash, 2026-08-27), per report:
    #
    #   budget    Stage A    Stage B    thinking    $/report
    #   default     1,715     14,672      16,387     $0.0618
    #        0          0          0           0     $0.0210   (-66%)
    #      512        408      5,569       5,977     $0.0361   (-42%)
    #     1024        847      9,927      10,774     $0.0480   (-22%)
    #
    # An earlier estimate put Stage B at ~5,470; it is ~3x that. Per-job thinking
    # ranges 259-2,767 across the jobs (12 fixed + 2 per critical factor, 10-22,
    # typically 16-18), not a flat ~391.
    #
    # ⚠️ THE CAP IS NOT FREE, and the earlier "outputs substantively identical at
    # 0/512/1024/default" claim was based on ONE job. Across all of them, a
    # no-thinking model writes LONGER and does not self-compress: measured
    # revenue_forecast_insight at 79-81 output tokens uncapped vs 130-163 at
    # budget 0. `_post_process`'s word cap then HARD-CUT it mid-sentence with an
    # ellipsis (since 2026-12-07 it keeps the text whole to 1.5x the cap, then drops
    # WHOLE sentences; never "…"). In two runs, 2-3 of 12 narratives truncated at budget 0 that did
    # not truncate uncapped — and 512 and 1024 also truncate, so no budget
    # eliminates it. A handful of ungrounded numerals appeared too. Which jobs
    # trip varies run to run, so treat it as a rate, not a fixed list.
    #
    # 0 is shipped because the saving is large and the failure mode is a clipped
    # sentence rather than a wrong number. If that reads badly in the product,
    # 512 keeps 42% of the saving for one env-var change — which is exactly why
    # this is a setting. Re-run the eval before moving it.
    #
    # SEPARATE knobs on purpose: Stage A decides thesis / pros / cons / moat /
    # valuation on a 20-credit product, so it must be revertable on its own.
    #
    # A NEGATIVE value restores the model's own default (the resolver maps it to
    # None, reproducing the pre-change code path exactly). That is deliberately
    # not a pass-through of Gemini's own `-1` = "dynamic thinking": mapping to
    # None needs no assumption about SDK semantics and cannot be broken by an
    # SDK change. Resolved by `narrative_prompts.{narrative,stage_a}_thinking_budget()`.
    #
    # NOT capped, and that is a decision rather than an oversight: the two
    # post-assembly syntheses (`synthesize_core_thesis`,
    # `synthesize_critical_factors`) and the agentic-fallback single-pass analysis.
    # (Report chat was in this list; the route was deleted 2026-09-11 — it had no
    # client caller and bypassed every chat guardrail.)
    #
    # THE DEEP-RESEARCH AGENTIC LOOP (research_agent._agentic_research) was neither
    # capped NOR on this list: `create_tool_chat` had no thinking knob, so up to five
    # calls per deep report thought at the model default, and the $/report table
    # above — measured on the DIRECT path, which never runs the loop — silently
    # excluded them. It now has its own setting, same semantics as the two above,
    # and the loop emits GEMINI_USAGE per round so the deep door can be measured.
    # Re-run scripts/eval_report_thinking.py on the deep path before moving it.
    #
    # 0 MEANS "off", NOT a literal wire value (2026-11-15): gemini-3.5-flash-lite answers
    # thinking_budget=0 with 400 INVALID_ARGUMENT, and Google routes every gemini-2.5-flash
    # request to it from 2026-12-01. The encoder (`gemini._thinking_config`) sends a 0 as
    # thinking_level "minimal" to a request that names gemini-3.5-flash-lite (its real off: 0
    # thought tokens), as budget 1 to one that names gemini-2.5-flash (the smallest budget both
    # sides of the reroute accept), and as 0 to every other model. Every 0 below is safe from the
    # 400, but budget 1 is NOT off once served by 3.5-flash-lite: it thinks like level "low" on
    # real prompts (re-measured 2026-11-16: Stage B ~500 thought tokens per call, a deep report
    # +56%). Requests must name gemini-3.5-flash-lite before 2026-12-01 to stay at 0.
    REPORT_NARRATIVE_THINKING_BUDGET: int = 0
    REPORT_STAGE_A_THINKING_BUDGET: int = 0
    REPORT_AGENTIC_THINKING_BUDGET: int = 0

    # ── Function-calling tool results ─────────────────────────────────────────
    # One budget for every tool result fed back to the model. Three call sites used
    # to hard-cut `json.dumps(result)[:N]` at 8000 / 5000 / unbounded, handing the
    # model broken JSON with no marker; `gemini.truncate_tool_result` now prunes
    # structurally and stamps `_truncated`. Tool handlers also get a per-call
    # timeout: an INDEX tool recomputing a cold detail cache used to hold the whole
    # stream with no bound (the context resolver caps the same call at 4 s).
    GEMINI_TOOL_RESULT_MAX_CHARS: int = 8000
    CHAT_TOOL_TIMEOUT_SECONDS: float = 8.0
    # One agentic round's tool calls run CONCURRENTLY (`gemini._gather_tool_calls`, 2026-10-08):
    # at most CHAT_TOOL_ROUND_MAX_CONCURRENCY handlers wait at once, and at most
    # CHAT_TOOL_ROUND_MAX_JOBS unique calls with a handler run per round (every call past it is
    # answered `too_many_tool_calls`). Read at call time. The defaults (4 / 8) are two waves; with
    # the 30 s ceilings (`explain_price_move`, `get_market_snapshot`) two waves alone can pass the
    # send door's 50 s budget (`CHAT_SEND_BUDGET_SECONDS`), so the send door also hands its tool
    # rounds the budget's DEADLINE: each job's wait is capped at the time left and a job still
    # queued when it runs out never starts (`gemini._gather_tool_calls`). An out-of-range value
    # fails the deploy at boot (Railway keeps the previous deployment running).
    CHAT_TOOL_ROUND_MAX_CONCURRENCY: int = Field(4, ge=1, le=16)
    CHAT_TOOL_ROUND_MAX_JOBS: int = Field(8, ge=1, le=16)
    # Kill switch for Ask Cay AI's Caydex data tools (2026-10-08): `check_company_financials`
    # (a company's reported figures, read through the same cache-aside services the Financials
    # and Overview tabs use — no Gemini on that path) AND `check_asset_profile` (company, fund
    # and coin facts: the CEO and executives, headcount, a fund's fees and holdings, a coin's
    # supply). False withdraws BOTH tools from every chat at once — the declarations, the handler
    # maps and the prompt's capability block all filter through `chat_tools.tools_for_asset_type`
    # — and the WHAT YOU KNOW rule drops its company-reported tier, "current executives"
    # included (`ChatService._knowledge_rule`), back to the 2026-09-16 text — with
    # CHAT_ANSWER_FIRST_ENABLED also off (with it on, the background tier is its answer-first
    # wording, and ANSWER FIRST carries the no-memory-figures ban). Read per turn; flipping it
    # needs a Railway variable change and a restart.
    CHAT_DATA_TOOLS_ENABLED: bool = True
    # Wall-clock budget for the NON-STREAMING chat door (`POST /messages`, the client's
    # stream-failure fallback). It sends nothing until the answer is complete and iOS gives
    # it a 60 s idle timeout, while the server's own ceilings on that path are all LARGER
    # (90 s per Gemini call ×2, a 75 s tool, +8 s widget) — so the server could charge and
    # persist a turn the client had already abandoned as failed. Strictly below the client's
    # ceiling; on expiry the door answers GEMINI_UNAVAILABLE before any write and the
    # `finally` refunds.
    CHAT_SEND_BUDGET_SECONDS: float = 50.0
    # The streamed door's twin: one wall-clock budget for the WHOLE turn (pump + fallback),
    # enforced inside the keepalive loop. Keepalives reset iOS's 120 s idle timeout
    # indefinitely, so without it the only bound was the sum of every inner ceiling — up to
    # four tool rounds of sequential 8–75 s tools plus 90 s reads — and a stalled turn held
    # the user, the single worker and the credit for many minutes. Past it the turn settles
    # like any transient Gemini failure (refund, GEMINI_UNAVAILABLE), never a bare 500.
    CHAT_STREAM_BUDGET_SECONDS: float = 150.0
    # SSE keepalive interval on the chat stream. iOS's stream request times out after
    # 120 s of SILENCE, and two things legitimately go quiet longer than that used to be
    # possible: a synthesis round buffers its specialists until the gather completes, and
    # a grounded web search may run ~75 s inside one tool call. A comment frame
    # (": keepalive") every N seconds resets the client's idle clock; every SSE client
    # ignores comment lines, so old builds are unaffected.
    CHAT_STREAM_KEEPALIVE_SECONDS: float = 15.0

    # Multi-agent chat (Phase 3): a cheap router classifies each question and routes to a topic
    # specialist (valuation/technicals/macro/…); genuinely cross-domain questions run several
    # specialists in parallel + a synthesizer. Kill switch → the plain single-agent streaming path.
    CHAT_MULTI_AGENT_ENABLED: bool = True

    # Report chat MODE VOICE (2026-10-02): a REPORT session answers as "Cay AI · <Style> Agent"
    # — the report persona's method as tone and priorities (agents/report_voice_prompt.py),
    # chosen from the grounded report's own persona, else the reference segment. Cay AI stays
    # the speaker; the block is name-free, third-person and never a greeting. Ships ON (owner
    # decision); this is the ROLLBACK switch — False restores the neutral report chat on the
    # next turn (a Railway variable + restart, no deploy). It is read per turn, so a chat
    # already open simply loses or regains the voice. The iOS chip's mode label is
    # independent of it (the app shows the label whatever the backend renders).
    CHAT_REPORT_VOICE_ENABLED: bool = True
    # Cay AI ANSWERS FIRST (owner, 2026-12-10: "Cay AI should able to answer things outside of
    # the scope … it should not have just answers like because ground truth doesn't have the
    # answer so i can't answer"). On, the chat system instruction carries `ANSWER FIRST`: the
    # first sentence answers; a how-likely / how-much / what-if question gets a labelled estimate
    # built from Caydex's data and a named method or study; a missing input is one clause AFTER
    # the answer; remembered company figures, future prices/returns/levels and their odds,
    # cheap/expensive verdicts and credit ratings for a named company stay banned. The automatic
    # web tier searches any gap Caydex's tools cannot settle (caps unchanged). Ships ON; this is
    # the ROLLBACK switch: set it to exactly `false` (a malformed value fails the boot, and
    # Railway keeps the previous deployment) and every chat system instruction returns to its
    # 2026-12-09 text byte for byte (`tests/test_chat_answer_first_policy.py`). Deep dives are
    # unchanged either way. Read per turn; a Railway variable change and a restart.
    CHAT_ANSWER_FIRST_ENABLED: bool = True
    # With ANSWER FIRST on: may Cay AI give a probability for a NAMED company ("a 15-30% chance
    # Joby needs new funding within a year")? On (the owner's choice, 2026-12-10, "option 1"),
    # yes, labelled as an estimate with its basis. Off, a how-likely question about a named
    # company gets the historical rate for companies with a similar profile and this company's
    # own evidence, with no company-specific probability. It exists because counsel's review of
    # AI chat answers (documents/OWNER_TASKS.md) is still open: off is the narrower posture.
    CHAT_ISSUER_ESTIMATES_ENABLED: bool = True

    # How many specialist lenses a cross-domain ("synthesize") turn may run in parallel.
    # This is the single most expensive path in chat and the only one that is not
    # comfortably profitable: each specialist is its own agentic stream (`max_rounds=2`,
    # its own tool fan-out), and the merge is a further call on top. Measured, a 3-lens
    # turn costs roughly 4x a single-lens one — which puts it AT OR BELOW the net revenue
    # of the 1 credit it charges on the Max tier ($0.0085/credit after Apple's 15%).
    #
    # Chat is priced at a flat 1 credit deliberately and permanently (the price basis
    # would otherwise be an LLM classification, i.e. nondeterministic, and raising the
    # price after credit packs are sold devalues a consumable — App Store 3.1.1). So the
    # variance is bounded HERE, on the cost side, rather than passed to the user.
    #
    # 2 keeps the cross-domain answer genuinely multi-lens while cutting the worst case by
    # a third. Raising it back to 3 is a real money decision, not a tuning knob.
    CHAT_MAX_SPECIALISTS: int = 2

    # Chat RAG quality (Phase 4). Query rewrite resolves follow-ups ("why is it down?") into a
    # standalone search query (only when the message looks context-dependent, so standalone questions
    # skip the call). Rerank pulls a wider candidate set then LLM-scores it down to top-K. Both are
    # cheap flash-lite calls with graceful fallback; kill switches here.
    CHAT_QUERY_REWRITE_ENABLED: bool = True
    CHAT_RERANK_ENABLED: bool = True
    RAG_RERANK_CANDIDATES: int = 20  # wider vector search before reranking down to RAG_TOP_K_RESULTS

    # Master switch for chat RAG. OFF because the corpus is EMPTY and nothing in this
    # repo ingests it: `book_chunks` / `article_chunks` / `company_filing_chunks` are
    # written by no code here (migration 086's header says as much), and
    # `generate_embedding` has exactly one caller — the query side. Left on, every
    # single chat turn paid for an embedding call plus a Supabase RPC to retrieve
    # nothing, and ~40% of turns also paid for a flash-lite query rewrite first — two
    # network round trips on the time-to-first-token path for a guaranteed empty result.
    # Deliberately a flag and NOT an emptiness probe: a per-turn COUNT is another round
    # trip, and it would fail OPEN on a transient DB error (silently resuming the waste).
    # Flip this to True on the day an ingestion pipeline lands.
    CHAT_RAG_ENABLED: bool = False

    # Per-turn model routing. `chat_router.route_question()` already classifies every
    # turn on the critical path and the result was used only to pick a prompt lens —
    # the classification is already paid for, so choosing a model from it costs nothing.
    # A conceptual question with no ticker and no on-screen data ("what is a P/E
    # ratio?") does not need the flagship model; measured, that turn is ~900 prompt
    # tokens and the cheap model answers it for roughly a quarter of the price.
    # Ships OFF: this is the one cost lever that can change what a user reads, so it
    # wants an offline eval plus real answers reviewed before it is switched on
    # (scripts/eval_model_routing.py). See `select_model` for the fail-closed rules.
    CHAT_MODEL_ROUTING_ENABLED: bool = False
    CHAT_CHEAP_MODEL: str = "gemini-2.5-flash-lite"

    # Output ceiling for CHAT only (report generation keeps GEMINI_MAX_TOKENS=8192).
    # Output is the majority of a chat turn's cost, and the chat system prompt already
    # demands "SHORT, direct… AT MOST 2-3 brief supporting bullet points" — measured,
    # real answers land around 150 tokens. An 8192 ceiling on a 150-token brief only
    # ever binds when something has gone wrong (a loop, a runaway list), so this is a
    # blast-radius cap, not a style control: it should never fire on a healthy turn.
    #
    # ⚠️ It DID fire on healthy turns while it was 1200, because Gemini's
    # `max_output_tokens` bounds THOUGHTS + ANSWER together and chat thinking was
    # unbounded. Prod log for the TestFlight "answer cut off mid-sentence" report
    # (2026-09-16, a CRYPTO turn, `cap=1200`): `thoughts_tok=1150 output_tok=40` —
    # the model spent 1150 of the 1200 on private reasoning and the visible answer
    # got 40 tokens before MAX_TOKENS. Two things fixed that, and both are needed:
    # the ceiling below leaves room for a full brief AFTER a capped thinking pass,
    # and `CHAT_THINKING_BUDGET` bounds the pass so it cannot grow into the answer's
    # share again. A healthy answer is still ~150 tokens; this remains a blast-radius
    # cap on a runaway list, sized so that it never binds on thinking.
    CHAT_MAX_OUTPUT_TOKENS: int = 2048

    # Thinking ceiling for every CHAT model call (stream_agentic / stream_text /
    # generate_with_tools / generate_text on the chat path). Same semantics as the
    # three REPORT_*_THINKING_BUDGET knobs above: a positive value is the ceiling in
    # tokens; a NEGATIVE value restores the model's own default (mapped to None by
    # `chat_service._chat_thinking_budget()`, reproducing the pre-change code path);
    # 0 disables thinking — which also BLANKS the thinking card, because the
    # streamed `include_thoughts=True` summaries are what that card renders, so
    # 0 is a cost lever with a visible product cost. 1024 is the shipped ceiling:
    # under the 2048 output cap it guarantees at least half the budget to the
    # visible answer, and the prod turn above (1150 thought tokens) would have
    # finished inside it with room to spare.
    CHAT_THINKING_BUDGET: int = 1024

    # When a streamed chat answer is still cut by MAX_TOKENS after the caps above
    # (the model was mid-sentence when the ceiling hit), the stream door runs ONE
    # continuation round — same system instruction, the partial answer fenced as
    # data, "continue from the exact point it stops" — and streams the rest into the
    # SAME turn, so the user reads a complete answer without a tap. A continuation
    # that is itself cut, empty, or fails leaves the turn marked truncated: refunded,
    # `truncated=true` on the wire, and a "Continue your answer" chip instead of the
    # usual follow-ups. MAX_TOKENS only (`gemini.is_length_cut`): a SAFETY / RECITATION
    # stop is marked and refunded but neither continued nor given the chip — asking the
    # model to resume a blocked passage is a dead end. Rollback switch only; the cut
    # handling stays on when OFF.
    CHAT_AUTO_CONTINUE_ENABLED: bool = True

    # The "AI Analyst" / deep-dive turn is the one chat answer that is DELIBERATELY long: a
    # verdict line, 4-5 titled sections and a "what to watch" list (see
    # `ChatService._DEEP_DIVE_STYLE`). The ordinary ceiling above assumes the brevity directive,
    # and it is not a style control — so under it (1200 at the time) the brief was cut off MID-SENTENCE, leaving
    # a dangling `**` rendered as literal asterisks. Measured on a live SPY tap: 683 output
    # tokens went to the agentic round's thinking + tool calls before the prose even started,
    # so the answer had no room left.
    #
    # ⚠️ CORRECTION (measured 2026-08-27 via scripts/eval_report_thinking.py): this used to
    # say "gemini-2.5-flash counts thinking in `output_tok`". It does NOT.
    # `candidates_token_count` EXCLUDES thoughts — settled by the arithmetic on a real
    # uncapped call, `total - prompt - candidates - thoughts == 0`. Two consequences:
    # `GEMINI_USAGE output_tok` under-reported billed output until `thoughts_tok` was added
    # beside it, and the mechanism above is thinking competing for the same GENERATION
    # ceiling rather than being counted inside `candidates` — the observed truncation is
    # real either way, but do not reason from the wrong model of the counters.
    #
    # Applies ONLY when `is_deep_dive`, which is button-only and cached for 24h — so this
    # raises the ceiling on a rare turn, not on the per-turn cost base.
    CHAT_DEEP_DIVE_MAX_OUTPUT_TOKENS: int = 3500

    # Reuse the stored rolling summary instead of regenerating it every turn.
    # `_condense_history` fires a flash-lite call on EVERY turn once a chat passes
    # `_RECENT_TURNS`, re-summarising almost the same older messages each time. The
    # summary is persisted on the session and refreshed only after this many new
    # MESSAGES have entered the older slice. One chat TURN writes two messages (the user's
    # and the assistant's), so this value is a message count and the cadence it buys is
    # N/2 turns — 4 here means one summariser call every 2 turns, not every 4. The comment
    # here and in migration 130 both said "one call per N turns", overstating the saving 2x.
    # Left at 4 deliberately: halving the LLM calls is still the win, and a longer watermark
    # trades bounded staleness in the summary for a smaller one.
    # The trade is bounded staleness in the SUMMARY only; the recent turns are always
    # verbatim, so nothing the user just said can be stale.
    CHAT_SUMMARY_REFRESH_AFTER_MESSAGES: int = 4

    # Apply the reader's learning preferences to chat answers (Pro/Max only).
    #
    # ⚠️ SHIPS OFF IN CODE, AND THE GATE WAS LEGAL, NOT TECHNICAL. Turning this on changes
    # the app from producing output that is identical for everyone to output composed for
    # one reader. The design keeps that on the safe side of the line — it personalizes
    # PEDAGOGY (what to cover first, at what reading level), never a view about a
    # security, and the profile deliberately excludes the five suitability inputs. The
    # Terms §2 "Learning preferences" carve-out it waited for has been live since
    # 2026-08-13 (Terms, Privacy and both in-app mirrors; the Support page since
    # 2026-11-15), so it is turned on with a Railway variable, not a code change.
    # While it is off, a consented Pro/Max reader's Settings row reads "On — not switched
    # on yet, we'll start using it soon" (`PersonalizationConsentViewModel.statusText`).
    #
    # Independent of the tier gate on purpose: `signals_unlocked` answers "may this user
    # have it", this answers "does the feature exist yet".
    CHAT_PERSONALIZATION_ENABLED: bool = False

    # Cross-session memory (rung 2): what the reader has been asking about, carried
    # between conversations. Costs no LLM — both facts are already computed each turn
    # (the router's specialist, the session's ticker) and were simply being discarded.
    #
    # Separate from CHAT_PERSONALIZATION_ENABLED so the two can be judged apart: the
    # preference block is something the reader TOLD us, this is something we OBSERVED,
    # and a reader may reasonably feel differently about the second. It is gated behind
    # the same tier + consent checks regardless, so this flag can only ever narrow.
    # ⚠️ KEEP OFF until it has its OWN disclosure: no Terms, Privacy or consent text
    # mentions remembering what a reader asked about (audit 2026-11-15), revoking consent
    # leaves the stored rows in place, and there is no way to view or clear them.
    CHAT_MEMORY_FACTS_ENABLED: bool = False

    # ── Chat security / abuse & cost controls (denial-of-wallet, OWASP LLM10) ──
    # Input hygiene: a normalized+stripped user message over CHAT_MESSAGE_MAX_CHARS
    # is rejected with a friendly CHAT_MESSAGE_TOO_LONG (the Pydantic HARD_MAX is a
    # cheaper structural 422 for absurd payloads before any work). Client `context`
    # (grounding text injected into the SYSTEM instruction) is normalized + truncated
    # to CHAT_CONTEXT_MAX_CHARS. CHAT_PROMPT_MAX_CHARS is the final assembled-input
    # ceiling (defense-in-depth so a fat context can't blow up token spend).
    CHAT_MESSAGE_MAX_CHARS: int = 4000       # friendly limit (~1k tokens) enforced in-endpoint
    CHAT_MESSAGE_HARD_MAX: int = 8000        # structural Pydantic 422 ceiling
    CHAT_CONTEXT_MAX_CHARS: int = 8000       # client-supplied grounding, truncated not rejected
    CHAT_PROMPT_MAX_CHARS: int = 24000       # assembled-prompt input cap (~6k tokens)
    # Per-user (per-install for guests) request rate limit on the send + stream
    # endpoints, sharing one bucket so switching endpoints can't dodge it.
    CHAT_RATE_LIMIT_PER_MINUTE: int = 15
    # Durable daily turn budget (Supabase chat_usage_budget, migration 096) — GUESTS ONLY.
    # A guest's turn is claimed atomically BEFORE the Gemini call; over the cap → 409
    # CHAT_DAILY_LIMIT_REACHED. `_claim_chat_turn_or_error` runs only for a guest caller, and
    # since the account wall (2026-09-07) no chat caller is a guest, so this cap cannot fire
    # today: a signed-in account's ceiling is its credits (one per turn) and
    # CHAT_RATE_LIMIT_PER_MINUTE. Owner 2026-12-21: "Keep as is" (no signed-in daily cap).
    # ⚠️ Setting this to 0 does NOT switch chat off for anyone signed in. The token count
    # recorded beside it is observability only — nothing enforces a token ceiling (a
    # `CHAT_DAILY_TOKEN_LIMIT` used to be declared here and read by nothing; removed 2026-09-11).
    CHAT_DAILY_TURN_LIMIT: int = 60
    # Anti-rotation ceiling for GUESTS only, keyed on `trusted_client_ip` rather than the
    # client-chosen `X-Guest-Id`. The per-install budget above is the fair-use limit; this is
    # the one a caller cannot reset by minting a new header. Set well above the per-install
    # figure so a shared network (office, campus, CGNAT) is not throttled in normal use — it
    # bounds abuse, it is not a second fair-use limit. Signed-in users are exempt: their bucket
    # is a real account id, which is not rotatable.
    CHAT_DAILY_TURN_LIMIT_PER_IP: int = 300

    # ── Report-chat web search (Brave Search API, `chat_web_search_service`) ──────
    #
    # Report chat offers a `web_search` tool ONLY on a turn where the user explicitly asks to
    # search the web, look something up or verify/double-check it (`chat_intent.
    # is_web_search_intent`), in a REPORT session on a TICKER_REPORT screen, for a signed-in
    # caller. Brave rather than Gemini's built-in search grounding: grounded answers must carry
    # a Google-branded Search Suggestions chip and may not be modified, mixed or cached, which a
    # "Cay AI by Caydex" answer cannot honour (IDENTITY_RULE), and gemini-2.5 cannot combine the
    # built-in search tool with function tools. Brave's terms allow TRANSIENT storage only and
    # forbid using results to evaluate or train an AI: so no Supabase tier, no cross-user cache,
    # a short per-user in-process cache at most, and the eval scripts force the switch off.
    #
    # `BRAVE_SEARCH_API_KEY` unset (the default) = the feature is OFF. Set it on the Railway WEB
    # service only. `CHAT_REPORT_WEB_SEARCH_ENABLED` is the rollback switch, read per turn.
    BRAVE_SEARCH_API_KEY: str = ""
    BRAVE_SEARCH_BASE_URL: str = "https://api.search.brave.com/res/v1"
    # Read / write / pool timeout per request (connect is a fixed 2 s); the service adds a hard
    # bound of +2 s around the whole call.
    BRAVE_SEARCH_TIMEOUT_SECONDS: float = 4.0
    # Plan-dependent: a plan that rejects `extra_snippets` answers 422 on EVERY search, so it
    # ships off and is turned on only after a smoke test on the live plan.
    BRAVE_SEARCH_EXTRA_SNIPPETS: bool = False
    CHAT_REPORT_WEB_SEARCH_ENABLED: bool = True
    # ONE fail-CLOSED denial-of-wallet bucket in `chat_usage_budget` (no migration): searches a
    # day across ALL accounts. No per-account cap (owner decision 2026-10-03: the global cap
    # only), so one account can use the whole day's allowance; what bounds it is that account's
    # credits and the per-minute chat rate limit — a turn whose search ran always costs its credit
    # (no free follow-up; its cut answer stays charged, `chat._settles_no_cost`). At about $5 per 1,000 requests,
    # 180 bounds the bill at about $0.90 a day (~$27 a month) — sized to the owner's Brave
    # dashboard limit ($25 a month plus the $5 monthly credit). `0` disables the search.
    CHAT_REPORT_WEB_SEARCH_DAILY_CAP: int = 180
    # The per-user, process-local transient cache (an iOS re-POST of the same question, or the
    # same query twice, must not pay twice). Never shared across users.
    CHAT_REPORT_WEB_SEARCH_CACHE_TTL_SECONDS: int = 120
    # Web source pills (`{kind:"web", label, detail, title, url, published_at}`) are shown LIVE —
    # the re-sent `sources` frame and the `done` message — and, while this is True, also written
    # into the stored `rich_content.sources`, so a reopened chat shows them again; they go when the
    # conversation (or the account) is deleted. Default True since 2026-10-09 to match production
    # (on in Railway since 2026-10-03). Owner decision 2026-10-09: no written storage confirmation
    # from Brave is needed (accepted risk — Brave's terms allow transient storage only). Privacy
    # Policy §3 says the source list is saved; `tests/test_legal_pages.py` ties that sentence to
    # this default, so flipping it back means rewriting §3 in all three copies first.
    # `thinking.web_searched` (a flag, no result content) is stored either way. False = live only:
    # nothing new is stored, and rows written while it was on keep their pills (history shows
    # them). It covers the PILLS only: the answer text, `thinking.reasoning` and the session's
    # rolling summary are stored as for any chat turn. The eval scripts force web search itself
    # off (`CHAT_REPORT_WEB_SEARCH_ENABLED`), so an eval run produces no web pill to store.
    CHAT_WEB_SOURCES_PERSIST: bool = True

    # ── Web search beyond report chat (owner decisions 2026-10-08, PLAN A8) ───────
    #
    # Every switch below is FAIL-CLOSED and ALSO requires the master switch above
    # (`CHAT_REPORT_WEB_SEARCH_ENABLED`, which the eval scripts force off) plus a Brave key. Both
    # open ONLY for a signed-in caller whose `X-AI-Consent-Version` header (the AI consent the
    # user ACCEPTED in the app) is at least `CHAT_WEB_SEARCH_MIN_CONSENT_VERSION`: consent v3 is
    # the permission screen that discloses search in every chat and the automatic search; a
    # missing, unreadable or older header stays closed (`chat_web_search_service.
    # decide_web_search`). Report chat's explicit-ask search keeps its own gate (app ≥ 1.1.0).
    #
    # Explicit asks ("search the web", "verify", "the latest news") in ANY chat, Learn included.
    CHAT_WEB_SEARCH_ALL_CHATS_ENABLED: bool = False
    # The AUTOMATIC fallback: the model calls Caydex's tools first and may call the web search
    # (unforced) only when they cannot answer — never for prices, quotes, market data, FX, the
    # VIX or the DXY, never in a Learn chat or a deep dive. "off" (default) does nothing;
    # "shadow" declares nothing, claims nothing and makes no search call — it logs one counts-only
    # `AUTO_WEB_SHADOW` line per eligible turn; "on" declares the tool. Any other value reads as
    # "off" (here and again at read time).
    CHAT_AUTO_WEB_SEARCH_MODE: Literal["off", "shadow", "on"] = "off"
    # The automatic tier's share of the explicit cap above (it is claimed THEN the global cap is
    # claimed too, so the 180 is never exceeded): at most this many automatic searches a day
    # across all accounts, and at most the per-account number for one account. Explicit asks may
    # always use the whole global cap. Out-of-range values fail the deploy at boot.
    CHAT_AUTO_WEB_SEARCH_DAILY_CAP: int = Field(100, ge=0, le=180)
    CHAT_AUTO_WEB_SEARCH_PER_ACCOUNT_DAILY: int = Field(5, ge=0, le=50)
    # Staged rollout: comma-separated user ids that may get the automatic tier while it is "on";
    # empty = every signed-in caller with consent v3.
    CHAT_AUTO_WEB_SEARCH_ACCOUNT_ALLOWLIST: str = ""
    # The AI consent version whose permission screen discloses every-chat and automatic search.
    # Never below 3 (the Privacy Policy's consent clause depends on it): a lower value fails the
    # deploy. `scripts/asc_review_resubmit.py` checks this default before the any-chat review notes.
    CHAT_WEB_SEARCH_MIN_CONSENT_VERSION: int = Field(3, ge=3, le=999)

    # ── Updates Insights jump search (Brave, `jump_web_search_service`, 2026-10-28) ────────────
    #
    # When a stock JUMPS (an Unusual/Extreme move in the current session), the Insights sweeper
    # searches the web for the reason and feeds what it finds into that ticker's card; the pages
    # are listed in the card's Sources. Owner decision 2026-10-28 ("i pick option 2, i don't
    # think we break any terms"): ON at deploy, and the card — which is SHARED by every watcher
    # and served until a newer card replaces it — may hold text written from those pages and
    # their titles and links.
    # Still binding: web results are never used to evaluate or tune the AI (Brave §3(b)(xiii):
    # "to create, evaluate, train, re-train, fine-tune, benchmark … or otherwise improve
    # artificial intelligence models or services"); chat's number check and refund judge still
    # skip web turns. ONE narrow exception, an ACCEPTED RISK (owner 2026-11-13:
    # "Accept the risk"), not a reading of the clause: the runtime grounding check of a web-only
    # Insights card against the pages it was written from (the word checks + `_judge_web_only`),
    # before it is shown — the clause may cover it. Nothing else is exempt (no offline grading,
    # calibration, benchmark or prompt tuning on web results or on cards written from them).
    # SYSTEM_DESIGN_GUIDELINES §9b.10a "What still binds".
    # The query is only a company name, never anything about a user. Needs the Brave key too.
    #
    # The switch is read at call time on BOTH sides: OFF stops new searches AND withholds every
    # stored card built with web results (`news_insight_service._row_to_card`) — a switch that
    # only stops writes keeps serving what was stored (the 2026-10-02 grounding lesson).
    UPDATES_JUMP_WEB_SEARCH_ENABLED: bool = True
    # Searches a day across all scopes, in its OWN fail-closed bucket in `chat_usage_budget` —
    # outside chat's 180, which it must never eat. ~$5 per 1,000 requests: 80 bounds it at
    # ~$0.40 a day (~$9 a month over the trading days). Chat and this share ONE Brave key and
    # dashboard spend limit: raise that limit by about this much first. `0` disables the search.
    # Owner 2026-11-27: "do Brave 80 a day" (was 40, spent by 10:07 ET on 2026-11-23). The
    # service paces it through the session, so the morning never spends the afternoon's share.
    UPDATES_JUMP_WEB_SEARCH_DAILY_CAP: int = Field(80, ge=0, le=200)
    # ── Claude web-search FALLBACK for the jump search (owner 2026-11-27: "use Claude API (200
    # credits as fallback)", "Claude Sonnet 5.5", "40 a month") ──
    # When Brave's day is used up, Brave fails or finds nothing, or Brave's pages explain nothing
    # about an hour into the move, `jump_claude_lookup_service` asks Claude (server-side web search)
    # for the pages. Ships OFF: the Privacy and Terms pages must name Anthropic as a second web
    # search provider before this is turned on (documents/OWNER_TASKS.md). Read at call time.
    UPDATES_JUMP_CLAUDE_FALLBACK_ENABLED: bool = False
    UPDATES_JUMP_CLAUDE_MODEL: str = "claude-sonnet-5-5"
    # Dollars a calendar month (ET) this fallback may spend from the shared $200 Claude credit
    # (marketing + Learn used ~$1-5 a month in 2026-11). Each lookup is pre-charged at its worst
    # case before the call. 0 = no lookups.
    UPDATES_JUMP_CLAUDE_MONTHLY_BUDGET_USD: float = Field(40.0, ge=0, le=200, allow_inf_nan=False)
    # Lookups a day (ET), so one broad-move day cannot spend the month. 0 = no lookups.
    UPDATES_JUMP_CLAUDE_DAILY_LOOKUPS: int = Field(30, ge=0, le=60)

    @field_validator("CHAT_AUTO_WEB_SEARCH_MODE", mode="before")
    @classmethod
    def _auto_web_search_mode_fails_closed(cls, value: object) -> str:
        """`CHAT_AUTO_WEB_SEARCH_MODE`: off / shadow / on, case- and space-insensitive; anything
        else (a typo, an empty string, a bool) reads as "off" rather than failing the deploy —
        the switch must never open by accident, and a bad value must not take the API down."""
        if isinstance(value, str):
            v = value.strip().lower()
            if v in ("off", "shadow", "on"):
                return v
        return "off"

    # ── Pre-warmed suggestion-chip answers (`chat_starter_warm_service`) ──────────
    #
    # The day's global chips are answered by a background pass and stored for one ET day,
    # so tapping one replays a stored answer instead of paying a Gemini turn. The cap
    # bounds DISTINCT questions per day: the chip set drifts intraday as the hot-ticker and
    # hot-sector slots track the tape, so it is not simply "eight". A cap that binds every
    # day is logged as a warning — it means the chips are churning faster than the warmer
    # can follow and the feature has quietly stopped helping.
    CHAT_STARTER_WARM_ENABLED: bool = True
    CHAT_STARTER_WARM_DAILY_CAP: int = 60
    # How often the warm pass runs while the market is active. Matched to
    # `ChatStartersService._RESPONSE_TTL_SECONDS` (900) so a newly promoted chip is warmed
    # about as fast as it can appear; a shorter interval would just re-read the same set.
    CHAT_STARTER_WARM_INTERVAL_SECONDS: int = 900
    # The tape-bound chips ("What tickers are hot today?", the hot-ticker / hot-sector /
    # hot-topic / trending slots) are RE-WARMED through the regular session once their row
    # is older than this, and a row older than TWICE this during the session is refused at
    # read time. One hour: ~6 re-warms of ≤5 chips a day, inside the daily cap above (which
    # counts them). Evergreen chips keep the once-a-day write. The first write of a
    # tape-bound chip also waits for the regular session — at 04:05 ET the screener still
    # reports the previous close, and that answer used to be replayed as "today" all day.
    CHAT_STARTER_WARM_TAPE_TTL_SECONDS: int = 3600
    # A replayed warm row's inline card (`widget`) is re-fetched by symbol when older than
    # this, and dropped if the re-fetch fails — never a warm-time `current_price` under a
    # green "Live" dot hours later.
    CHAT_STARTER_WIDGET_MAX_AGE_SECONDS: int = 900

    # A charged chat turn earns the session ONE free follow-up, valid for this many seconds.
    #
    # Chat is a flat 1 credit per turn and stays that way, so the cost of the decision is
    # "meter anxiety": a user who must spend a credit to ask "what does that mean?" learns
    # to stop asking, and asking is the retention loop. This buys that back without making
    # the price unpredictable — the allowance is granted by a turn the user ALREADY paid
    # for, so nothing about the cost of sending a message becomes uncertain.
    #
    # 300s (5 min) is long enough to read an answer and type a real follow-up, short enough
    # that it is not a free-chat mode. The bound that matters is structural, not temporal:
    # only a CHARGED turn grants one, so the worst case is 2 turns per credit no matter how
    # this is tuned. Set to 0 to disable (grant_free_followup then also CLEARS live windows,
    # so it is a true kill switch rather than a slow drain).
    #
    # ⚠️ PARKED OFF (0), deliberately — the machinery is built, tested and intact, it is just
    # not granting. The product call was that a standing ~50% discount is not worth paying
    # for meter anxiety yet. NOTHING was deleted: migration 154's column, the two RPCs
    # (grant_free_followup / claim_free_followup), the `_free` quota branch, the
    # ChatTurnCostDTO "free_followup" arm and the server-authored badge label are all still
    # here, and `tests/test_chat_free_followup.py` still exercises them against an explicitly
    # pinned non-zero window, so the coverage does not go vacuous while the default is 0.
    # OWNER DECISION 2026-10-03: no free follow-up — every chat question costs a credit. While
    # this is 0, `_claim_chat_quota` does not even call `claim_free_followup`, so a window left
    # in the table can never make a turn free. Re-enabling is an owner pricing decision; the
    # mechanism is unchanged: CHAT_FREE_FOLLOWUP_SECONDS=300 in the Railway environment and a
    # RESTART (settings is an lru_cache'd singleton).
    CHAT_FREE_FOLLOWUP_SECONDS: int = 0

    # The unanswered-turn refund (owner decision 2026-10-09, `services/chat_answer_coverage.py`):
    # when a cheap judge finds the reply did not give what the user's MAIN question asked for, the
    # turn's credit is handed back — silently (no label under the answer; credit history reads
    # "Not charged - Cay AI didn't fully answer"). "on" judges and refunds; "shadow" judges and
    # logs one `CHAT_UNANSWERED` line, never refunds; "off" does nothing. Any other value reads
    # as "off" (here and again at read time). Never judged: a turn whose web results reached the
    # answer or whose model history holds such an answer (Brave's terms), a turn whose web search
    # spent a unit of the global daily cap (owner decision 2026-10-03), a cache / starter replay,
    # a deep dive, an already-settled turn, a question or reply too long to be read whole.
    CHAT_UNANSWERED_REFUND_MODE: Literal["off", "shadow", "on"] = "on"
    # At most this many such refunds per account per ET day (a `chat_usage_budget` bucket, claimed
    # only on a "not answered" verdict); past it an unanswered turn is charged normally. 0 = none.
    CHAT_UNANSWERED_REFUND_DAILY_CAP: int = Field(10, ge=0, le=100)
    # The judge's own ceiling. A timeout leaves the turn charged. The send door judges only with
    # 2 s (previous-turn read) + this + 3 s (money-section grace) of CHAT_SEND_BUDGET_SECONDS
    # left — 11 s by default, derived (`chat_answer_coverage.send_door_min_seconds`) — and its
    # decision ends by that budget's deadline.
    CHAT_UNANSWERED_JUDGE_TIMEOUT_SECONDS: float = Field(6.0, ge=1, le=15)

    @field_validator("CHAT_UNANSWERED_REFUND_MODE", mode="before")
    @classmethod
    def _unanswered_refund_mode_fails_closed(cls, value: object) -> str:
        """`CHAT_UNANSWERED_REFUND_MODE`: off / shadow / on, case- and space-insensitive; anything
        else (a typo, an empty string, a bool) reads as "off" rather than failing the deploy."""
        if isinstance(value, str):
            v = value.strip().lower()
            if v in ("off", "shadow", "on"):
                return v
        return "off"

    # Report pre-warming. After each market close the persona-neutral
    # ticker_data_cache goes stale; warming the top watchlist tickers means the
    # first report (and any same-session burst) skips re-collecting it. This runs
    # the FULL persona-neutral collection — the ~20-call FMP fan-out PLUS the
    # persona-neutral grounded precompute (which for a cold ticker makes some
    # Gemini-grounded calls). Idempotent: a still-fresh collection is a one-DB-read
    # no-op, so real work only happens right after a new close cycle.
    REPORT_PREWARM_ENABLED: bool = True
    REPORT_PREWARM_TOP_N: int = 20
    REPORT_PREWARM_INTERVAL_SECONDS: int = 3600

    # Home dashboard warmer (`main._run_home_dashboard_warmer`). The name is historical: it
    # used to warm only the Daily Scanners, by reading through their cache, during the
    # regular session. It now keeps EVERY shared Home section hot around the clock — Market
    # Pulse, the screener universe, scanners, themes, signals and the Trillion group — by
    # rebuilding each one BEFORE its TTL runs out (`refresh_due_sections`), so a lone open
    # after hours finds a warm cache too. Off = the loop idles (nothing is warmed; the boot
    # warm below still runs once). FMP spend: the pulse rebuilds about once a minute at all
    # hours. In the regular session (and the first 10 min after the close) each build makes
    # five intraday-sparkline calls (~7-8 trading days of 5-min bars each), so about 6 small
    # calls a minute plus the universe sweeps. Outside it a finished session's bars are
    # final and memoized (`home_dashboard_service._spark_memo`), so a pulse rebuild costs ~0
    # FMP chart calls; its prices come from the universe below. The screener universe is the
    # one large response (~7,000 rows a sweep): about one sweep a minute 04:00-20:00 ET on
    # trading days, but only one every ~14 min in a closed window — overnight, weekends,
    # holidays — where prices cannot move (15-min `price_service._UNIVERSE_CLOSED_TTL`).
    # So about 7-8 calls a minute in session (~1% of Premium's 750/min), about 1 a minute
    # pre-market and after hours, and about 4 sweeps an hour in a closed window: ~1,180
    # universe sweeps a trading day and ~100 a closed day (a fixed 50 s cadence would be
    # ~1,700 every day). Turning it off means a lone open after hours pays the cold builds
    # (1.4-2.7 s measured, up to the 8 s guard).
    SCANNER_PREWARM_ENABLED: bool = True
    # The scanners' REFRESH-AHEAD age: the warmer rebuilds the scanner section once its
    # entry is this old. Must stay below the 1200 s scanner TTL by more than one tick plus
    # one build; `home_dashboard_service` clamps it into [60, 1080], and the warmer logs any
    # section whose ordering an override breaks. A build reads the shared screener universe
    # (warmed on its own), three rank-1 sparklines (memoized outside the regular session,
    # like the pulse's) and 24 h-cached floats: a handful of FMP calls, not the ~135 the old
    # per-symbol build made.
    SCANNER_PREWARM_INTERVAL_SECONDS: int = 900
    # How long Railway's deploy gate (`/health/pdf`, the web service's stored Healthcheck Path) waits
    # for the Home first-paint warm (`main._run_home_boot_warm`: the movers close map plus
    # every shared Home section) before promoting a new deployment. Until the warm finishes
    # or this many seconds pass, `/health/pdf` answers 503 {"status": "warming"} and Railway
    # keeps serving the OLD deployment — without it the first Home request after every deploy
    # waited 8.1-8.5 s (17 of 17 in production). Cold pieces run in parallel: typically about
    # 5 s, about 15 s on a bad day; 45 s is 3x headroom. The deadline is enforced IN THE
    # ROUTE, so a hung warm can never hold a deploy longer, and 3 x this must stay within
    # the web service's stored Healthcheck Timeout (300) — pinned by tests/test_deploy_command_parity.py.
    # 0 = no gate (the warm still runs).
    HOME_BOOT_WARM_MAX_WAIT_SECONDS: int = 45
    # The Home warmer's tick. Each tick only CHECKS ages and kicks background builds (it
    # never awaits one), so it is cheap. Every section's refresh-ahead age + this tick + its
    # worst-case build must stay below that section's TTL (pulse 40 + 10 + 6 < 60, the
    # screener universe 45 + 10 + 3 < 60, or 840 + 10 + 3 < 900 inside a closed window).
    # 12 s already breaks the universe and 14 s the pulse; the warmer logs any broken
    # section at start-up (`warm_ordering_violations`). Values below 1 are treated as 1.
    HOME_WARM_TICK_SECONDS: int = 10

    # Index detail pre-warm. Only THREE symbols are reachable (`_INDEX_PROFILES`), and
    # they are the ones Home Market Pulse links to, so this is a bounded ~3-call pass.
    # It exists because the index screen's expensive sections are process-local on a 12h
    # Tier-2 / 1h Tier-1 cadence: every Railway redeploy left the first viewer of each
    # index paying a cold build (measured 5.63s for ^GSPC, 11.42s for ^DJI).
    INDEX_PREWARM_ENABLED: bool = True
    INDEX_PREWARM_INTERVAL_SECONDS: int = 1800  # 30 min — under the 45s assembled TTL is
    # pointless; what matters is keeping the 12h SECTIONS and the AI stories warm.

    # On-view report pre-warm: when a user opens a ticker's detail view, iOS
    # fires POST /stocks/{ticker}/prewarm-report, which warms the persona-neutral
    # ticker_data_cache so a later Generate Analysis skips the ~20-call FMP
    # fan-out. Bounded across DISTINCT tickers by REPORT_PREWARM_DETAIL_CONCURRENCY
    # (same-ticker collapses via _INFLIGHT; fresh tickers are a cheap no-op).
    # NOTE: this runs the FULL persona-NEUTRAL collection (_collect_fresh) — the
    # ~20-call FMP fan-out PLUS the persona-neutral GROUNDED precompute (which,
    # for a cold ticker, makes some Gemini-grounded calls: moat grounding for
    # most names, price-catalyst for big movers, a market-wide geopolitical
    # scan). It skips only the per-persona Stage-A scoring + Stage-B narratives.
    # So it is a latency/cost-SHIFT (and bounded Gemini spend), NOT free and NOT
    # a throughput increase (reports stay MAX_CONCURRENT_AGENT_RUNS-bound).
    # The endpoint is rate-limited + capped at REPORT_PREWARM_MAX_INFLIGHT
    # in-flight warms so a distinct-cold-ticker burst can't drain quota. Kill switch.
    REPORT_PREWARM_ON_VIEW_ENABLED: bool = True
    REPORT_PREWARM_DETAIL_CONCURRENCY: int = 3

    # ── Whale profile pre-warm ───────────────────────────────────────────
    # `whale_profile_cache` holds an ASSEMBLED profile and is written only by the request
    # path, so after a restart all 56 whales are Tier-2 cold and the first visitor to
    # each pays the rebuild. This warms them in the background instead.
    #
    # Cheap by construction: 55 of 56 whales are served from a stored
    # `whale_filing_snapshots` row and make ZERO FMP calls; only a whale with no snapshot
    # at all reaches the FMP path.
    WHALE_PREWARM_ENABLED: bool = True
    # Distinct-whale concurrency. The postgrest client is SYNCHRONOUS, so parallel builds
    # serialize on the event loop anyway — this exists to stop them from also starving
    # real user requests. Keep it low.
    WHALE_PREWARM_CONCURRENCY: int = 3
    REPORT_PREWARM_MAX_INFLIGHT: int = 50

    # ── Emerging Frontiers: monthly theme rotation + daily theme insights ──────
    # Both default OFF: they write to tables that migration 174 creates, and a loop that
    # runs before the migration is applied would only log failures every wake. The owner
    # applies 174, then sets these to true on Railway. `services/theme_rotation/`.
    #
    # Rotation: every theme is re-scored on the first US trading day of each month
    # (18:30 ET) and changes only when a better on-theme stock clearly outranks a member.
    # The change fraction is a CEILING (owner decision 2026-09-23), not a target.
    THEME_ROTATION_ENABLED: bool = False
    # A dry run computes and records decisions but never publishes a basket.
    THEME_ROTATION_DRY_RUN: bool = False
    THEME_ROTATION_MAX_CHANGE_FRACTION: float = 0.30
    # Model for the relevance check on each newcomer's company description. A verdict
    # can only BLOCK an addition; it never adds points.
    THEME_ROTATION_FIT_MODEL: str = "gemini-2.5-flash"
    # Insights: per theme, after each US close (18:15 ET) — equal-weight performance vs
    # an S&P 500 ETF, and a short "why it's moving" summary from its stocks' news.
    # ~$1-2/month total at the default model (measured estimate, 2026-09-23); it does not
    # scale with users — generated once per theme and served from `theme_daily_insights`.
    THEME_INSIGHTS_ENABLED: bool = False
    THEME_INSIGHTS_MODEL: str = "gemini-2.5-flash"
    THEME_INSIGHTS_THINKING_BUDGET: int = 512
    # ^GSPC is not licensed; SPY tracks it (corr 0.996, index_service).
    THEME_BENCHMARK_SYMBOL: str = "SPY"

    # Home "Trillion-Dollar Club Bets" (migration 175): what the $1T companies own in other
    # companies. BOTH off until migration 175 is applied and seeded. ENABLED gates the Home
    # section and the detail route; JOBS_ENABLED gates the 3-day / weekly loops (membership
    # from dated market-cap closes + 13F builds). Kill switches that need no deploy: the
    # `notification_job_state` rows `trillion_club_daily` / `trillion_club_weekly`.
    TRILLION_CLUB_ENABLED: bool = False
    TRILLION_CLUB_JOBS_ENABLED: bool = False

    # ── Trillion Club stake finder (migration 205, `services/trillion_club/stake_finder.py`) ──
    # An 18:30 ET job, every 3 days, reads SEC filings — a member's own Schedule 13D/13G (structured XML)
    # and other companies' filings found through EDGAR full-text search — and turns a newly
    # disclosed stake into an AUTO row (a member's plain-share 13D/13G only), a one-tap Telegram
    # PROPOSAL, or a digest HEADS-UP. Also needs TRILLION_CLUB_JOBS_ENABLED, SEC_EDGAR_USER_AGENT
    # and the marketing review bot: no delivered Withdraw note means nothing is published. The
    # `notification_job_state` row `trillion_club_stake_finder` is the no-deploy stop.
    TRILLION_CLUB_STAKE_FINDER_ENABLED: bool = False
    # Evidence tiers that may auto-publish, comma-separated. This build accepts only `13dg`;
    # `sec_closing` is the owner-approved follow-up after a reviewed trial and is refused (with
    # an ERROR, like any unknown token) until it ships. Read at call time; blank = none.
    TRILLION_CLUB_STAKE_AUTO_TIERS: str = ""
    # Auto-publish only filings filed on or after this date (YYYY-MM-DD, ET); earlier ones come
    # as proposals. Blank = never; malformed = an ERROR and never. A string parsed at call time,
    # so a bad value can never stop the deploy. Moving it forward also resets the breaker.
    TRILLION_CLUB_STAKE_AUTO_SINCE: str = ""
    # How far back each run searches; the findings ledger makes the overlap free.
    TRILLION_CLUB_STAKE_LOOKBACK_DAYS: int = Field(45, ge=7, le=120)

    # ── Wiser weekly content engine (migration 204, `services/learn_weekly/`) ─────────────────
    # A Friday "Feature Deep Dive" (and, later, a category piece on LEARN_SLOT_WEEKDAYS) written
    # from an SEC-grounded fact sheet, narrated by the separate `learn_narrator` service, approved
    # by the owner in Telegram and only then written to `money_move_articles`. Every switch is
    # fail-closed: nothing builds until LEARN_WEEKLY_ENABLED, nothing publishes while
    # LEARN_WEEKLY_DRY_RUN (frozen per piece when the row is created — the Thursday topic step for a
    # Deep Dive, `topic.py` create_piece — so flip it before Thursday 18:00 ET to make that Friday
    # live; the one later change is `ledger.promote_rehearsed_sync`), and the `notification_job_state`
    # rows `learn_weekly_topic` / `learn_weekly_build` / `learn_weekly_deadman` are the no-deploy
    # kill switches. Hours are America/New_York.
    LEARN_WEEKLY_ENABLED: bool = False
    LEARN_WEEKLY_DRY_RUN: bool = True
    LEARN_DEEP_DIVE_ENABLED: bool = False
    LEARN_SLOT_ENABLED: bool = False
    # Category-slot publish days: mon..sun tokens, normalised like MARKETING_POST_WEEKDAYS but
    # parsed at CALL time by `learn_weekly.schedule.parse_slot_weekdays` (unknown tokens dropped
    # with an ERROR; nothing left -> "mon"). One slot a week until the Deep Dive is stable.
    LEARN_SLOT_WEEKDAYS: str = "mon"
    LEARN_TOPIC_HOUR_ET: int = Field(18, ge=0, le=23)            # Thursday topic card
    LEARN_DEEP_DIVE_BUILD_HOUR_ET: int = Field(8, ge=0, le=23)   # Friday build
    LEARN_DEEP_DIVE_PUBLISH_HOUR_ET: int = Field(23, ge=0, le=23)
    LEARN_SLOT_PUBLISH_HOUR_ET: int = Field(5, ge=0, le=23)
    LEARN_SLOT_BUILD_LEAD_HOURS: int = Field(41, ge=6, le=96)
    LEARN_REVIEW_HOLD_HOURS: int = Field(48, ge=1, le=72)
    # Shared secret of the `learn_narrator` worker (`/api/v1/internal/learn/*`). Unset → every
    # internal route answers 403 (fail-closed), like MARKETING_WORKER_TOKEN.
    LEARN_NARRATOR_TOKEN: Optional[str] = None
    # Which engine new narration jobs are FROZEN with ("chatterbox" = the catalog voice clone,
    # "kokoro" = the licence-clean fallback). The job decides, never the worker's environment;
    # the worker only declares the engines it can render. Set from the Phase-0 benchmark.
    LEARN_NARRATOR_ENGINE: str = "chatterbox"
    LEARN_NARRATOR_KOKORO_VOICE: str = "am_michael"

    @field_validator("LEARN_NARRATOR_ENGINE", mode="before")
    @classmethod
    def _learn_engine_known(cls, value: object) -> str:
        """Strip and lower-case (a Railway value "Kokoro " is the owner's intent, not a typo to punish).
        The inline literal mirrors `learn_weekly.contracts.ENGINES` (config imports no app module;
        tests/test_learn_weekly_scheduler.py pins the two equal). Anything else fails the DEPLOY: a
        job frozen with an unknown engine is one no worker can ever render."""
        known = ("chatterbox", "kokoro")
        text = value.strip().lower() if isinstance(value, str) else value
        if text not in known:
            raise ValueError(f"LEARN_NARRATOR_ENGINE must be one of {known}, got {value!r}")
        return text

    @field_validator("LEARN_NARRATOR_KOKORO_VOICE", mode="before")
    @classmethod
    def _learn_kokoro_voice_shape(cls, value: object) -> str:
        """A Kokoro voice id ("am_michael", "af_heart"): lang+gender prefix, underscore, name. A
        malformed value fails the deploy instead of every narration enqueue on a Friday."""
        import re

        text = value.strip().lower() if isinstance(value, str) else ""
        if not re.fullmatch(r"[a-z]{2}_[a-z]{2,24}", text):
            raise ValueError(f"LEARN_NARRATOR_KOKORO_VOICE must look like 'am_michael', got {value!r}")
        return text
    # "shadow" (default) records the in-app judge's verdicts for the review header only;
    # "enforce" makes them fail a section; "off" skips the call. Anything else = enforce.
    LEARN_JUDGE_MODE: str = "shadow"
    LEARN_WRITER_MODEL: str = "gemini-2.5-flash"
    # Thought tokens bill at the output rate and count toward max_output_tokens; 0 like the
    # marketing writer (config REPORT_* budgets, measured −66% cost at 0).
    LEARN_WRITER_THINKING_BUDGET: int = 0
    LEARN_MAX_CONTENT_REJECTIONS: int = Field(2, ge=1, le=6)
    LEARN_MAX_WRITER_FAILURES: int = Field(3, ge=1, le=6)
    # Cover art for every weekly piece (`learn_weekly/cover_art.py`, owner 2026-11-01): ONE image call
    # + ONE short text call per piece, in the catalog's art system (`money_moves_art_style`), uploaded
    # to the PUBLIC `money-moves-images` bucket. Fail-closed switch; any art failure or a step past
    # LEARN_ART_TIMEOUT_SECONDS leaves the piece ARTLESS (iOS draws its gradient) — never a failed or
    # delayed build. The models mirror scripts/generate_money_moves_art.py's MM_ART_MODEL /
    # MM_SUBJECT_MODEL defaults.
    LEARN_ART_ENABLED: bool = False
    LEARN_ART_MODEL: str = "gemini-3-pro-image"
    LEARN_ART_SUBJECT_MODEL: str = "gemini-2.5-flash"
    LEARN_ART_TIMEOUT_SECONDS: int = Field(120, ge=15, le=600)
    LEARN_SERVED_WEEKLY_MAX: int = Field(40, ge=4, le=500)

    # Rate limiting
    RATE_LIMIT_PER_MINUTE: int = 60
    # Per-ACCOUNT ceilings on the five market-data routers (stocks / etfs / indices / crypto /
    # commodities), keyed on the token's user id. They existed with NO per-caller bound: one
    # free account could request `/stocks/{t}/growth` for 150 distinct uncached symbols a
    # minute (5 FMP calls each, unknown tickers included) and exhaust the plan-wide FMP
    # minute budget, so every other user's Home, detail screens, report collection and
    # pre-warmers surfaced FMP_RATE_LIMITED — with no credits spent and nothing to identify
    # the account from FMP's side. `MARKET_RATE_LIMIT_PER_MINUTE` is sized to real browsing
    # (one TickerDetailView open fires ~12-15 stocks routes in parallel; iOS intercepts a
    # 429, so this must never fire on a human); `MARKET_FANOUT_RATE_LIMIT_PER_MINUTE` is the
    # tighter bound on the handlers that cost ~5 upstream calls on a cache miss.
    MARKET_RATE_LIMIT_PER_MINUTE: int = 300
    MARKET_FANOUT_RATE_LIMIT_PER_MINUTE: int = 60
    # The Earnings and Signal of Confidence handlers (2026-12-21, FIN-X-2): ~4 and ~9 FMP calls
    # on a cache miss — Signal of Confidence is the costliest Financials card — and they carried
    # only the 300/min router ceiling, so one scripted account could spend ~2,700 FMP calls a
    # minute through Signal of Confidence alone. Their own bucket (both routes share it): 30 a
    # minute is 15 Financials-tab opens (one request each per open) and bounds the abuse at
    # ~270 calls a minute, the fan-out bucket's ~300.
    MARKET_FANOUT_HEAVY_RATE_LIMIT_PER_MINUTE: int = 30

    # Timeouts
    HTTP_TIMEOUT_SECONDS: int = 30

    # Logging
    LOG_LEVEL: str = "INFO"

    # Error monitoring (Sentry). Optional — an unset DSN keeps the SDK fully inert,
    # so local dev is a no-op. Set SENTRY_DSN on Railway (prod) only. The digest
    # job's READ creds (SENTRY_API_TOKEN / SENTRY_ORG / SENTRY_PROJECT) are NOT
    # here — scripts/error_digest.py reads them straight from the environment, so it
    # runs standalone and the API process never needs them.
    SENTRY_DSN: Optional[str] = None
    SENTRY_TRACES_SAMPLE_RATE: float = 0.0   # 0 = errors only (no perf tracing); cheap

    # ── Marketing engine (SYSTEM_DESIGN_GUIDELINES §12) ────────────────────────────
    # Two processes share these tables and nothing else: the MEDIA WORKER (a Railway cron
    # service built from marketing/Dockerfile, entrypoint `python -m marketing.main`, holding
    # NO Supabase key) and the PUBLISHER loop in this process's lifespan. Every flag below is
    # read by the web process; the worker reads its own MARKETING_* environment directly
    # because it never imports app.config (it has no SUPABASE_URL to satisfy this class).
    #
    # Fail-CLOSED defaults: nothing runs, nothing publishes, and every run is a dry run until
    # each switch is flipped deliberately in the Railway environment.
    #
    # MARKETING_ENABLED gates the PUBLISHER loop in this process. The worker is a separate
    # Railway service: it is "off" when it is not deployed, or when its token is unset here
    # (every worker call then answers 403). The two switches are independent on purpose —
    # the worker can rehearse (dry-run rows, no publishing) with the publisher still off.
    MARKETING_ENABLED: bool = False
    # Dry run: the publisher makes no NEW post — it logs what it WOULD send. Two things still
    # reach a platform: reconcile checks posts that were already claimed live (billed X timeline
    # reads; it never resends under dry run), and a Retract the owner confirmed still deletes. The
    # worker sends the same flag on its run row so a dry-run day is visible in marketing_runs.
    MARKETING_DRY_RUN: bool = True
    # New marketing_posts rows are born `pending_review` and need a reviewer's Approve (the
    # Telegram review bot → `run_service.review_post`); True makes media-less TEXT posts
    # `approved` at birth (media posts always wait for review). Keep False until the semantic
    # judge meets its calibration gate (§12.5 / rules/marketing.md §7a).
    MARKETING_AUTO_PUBLISH: bool = False
    # Shared secret for the internal worker API (`X-Marketing-Worker-Token`). Unset = every
    # worker call answers 403, so a forgotten variable is loud on the first cron tick.
    MARKETING_WORKER_TOKEN: Optional[str] = None
    # A run whose row has not been TOUCHED (started_at / updated_at — every stage checkpoint
    # bumps it) for longer than this is considered abandoned (the cron container was killed
    # mid-stage) and may be re-claimed by the next tick.
    # ⚠️ INVARIANT: strictly LESS than the worker's cron period (marketing/railway.toml fires
    # hourly). At exactly 3600 the next tick lands at started_at + 3600 ± boot jitter, so a
    # killed run was re-claimed only when the tick happened to be a few seconds late. 2700
    # leaves a 15-minute margin; Railway already skips a tick whose predecessor is still
    # running, so a genuinely alive run never needs the window to protect it from the cron.
    MARKETING_RUN_STALE_SECONDS: int = 2700
    # A deterministically failing day must not re-run on every hourly tick until midnight
    # (each attempt re-uploads artefacts and, in later phases, spends Gemini/TTS time). After
    # this many attempts the claim answers `attempts_exhausted` and the day needs a human.
    MARKETING_MAX_RUN_ATTEMPTS: int = 6
    # The worker's run hour, MIRRORED here: the ET hour (0-23) from which the worker's hourly cron tick may
    # start a day's run. It MUST equal the worker service's own MARKETING_RUN_HOUR_ET (marketing/main.py,
    # default 16 there too; tests/test_marketing_metrics.py pins the two defaults equal) — this process
    # cannot read the worker's environment, so change both together. The run-health alert times itself
    # from it (services/marketing/digest_service.py): the nightly check from this hour +
    # MARKETING_MAX_RUN_ATTEMPTS (capped at 23 — 22:00 ET with the defaults; none at all at hour 23), the
    # next day's final word from this hour (16:00 ET). Anything outside 0-23 fails the deploy at boot.
    # It is also the SPOTLIGHT lane's deadline: that lane is open only while MARKETING_SPOTLIGHT_HOUR_ET +
    # MARKETING_MAX_RUN_ATTEMPTS <= this hour (below), so every spotlight attempt has ended before the main
    # run's first tick and the run-health timing above covers both lanes.
    MARKETING_RUN_HOUR_ET: int = Field(16, ge=0, le=23)
    # ── The SPOTLIGHT lane (owner decision 2026-11-15: "Add a second daily post" on "Tue, Thu, Sat", "Full
    # set: video + picture", in its own morning slot). A second run on a spotlight day, claimed as its own
    # row (UNIQUE (run_date, lane), migration 210) through POST /api/v1/internal/marketing/lanes/spotlight/
    # claim. Its series chain (selection.spotlight_plan_for: the single-company spotlight series, then Money
    # Map) ends in a SKIP — never the lesson — and is gated by the same MARKETING_NEWS_SERIES ∩ shipped series
    # ∩ MARKETING_CONTENT_CLASSES as the main lane. Master switch, fail-closed: while False the lane's claim
    # answers `not_scheduled` before any read or write, and no other code path changes (the main lane is byte
    # for byte today's). Read at CALL time (selection.spotlight_on / spotlight_lane_open).
    MARKETING_SPOTLIGHT_ENABLED: bool = False
    # Owner decision 2026-11-27 ("Full replacement … Money Map posts only … off until you switch it on"): the review bot's
    # "🔄 Next company" button on a Money Map run's review bundles (needs MARKETING_REVIEW_BUNDLES), its tap, the claim of a
    # replacement that has not started, and create_posts of a replacement run all read this NOW. Off: no button, every tap
    # refused, a replacement not yet started is closed unrun (the owner is told once), one already rendering cannot post.
    # Needs migration 215 (a replacement is its own run: UNIQUE (run_date, lane, replacement)). Web only: the worker
    # never reads it. "↩ Post {SYM} after all" (restoring the original) does NOT read it, so the owner can still post
    # the original after switching replacements off.
    MARKETING_REPLACE_ENABLED: bool = False
    # Owner 2026-12-08 ("it should show each card step by step", "Yes, start those"; news-v29): the ROSTER build-up —
    # Congress Count and the Form 4 videos (ceo_buys, insider_buys, insider_spotlight) reveal their list one row per
    # spoken line, like the 13F's. Read at freeze time (script_service.freeze_video_features), exact True only: off
    # keeps today's Form 4 / Congress videos byte for byte even with build_up in MARKETING_VIDEO_FEATURES. Needs a
    # worker that declares build_up_lists (deploy the worker first). Web only: the worker never reads it. Change it
    # only in the morning ET (rules/marketing.md §3).
    MARKETING_BUILD_UP_ROSTER_ENABLED: bool = False
    # Owner 2026-12-10 (news-v30, "show each card step by step. and the voice read each card"): the THEME build-up —
    # the weekly theme video keeps its cover and reveals one company card per spoken line. Read at freeze time, exact
    # True only: off keeps today's theme video byte for byte. Needs a worker that declares safe_zone_v1 (deploy the
    # worker first). Web only. Change it only in the morning ET (rules/marketing.md §3).
    MARKETING_BUILD_UP_THEME_ENABLED: bool = False
    # Owner 2026-12-10 ("do B for the last spoken line"): the weekly A/B of the video's spoken LAST line — on a live
    # day of an odd ISO week (arm B, post_copy.end_card_arm) the end card's voice says the series' soft line
    # (post_copy.END_CARD_SOFT_VOICE, "Track insider filings like these in Caydex on the App Store.") instead of
    # "Download Caydex on the App Store."; even weeks keep that line (arm A, the control). Read at freeze time, exact
    # True only: off keeps today's line every week. The end card still DRAWS the download CTA. Web only; any worker.
    # Rollback: switch off first, then roll the web back below this release only after that day's media_ready on both
    # lanes — an older web refuses a stored soft end_card.voice (that day's video would lose its end card).
    MARKETING_END_LINE_AB: bool = False
    # 2026-12-19 (follower growth, owner "Start both"): the running comparison (post_tests.TESTS, e.g. "opening_1").
    # While it names one, create_posts labels each VIDEO post with the arm its script really was and the weekly
    # digest compares the arms' 3-second holds. "" = no test, rows byte for byte as before; an unknown id labels
    # nothing (ERROR). A note only: it never changes what is made or posted. Web only.
    MARKETING_POST_TEST: str = ""
    # 2026-12-19 (owner: "Build it, replace daily"): stories approved on the laptop page at the weekend
    # (scripts/marketing_studio.py → marketing_studio_items, migration 222) post by themselves at the times set there, with
    # no Telegram approval, and a day that has one starts no main or spotlight run. Off: neither table is read and every
    # path is as before. Needs migration 222 applied FIRST, and MARKETING_ENABLED for anything to go out. Web only.
    # Rollback: switch off (nothing more is released; what is scheduled waits), then roll the web back.
    MARKETING_STUDIO_ENABLED: bool = False
    # The spotlight lane's run hour, MIRRORED here like MARKETING_RUN_HOUR_ET: the ET hour (0-23) from which the
    # worker's hourly tick may claim a spotlight run. It MUST equal the worker service's own
    # MARKETING_SPOTLIGHT_HOUR_ET (marketing/main.py; the defaults are pinned equal) — change both together.
    # Why 10, not 9: the Form 4 feed needs the morning to carry the previous evening's filings (the spotlight's
    # freshness gate). The lane is OPEN only while this hour + MARKETING_MAX_RUN_ATTEMPTS <= MARKETING_RUN_HOUR_ET
    # (10 + 6 = 16 with the defaults): otherwise its last attempts would run into the main run's, so the lane is
    # CLOSED and an ERROR is logged once (selection.spotlight_lane_open) — never a failed deploy. Anything
    # outside 0-23 fails the deploy at boot.
    MARKETING_SPOTLIGHT_HOUR_ET: int = Field(10, ge=0, le=23)
    # Publisher cadence. It is an interval loop like notification_dispatch, not a daily claim:
    # posts become `approved` at arbitrary times (a reviewer's Approve) and Upload-Post jobs finish
    # asynchronously, so it must wake often enough to publish and to reconcile.
    MARKETING_PUBLISHER_INTERVAL_SECONDS: int = 600
    # Hard cap on any rendered clip. 90 s is Facebook Reels' maximum; 75 leaves headroom for
    # the burned-in disclaimer card.
    MARKETING_MAX_VIDEO_SECONDS: int = 75
    # Storage bucket for every published artefact. PUBLIC by design (migration 170): Meta and
    # Upload-Post fetch the MP4 by URL, and podcast enclosures must be stable unsigned URLs.
    MARKETING_MEDIA_BUCKET: str = "marketing-media"
    # Signed-upload URLs minted for the worker expire server-side (Supabase default 2 h); the
    # worker uploads within seconds of minting, so a stale URL means a stuck stage, not a leak.
    # Post-launch target of the public smart link `/go/{campaign}` and the landing page's App
    # Store button (e.g. https://apps.apple.com/app/id6759525689). Empty = PRE-LAUNCH: both
    # point at the landing page at `/`. Only an https apps.apple.com URL is accepted; anything
    # else logs ERROR once and falls back (services/marketing/smart_link.py). A VALID URL also
    # switches every new caption's code-owned value line from the claim-free "Caydex: AI research on
    # public companies." to "… — on the App Store." (post_copy.value_line, read at WRITE time) — all but
    # the YouTube description, which keeps that claim-free line and adds the store line: "Download Caydex on
    # the App Store." (news-v26, owner 2026-12-03; "Search Caydex on the App Store." during a pre-order —
    # post_copy.cta_for / store_line; Batch 1 review F7: "on the App Store" once, and no link Shorts cannot tap).
    MARKETING_APP_STORE_URL: str = ""
    # True while the App Store page is a PRE-ORDER: the landing button reads "Pre-order Caydex for
    # iPhone" and new captions say "pre-order on the App Store" (not the YouTube description: its
    # store line, "Search Caydex on the App Store.", finds the pre-order page). Honoured ONLY while
    # MARKETING_APP_STORE_URL is valid (smart_link.store_state); it never changes where /go points.
    # Read at WRITE time — an accepted caption keeps its words until its post expires (run day + 1,
    # ET). Set it False on release day. Fail-closed. Web only (the worker never composes captions).
    MARKETING_APP_STORE_PREORDER: bool = False
    # App Analytics provider token (`pt`). When set, `/go` appends pt=<token>&ct=<campaign>&mt=8
    # so App Store Connect attributes installs per platform; empty = no campaign parameters.
    MARKETING_APP_STORE_PROVIDER_TOKEN: str = ""
    # X bills per post that carries a URL, so X captions are link-free unless this is flipped
    # (read by the writer's X caption composer, post_copy.py). Fail-closed.
    MARKETING_X_ALLOW_URLS: bool = False
    # The closed FIRST-LINE PREFIXES of the template captions (owner decision 2026-11-15 "Loosen caption hype
    # words", scope "Spotlights + Form 4 + earnings"; news_templates.FIRST_LINE_PREFIXES: "🚨 BREAKING:" only while
    # the source is at most one federal business day old, "🚨 Insider purchase alert:", "🐋 13F filing:"), at the
    # start of a caption's first line only — never the YouTube title, the picture, the alt text or the video.
    # Read ONCE per template build (script_service._build_template_day, beside MARKETING_X_ALLOW_URLS) and FROZEN
    # into the accepted output (`first_line_prefix_on`): create_posts re-composes from the frozen value, so flipping
    # this between a build and its posts neither refuses the day nor changes a caption — and turning it off never
    # removes a prefix from a day already built (reject that bundle in review). Fail-closed: False = every caption
    # byte for byte the unprefixed composition. Web only (the worker never composes captions).
    MARKETING_FIRST_LINE_PREFIX: bool = False
    # STORY CAPTIONS (owner 2026-12-11, news-v31): a template caption becomes an icon + a hook (headline or question,
    # rotated A/B/C per series and day) + one context line + the caveat, with the per-row figures the picture already
    # draws left to the picture; the caption suffix becomes CTA → series hashtags → "Not investment advice. <date>".
    # Captions ONLY — never the picture, video, narration, end card, image footer or YouTube title. Exact True only,
    # read ONCE per template build beside MARKETING_FIRST_LINE_PREFIX and FROZEN into the accepted output
    # (`story_captions`): create_posts re-composes from the frozen value. False = every caption byte for byte news-v30.
    # Web only. Turn on in the morning ET, after reading `scripts/marketing_news_preview.py --caption-style story`.
    MARKETING_STORY_CAPTIONS: bool = False
    # ── The Myth vs Fact lesson's viral-style visuals (owner 2026-12-12: "Two-lane animated", "Split MYTH vs FACT
    # panel", mocks round 7 approved: "Approve, build it"; app/services/marketing/lesson_visuals.py). Exact True only,
    # read at WRITE time (`script_service._frozen_output`) and frozen into the accepted lesson output as its block, for a
    # holder declaring lesson_v2 only. SPLIT_IMAGE: the picture becomes the myth in a speech bubble + the picture's
    # own 2-4 paragraphs as fact cards + "For education only · Not investment advice". ANIM: the video becomes the reviewed two-lane
    # animation of the lesson's scene (`lesson_visuals.SCENES`; a lesson without one keeps today's video), any render
    # failure = today's video. Off = every lesson byte for byte today's. Web only (the worker reads the block). Turn on
    # in the morning ET; rollback: off first — a built day keeps its frozen blocks.
    MARKETING_LESSON_SPLIT_IMAGE: bool = False
    MARKETING_LESSON_ANIM_ENABLED: bool = False
    # ── Per-post ART (owner decisions 2026-11-15: "Google draws, Claude checks"; "Picture and video cover";
    # main lane "Video cover now, pictures later"). A single-company template post may get ONE new 16:9 picture
    # in the Money Moves art style (app/services/money_moves_art_style.py, imported read-only — Money Moves itself
    # is untouched): Claude writes a short brief from name-free company facts, the image model draws it, Claude
    # inspects the drawn picture, at most one redraw; only a picture that passed is stored (public, content-
    # addressed marketing-media/art/<sha256[:32]>.jpg). The worker draws it on the spotlight 'feature' picture
    # band and/or the video's opening card, with a burned "AI illustration" label. There is NO fallback for the
    # brief or the check, and art is OPTIONAL: any failure, a missing key, an open Claude breaker, the budget —
    # no art that day and today's drawing, never a refused, skipped or failed day. WEB service only (the worker
    # gets no new variable; its 'post_art' capability is code).
    # Master switch, fail-closed, read at CALL time: off → no art step, and the read-back stops sending art to
    # the worker at once (a real kill switch: an accepted output with art is then drawn without it). Owner decision
    # 2026-11-20 ("Keep the code but use it nowhere for now; the switch stays off"): leave it OFF — no shipped series
    # carries art (post_art.ART_SERIES is empty), so even on it would only record `not_a_company_series`.
    MARKETING_ART_ENABLED: bool = False
    # The month's art ceiling in USD (the ET month): the spend recorded in marketing_scripts.output.art.usage +
    # this run's WORST case (2 draws × the image call's attempts × MARKETING_ART_IMAGE_MICROS + 4 Claude calls at
    # CAYDEX_CLAUDE_MAX_TOKENS output) must stay under it, else no art (`budget_cap`); an unreadable spend read is
    # no art (`budget_unreadable`). 0 = no art. Calls whose billing is unknown (a timeout, a cancelled call) count
    # at their worst case. Out of range, NaN or inf fails the deploy.
    MARKETING_ART_MONTHLY_BUDGET_USD: float = Field(30.0, ge=0, le=500, allow_inf_nan=False)
    # The art step's OWN wall-clock budget, on top of the template build's (script_service
    # TEMPLATE_BUILD_BUDGET_SECONDS). The ceiling (le 240) is what keeps the build + art + two kick waits under the
    # worker's script poll budget and the voice stage inside its start margin (pinned by tests); a value outside
    # 60-240 fails the deploy. Each Claude call inside it gets a client deadline that fits what is left.
    MARKETING_ART_BUDGET_SECONDS: int = Field(180, ge=60, le=240)
    # The brief and check model (Claude's vision; no temperature — API 2026-10-21). Opus 5.5 always thinks, so
    # each call is sent with max_tokens = CAYDEX_CLAUDE_MAX_TOKENS at effort low. A blank model, or one without a
    # price in services/marketing/digest_service.py's Claude price table, means no art (ERROR once): the cap could
    # not price it. Uses the shared CAYDEX_ANTHROPIC_API_KEY; no key = no art. An art call opens the shared Claude
    # breaker only on used-up credits or an auth refusal — a 429 or an overload only means no art that run.
    MARKETING_ART_CLAUDE_MODEL: str = "claude-opus-5-5"
    # The drawing model (integrations/gemini.py::generate_image, the Money Moves art model). A blank value, or a
    # "-preview" / "-latest" model (they move or vanish), means no art (ERROR once).
    MARKETING_ART_IMAGE_MODEL: str = "gemini-3-pro-image"
    # The price of ONE image call in micro-USD (134,000 = $0.134, the 1K/2K price on 2026-11-15), used by the
    # monthly cap and the weekly digest's "art ≈ $" part. Outside 1,000-1,000,000 fails the deploy.
    MARKETING_ART_IMAGE_MICROS: int = Field(134_000, ge=1_000, le=1_000_000)
    # The semantic compliance judge (services/marketing/judge.py), the second gate after the
    # regex validators: `enforce` (a verdict fails the round / drops the outlet), `shadow`
    # (verdicts recorded, never block — safe while no run creates posts), `off`. Anything
    # unrecognised is treated as `enforce` (fail closed). Web-side only: the worker never writes copy.
    MARKETING_JUDGE_MODE: str = "enforce"
    # The Telegram REVIEW BOT (services/marketing/review_service.py, design doc §12.9): the owner
    # approves / rejects each `pending_review` post from their phone. Web process only — the
    # worker never holds it. ALL THREE must be set or the bot is OFF: no notification is sent and
    # the webhook answers 403 while the secret is unset (fail-closed, ERROR logged once).
    #   BOT_TOKEN      — from @BotFather. Telegram puts it in the request URL path; it is redacted
    #                    from logs (log_redaction.py) and never appears in an exception message.
    #   REVIEW_CHAT_ID — the owner's PRIVATE chat id, which equals their Telegram user id. The
    #                    allow-list: a button tap is honoured only when BOTH the tapping user and
    #                    the chat are this id.
    #   WEBHOOK_SECRET — 1-256 chars of [A-Za-z0-9_-]; Telegram echoes it in the
    #                    X-Telegram-Bot-Api-Secret-Token header of every webhook call.
    MARKETING_TELEGRAM_BOT_TOKEN: Optional[str] = None
    MARKETING_TELEGRAM_REVIEW_CHAT_ID: Optional[int] = None
    MARKETING_TELEGRAM_WEBHOOK_SECRET: Optional[str] = None
    # Public origin of THIS web service — where Telegram delivers the review webhook
    # (`<base>/marketing/telegram/webhook`, registered at startup). Must be https.
    MARKETING_PUBLIC_BASE_URL: str = "https://caydexinvest.com"

    # ── Phase 5: the platform adapters (services/marketing/outlets.py, design doc §12.10) ──────
    # Every credential below lives on the WEB service only — the worker never holds a social
    # secret (rules/marketing.md §2). A platform publishes only when it is LISTED here AND its
    # credentials are complete (`outlets.enabled_platforms()`); the same predicate decides whether
    # the Telegram review message carries Approve/Reject buttons or is a read-only preview.
    # Comma-separated platform names, e.g. "bluesky,x". Empty = no platform publishes (fail-closed).
    MARKETING_PUBLISH_PLATFORMS: str = ""
    # X (API v2, pay-per-use). OAuth 1.0a USER context of the brand account that owns the developer
    # app (console-minted; no callback). ALL FOUR must be set, and MARKETING_X_MONTHLY_BUDGET_USD
    # must be > 0, or X is OFF.
    MARKETING_X_CONSUMER_KEY: Optional[str] = None
    MARKETING_X_CONSUMER_SECRET: Optional[str] = None
    MARKETING_X_ACCESS_TOKEN: Optional[str] = None
    MARKETING_X_ACCESS_TOKEN_SECRET: Optional[str] = None
    # Monthly X spend ceiling in USD, enforced by OUR ledger (every create attempt, read and delete
    # is journaled in marketing_posts.metadata.charges). X's own console cap and prepaid balance
    # have failed to hold for other developers (2026), so this is the real limit. 0 = X off.
    MARKETING_X_MONTHLY_BUDGET_USD: float = 0.0
    # Sends POST /2/tweets `made_with_ai: true` (rules/marketing.md §1: set the platform AI flags).
    # X documents it for AI media; its effect on a text-only post is untested — the go-live post
    # shows it. Set False if X refuses it.
    MARKETING_X_MADE_WITH_AI: bool = True
    # Bluesky (atproto). The handle (e.g. caydex.bsky.social) and an APP PASSWORD (Settings → App
    # Passwords — never the account password). Both must be set or Bluesky is OFF.
    MARKETING_BLUESKY_HANDLE: Optional[str] = None
    MARKETING_BLUESKY_APP_PASSWORD: Optional[str] = None
    # Where createSession goes. The account's own PDS is then read from the session's DID document.
    MARKETING_BLUESKY_SERVICE: str = "https://bsky.social"
    # Upload-Post (Stage 2: TikTok, YouTube, Instagram, Facebook, LinkedIn, Threads through one
    # middleman API — design doc §12.10). The API key (`Authorization: Apikey`) and the Upload-Post
    # PROFILE name (`user`) the social accounts are connected to; both must be set or every
    # Upload-Post platform is OFF. Facebook posts only to a Page and LinkedIn would otherwise post to
    # the member's PERSONAL profile, so each of those two is off until its page id is set
    # (fail-closed). The LinkedIn value is the organization URN (urn:li:organization:N) or its id.
    MARKETING_UPLOAD_POST_API_KEY: Optional[str] = None
    MARKETING_UPLOAD_POST_USER: Optional[str] = None
    MARKETING_UPLOAD_POST_FACEBOOK_PAGE_ID: Optional[str] = None
    MARKETING_UPLOAD_POST_LINKEDIN_PAGE_ID: Optional[str] = None
    # A publish that definitely never reached the platform (connect error, 429, 401) goes back to
    # `approved` with a back-off; after this many attempts it is `failed` (and the owner is told).
    MARKETING_PUBLISH_MAX_ATTEMPTS: int = 3
    # A `queued` row whose outcome is unknown (a timeout after sending, a crash between the claim
    # and the call) is reconciled against the platform once it is this old. Well above
    # 2 × the 120 s ledger statement bound plus the client timeouts, so a slow but live publish is
    # never "reconciled" while its own write is still in flight.
    MARKETING_PUBLISH_RECONCILE_AFTER_SECONDS: int = 600
    # The MEASURE step (services/marketing/metrics_service.py, design doc §12.11): once per ET day,
    # at the first publisher tick at or after 06:00 ET, it reads the engagement counts of our
    # published posts (younger than 30 days) into marketing_posts.metrics. Bluesky reads are free;
    # X reads are BILLED ($0.001 per post returned, $0.010 per account read), journaled and held
    # under MARKETING_X_MONTHLY_BUDGET_USD with four posts of headroom, priced at what a post would
    # reserve right now: $0.015 each ($0.06), or $0.20 each ($0.80) while MARKETING_X_ALLOW_URLS is on
    # (outlet_x.metrics_headroom_micros). Also requires MARKETING_ENABLED. Fail-closed.
    MARKETING_METRICS_ENABLED: bool = False
    # The weekly DIGEST (services/marketing/digest_service.py): Monday at or after 09:00 ET, one
    # Telegram message about the previous week, read from our own ledger only. Also requires the
    # review bot (the three MARKETING_TELEGRAM_* settings). Fail-closed. The run-health alert has no
    # switch: it runs whenever the bot is configured, like the publish feed's alerts — a nightly check
    # on a posting day and a final word the next day, both timed from MARKETING_RUN_HOUR_ET (above).
    MARKETING_DIGEST_ENABLED: bool = False
    # The digest's weekly COST line (digest_service.weekly_cost). The Upload-Post plan's MONTHLY price
    # in USD — 0 = the Free plan; Basic billed annually = 16, monthly = 24. Each digest week is charged
    # 7/30.4375 of it (the plan fee is fixed, so it is shown apart from the usage parts).
    MARKETING_UPLOAD_POST_MONTHLY_USD: float = Field(0.0, ge=0, le=10_000, allow_inf_nan=False)
    # The alert line for last week's USAGE cost — X (our ledger) + Gemini + the worker, never the plan
    # fee: above it the digest adds a ⚠️ line. 0 = no alert. A negative, non-finite or absurd value
    # (either setting) fails the deploy at boot — Railway keeps the previous deployment running.
    MARKETING_WEEKLY_COST_WARN_USD: float = Field(1.0, ge=0, le=10_000, allow_inf_nan=False)
    # ── Drop 1 (2026-10-09): image posts and review bundles. All fail-closed. ──────────────────
    # Review BUNDLES (services/marketing/review_service.py): one Telegram decision per bundle (the
    # run's video posts; its image/text posts) instead of one per post. Off = today's per-post review.
    MARKETING_REVIEW_BUNDLES: bool = False
    # Image posts: Facebook, LinkedIn, Threads, Bluesky (and X, below) post the day's 4:5 image card
    # (title + 2-4 paragraphs, rendered by the worker) with their existing caption, instead of text
    # alone. Read at WRITE time (script_service, when the accepted output is assembled) and frozen into
    # it as `post_formats`, like the store state: the worker learns the formats only from the script
    # read-back — it has no environment variable of its own for this. Off = every such post is text.
    MARKETING_IMAGE_POSTS: bool = False
    # X image posts, on top of MARKETING_IMAGE_POSTS (X's media upload and alt text are billed and its
    # image price is unconfirmed until the one live test post — OWNER_TASKS). Off = X stays text.
    MARKETING_X_IMAGES: bool = False
    # What one X IMAGE post is journaled and reserved at, in micro-dollars, until the console confirms
    # the real price (the text-post price is outlet_x's own constant). 0..$1.00; anything else fails
    # the deploy at boot.
    MARKETING_X_IMAGE_POST_MICROS: int = Field(200_000, ge=0, le=1_000_000)
    # What an X image post's media UPLOAD (POST /2/media/upload) is journaled at, in micro-dollars — its
    # own write-ahead charge `x_media_upload`, beside the alt text's `x_media_alt` (Batch 1, 2026-10-15).
    # X's pricing page has no line for an upload; one developer-forum report says it is billed, and our
    # ledger is the only X spend cap that holds, so it is reserved at $0.015 until the OWNER_TASKS 14.5
    # live test lists every X usage event. 0 = journal no upload charge (X confirmed it free). Dormant
    # while MARKETING_X_IMAGES is off (only an X image post uploads). Read at publish time by
    # outlet_x.prepare and at measure time by outlet_x.metrics_headroom_micros. 0..$0.20; anything else
    # fails the deploy at boot.
    MARKETING_X_MEDIA_UPLOAD_MICROS: int = Field(15_000, ge=0, le=200_000)
    # ── Batch 1 (2026-10-15): which platforms post the day's PICTURE, on top of MARKETING_IMAGE_POSTS ──
    # Comma-separated, case- and space-insensitive, normalised to the sorted set; the members may be
    # bluesky, facebook, linkedin, threads (schemas.marketing.IMAGE_PLATFORMS). X is NOT one: it keeps its
    # own switch, MARKETING_X_IMAGES — an "x" here is dropped and logged at ERROR, like an unknown token
    # (never a failed deploy). Empty = no platform posts the picture (every such post is text). Read at
    # WRITE time with the other image switches (script_service._frozen_output) and frozen into the
    # accepted output's `post_formats`: a platform left off is text ON PURPOSE, never an `image_fallback`.
    # The default is every image platform — exactly the drop-1 behaviour.
    MARKETING_IMAGE_PLATFORMS: str = "bluesky,facebook,linkedin,threads"

    @field_validator("MARKETING_IMAGE_PLATFORMS", mode="before")
    @classmethod
    def _image_platforms_fail_closed(cls, value: object) -> str:
        """Normalise `MARKETING_IMAGE_PLATFORMS` to the sorted, comma-joined set of image platforms. The
        inline literal mirrors `schemas.marketing.IMAGE_PLATFORMS` (config imports no app module;
        tests/test_marketing_script_flow.py pins the two equal). "x" and unknown tokens are dropped with
        an ERROR; a non-string is no platform (text posts — the fail-closed side)."""
        import logging

        known = ("bluesky", "facebook", "linkedin", "threads")
        if not isinstance(value, str):
            logging.getLogger(__name__).error(
                "MARKETING_IMAGE_PLATFORMS: not a string (%s) — no platform posts the picture",
                type(value).__name__)
            return ""
        tokens = {t.strip().lower() for t in value.split(",") if t.strip()}
        if "x" in tokens:
            logging.getLogger(__name__).error(
                "MARKETING_IMAGE_PLATFORMS: dropped x — X posts the picture only through MARKETING_X_IMAGES")
        unknown = sorted(tokens - set(known) - {"x"})
        if unknown:
            logging.getLogger(__name__).error(
                "MARKETING_IMAGE_PLATFORMS: ignored unknown platform(s) %s",
                ",".join(t[:24] for t in unknown[:10]))
        return ",".join(sorted(tokens & set(known)))

    # ── Drop 2 (Company Weekly, 2026-10-09): which content classes selection may pick ───────────
    # "A" = the Learn lesson (writer + judge); "C" = filings templates (CEO Buys, Insider Buys, 13F
    # Season, Congress Count); "F" = fundamentals templates (Company Stakes, Earnings vs Estimates,
    # Money Map, theme explainer). Comma-separated, case- and space-insensitive; normalised to the
    # sorted set ("c, f" -> "A,C,F"). "A" is always on (every chain ends in the lesson); an unknown
    # token is dropped and logged at ERROR — fail-closed, never a failed deploy. Read at kick time AND
    # at create_posts (schemas.marketing.parse_content_classes). Default "A" = today's lesson-only
    # selection, byte for byte. The owner sets "A,C,F" after migration 190.
    MARKETING_CONTENT_CLASSES: str = "A"

    @field_validator("MARKETING_CONTENT_CLASSES", mode="before")
    @classmethod
    def _content_classes_fail_closed(cls, value: object) -> str:
        """Normalise `MARKETING_CONTENT_CLASSES` to the sorted, comma-joined set of known classes,
        always including "A". The inline literal mirrors `schemas.marketing.CONTENT_CLASSES` (config
        imports no app module; tests/test_marketing_run_service.py pins the two equal)."""
        import logging

        known = ("A", "C", "F")
        if value is None:
            return "A"
        if not isinstance(value, str):
            logging.getLogger(__name__).error(
                "MARKETING_CONTENT_CLASSES: not a string (%s) — using A only", type(value).__name__)
            return "A"
        tokens = {t.strip().upper() for t in value.split(",") if t.strip()}
        unknown = sorted(tokens - set(known))
        if unknown:
            logging.getLogger(__name__).error(
                "MARKETING_CONTENT_CLASSES: ignored unknown class(es) %s",
                ",".join(t[:16] for t in unknown[:10]))
        return ",".join(sorted((tokens & set(known)) | {"A"}))

    # ── Drop 2b (Company Weekly): the per-series switch, under the class switch above ────────────
    # Which NEWS SERIES selection may use. A series runs only when its class is in
    # MARKETING_CONTENT_CLASSES, its id is listed HERE and its code has shipped
    # (selection.SHIPPED_SERIES); a series off here falls through to the next step of its day's
    # chain, which ends in the lesson (the main lane) or in a skip (the spotlight lane). It gates BOTH lanes
    # (2026-11-15): the kill switch for a series is this one setting, whichever lane would post it. Ids:
    # ceo_buys, insider_buys, thirteen_f, congress_count, company_stakes, earnings, money_map,
    # theme_explainer, insider_spotlight, thirteen_f_spotlight (the last two: the spotlight lane's
    # single-company series). Comma-separated, case- and
    # space-insensitive, normalised to the sorted set. An unknown id is dropped here, and a listed
    # series that has not shipped yet is dropped at kick time — both logged at ERROR, never a failed
    # deploy. Empty = no news series (every posting day is the lesson). Read at kick time
    # (selection.parse_news_series), and only while a news class is on: with the classes at "A"
    # nothing reads it. The default is the Drop-2a series, so a series shipped later stays OFF until
    # the owner adds its id here (a Railway variable) — one series at a time.
    MARKETING_NEWS_SERIES: str = "ceo_buys,insider_buys,thirteen_f,money_map"

    @field_validator("MARKETING_NEWS_SERIES", mode="before")
    @classmethod
    def _news_series_fail_closed(cls, value: object) -> str:
        """Normalise `MARKETING_NEWS_SERIES` to the sorted, comma-joined set of known series ids. The
        inline literal mirrors `selection.SERIES` (config imports no app module;
        tests/test_marketing_news_series_switch.py pins the two equal). Whether a series has SHIPPED is
        code, not configuration: it is decided at kick time, never here. A non-string is no series."""
        import logging

        known = ("ceo_buys", "insider_buys", "thirteen_f", "congress_count", "company_stakes", "earnings",
                 "money_map", "theme_explainer", "insider_spotlight", "thirteen_f_spotlight")
        if not isinstance(value, str):
            logging.getLogger(__name__).error(
                "MARKETING_NEWS_SERIES: not a string (%s) — no news series", type(value).__name__)
            return ""
        tokens = {t.strip().lower() for t in value.split(",") if t.strip()}
        unknown = sorted(tokens - set(known))
        if unknown:
            logging.getLogger(__name__).error(
                "MARKETING_NEWS_SERIES: ignored unknown series %s",
                ",".join(t[:24] for t in unknown[:10]))
        return ",".join(sorted(tokens & set(known)))

    # ── Batch 1 (2026-10-15): the App Store FIRST COMMENT (owner decision 6) ──────────────────────
    # Which platforms' posts carry the automatic first comment — the store line (post_copy.store_line):
    # "Download Caydex on the App Store." while the app is live (news-v26, owner 2026-12-03: "change the
    # YouTube description and first comment too"), "Search Caydex on the App Store." during a pre-order; a
    # post created before news-v26 keeps (and still sends) its "Search …" comment. Sent through Upload-Post
    # (`<platform>_first_comment`; it "never fails the publish" — a refused comment comes back as an
    # Upload-Post warning). Members: youtube, instagram,
    # facebook, threads, linkedin, tiktok (schemas.marketing.FIRST_COMMENT_PLATFORMS; TikTok posts it only
    # once the account was reconnected with the comments capability). "x" (a comment is another billed
    # post) and "bluesky" (direct, and its caption already carries a tappable link) are refused, an
    # unknown token is dropped — each logged at ERROR, never a failed deploy. Comma-separated, case- and
    # space-insensitive, normalised to the sorted set. Read at call time by `run_service.create_posts`,
    # which stamps the text on each listed platform's post only while the run's accepted output says the
    # app is on the store (store state live or preorder). Empty (the default) = no first comment.
    MARKETING_FIRST_COMMENT_PLATFORMS: str = ""

    @field_validator("MARKETING_FIRST_COMMENT_PLATFORMS", mode="before")
    @classmethod
    def _first_comment_platforms_fail_closed(cls, value: object) -> str:
        """Normalise `MARKETING_FIRST_COMMENT_PLATFORMS` to the sorted, comma-joined set of platforms that
        may carry the first comment. The inline literal mirrors `schemas.marketing.FIRST_COMMENT_PLATFORMS`
        (config imports no app module; tests/test_marketing_run_service.py pins the two equal). A
        non-string is no platform (no comment — the fail-closed side)."""
        import logging

        known = ("youtube", "instagram", "facebook", "threads", "linkedin", "tiktok")
        if not isinstance(value, str):
            logging.getLogger(__name__).error(
                "MARKETING_FIRST_COMMENT_PLATFORMS: not a string (%s) — no first comment", type(value).__name__)
            return ""
        tokens = {t.strip().lower() for t in value.split(",") if t.strip()}
        refused = sorted(tokens & {"x", "bluesky"})
        if refused:
            logging.getLogger(__name__).error(
                "MARKETING_FIRST_COMMENT_PLATFORMS: refused %s — never a first comment there (X: a comment is "
                "another billed post; Bluesky: its caption already carries a tappable link)", ",".join(refused))
        unknown = sorted(tokens - set(known) - {"x", "bluesky"})
        if unknown:
            logging.getLogger(__name__).error(
                "MARKETING_FIRST_COMMENT_PLATFORMS: ignored unknown platform(s) %s",
                ",".join(t[:24] for t in unknown[:10]))
        return ",".join(sorted(tokens & set(known)))

    # ── Batch 2 (2026-10-19, "first seconds"): what the worker may add to the day's VIDEO ──────────
    # Members: hook_card (a lesson video opens on a card drawing its hook), data_card (in a template video,
    # the day's post image replaces the card named by data_card_slot — a fact card, never a hedge card —
    # template_onscreen.data_card_slot), push_in (card 0 zooms in slowly) —
    # schemas.marketing.VIDEO_FEATURES. Comma-separated, case- and space-insensitive, normalised to the
    # sorted set; an unknown token is dropped and logged at ERROR (never a failed deploy); a non-string is
    # no feature. Read at WRITE time (script_service._frozen_output, like MARKETING_IMAGE_PLATFORMS) and
    # frozen into the accepted output as `video_features` — only the features that apply to the day's
    # script (a lesson: hook_card, push_in; a template: data_card, push_in), and only when the worker
    # holding the run declared `video_v2` on its claim (an older worker gets none and renders today's
    # video). Empty (the default) = no feature: today's video. Deploy the web first, then the worker.
    # news-v26 (2026-11-28, owner decisions on Alphabet's 13F spotlight video): build_up (a 13F video opens on its
    # cover's title and first row, then adds one row per narration line) and short_end (every video ends on the
    # short end card — the store CTA with a drawn download icon, the one disclaimer sentence and the date, the store
    # line spoken over it), each only for a holder that ALSO declared `video_v3`. For these two the WORKER deploys
    # first (a look change), then the web, then the tokens one at a time in the morning ET. The last screen's
    # "Download Caydex on the App Store" (owner 2026-12-03, in place of "Search …" on a live day) needs no token: the
    # read-back names it to every `video_v3` holder (script_service.end_card_cta), short_end or not.
    # 2026-12-05 (owner: "do first 2 second fix", "sound effects yes"): entrance (card 0's body slides in over the
    # first half second; the narration's leading silence cut) and sfx (code-generated sound effects under the
    # narration, the narration raised to a fixed peak), each only for a holder that declared `video_v4` — the WORKER
    # deploys first, then the web, then the tokens in the morning ET. 2026-12-05 (owner: "series names and badges: yes"):
    # series_badge (the series' code-owned name in a pill in the brand row, schemas.SERIES_BADGES), only for a holder
    # that declared `video_v5` — same order. 2026-12-06 (owner: "Yes, as recommended"): mm_animated (the animated
    # Money Map, Money Map only, frozen beside build_up + short_end on a LIVE store day), only for a holder that
    # declared `video_v6` — same order. 2026-12-10 (owner: "Faceless walker (Recommended)"): walker (the half-size
    # faceless Clerk walking under the captions on every video but the animated Money Map), only for a holder that
    # declared `safe_zone_v1` — same order.
    MARKETING_VIDEO_FEATURES: str = ""

    # 2026-12-05 (owner: "retiring checklist and re-routing earnings and question_hook: do what you need to … the goal
    # is the have more users view and follow"): the platforms a SERIES does not post to, as `series:platform` pairs,
    # comma-separated (e.g. "earnings:instagram,earnings:youtube" — the plan: earnings stays on Facebook, LinkedIn,
    # TikTok and the text outlets, off Instagram and YouTube). Read at WRITE time (script_service._frozen_output): a
    # listed platform's post is left out of the stored output, so the worker never renders or posts for it and
    # create_posts never records it. A pair naming an unknown series or platform is dropped and logged at ERROR; a drop
    # that would leave a template under its minimum outlets (news_templates.NEWS_MIN_OUTLETS) is not made (WARNING).
    # Empty (the default) = every series posts everywhere it does today. Lessons are never touched.
    MARKETING_SERIES_SKIP_PLATFORMS: str = ""

    @field_validator("MARKETING_VIDEO_FEATURES", mode="before")
    @classmethod
    def _video_features_fail_closed(cls, value: object) -> str:
        """Normalise `MARKETING_VIDEO_FEATURES` to the sorted, comma-joined set of known video features. The
        inline literal mirrors `schemas.marketing.VIDEO_FEATURES` (config imports no app module;
        tests/test_marketing_script_flow.py pins the two equal). A non-string is no feature (today's video
        — the fail-closed side)."""
        import logging

        known = ("hook_card", "data_card", "push_in", "build_up", "short_end", "entrance", "sfx", "series_badge",
                 "mm_animated", "walker")
        if not isinstance(value, str):
            logging.getLogger(__name__).error(
                "MARKETING_VIDEO_FEATURES: not a string (%s) — no video feature", type(value).__name__)
            return ""
        tokens = {t.strip().lower() for t in value.split(",") if t.strip()}
        unknown = sorted(tokens - set(known))
        if unknown:
            logging.getLogger(__name__).error(
                "MARKETING_VIDEO_FEATURES: ignored unknown feature(s) %s",
                ",".join(t[:24] for t in unknown[:10]))
        return ",".join(sorted(tokens & set(known)))

    # ── Batch 3 (2026-10-20, "more surfaces, more days"): three switches, each defaulting to today ──
    # Which platforms post the day's narrated VIDEO as an EXTRA post, beside their picture/text post (owner
    # decision 2, 2026-10-15): facebook, linkedin, threads (schemas.marketing.EXTRA_VIDEO_PLATFORMS). "x" is
    # refused (X never posts two formats), so is "bluesky" (Bluesky video is not built — deferred to the week-4
    # review), and an unknown token is dropped — each logged at ERROR, never a failed deploy. Comma-separated,
    # case- and space-insensitive, normalised to the sorted set. Read at WRITE time (script_service._frozen_output,
    # like MARKETING_IMAGE_PLATFORMS) and frozen into the accepted output (`extra_post_formats` + `video_posts`),
    # only on a day that has a video; `create_posts` appends those posts itself, always for review. A change acts
    # from the next run's script: a video already frozen is stopped at its review (drop or Reject). Empty (the
    # default) = no extra post anywhere — today's posts, byte for byte.
    MARKETING_VIDEO_EXTRA_PLATFORMS: str = ""

    @field_validator("MARKETING_VIDEO_EXTRA_PLATFORMS", mode="before")
    @classmethod
    def _video_extra_platforms_fail_closed(cls, value: object) -> str:
        """Normalise `MARKETING_VIDEO_EXTRA_PLATFORMS` to the sorted, comma-joined set of platforms that may post
        an extra video. The inline literal mirrors `schemas.marketing.EXTRA_VIDEO_PLATFORMS` (config imports no
        app module; tests/test_marketing_run_service.py pins the two equal). "x", "bluesky" and unknown tokens
        are dropped with an ERROR; a non-string is no platform (no extra video — the fail-closed side)."""
        import logging

        known = ("facebook", "linkedin", "threads")
        if not isinstance(value, str):
            logging.getLogger(__name__).error(
                "MARKETING_VIDEO_EXTRA_PLATFORMS: not a string (%s) — no extra video", type(value).__name__)
            return ""
        tokens = {t.strip().lower() for t in value.split(",") if t.strip()}
        if "x" in tokens:
            logging.getLogger(__name__).error(
                "MARKETING_VIDEO_EXTRA_PLATFORMS: dropped x — X never posts two formats")
        if "bluesky" in tokens:
            logging.getLogger(__name__).error(
                "MARKETING_VIDEO_EXTRA_PLATFORMS: dropped bluesky — Bluesky video is not built (deferred to the "
                "week-4 review)")
        unknown = sorted(tokens - set(known) - {"x", "bluesky"})
        if unknown:
            logging.getLogger(__name__).error(
                "MARKETING_VIDEO_EXTRA_PLATFORMS: ignored unknown platform(s) %s",
                ",".join(t[:24] for t in unknown[:10]))
        return ",".join(sorted(tokens & set(known)))

    # The POSTING DAYS (owner decision 3, 2026-10-15): three-letter day tokens — mon, tue, wed, thu, fri, sat,
    # sun (selection.WEEKDAY_TOKENS) — comma-separated, case- and space-insensitive, normalised to weekday order.
    # An unknown token is dropped and logged at ERROR; an empty value, one with no known day left, or a
    # non-string is the default with an ERROR — never a failed deploy, never a week without a posting day. A
    # week without "sat" (the weekly lesson day) is WARNED, not forced. Read at CALL time through
    # selection.post_weekdays() — the posting calendar, the posting ordinal, the series plan, the digest and the
    # run-health timing — and by selection.news_recent_limit(), the ledger read: 60 posting days of history, so
    # 240 rows at four days a week and 420 at seven. Change it only in the morning ET (never between 16:00 ET
    # and the day's media_ready), and never to seven days while MARKETING_CONTENT_CLASSES is "A" alone (the
    # lesson pool would start repeating within weeks). The default is today's Mon/Tue/Thu/Sat, byte for byte.
    MARKETING_POST_WEEKDAYS: str = "mon,tue,thu,sat"

    @field_validator("MARKETING_POST_WEEKDAYS", mode="before")
    @classmethod
    def _post_weekdays_fail_closed(cls, value: object) -> str:
        """Normalise `MARKETING_POST_WEEKDAYS` to its known day tokens, comma-joined in weekday order (mon first).
        The inline literal mirrors `selection.WEEKDAY_TOKENS` (config imports no app module;
        tests/test_marketing_selection.py pins the two equal). An unknown token is dropped with an ERROR; an empty
        value, one with no known day left or a non-string is the default with an ERROR; no "sat" is a WARNING."""
        import logging

        known = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
        if not isinstance(value, str):
            logging.getLogger(__name__).error(
                "MARKETING_POST_WEEKDAYS: not a string (%s) — using the default mon,tue,thu,sat",
                type(value).__name__)
            return "mon,tue,thu,sat"
        tokens = {t.strip().lower() for t in value.split(",") if t.strip()}
        unknown = sorted(tokens - set(known))
        if unknown:
            logging.getLogger(__name__).error(
                "MARKETING_POST_WEEKDAYS: ignored unknown day(s) %s — the tokens are mon,tue,wed,thu,fri,sat,sun",
                ",".join(t[:24] for t in unknown[:10]))
        days = [day for day in known if day in tokens]
        if not days:
            logging.getLogger(__name__).error(
                "MARKETING_POST_WEEKDAYS: no posting day left — using the default mon,tue,thu,sat")
            return "mon,tue,thu,sat"
        if "sat" not in days:
            logging.getLogger(__name__).warning(
                "MARKETING_POST_WEEKDAYS: %s has no sat — Saturday is the week's one lesson-only day; without it a "
                "news week posts the lesson only when a news day falls through to it", ",".join(days))
        return ",".join(days)

    # The SPOTLIGHT lane's days (owner decision 2026-11-15: "Tue, Thu, Sat"): the same day tokens as
    # MARKETING_POST_WEEKDAYS (selection.WEEKDAY_TOKENS), comma-separated, case- and space-insensitive, normalised
    # to weekday order. Unlike MARKETING_POST_WEEKDAYS it NEVER falls back to its default: an unknown token is
    # dropped with an ERROR, and a value with no known day left or a non-string is "" with an ERROR — no spotlight
    # day, the lane closed. A blank value is "" too (a deliberate "no day"). Read at CALL time
    # (selection.spotlight_weekdays) by the lane's claim gate, its plan and the ledger-read size; the week's LAST
    # listed day is the one that leads with the 13F spotlight in season. Change it only in the morning ET, never
    # between MARKETING_SPOTLIGHT_HOUR_ET and that day's spotlight media_ready. Inert while
    # MARKETING_SPOTLIGHT_ENABLED is off.
    MARKETING_SPOTLIGHT_WEEKDAYS: str = "tue,thu,sat"

    @field_validator("MARKETING_SPOTLIGHT_WEEKDAYS", mode="before")
    @classmethod
    def _spotlight_weekdays_fail_closed(cls, value: object) -> str:
        """Normalise `MARKETING_SPOTLIGHT_WEEKDAYS` to its known day tokens, comma-joined in weekday order (mon
        first). The inline literal mirrors `selection.WEEKDAY_TOKENS` (config imports no app module;
        tests/test_marketing_selection.py pins the two equal). FAIL-CLOSED, never the default: an unknown token is
        dropped with an ERROR; no known day left (blank excepted) or a non-string is "" with an ERROR."""
        import logging

        known = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
        if not isinstance(value, str):
            logging.getLogger(__name__).error(
                "MARKETING_SPOTLIGHT_WEEKDAYS: not a string (%s) — no spotlight day, the lane is closed",
                type(value).__name__)
            return ""
        tokens = {t.strip().lower() for t in value.split(",") if t.strip()}
        unknown = sorted(tokens - set(known))
        if unknown:
            logging.getLogger(__name__).error(
                "MARKETING_SPOTLIGHT_WEEKDAYS: ignored unknown day(s) %s — the tokens are mon,tue,wed,thu,fri,sat,sun",
                ",".join(t[:24] for t in unknown[:10]))
        days = [day for day in known if day in tokens]
        if not days and tokens:
            logging.getLogger(__name__).error(
                "MARKETING_SPOTLIGHT_WEEKDAYS: no known day left — no spotlight day, the lane is closed")
        return ",".join(days)

    # Instagram TRIAL REELS (shown to non-followers first): off | share_if_liked | dont_share, mapped to
    # Upload-Post's `share_mode` (TRIAL_REELS_SHARE_TO_FOLLOWERS_IF_LIKED / TRIAL_REELS_DONT_SHARE_TO_FOLLOWERS —
    # schemas.marketing.INSTAGRAM_TRIAL_MODES). Case- and space-insensitive; blank is off; an unknown value or a
    # non-string is off with an ERROR (never a failed deploy). Read at SEND time by the Upload-Post outlet (it is
    # distribution, not content — like the page ids), so a change acts on the next Instagram post sent; a trial
    # mode also drops `share_to_feed` (it applies to regular Reels only). Upload-Post documents Trial Reels for
    # accounts with at least 1,000 followers: check the in-app Trial toggle first — a refusal fails that day's
    # Instagram post. Off (the default) = today's fields, byte for byte.
    MARKETING_INSTAGRAM_TRIAL_MODE: str = "off"

    @field_validator("MARKETING_INSTAGRAM_TRIAL_MODE", mode="before")
    @classmethod
    def _instagram_trial_mode_fail_closed(cls, value: object) -> str:
        """Normalise `MARKETING_INSTAGRAM_TRIAL_MODE` to one known mode. The inline literal mirrors
        `schemas.marketing.INSTAGRAM_TRIAL_OFF` + `INSTAGRAM_TRIAL_MODES` (config imports no app module;
        tests/test_marketing_outlet_upload_post.py pins them equal). Blank is "off"; an unknown value or a
        non-string is "off" with an ERROR (a regular Reel — the fail-closed side)."""
        import logging

        known = ("off", "share_if_liked", "dont_share")
        if not isinstance(value, str):
            logging.getLogger(__name__).error(
                "MARKETING_INSTAGRAM_TRIAL_MODE: not a string (%s) — off (a regular Reel)", type(value).__name__)
            return "off"
        mode = value.strip().lower()
        if not mode:
            return "off"
        if mode not in known:
            logging.getLogger(__name__).error(
                "MARKETING_INSTAGRAM_TRIAL_MODE: ignored unknown mode %r — off (a regular Reel); the modes are %s",
                mode[:24], ",".join(known))
            return "off"
        return mode

    # ── Caydex Fair Value Estimate (DCF, model dcf-v2) ─────────────────────────────────────
    # Two fail-CLOSED switches (documents/OWNER_TASKS.md §2.1 has the rollout order):
    #
    # DCF_SHADOW — compute and RECORD the estimate (dcf_fair_value_cache + the append-only
    #   dcf_fair_value_history) for every valuation snapshot served, in the background, while
    #   showing it to NOBODY and leaving FMP's DCF in place. This is the live watch.
    #
    # DCF_ENABLED — PUBLISH it, to every client at once (App Store builds included — there is
    #   no per-build gate): the valuation snapshot carries `caydex_estimate` instead of FMP's
    #   `dcf`; new reports carry `wall_street_consensus.caydex_fair_value` and derive fair value,
    #   persona margin of safety and `research_reports.fair_value_estimate` from it; the Stage
    #   A/B evidence, the PDF hero and the chat context quote it. Turning it OFF again is a kill
    #   switch: the report read hooks and the PDF drop any stored estimate block at serve time.
    #
    # The model's constants are NOT settings: they live in the service, versioned as
    # MODEL_VERSION and frozen in documents/research/dcf-methodology-v2.md, so an environment
    # variable can never change a published value without a model-version change.
    DCF_SHADOW: bool = False
    DCF_ENABLED: bool = False

    # Disclaimer
    LEGAL_DISCLAIMER: str = (
        "For educational purposes only. Not financial advice. "
        "AI generated content may be inaccurate. Always do your own research "
        "and consult a qualified financial advisor."
    )

    model_config = SettingsConfigDict(
        # ABSOLUTE, anchored to this file — not the bare ".env", which pydantic resolves
        # against the CURRENT WORKING DIRECTORY. Start uvicorn from the repo root (which is
        # what `--app-dir backend` invites, since it only adds to sys.path and does NOT chdir)
        # and pydantic looked for `<repo-root>/.env`, found nothing, and failed with five
        # "Field required" errors that read like missing secrets rather than a missing file.
        #
        # `source backend/.env` is not a workaround: the file has no `export` prefixes, so
        # those assignments stay in the shell and are never inherited by the child process.
        #
        # Real environment variables still win over the file, so Railway is unaffected.
        env_file=_BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore"
    )


@lru_cache()
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
