"""
Shared symbol → asset-class detection.

Single source of truth for "what kind of thing is this ticker", extracted from
`chat_service._detect_asset_type` so the intraday-chart paths can answer the one
question that actually matters to them: **does this asset trade outside US equity
regular hours?**

Why this exists as a shared module rather than a per-service heuristic: the
holdings card, the Home Market Pulse tile and the asset DETAIL chart must draw
the same series by construction. `chart_helper._filter_regular_hours` is a pure
time-of-day filter, so a 24/7 series fetched with `extended_hours=False` loses
roughly 70% of its bars and then `_intraday_sparkline` pins the "latest day" to
the last SURVIVING bar — a Bitcoin card ends up drawing yesterday's 09:30–16:00
slice beside a live price. `crypto_service` and `commodity_service` already pass
`extended_hours=True` for their detail charts, so any caller that doesn't
diverges from the chart one tap away.

Deliberately symbol-based, NOT database-based. `watchlist_items.asset_type`
exists but defaults to `'Stock'` and is never written by `POST /api/v1/watchlist`
(the only path the iOS add-ticker flow uses), so every normally-added row claims
to be a stock. A stored value is honoured when it is meaningful; otherwise the
symbol decides.
"""

import logging
from typing import Any, Dict, FrozenSet, Iterable, Optional

logger = logging.getLogger(__name__)

# FMP's USD-suffixed commodity codes. Checked BEFORE the crypto heuristic below:
# the generic `endswith("USD")` test would otherwise swallow GCUSD/CLUSD/... and
# label gold and crude oil as crypto. No symbol collides between the two sets.
# PAUSD (palladium) and ZWUSD (wheat) were MISSING while both are live in
# commodity_service._COMMODITY_PROFILES and commodities._COMMODITY_NEWS_TICKERS — so
# every classifier built on this set fell through to the generic `endswith("USD")`
# crypto rule and called them crypto. That is not cosmetic: it drives the
# extended-hours fetch window and the technical-analysis TTL + weekly bucketing.
# `ZUSD` looks like the typo that lost ZWUSD; it is kept because nothing serves it
# either way, and removing a symbol is a behaviour change for no benefit.
_COMMODITY_SYMBOLS = frozenset({
    "GCUSD", "SIUSD", "CLUSD", "NGUSD", "PLUSD", "PAUSD", "HGUSD",
    "ZSUSD", "ZCUSD", "ZWUSD", "ZUSD", "LBUSD", "OJUSD", "KCUSD",
    "SBUSD", "CTUSD", "CCUSD",
})

# Friendly English names, matched ONLY when a caller opts in. Deliberately NOT
# part of the session-window decision: several are real listed equities —
# "GOLD" is Barrick Mining (NYSE), and this repo's own commodities endpoint
# lists it among the gold-related EQUITIES ("GC": "GLD,IAU,GOLD,NEM,AEM").
# Treating it as a commodity would give an ordinary equity holding a 24/7
# refresh gate and an extended-hours sparkline unlike every other equity row
# beside it. Chat opts in because it only voices the name, never fetches a chart.
_COMMODITY_ALIASES = frozenset({
    "GOLD", "SILVER", "OIL", "NATGAS", "PLATINUM", "COPPER",
})

_BARE_CRYPTO_SYMBOLS = frozenset({
    "BTC", "ETH", "SOL", "ADA", "DOT", "AVAX", "MATIC", "LINK",
    "XRP", "DOGE", "SHIB", "UNI", "AAVE", "LTC", "BCH", "ATOM",
})

# Asset classes whose sessions are NOT the US equity 09:30–16:00 ET window.
#
# Crypto only, since Phase 4. `commodity` used to be here because the FMP futures codes
# (GCUSD, CLUSD, …) were continuously quoted (~23h/day) — but those symbols are blocked
# now, and every surviving commodity screen is served by either a NYSE Arca ETF
# (GLD/SLV/PPLT/PALL — the equity session) or a FRED daily settlement (no intraday bars
# at all). Keeping `commodity` here drew GLD's 04:00–20:00 bars on a 24-hour axis and
# ran the 24/7 refresh gate for a number that moves on equity hours or once a day.
# iOS `ChartCoordinateSystem.window(for:)` mirrors this set; the two must agree.
_ROUND_THE_CLOCK = frozenset({"crypto"})

# Stored `asset_type` values that are specific enough to trust. Anything else
# (None, "", the "Stock" column default, "equity", …) falls through to symbol
# detection, because the default is indistinguishable from a real stock.
_TRUSTED_STORED_CLASSES = frozenset({"crypto", "commodity", "index", "etf"})

