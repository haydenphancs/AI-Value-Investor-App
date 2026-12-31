"""Chat schemas matching DB chat_sessions + chat_messages tables."""

from enum import Enum
from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import Optional, List, Any, Dict, Literal

from app.config import settings


# ── Context types ───────────────────────────────────────────────────
#
# The screen the user is asking from. iOS sends {context_type, reference_id}
# instead of a big raw context string; the backend's ChatContextResolver
# fetches the already-cached data for that screen and injects a compact
# grounding block into the Gemini prompt. Carried as plain `Optional[str]`
# in the request/response models (NOT the enum) so an unknown value from an
# older client degrades gracefully instead of 422-ing — the resolver
# normalizes and validates internally.

class ChatContextType(str, Enum):
    TICKER_REPORT = "TICKER_REPORT"
    STOCK = "STOCK"
    ETF = "ETF"
    CRYPTO = "CRYPTO"
    INDEX = "INDEX"
    COMMODITY = "COMMODITY"
    MONEY_MOVES_ARTICLE = "MONEY_MOVES_ARTICLE"
    JOURNEY_LESSON = "JOURNEY_LESSON"
    BOOK = "BOOK"
    # The Updates tab: reference_id is the feed scope (a ticker, a coin pair or "__MARKET__").
    # The resolver reads that scope's Insight card, newest headlines and news-tone trend.
    UPDATES_SCOPE = "UPDATES_SCOPE"
    # One portfolio the user entered (batch 2, 2026-12-10): reference_id is the portfolio's
    # UUID. Owner-scoped and server-built only (`portfolio_chat_context`): weights, sectors,
    # ratings and dated events — never dollar amounts, share counts or the portfolio's name.
    # Off until `PORTFOLIO_CHAT_ENABLED` AND the chat hooks land (it fails closed before).
    PORTFOLIO = "PORTFOLIO"
    NONE = "NONE"


# ── Request Schemas ─────────────────────────────────────────────────

# Hard ceilings on the two client-chosen grounding fields. Legitimate values are short
# (enum names ≤ 19 chars; the longest reference is "TICKER|persona|<uuid>" ≈ 70) and both
# reach log lines and Supabase filters, so an unbounded value is a log-flood / forged-line
# vector, not a feature. A Pydantic 422 — the same non-contract body the message/context
# hard maxima below already accept for absurd payloads.
CONTEXT_TYPE_MAX_LENGTH = 64
REFERENCE_ID_MAX_LENGTH = 256


class CreateChatSessionRequest(BaseModel):
    stock_id: Optional[str] = None  # ticker symbol, optional (back-compat)
    context_type: Optional[str] = Field(  # ChatContextType value (screen the user asks from)
        default=None, max_length=CONTEXT_TYPE_MAX_LENGTH,
    )
    reference_id: Optional[str] = Field(  # e.g. ticker, "TICKER|persona", article slug, book order
        default=None, max_length=REFERENCE_ID_MAX_LENGTH,
    )