# The wire vocabulary iOS switches on (`MarketTickerType`, `AssetDetailRouter`) and the
# only values a WRITER may persist verbatim into `watchlist_items.asset_type`. Lives here,
# beside the resolver, so `POST /watchlist` and `POST /tracking/holdings` cannot drift
# apart — the holdings route used to write `request.asset_type or "Stock"`, which upserted
# the capitalised column default OVER a migrated `'crypto'` / `'etf'` value.
WIRE_CLASSES = frozenset({"stock", "etf", "index", "commodity", "crypto"})


# A declared class the app sends that is not itself a wire class, and the wire class it IS.
# The search route labels a mutual fund / closed-end fund "fund"; iOS opens it on the ETF
# screen (`MarketTickerType.resolve`: "fund" → `.etf`). Stored as "stock" (the old
# fallback), a fund passed every "companies only" filter — the portfolio quality mix ran
# three company-rating builds per fund per tap (review round 3).
_DECLARED_ALIASES = {"fund": "etf"}


def declared_wire_class(declared: Optional[str]) -> Optional[str]:
    """The wire class a client DECLARED, lower-cased (``"fund"`` → ``"etf"``), or None when
    the declaration is missing or names no wire class."""
    normalized = (declared or "").strip().lower()
    normalized = _DECLARED_ALIASES.get(normalized, normalized)
    return normalized if normalized in WIRE_CLASSES else None


def stored_asset_type(symbol: Optional[str], declared: Optional[str]) -> Optional[str]:
    """The `asset_type` a writer should persist for *symbol*, or None to OMIT the key.

    A declared wire class is authoritative (lower-cased; a declared "fund" is "etf").
    Without one, the class is derived from the symbol — and returned only when it is
    SPECIFIC: a derived ``"stock"`` is the same information as the column default, and
    writing it on an upsert would clobber a stored ``'crypto'``/``'etf'`` the row already
    carries.
    """
    declared_class = declared_wire_class(declared)
    if declared_class is not None:
        return declared_class
    derived = resolve_asset_class(symbol, None)
    return derived if derived != "stock" else None


def detect_asset_class(
    symbol: Optional[str], *, include_aliases: bool = False, include_bare_coins: bool = False
) -> str:
    """Classify a symbol as ``index`` | ``commodity`` | ``crypto`` | ``stock``.

    Lowercase to match the app's wire vocabulary (``MarketTickerType`` on iOS,
    ``_PULSE_SYMBOLS[i]["type"]`` on the backend). An empty/unknown symbol is
    treated as a stock — the conservative default, since it keeps the regular
    -hours filter on rather than silently widening a series.

    ``include_aliases`` opts in to the friendly English commodity names
    (``GOLD``, ``OIL``, …). Off by default because those collide with real
    listed equities; only callers that merely *describe* an asset (chat) should
    turn it on, never a caller choosing a chart's session window.

    ``include_bare_coins`` opts in to calling a BARE coin ticker (``BTC``, ``LTC``)
    crypto. Off by default since migration 160: a coin is stored and routed in the
    PAIR form (``BTCUSD``), so a bare ticker means the listed SECURITY of that name —
    BTC is the Grayscale Bitcoin Mini Trust ETF, LTC is LTC Properties (a REIT), BCH is
    Banco de Chile, ATOM is Atomera, LINK is Interlink Electronics. With the arm on by
    default, a push about LTC Properties' earnings routed to the Litecoin screen, the
    overnight price-alert cycle quoted the REIT every minute as if it were a coin, and
    the ETF's sparkline got a 24/7 window. Chat opts in: a user who types "BTC" into a
    conversation means Bitcoin, and chat only describes, never routes or persists.
    """
    if not symbol:
        return "stock"
    sid = str(symbol).strip().upper()
    if not sid:
        return "stock"
    if sid.startswith("^"):
        return "index"
    if sid in _COMMODITY_SYMBOLS or (include_aliases and sid in _COMMODITY_ALIASES):
        return "commodity"
    # The USD/USDT suffix rule needs a base symbol in front of it. "USD" on its
    # own is a real listed ETF (ProShares Ultra Semiconductors); without the
    # length check it would be classified as a coin and fetched with extended
    # hours, disagreeing with its own ETF detail chart.
    if len(sid) > 3 and (sid.endswith("USD") or sid.endswith("USDT")):
        return "crypto"
    if include_bare_coins and sid in _BARE_CRYPTO_SYMBOLS:
        return "crypto"
    return "stock"


def resolve_asset_class(symbol: Optional[str], stored: Optional[str] = None) -> str:
    """Asset class for a symbol, preferring a *meaningful* stored value.

    ``stored`` is the persisted ``asset_type`` (e.g. ``watchlist_items.asset_type``).
    It is used only when it names a specific non-stock class — the column's
    ``'Stock'`` default is applied to every row inserted by the watchlist endpoint,
    so trusting it blindly would classify Bitcoin as an equity.
    """
    normalized = (stored or "").strip().lower()
    if normalized in _TRUSTED_STORED_CLASSES:
        return normalized
    return detect_asset_class(symbol)


def trades_extended_hours(asset_class: str) -> bool:
    """True when the class trades outside the US equity regular session.

    Feeds ``chart_helper.fetch_chart_data(..., extended_hours=...)``: pass True
    and the intraday series keeps its full session instead of being clipped to
    09:30–16:00 ET.
    """
    return (asset_class or "").strip().lower() in _ROUND_THE_CLOCK


def symbol_trades_extended_hours(
    symbol: Optional[str], stored: Optional[str] = None
) -> bool:
    """Convenience: resolve the class for *symbol* and answer the 24/7 question."""
    return trades_extended_hours(resolve_asset_class(symbol, stored))


def uses_coingecko_price(symbol: Optional[str]) -> bool:
    """True when CoinGecko is the correct PRICE source for *symbol*.

    ⚠️ Crypto CLASSIFICATION alone is not this question, and using it alone shipped a
    real production bug. `_BARE_CRYPTO_SYMBOLS` used to call a bare ``BTC`` / ``ETH`` /
    ``LTC`` "crypto" by default (now opt-in via ``include_bare_coins``) — but on FMP
    those same tickers are listed securities we are fully licensed for:

        BTC  → Grayscale Bitcoin Mini Trust ETF   (AMEX)   real $34.68
        ETH  → Grayscale Ethereum Mini Trust ETF  (AMEX)   real $23.68
        XRP  → Bitwise XRP ETF                    (AMEX)   real $15.92
        ATOM → Atomera Incorporated               (NASDAQ) real $4.14
        BCH  → Banco de Chile                     (NYSE)   real $42.37
        LTC  → LTC Properties, Inc. (a REIT)      (NYSE)   real $42.01

    Routing those to CoinGecko served the COIN price for a listed security — BTC at
    $78,984 against a real $34.68, a **2,277x** error, under the name "Bitcoin", and a
    REIT rendered as "Litecoin". Measured against FMP on 2026-09-09.

    The correct test is the CONJUNCTION: this is crypto *and* FMP genuinely cannot serve
    it. `is_blocked_symbol` is the licence question and is the authority on the second
    half — a symbol FMP can serve must keep going to FMP. That makes the pair form
    (``BTCUSD``) route to CoinGecko while the bare form (``BTC``) stays on FMP, which is
    exactly the distinction the two ticker namespaces carry.

    Does NOT consult ``CRYPTO_PRICE_SOURCE``: the callers AND this with their own
    ``_fmp_crypto_enabled()`` gate so the "hide, don't remove" kill-switch stays one
    explicit test at each call site.
    """
    # Local import: `fmp_entitlements` pulls in the CoinGecko id map, and keeping this
    # out of module scope leaves `asset_class` importable by anything without dragging
    # the integration layer in behind it.
    from app.integrations.fmp_entitlements import _is_fx_pair, is_blocked_symbol

    if detect_asset_class(symbol) != "crypto" or not is_blocked_symbol(symbol):
        return False
    # `detect_asset_class` calls ANY sufficiently long USD-suffixed symbol crypto, so an
    # FX pair lands here too — and CoinGecko happily answers for it. `EURUSD` resolved to
    # a euro STABLECOIN quoting $1.18: close enough to the real EUR/USD rate to look
    # correct, and wrong the moment that coin depegs. FX is blocked on FMP and has no
    # licensed substitute, so it must stay absent rather than borrow a lookalike.
    return not _is_fx_pair(str(symbol or "").strip().upper())


def canonical_stored_symbol(symbol: Optional[str], asset_type: Optional[str] = None) -> str:
    """The form a symbol must be PERSISTED in, so it is never ambiguous later.

    ⚠️ A bare coin ticker is genuinely ambiguous and the app knows it: `search_stocks`
    deliberately returns BOTH rows for "BTC" — "Bitcoin" from `_CRYPTO_NAMES` and
    "Grayscale Bitcoin Mini Trust ETF" from FMP — because each of BTC/ETH/SOL is also a
    real US listing. Both used to be stored as the identical string "BTC", after which
    nothing downstream could tell which the user meant, and the price shown was whichever
    source the routing happened to pick.

    Seven of the sixteen bare symbols collide with live securities:
        BTC/ETH -> Grayscale mini-trust ETFs, XRP -> Bitwise ETF (AMEX)
        LTC -> LTC Properties (a REIT), BCH -> Banco de Chile, ATOM -> Atomera (NASDAQ)

    Resolution: COINS are stored in the PAIR form ("BTCUSD"), which is what
    `uses_coingecko_price` already routes to CoinGecko, leaving the bare form to mean the
    listed security. `CryptoSymbol.bare()` on iOS and `_normalize_crypto_symbol` on the
    backend both already accept either form, so nothing downstream needs to change.

    `asset_type` is the client's own statement of intent and wins when it is given. When
    it is absent — an older build that predates this field — a bare symbol that names a
    coin we can price is resolved toward the COIN, because that is what the app's own
    conventions say it means: search lists the coin first for an exact match, the crypto
    screen's star writes the bare form, and `_BARE_CRYPTO_SYMBOLS` classifies it as crypto.
    """
    s = str(symbol or "").strip().upper()
    if not s:
        return s
    declared = (asset_type or "").strip().lower()

    # An explicit non-crypto declaration is decisive: this is the listed security.
    if declared and declared != "crypto":
        return s

    if declared == "crypto" or s in _BARE_CRYPTO_SYMBOLS:
        # Already a pair (or an unrelated symbol) — leave it alone.
        if s.endswith("USD") and len(s) > 3:
            return s
        from app.integrations.coingecko import SYMBOL_TO_COINGECKO_ID

        if s in SYMBOL_TO_COINGECKO_ID:
            return f"{s}USD"
    return s