class SendChatMessageRequest(BaseModel):
    message: str
    context: Optional[str] = None  # legacy/BOOK client context string (title/author/core)
    context_type: Optional[str] = Field(  # per-message override of the session's context type
        default=None, max_length=CONTEXT_TYPE_MAX_LENGTH,
    )
    reference_id: Optional[str] = Field(  # per-message override of the session's reference id
        default=None, max_length=REFERENCE_ID_MAX_LENGTH,
    )

    # Structural hard ceilings (a cheap Pydantic 422 for absurd payloads BEFORE any
    # work). The friendly, contract-shaped 400 (CHAT_MESSAGE_TOO_LONG) is enforced in
    # the endpoint via chat_security.validate_message — a Pydantic 422 emits FastAPI's
    # default body, NOT the {error_code,...} shape iOS decodes, so both layers exist.
    @field_validator("message")
    @classmethod
    def _message_within_hard_max(cls, v: str) -> str:
        if v is not None and len(v) > settings.CHAT_MESSAGE_HARD_MAX:
            raise ValueError(
                f"message exceeds the {settings.CHAT_MESSAGE_HARD_MAX}-character hard limit"
            )
        return v

    @field_validator("context")
    @classmethod
    def _context_within_hard_max(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and len(v) > settings.CHAT_MESSAGE_HARD_MAX:
            raise ValueError(
                f"context exceeds the {settings.CHAT_MESSAGE_HARD_MAX}-character hard limit"
            )
        return v


class UpdateChatSessionRequest(BaseModel):
    title: Optional[str] = None
    is_saved: Optional[bool] = None


# ── Rich Media Widget Schemas ───────────────────────────────────────

# A non-finite float is not merely a bad number here — `json.dumps` emits the bare tokens
# `NaN` / `Infinity`, which are invalid JSON (the iOS decoder rejects the WHOLE message) and
# which Postgres JSONB refuses outright, losing the persisted turn. `allow_inf_nan=False` makes
# Pydantic reject it at the boundary instead, as a last line behind the service-layer filtering
# in `ChatService._normalize_historical` / `_build_stock_widget`.
_NO_INF_NAN = ConfigDict(allow_inf_nan=False)


class HistoricalDataPoint(BaseModel):
    """Single day of OHLCV price data for chart rendering."""
    model_config = _NO_INF_NAN

    date: str
    open: float
    high: float
    low: float
    close: float
    volume: int


class StockChartWidget(BaseModel):
    """Structured payload the frontend uses to render a native stock chart."""
    model_config = _NO_INF_NAN

    widget_type: str = "stock_chart"
    ticker: str
    company_name: str
    current_price: float
    change: float
    change_percent: float
    day_high: float
    day_low: float
    # False ⇒ `day_high`/`day_low` are PLACEHOLDERS and must not be rendered.
    #
    # A companion boolean rather than making the two floats Optional: iOS declares them as
    # non-Optional `Double` in two shipped models, so a null on the wire is a decode failure
    # for every build already in the field. Same constraint and same shape as `pe_known`.
    #
    # They are 0.0 rather than absent because the card used to emit exactly that — from
    # `quote.get("dayHigh") or 0` against a `/stable/quote` key that is 402 under the FMP
    # Order Form — and render it as "$0.00" beside a live price. Defaults False so an
    # unmigrated writer cannot re-assert a fabricated range by omission.
    day_range_known: bool = False
    # False ⇒ `change` / `change_percent` are 0.0 PLACEHOLDERS: the quote source answered
    # with no change (a CoinGecko `null` 24 h change, a FRED single observation, a profile
    # row without one). Same shape as `day_range_known` and for the same reason — the two
    # floats are non-Optional `Double` on the wire in shipped builds. Defaults True so a
    # writer that does not know the flag keeps the legacy "the numbers are real" reading.
    change_known: bool = True
    volume: int
    avg_volume: int
    # None for a FUND as well as for an unknown one (2026-12-28): the listing's market value is not
    # a fund's size, and the card printed it as one. Every shipped build hides the row on null.
    market_cap: Optional[float] = None
    # A fund's net assets, in the card's own currency, only when the app already held them; None =
    # unknown, or not a fund. Additive and Optional: builds before 1.06 ignore the key.
    total_assets: Optional[float] = None
    pe_ratio: Optional[float] = None
    year_high: Optional[float] = None
    year_low: Optional[float] = None
    # None = unknown (old builds/data); True = US session open → the card shows a green "Live"
    # dot, otherwise "Closed". Optional so old iOS builds ignore it (subset parity holds).
    is_market_open: Optional[bool] = None
    # The ISO code of the currency the price fields are in (the listing's TRADING currency), or
    # None when unknown — never defaulted to USD. This dict is also the quote tool result the chat
    # model reads, and the prompt places a price "in the currency the stock trades in": without the
    # code a US quote had to be answered "(currency not confirmed)" (final review 2026-10-09).
    # Additive and Optional: iOS ignores unknown keys.
    currency: Optional[str] = None
    # A COIN's change over 7 days (daily close 7 days ago → `current_price`), for the chat model:
    # a "why did it move this week" answer had no size or direction. None for every other class.
    change_7d_percent: Optional[float] = None
    historical_data: List[HistoricalDataPoint] = []
    # The "Delisted" label (`app/schemas/listing_status.py`): all four set together for a
    # CONFIRMED delisting, else all None. `current_price` is then the LAST close and
    # `is_market_open` False. Optional, so shipped builds ignore them (subset parity holds).
    listing_status: Optional[Literal["delisted"]] = None
    delisted_date: Optional[str] = None
    delisted_exchange: Optional[str] = None
    last_trade_date: Optional[str] = None


class MarketOverviewSector(BaseModel):
    """Sector entry for the market overview widget."""
    sector: str
    change_percent: float


class MarketOverviewMacroItem(BaseModel):
    """Macro indicator for the market overview widget."""
    title: str
    signal: str  # "positive", "neutral", "cautious"


#: What `MarketOverviewWidget.pe_ratio` IS (2026-10-21). The index pipeline has no licensed
#: per-index P/E; the figure is one US-market composite, identical for ^GSPC, ^IXIC and ^DJI,
#: and `historical_avg_pe` is the same composite's own 10-year average — never an index's.
MARKET_PE_BASIS = (
    "US market composite: the average of the US sector median TTM P/Es, the same figure for "
    "every index (not this index's own P/E); historical_avg_pe is that same composite's own "
    "10-year average"
)

#: What `MarketOverviewWidget.macro_indicators` ARE: the index pipeline writes those signals
#: with the model (`index_service`), so they are labels, not readings. The widget is also the
#: tool result the chat model reads, which is why the basis travels with it.
MACRO_INDICATORS_BASIS = "outlook labels written by Cay AI, not measured data"


class MarketOverviewWidget(BaseModel):
    """Structured payload the frontend uses to render a market overview card."""
    widget_type: str = "market_overview"
    pe_ratio: float
    # False when the market multiple is UNKNOWN (`/stable/quote` is unlicensed, so the P/E
    # comes only from the sector-benchmark composite; a thin recompute leaves it 0):
    # `pe_ratio` / `earnings_yield` are then 0.0 placeholders. Same flag the index screen
    # carries (`ValuationSnapshotResponse.pe_known`); the card rendered "P/E (TTM) 0.0x ·
    # Yield 0.0%" under a badge reading "Unknown" without it. Defaults True.
    pe_known: bool = True
    # The 0 sentinel stays: iOS decodes `forwardPe` as a NON-optional Double, so a null would
    # be a decode failure on every shipped build. `forward_pe_known` (2026-10-08) carries the
    # truth — False unless a real forward multiple exists (the index pipeline has no source for
    # one and writes 0.0). Additive; iOS ignores unknown keys.
    forward_pe: float
    forward_pe_known: bool = False
    valuation_level: str  # "Bargain", "Fair Value", "Expensive", "Overheated"
    earnings_yield: float
    # False unless the earnings yield is a real figure: it is 1/PE, written as 0 whenever the P/E
    # is unknown (final review 2026-10-09). The 0 sentinel stays — iOS decodes `earningsYield` as a
    # non-optional Double and gates the card on `pe_known`; this flag is for the chat model, which
    # reads this card as a tool result. Fail-closed default; additive (iOS ignores unknown keys).
    earnings_yield_known: bool = False
    # The trading day (ET, ISO) the sector moves describe: `as_of` is only when they were read.
    sectors_session_date: Optional[str] = None
    historical_avg_pe: float
    # False → `historical_avg_pe` is the 0 placeholder (the composite's own 10-year average is
    # unknown). Fail-closed default; additive — iOS reads it as Optional, older builds ignore it.
    historical_avg_pe_known: bool = False
    # How to read `pe_ratio` / `historical_avg_pe` (`MARKET_PE_BASIS` when the P/E is known,
    # else None). For the chat model, which took the composite for the named index's own P/E.
    pe_basis: Optional[str] = None
    sectors: List[MarketOverviewSector] = []
    advancing: int = 0
    declining: int = 0
    macro_indicators: List[MarketOverviewMacroItem] = []
    # How to read `macro_indicators` (`MACRO_INDICATORS_BASIS` when any are present, else
    # None). Additive and unread by iOS; it is there for the chat model, which reads this card
    # as a tool result and otherwise took the labels for measured data.
    macro_indicators_basis: Optional[str] = None
    # The index the card was built for (`^GSPC`, `^IXIC`, …). Gives the card an IDENTITY
    # for `chat_tools.widget_key` — every overview card used to key as `market_overview:`
    # so, on an index chat, a tool card for a DIFFERENT index was deduped against the
    # screen's own (review finding, 2026-09-19). Optional and unread by iOS, which
    # decodes only the fields it knows.
    symbol: Optional[str] = None
    # When the figures were read (ISO-8601 UTC, "2026-12-20T14:05:00Z"): the payload is stored
    # and replayed, and a reopened chat must be able to date its card. None on older rows.
    as_of: Optional[str] = None


# ── Chat Message / Session Response Schemas ─────────────────────────

class ChatTurnCost(BaseModel):
    """What one chat turn actually cost the user.

    Chat is a flat 1 credit and always will be, so the interesting cases are the ones
    where it cost LESS — a follow-up covered by the previous turn, or a credit handed
    back because the answer was degraded or came from a zero-cost cache hit. Those are
    the only ones iOS renders; a normal charge shows nothing, because stamping a price
    on every answer turns the chat into a meter and suppresses the asking this product
    depends on.

    Persisted into `chat_messages.rich_content["credit"]` (no migration — the same trick
    `thinking`/`sources`/`suggestions` already use), so the chip survives a history
    reload. `balance` is deliberately NOT persisted and lives only on the live SSE frame:
    a spendable balance is an ACCOUNT fact, and replaying "42 credits left" on a
    three-day-old message would be showing the user a number that was true once.
    """

    outcome: str                       # "charged" | "free_followup" | "refunded" | "guest"
    credits: int = 0                   # credits actually retained for this turn
    reason: Optional[str] = None       # machine-readable: chat_cache_hit, chat_degraded_unmerged, …
    label: Optional[str] = None        # server-authored display string (ships without an App Store release)


class ChatSourcePill(BaseModel):
    """The CONTRACT for one element of `ChatMessageResponse.sources` (documentation and the
    parity tests validate every pill the backend builds against it; the response field itself
    stays `List[Any]` so a legacy row can never fail validation).

    A grounding pill is `{label, detail}`: the screen the chat was opened on, then one per data
    tool that delivered ("Company financials · KO", `chat_tools.with_data_pill`), at most
    `MAX_BASE_PILLS`. A web pill (report chat's web search, built by
    `chat_web_search_service` — never model text) adds `kind: "web"`, `title`, an https `url`
    and a date-only `published_at`; `label` stays "Web" and `detail` is the publisher (named
    from the URL's own host), so a shipped build that decodes only `{label, detail}` shows a
    plain "Web · Reuters" pill. iOS: `ChatSource` in `Models/ChatConversationModels.swift`."""

    label: str
    detail: Optional[str] = None
    kind: Optional[str] = None            # "web" for a web pill; absent on grounding pills
    title: Optional[str] = None           # ≤ 120 chars
    url: Optional[str] = None             # https only
    published_at: Optional[str] = None    # "YYYY-MM-DD" or None


class ChatMessageResponse(BaseModel):
    id: str
    session_id: str
    role: str
    content: str
    widget: Optional[Any] = None  # single widget (back-compat); StockChartWidget/MarketOverviewWidget
    widgets: Optional[List[Any]] = None  # Phase 2: multi-widget list (chart + comparison charts, …)
    rich_content: Optional[Any] = None
    citations: Optional[List[Any]] = None
    tokens_used: Optional[int] = None
    # Futuristic-chat additions (all Optional → legacy rows + old iOS builds stay valid):
    #  • sources     — "source" pills shown in the thinking card: grounding pills
    #                   `{label, detail}` first, then — report chat's web search only — up to 5
    #                   web pills (`ChatSourcePill`, kind "web"). Stays `List[Any]`: tightening
    #                   it would reject legacy rows. Web pills are LIVE only (the `sources`
    #                   frame, `done`, the send-door response) while CHAT_WEB_SOURCES_PERSIST is
    #                   False; a stored web pill with an unsafe URL is dropped on read.
    #  • suggestions — 1-2 AI-generated follow-up questions to show after the answer
    #  • thinking    — {stages: [str], source_count: int, elapsed_ms: int} for the "Done in Xs · N sources" card;
    #                   `source_count` counts the STORED pills, and `web_searched: true` is
    #                   present only on a turn whose web results reached the answer (the badge)
    #  • credit      — what this turn cost (see ChatTurnCost). Absent on every legacy row
    #                   and on any turn charged normally; present only when there is GOOD
    #                   news to show, so iOS renders a chip for a free or refunded turn
    #                   and nothing at all otherwise.
    sources: Optional[List[Any]] = None
    suggestions: Optional[List[str]] = None
    thinking: Optional[Dict[str, Any]] = None
    credit: Optional[Dict[str, Any]] = None
    #  • truncated   — True ONLY when the model cut this answer (MAX_TOKENS / SAFETY /
    #                   RECITATION after real text) and no continuation completed it.
    #                   Backed by `rich_content.truncated` (no migration); absent → None on
    #                   every legacy row and every complete turn, so old iOS builds decode
    #                   unchanged. iOS renders a "cut short" notice; the `suggestions` list
    #                   then carries the single "Continue your answer" chip.
    truncated: Optional[bool] = None
    #  • context_grounded — did the screen's grounding reach the model on THIS turn?
    #                   True / False only for a context type the server can vouch for
    #                   (TICKER_REPORT today: the resolver BUILT the report block, never a
    #                   client pass-through); None for every other type, every legacy row
    #                   and an old server. iOS keeps its "Grounded on …" chip on None and
    #                   softens it on False. Backed by `rich_content.context_grounded`.
    context_grounded: Optional[bool] = None
    created_at: str


class ChatSessionResponse(BaseModel):
    id: str
    title: Optional[str] = None
    session_type: Optional[str] = "NORMAL"
    stock_id: Optional[str] = None
    context_type: Optional[str] = None  # screen the chat is grounded on (re-grounds on history reload)
    reference_id: Optional[str] = None  # ticker / "TICKER|persona" / slug / book order
    # The company, fund or coin behind the symbol ("Oracle Corporation"), so the history search finds
    # a chat by it (2026-12-28). From memory only: None whenever the name is not at hand. Additive.
    subject_name: Optional[str] = None
    # What people also call it ("google", "youtube"), for the same search. None without any. Additive.
    subject_aliases: Optional[List[str]] = None
    preview_message: Optional[str] = None
    message_count: int = 0
    is_saved: bool = False
    created_at: str
    last_message_at: Optional[str] = None


class ChatSessionListResponse(BaseModel):
    """Response for GET /chat/sessions — one PAGE of the user's sessions.

    `total` is the page length (its historical meaning; iOS decodes it as non-optional
    Int, so it stays). `has_more` says whether another page exists at `offset + limit`
    — the client walks pages until it is false so the history panel lists EVERY
    session (TestFlight 2026-09-16, E6: the account had grown past the single 50-row
    page the app fetched, and the oldest chats silently fell off the list). Optional
    on the wire so older builds decode unchanged; they simply keep showing one page.
    """
    sessions: List[ChatSessionResponse]
    total: int
    has_more: Optional[bool] = None


class ChatHistoryResponse(BaseModel):
    """Response for GET /chat/sessions/{id} — session + messages."""
    session: ChatSessionResponse
    messages: List[ChatMessageResponse]