def profile_is_fund(profile: Any) -> bool:
    """True only when an FMP company profile POSITIVELY says the symbol is a fund.

    The Financials services use this to tell a fund's genuinely empty statements (a
    cacheable company-shape answer) from an operating company's empty response (a
    possible outage the writer must refuse). So it trusts nothing but a real ``True``
    on ``isEtf`` / ``isFund`` of a dict profile: a missing key, ``None``, the string
    ``"true"``, ``1``, a list or an exception instance all read as NOT a fund, and the
    caller keeps its refusal.
    """
    if not isinstance(profile, dict):
        return False
    return profile.get("isEtf") is True or profile.get("isFund") is True


# ── News related-ticker chips ─────────────────────────────────────────────────

#: Codes in `market_news_relevance.MARKET_INSTRUMENT_SYMBOLS` that are NOT a listed fund
#: (index / rate / dollar codes, bare coin names, and symbols that are also a company or
#: another instrument: DOW is Dow Inc., USD a leveraged ETF, OIL an ETN and a word).
_NOT_A_FUND = frozenset({
    "SPX", "INX", "GSPC", "DJI", "DJIA", "DOW", "IXIC", "NDX", "RUT", "VIX", "NYA",
    "SP500", "NASDAQ", "NYSE", "DXY", "TNX", "TYX", "FVX", "IRX", "USD", "OIL",
    "BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "BNB", "AVAX", "USDT", "USDC",
})
#: Commodity-proxy funds the news routes ask about (`COMMODITY_NEWS_TICKERS`) that the
#: relevance list does not carry.
_EXTRA_FUNDS = frozenset({"PPLT", "PALL", "GLDM", "SGOL", "AAAU", "BAR", "SIVR"})
_WELL_KNOWN_FUNDS: Optional[FrozenSet[str]] = None


def _well_known_funds() -> FrozenSet[str]:
    global _WELL_KNOWN_FUNDS
    if _WELL_KNOWN_FUNDS is None:
        from app.services.market_news_relevance import MARKET_INSTRUMENT_SYMBOLS

        _WELL_KNOWN_FUNDS = frozenset(MARKET_INSTRUMENT_SYMBOLS - _NOT_A_FUND) | _EXTRA_FUNDS
    return _WELL_KNOWN_FUNDS


def news_ticker_types(symbols: Iterable[Any]) -> Dict[str, str]:
    """``{SYMBOL: class}`` for the related-ticker chips of a news page, listing ONLY the
    symbols known to be something other than a stock (``etf`` | ``crypto`` |
    ``commodity`` | ``index``). A symbol left out is unknown and opens as a stock, as
    every chip did before (an ETF chip opened the stock screen, which cannot render a
    fund).

    Zero I/O: the symbol rules above, a fixed list of well-known funds, and the ETF
    bundles this process already holds (`etf_service.fund_symbols_in_memory`). Never
    raises: a failed evidence read only leaves symbols unknown (logged).
    """
    out: Dict[str, str] = {}
    pending = []
    for raw in symbols or ():
        sym = raw.strip().upper() if isinstance(raw, str) else ""
        if not sym or sym in out:
            continue
        cls = detect_asset_class(sym)
        if cls != "stock":
            out[sym] = cls
        elif sym in _well_known_funds():
            out[sym] = "etf"
        else:
            pending.append(sym)
    if pending:
        try:
            from app.services.etf_service import fund_symbols_in_memory

            for sym in fund_symbols_in_memory(pending):
                out[sym] = "etf"
        except Exception as e:  # noqa: BLE001 — evidence is optional
            logger.warning(
                "News chip fund evidence failed for %d symbol(s): %s: %s",
                len(pending), type(e).__name__, e,
            )
    return out
