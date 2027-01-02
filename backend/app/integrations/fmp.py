"""
Financial Modeling Prep (FMP) API Integration — Stable Endpoints
Handles financial data retrieval for stocks.
Requirements: Section 3.3 - Financial Modeling Prep API for fundamentals

NOTE: FMP deprecated all /api/v3 ("legacy") endpoints after August 31 2025.
      This client uses the /stable/ base URL with query-param-based routing.
"""

import asyncio
import json
import re
import httpx
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple
import logging

from app.config import settings
from app.log_redaction import redact_secrets
from app.utils.inflight import fail_shared_future
from app.utils.period_labels import latest_filed_13f_quarter

logger = logging.getLogger(__name__)


def _normalize_profile(profile: Dict[str, Any]) -> Dict[str, Any]:
    # FMP /stable/profile renamed `mktCap` → `marketCap`. Many callers
    # still read `mktCap`; alias it in-place so a single field rename
    # upstream can't silently zero out market-cap-driven logic (peer
    # filtering, competitor floors, sector aggregates).
    if not isinstance(profile, dict):
        return profile
    if profile.get("mktCap") in (None, 0) and profile.get("marketCap") is not None:
        profile["mktCap"] = profile["marketCap"]
    return profile


def _looks_like_iso_date(value: Any) -> bool:
    """True for a ``YYYY-MM-DD…`` prefix that parses. Pagination stop rules compare the
    10-char prefix as a string, so a malformed date must be ignored, not compared (a
    stray ``"N/A"`` sorts after every real date and would never stop a walk; ``""``
    sorts before and would stop it on page 0)."""
    if not isinstance(value, str) or len(value) < 10:
        return False
    try:
        datetime.strptime(value[:10], "%Y-%m-%d")
    except ValueError:
        return False
    return True


from app.integrations.fmp_entitlements import (
    INDEX_CONSTITUENT_PATHS,
    SYMBOL_SENSITIVE_PREFIXES,
    entitlement_error,
    is_blocked_symbol,
    normalize_path,
)


class EmptyAfterFailure(list):
    """An EMPTY list that remembers it is the product of a FAILED fetch.

    `get_stock_news` / `get_crypto_news` degrade a non-quota failure to `[]` so the News tab
    renders an empty feed rather than an error — but every consumer then read that `[]` as
    "this ticker has no news", and Ask Cay AI told the user "No company news was published
    today" about an outage. Callers that must tell the two apart check `fetch_failed`;
    every existing `for article in …` / `if not articles` keeps working unchanged.
    """

    fetch_failed = True

    def __init__(self, reason: str = ""):
        super().__init__()
        # REDACTED at construction: the reason is usually `str(httpx error)`, whose message is
        # the request URL — `apikey=<KEY>` included — and it is read by consumers that never
        # pass through the logging filter (chat grounding, the agent's tool results).
        self.reason = redact_secrets(reason)


class FMPException(Exception):
    """Base class for typed FMP integration errors."""


class FMPAuthException(FMPException):
    """Raised on 401 Unauthorized — invalid/expired FMP_API_KEY."""


class FMPRateLimitException(FMPException):
    """Raised on 429 — quota exhausted or burst limit hit."""

    def __init__(self, message: str, retry_after: Optional[str] = None):
        super().__init__(message)
        self.retry_after = retry_after


class FMPNotEntitledException(FMPException):
    """Raised when a path is outside the packages on the signed FMP Order Form.

    Deliberately NOT a subclass of :class:`FMPUnavailableException`: that means
    "transient, retry later", and this is the opposite — a permanent contractual
    condition that retrying can never fix. Callers should degrade *permanently*
    (hide the surface) rather than back off.

    Raised BEFORE the HTTP call, so a blocked endpoint costs nothing and does not
    inflate ``request_failures`` (which tracks genuine upstream flakiness). Without
    this, FMP answers ``402 Restricted Endpoint`` and the wrapper's generic
    ``except Exception`` logs an opaque HTTP error with no hint of the cause.

    The message names the package that would unlock the path and the entitled
    substitute — see ``fmp_entitlements.entitlement_error``.
    """


class FMPUnavailableException(FMPException):
    """Raised when FMP is transiently unavailable — a 5xx (502/503/504) or a
    network drop that persisted through retries. Distinct from a 429 (quota):
    this is upstream flakiness the caller should degrade around, not a bug in
    our code. Logged at WARNING (handled/degraded), so it does NOT page on-call.
    """


class FMPPartialPageException(FMPUnavailableException):
    """Raised when a PAGINATED fetch lost at least one page.

    A paginated fetch that drops a failed page returns a list that is
    indistinguishable from a complete one — the caller cannot tell 900 rows
    "because that is all there is" from 900 rows "because page 3 timed out".
    That ambiguity is destructive in the whale hydration path: the truncated set
    is aggregated and `_persist`-ed OVER the good stored set, and because
    `_congressional_raw_hash` hashes the member's own disclosures, the missing
    page also changes the hash and forces the full write path again next sweep.

    So a partial page set FAILS CLOSED: this is raised instead of returning the
    truncation, and each caller decides (skip the whale this sweep / omit the
    card / refuse to pin the 24h cache). Skipping one sweep is far cheaper than
    overwriting good data with incomplete data.

    Subclasses `FMPUnavailableException` because that is what it is — transient
    upstream flakiness, WARNING-level, not a bug in our code.

    ``partial`` carries the rows that DID arrive, for a caller that can honestly
    present incomplete data. Nobody may use it to write a cache or a snapshot.
    """

    def __init__(
        self,
        message: str,
        *,
        endpoint: str,
        pages_total: int,
        pages_failed: int,
        partial: Optional[List[Dict[str, Any]]] = None,
    ):
        super().__init__(message)
        self.endpoint = endpoint
        self.pages_total = pages_total
        self.pages_failed = pages_failed
        self.partial = partial if partial is not None else []


# ── In-flight request merging ────────────────────────────────────────
#
# A cold stock-detail open fans out ~89 FMP calls from a dozen services at once, many of
# them byte-identical (profile ×13, historical-price-eod/full ×10 for one ORCL open,
# 2026-12-03) — every copy holding one of the pool's 20 connections. `_make_request`
# collapses identical GETs that are in flight AT THE SAME MOMENT into one HTTP call. It is
# not a cache: the flight ends with its response, a failure is handed to every caller and
# never kept, and two calls awaited one after the other still make two requests.

# Paths never merged. `batch-eod` is ~12 MB with a single hourly background caller, so
# copying it for a joiner would cost more on the event loop than a merge could ever save.
_NO_MERGE_PATHS = frozenset({"batch-eod"})

# One INFO line per this many merges, so production shows the merge rate without a DEBUG
# line per call.
_MERGE_LOG_EVERY = 500


def _clone_json(value: Any) -> Any:
    """A deep copy of decoded JSON: dicts and lists rebuilt, everything else shared.

    Exact-type checks on purpose: only the plain containers `response.json()` produces are
    rebuilt (several times faster than `copy.deepcopy`). Scalars are immutable; any other
    object is handed on as it is.
    """
    if type(value) is dict:
        return {k: _clone_json(v) for k, v in value.items()}
    if type(value) is list:
        return [_clone_json(v) for v in value]
    return value


def _merge_key(endpoint: str, params: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    """The identity of a request: its endpoint and its query string WITHOUT the API key.

    Encoded by httpx itself, so two calls share a key exactly when they would send the same
    URL (`True` and `"true"`, a list value and its repeated keys, any key order). The raw
    endpoint is used, not `normalize_path`, which drops a query string written into it.
    """
    # Sorted by KEY only (keys are unique, so values are never compared), and passed as a
    # dict: that is the form httpx expands a list value from, exactly as `client.get` does.
    ordered = dict(sorted(
        ((k, v) for k, v in (params or {}).items() if k != "apikey"),
        key=lambda kv: kv[0],
    ))
    return endpoint.strip(), str(httpx.QueryParams(ordered))


class _Flight:
    """One merged request: its shared future and who may hold the original result.

    `waiters` counts every caller that awaits `fut` (the one that started it included). It
    is final once `fut` resolves, because the leader removes the flight from `_inflight` in
    the same synchronous step. `hand_out` gives the ORIGINAL object to exactly one claimant
    — the one that claims last — and a private copy to everyone else, because callers
    mutate what FMP returns (`_normalize_profile`, in-place sorts, added keys). A lone
    caller pays for no copy; when a waiter is cancelled, every claimant gets a copy.
    """

    __slots__ = ("fut", "waiters", "claimed")

    def __init__(self, fut: "asyncio.Future[Any]"):
        self.fut = fut
        self.waiters = 1
        self.claimed = 0

    def hand_out(self, value: Any) -> Any:
        i = self.claimed
        self.claimed += 1
        if i == self.waiters - 1:
            return value
        return _clone_json(value)


class FMPClient:
    """
    Client for Financial Modeling Prep API (stable endpoints).
    Provides company fundamentals, financials, and market data.

    Uses a persistent httpx.AsyncClient with connection pooling for
    efficient connection reuse across concurrent requests.
    """

    def __init__(self):
        """Initialize FMP client with API key from settings."""
        self.base_url = settings.FMP_BASE_URL
        self.api_key = settings.FMP_API_KEY
        self.timeout = settings.HTTP_TIMEOUT_SECONDS
        self._client: Optional[httpx.AsyncClient] = None
        # Monotonic count of requests that failed after retries. EVERY public method here
        # swallows its exception and returns [] / {}, which makes "upstream returned
        # nothing" indistinguishable from "upstream is down" at the call site — a 429, a
        # plan downgrade and a genuinely empty result all look identical. Callers that
        # need to tell them apart snapshot this before a fetch and compare after; a move
        # means the empty result was a FAILURE. Never reset — callers diff it.
        self.request_failures: int = 0
        # {"senate" | "house": oldest disclosure date in the last full feed read}
        # (`_note_congress_floor`).
        self.congress_feed_floor: Dict[str, str] = {}
        # In-flight merging (`_merged_request`). `_inflight` maps a request's identity to
        # its live flight; `_lead_tasks` holds the leader tasks so they are never collected
        # mid-request and so `close()` can stop them. `merged_requests` counts the calls
        # that joined a flight instead of sending their own request (diagnostic; never reset).
        self._inflight: Dict[Tuple[str, str], _Flight] = {}
        self._lead_tasks: Set["asyncio.Task[None]"] = set()
        self.merged_requests: int = 0

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create the persistent AsyncClient with connection pooling."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self.timeout,
                limits=httpx.Limits(
                    max_connections=20,
                    max_keepalive_connections=10,
                    keepalive_expiry=30,
                ),
            )
        return self._client

    async def close(self):
        """Close the persistent HTTP client. Call on app shutdown.

        Merged-request leaders are cancelled and awaited FIRST: a leader still running after
        the client closed would call `_get_client()`, which re-creates a client nothing ever
        closes. Their waiters get `FMPUnavailableException` (the leader's cancel path).
        """
        await self._stop_lead_tasks()
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    # Bound on how long `close()` waits for cancelled leaders. A cancelled `client.get`
    # unwinds at once; the bound only keeps a misbehaving one from hanging shutdown.
    _LEAD_STOP_TIMEOUT_SECONDS = 5.0

    async def _stop_lead_tasks(self) -> None:
        """Cancel every merged-request leader on this loop and wait for it to finish."""
        loop = asyncio.get_running_loop()
        mine: List["asyncio.Task[None]"] = []
        for task in list(self._lead_tasks):
            if task.done():
                continue
            if task.get_loop() is not loop:
                # Another (usually already closed) loop's task: it cannot be awaited here,
                # and cancelling it on a closed loop raises. Its flight is ignored by every
                # caller on this loop anyway (`_merged_request`).
                logger.warning(
                    "[fmp-merge] close(): leaving a leader task of another event loop (%s)",
                    task.get_name(),
                )
                continue
            task.cancel()
            mine.append(task)
        if mine:
            _done, pending = await asyncio.wait(mine, timeout=self._LEAD_STOP_TIMEOUT_SECONDS)
            if pending:
                logger.warning(
                    "[fmp-merge] close(): %d leader task(s) still running after %.0fs: %s",
                    len(pending), self._LEAD_STOP_TIMEOUT_SECONDS,
                    sorted(t.get_name() for t in pending),
                )
        self._lead_tasks.clear()
        self._inflight.clear()

    # ── Retry config for transient upstream failures ────────────────
    # FMP's gateway intermittently returns 5xx (502/503/504) or drops the
    # connection. These are transient and usually clear on a short retry, so a
    # single blip must NOT fail the request or page on-call. We retry with
    # exponential backoff, then degrade to a typed FMPUnavailableException
    # logged at WARNING (handled/degraded) — keeping it OUT of high-priority
    # Sentry. Real config errors (401) and quota (429) are NOT retried.
    _RETRYABLE_STATUS = frozenset({500, 502, 503, 504})
    _MAX_RETRIES = 2            # 3 attempts total
    _RETRY_BASE_DELAY = 0.5     # seconds; exponential backoff (0.5s, 1.0s)

    # Per-endpoint timeout overrides, keyed on `normalize_path(endpoint)`. Every other
    # endpoint uses the client default (`HTTP_TIMEOUT_SECONDS`, 30 s per read).
    #
    # `batch-eod` is the whole market's close in one response (~12 MB / ~65k rows, ~10 s
    # nominal), and FMP builds it before sending a byte. On 2026-09-30 22:29-23:56 UTC it
    # sent nothing for 30 s on every attempt of three hourly cycles, then answered normally
    # at 00:56 — a slow upstream, not a dead one. Its only caller is the hourly background
    # ingest (`price_service.refresh_close_snapshot`), so a longer wait costs nothing on a
    # request path. httpx's read timeout is PER SOCKET READ: the bound is ~6 min per fetch
    # when FMP sends nothing (3 attempts × 120 s) and ~15 min per cycle with the 429
    # backoff; a slow trickle has no total bound, exactly as before.
    _ENDPOINT_TIMEOUTS: Dict[str, httpx.Timeout] = {
        "batch-eod": httpx.Timeout(settings.HTTP_TIMEOUT_SECONDS, read=120.0),
    }

    _unpredicted_402: set = set()

    @classmethod
    def _note_unpredicted_402(cls, endpoint: str, params: Optional[Dict[str, Any]]) -> None:
        """WARNING once per (endpoint, symbol) for a 402 the manifest did not predict.

        Keyed on the SYMBOL too, because blocking is per-symbol on the endpoints we own
        (`SYMBOL_SENSITIVE_PREFIXES`): keyed on the path alone, only the first refused
        symbol was ever named and every later one 402'd silently for the life of the
        process — the manifest could not be corrected from the logs. The set is bounded
        by the number of distinct refused (path, symbol) pairs, which is small.
        """
        symbol = str((params or {}).get("symbol") or "").upper()
        key = (normalize_path(endpoint), symbol)
        if key in cls._unpredicted_402:
            return
        cls._unpredicted_402.add(key)
        logger.warning(
            "FMP 402 Restricted Endpoint on %s (symbol=%s) — NOT predicted by "
            "fmp_entitlements; classify it in the manifest (path or symbol rule). "
            "Further 402s for this path+symbol are not logged.",
            endpoint, symbol or None,
        )

    @staticmethod
    def _raise_if_not_entitled(
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Refuse a call the FMP contract does not cover, before it costs anything.

        Two independent checks, because FMP enforces on two axes:

        * **By endpoint** — ``quote``, ``grades``, ``dividends`` and 31 others belong to
          packages we did not buy.
        * **By SYMBOL, on endpoints we DO own** — ``historical-price-eod/full`` answers
          200 for ``AAPL`` and ``SHOP.TO`` but 402 for ``^GSPC``, ``GCUSD``, ``BTCUSD``
          and ``EURUSD``. Index, commodity, crypto and FX market data is simply not in
          the licence, so there is no endpoint to switch to; those asset classes need a
          different vendor. Missing this axis is easy: the endpoint looks entitled.
        """
        reason = entitlement_error(endpoint)
        if reason:
            raise FMPNotEntitledException(reason)

        path = normalize_path(endpoint)
        if not path.startswith(SYMBOL_SENSITIVE_PREFIXES):
            return
        symbol = (params or {}).get("symbol")
        if is_blocked_symbol(symbol):
            raise FMPNotEntitledException(
                f"symbol {symbol!r} is outside the FMP licence on {path!r} — index, "
                f"commodity, crypto and FX market data are not covered by any purchased "
                f"package (FMP answers 402 even though the endpoint itself is licensed). "
                f"Equities, ETFs and international listings are fine."
            )

    async def _make_request(
        self,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """Count failures, then delegate. See `_make_request_impl` for the contract.

        Thin on purpose: this is the single point every public method funnels through,
        so it is the only place a reliable "upstream failed" signal can be taken without
        editing the ~20 methods that each swallow their own exception.

        It is also where the LICENCE is enforced. FMP charges per Data Package and, since
        2026-09-03, answers ``402 Restricted Endpoint`` for anything outside the ones on
        our Order Form. Refusing here — before the request — means an unlicensed feature
        is *hidden* rather than half-working: no wasted call, no opaque HTTP error, and a
        message that names the package that would turn it back on. Nothing is deleted, so
        buying a package later re-enables the feature with a one-line manifest change.

        And it is where identical concurrent requests MERGE (`_merged_request`). The licence
        check runs for every caller BEFORE any join, so an unlicensed call never starts or
        joins a flight; `request_failures` still counts once per CALLER whose request
        failed, merged or not, because callers diff it around their own fetch.
        """
        self._raise_if_not_entitled(endpoint, params)
        try:
            if normalize_path(endpoint) in _NO_MERGE_PATHS:
                return await self._make_request_impl(endpoint, dict(params or {}))
            return await self._merged_request(endpoint, params)
        except Exception:
            self.request_failures += 1
            raise

    async def _merged_request(
        self,
        endpoint: str,
        params: Optional[Dict[str, Any]],
    ) -> Any:
        """Join the identical request already in flight, or lead a new one.

        The leader runs as its OWN task (`_lead_request`), never in a caller's frame, and
        every caller — the one that started it included — waits through `asyncio.shield`.
        So a caller that gives up (a `wait_for` deadline, a closed screen) cancels only its
        own wait: the request goes on for everyone else. Each caller gets its own copy of
        the result (`_Flight.hand_out`), because callers mutate it.
        """
        try:
            key = _merge_key(endpoint, params)
        except Exception as e:  # noqa: BLE001 — a value httpx cannot encode: send it unmerged
            # httpx raises the same way when it builds the URL, so the unmerged request
            # fails exactly as it did before merging existed.
            logger.debug("[fmp-merge] %s: params not mergeable (%s)", endpoint, type(e).__name__)
            return await self._make_request_impl(endpoint, dict(params or {}))

        loop = asyncio.get_running_loop()
        flight = self._inflight.get(key)
        if flight is None or flight.fut.get_loop() is not loop or flight.fut.done():
            # A flight of another event loop (tests; a script's second `asyncio.run`) is
            # never joined: its future cannot be awaited here.
            flight = _Flight(loop.create_future())
            self._inflight[key] = flight
            task = loop.create_task(
                self._lead_request(key, flight, endpoint, dict(params or {})),
                name=f"fmp:{normalize_path(endpoint)}",
            )
            self._lead_tasks.add(task)
            task.add_done_callback(
                lambda t, key=key, flight=flight: self._lead_done(t, key, flight)
            )
        else:
            flight.waiters += 1
            self.merged_requests += 1
            logger.debug("[fmp-merge] joined %s (waiters=%d)", endpoint, flight.waiters)
            if self.merged_requests % _MERGE_LOG_EVERY == 0:
                logger.info(
                    "[fmp-merge] %d FMP requests merged into an identical one in flight",
                    self.merged_requests,
                )
        value = await asyncio.shield(flight.fut)
        return flight.hand_out(value)

    async def _lead_request(
        self,
        key: Tuple[str, str],
        flight: _Flight,
        endpoint: str,
        params: Dict[str, Any],
    ) -> None:
        """Run one merged request and settle its shared future on EVERY exit.

        A failure is handed to every caller through the future and is never kept: the
        flight leaves `_inflight` here, so the next caller sends a fresh request.
        """
        try:
            value = await self._make_request_impl(endpoint, params)
        except asyncio.CancelledError:
            fail_shared_future(
                flight.fut,
                FMPUnavailableException(f"FMP request to {endpoint} was cancelled"),
            )
            raise
        except Exception as e:  # noqa: BLE001 — handed to every caller through the future
            fail_shared_future(flight.fut, e)
        else:
            if not flight.fut.done():
                flight.fut.set_result(value)
        finally:
            if self._inflight.get(key) is flight:
                del self._inflight[key]

    def _lead_done(
        self,
        task: "asyncio.Task[None]",
        key: Tuple[str, str],
        flight: _Flight,
    ) -> None:
        """The leader task's own completion: drop it, and settle a flight it never could.

        A task cancelled before its first step (e.g. `close()` right after a request
        started) never enters `_lead_request`'s body, so neither its `except` nor its
        `finally` runs. Without this its waiters would hang and its key would stay
        forever, so every later identical request would join a dead flight.
        """
        self._lead_tasks.discard(task)
        if not flight.fut.done():
            logger.warning(
                "[fmp-merge] leader %s ended without settling its flight (cancelled=%s)",
                task.get_name(), task.cancelled(),
            )
            fail_shared_future(
                flight.fut,
                FMPUnavailableException(f"FMP request to {key[0]} was cancelled"),
            )
        if self._inflight.get(key) is flight:
            del self._inflight[key]

    async def _make_request_impl(
        self,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """
        Make HTTP request to FMP API using the persistent client.

        Transient upstream failures (5xx in _RETRYABLE_STATUS or network drops)
        are retried with exponential backoff; when retries are exhausted, raises
        the typed FMPUnavailableException (logged at WARNING, not ERROR) so
        callers degrade gracefully and transient FMP blips don't page on-call.

        Args:
            endpoint: API endpoint path (relative to base_url)
            params: Optional query parameters

        Returns:
            Parsed JSON response (list or dict)

        Raises:
            FMPAuthException:        401 (bad/expired FMP_API_KEY)
            FMPRateLimitException:   429 (quota / burst limit)
            FMPUnavailableException: transient 5xx / network error after retries
            httpx.HTTPStatusError:   other non-retryable HTTP status (e.g. 400)
        """
        url = f"{self.base_url}/{endpoint}"

        if params is None:
            params = {}
        params["apikey"] = self.api_key

        # Only passed when an override exists: `timeout=None` would DISABLE the timeout
        # in httpx, and every other endpoint keeps the client default untouched.
        timeout = self._ENDPOINT_TIMEOUTS.get(normalize_path(endpoint))

        for attempt in range(self._MAX_RETRIES + 1):
            try:
                client = await self._get_client()
                if timeout is not None:
                    response = await client.get(url, params=params, timeout=timeout)
                else:
                    response = await client.get(url, params=params)

                # Log rate limit info when headers are present
                remaining = response.headers.get("X-RateLimit-Remaining")
                limit = response.headers.get("X-RateLimit-Limit")
                if remaining is not None:
                    try:
                        if int(remaining) <= 10:
                            logger.warning(
                                f"FMP rate limit low: {remaining}/{limit} remaining"
                            )
                    except (TypeError, ValueError):
                        pass

                if response.status_code == 401:
                    logger.error(
                        f"FMP auth failed on {endpoint}: 401 Unauthorized "
                        f"— check FMP_API_KEY in backend/.env"
                    )
                    raise FMPAuthException(
                        f"FMP returned 401 Unauthorized for {endpoint} "
                        f"(check FMP_API_KEY)"
                    )

                if response.status_code == 429:
                    # A 429 is handled/expected backpressure (esp. during the benchmark
                    # recompute's TTM burst): it's raised as a typed exception and the
                    # caller degrades/backs off via return_exceptions. Log at WARNING —
                    # NOT ERROR — so it doesn't page on-call as a bug, matching the
                    # FMPUnavailableException convention and the "warning = rate limits"
                    # logging rule. FMP /stable often omits Retry-After / X-RateLimit-*,
                    # so render those cleanly instead of "unknowns" / "None".
                    retry_after = response.headers.get("Retry-After")
                    logger.warning(
                        "FMP rate limit HIT on %s (Retry-After: %s, X-RateLimit-Limit: %s)",
                        endpoint,
                        retry_after or "not provided",
                        limit if limit is not None else "not provided",
                    )
                    raise FMPRateLimitException(
                        f"FMP rate limit hit on {endpoint}",
                        retry_after=retry_after,
                    )

                # Transient upstream 5xx — retry with backoff, then degrade.
                if response.status_code in self._RETRYABLE_STATUS:
                    if attempt < self._MAX_RETRIES:
                        delay = self._RETRY_BASE_DELAY * (2 ** attempt)
                        logger.warning(
                            "FMP %s returned %s — transient, retry %d/%d in %.1fs",
                            endpoint, response.status_code,
                            attempt + 1, self._MAX_RETRIES, delay,
                        )
                        await asyncio.sleep(delay)
                        continue
                    logger.warning(
                        "FMP %s unavailable: HTTP %s after %d attempts "
                        "(transient upstream)",
                        endpoint, response.status_code, self._MAX_RETRIES + 1,
                    )
                    raise FMPUnavailableException(
                        f"FMP returned {response.status_code} for {endpoint} "
                        f"after {self._MAX_RETRIES + 1} attempts"
                    )

                if response.status_code == 402:
                    # A live "Restricted Endpoint" the manifest did NOT predict. The
                    # pre-flight guard (`_raise_if_not_entitled`) is a prediction from
                    # `fmp_entitlements`; FMP's own answer is the oracle. Without this
                    # arm a 402 fell to `raise_for_status()`, was logged at ERROR on EVERY
                    # call (Sentry noise for a permanent condition) and classified
                    # FMP_UNAVAILABLE — 503, "try again shortly", iOS Retry button — for
                    # a refusal that can never succeed. Same class of failure the PIUSD
                    # note in `fmp_entitlements.is_blocked_symbol` records. Raise the
                    # CONTRACTUAL exception so the client renders its permanent state,
                    # and log ONCE per endpoint so the manifest can be corrected.
                    self._note_unpredicted_402(endpoint, params)
                    raise FMPNotEntitledException(
                        f"FMP refused {endpoint} with 402 Restricted Endpoint (not "
                        f"predicted by fmp_entitlements — add it to the manifest)"
                    )

                response.raise_for_status()
                return response.json()

            except httpx.TransportError as e:
                # Network-level transient error (connect/read timeout, reset,
                # protocol error). Retry with backoff, then degrade.
                if attempt < self._MAX_RETRIES:
                    delay = self._RETRY_BASE_DELAY * (2 ** attempt)
                    logger.warning(
                        "FMP %s network error (%s) — retry %d/%d in %.1fs",
                        endpoint, type(e).__name__,
                        attempt + 1, self._MAX_RETRIES, delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                logger.warning(
                    "FMP %s unavailable after %d attempts: %s",
                    endpoint, self._MAX_RETRIES + 1, redact_secrets(e),
                )
                raise FMPUnavailableException(
                    f"FMP request to {endpoint} failed after "
                    f"{self._MAX_RETRIES + 1} attempts: {type(e).__name__}"
                ) from e

            except httpx.HTTPStatusError as e:
                # Non-retryable HTTP status (4xx other than 401/429 handled
                # above, or a 5xx not in the retryable set). 403/404 = expected
                # "no data / endpoint unavailable", routinely handled by callers
                # (e.g. get_senate_disclosure catches the 404 and falls back), so
                # log WARNING to keep them OUT of Sentry; anything else is ERROR.
                # redact_secrets strips the apikey= that httpx echoes in the URL.
                status = getattr(getattr(e, "response", None), "status_code", None)
                log = logger.warning if status in (403, 404) else logger.error
                log(f"FMP API request failed: {endpoint} — {redact_secrets(e)}")
                raise

            except httpx.HTTPError as e:
                # Any other httpx error (decoding, redirect loop) — non-retryable.
                logger.error(
                    f"FMP API request failed: {endpoint} — {redact_secrets(e)}"
                )
                raise

    # ── Entitled price sources (the quote-family replacements) ──────

    async def get_company_screener(
        self,
        *,
        market_cap_more_than: Optional[int] = None,
        exchange: Optional[str] = None,
        actively_trading: Optional[bool] = None,
        is_fund: Optional[bool] = None,
        is_etf: Optional[bool] = None,
        limit: int = 10000,
        page: int = 0,
    ) -> List[Dict[str, Any]]:
        """Screener sweep — the entitled BATCH price source.

        `is_fund` / `is_etf` map to the screener's `isFund` / `isEtf` filters and are sent
        only when given, so existing callers are unchanged. Measured 2026-09-11 for the
        universe sweep (>$50M, NASDAQ/NYSE/AMEX, actively trading): WITHOUT `isFund=false`
        page 0 is 10,000 rows of which 3,719 are open-end mutual funds (GOLDX-style, one
        NAV print a day, `volume: 0`) and a second 1,648-row page follows. With it, on
        2026-10-08: 7,037 rows above $50M, 10,180 at every cap (over one page) — 6,073
        companies + 4,107 ETFs.

        ⚠️ `market_cap_more_than` HIDES rows whose server-side cap is null, whatever
        `marketCap` the row itself carries (2026-10-08: VMRK $22.5B, VYLR $48.6B, SKYD
        $10.1B; 666 rows of that sweep at `marketCapMoreThan=0`). To floor companies, ask for every cap
        and filter on the rows' own `marketCap` (`price_service._UNIVERSE_SLICES`,
        `scripts/build_benchmark_universe.py`).

        ⚠️ Paging is not a clean offset: page 1 of the 10,180-row sweep repeated 738 of
        page 0's rows (2026-10-08), so a moved boundary can drop a row unseen. Prefer
        filters that make each call one complete page.

        Replaces `batch-quote` ("Real-time Market Data", not purchased). Returns
        ``symbol, companyName, marketCap, sector, industry, beta, price, volume,
        avgVolume, exchange, exchangeShortName, country, isEtf, isFund,
        isActivelyTrading`` for the whole US universe in ~1 s.

        ⚠️ It carries **no change field**, so a day change has to be computed against a
        previous close — see `price_service` and migration 157.

        ⚠️ Hard ceiling of 10,000 rows per call regardless of `limit` (verified:
        limit=20000 and limit=50000 both return exactly 10,000). It DOES paginate (with
        the caveat above), so a universe larger than the ceiling must be split by filter
        or walk `page`.
        """
        params: Dict[str, Any] = {"limit": limit}
        if page:
            params["page"] = page
        if market_cap_more_than is not None:
            params["marketCapMoreThan"] = market_cap_more_than
        if exchange:
            params["exchange"] = exchange
        if actively_trading is not None:
            params["isActivelyTrading"] = "true" if actively_trading else "false"
        if is_fund is not None:
            params["isFund"] = "true" if is_fund else "false"
        if is_etf is not None:
            params["isEtf"] = "true" if is_etf else "false"
        data = await self._make_request("company-screener", params=params)
        return data if isinstance(data, list) else []

    async def get_batch_eod(self, trade_date: str) -> List[Dict[str, Any]]:
        """Every symbol's official OHLCV for one session, in one call.

        Entitled under package 7 ("EOD Price"). Measured: 65,690 rows / 11.7 MB / ~10 s —
        far too heavy for a request path, so `price_service.refresh_close_snapshot`
        calls this once a day and persists the result.

        ⚠️ The payload INCLUDES `^GSPC`, `GCUSD`, `BTCUSD` and `EURUSD`, all of which
        answer 402 on the per-symbol `historical-price-eod/full`. FMP enforces the symbol
        block on one endpoint and not the other. Callers MUST filter with
        `fmp_entitlements.is_blocked_symbol` — see the note in
        `price_service.refresh_close_snapshot`.
        """
        data = await self._make_request("batch-eod", params={"date": trade_date})
        return data if isinstance(data, list) else []

    # ── Company profile & quote ─────────────────────────────────────

    async def get_company_profile(self, ticker: str) -> Dict[str, Any]:
        """Get company profile and overview."""
        data = await self._make_request(
            "profile", params={"symbol": ticker.upper()}
        )
        return _normalize_profile(data[0]) if data else {}

    async def get_dcf(self, ticker: str) -> Dict[str, Any]:
        """FMP's discounted-cash-flow fair value: ``{symbol, date, dcf, "Stock Price"}``.

        The legacy v3 ``/profile`` carried a ``dcf`` field and the report collector read
        it from there; ``/stable/profile`` does not, so after the FMP rebuild every report's
        fair value silently fell back to the current price (2026-09-12). This is the
        entitled path (``fmp_entitlements.ENTITLED_PATHS``: "unnamed, serves 200"). Empty
        dict when FMP has no model for the symbol — callers must treat that as UNKNOWN,
        never as "fair value = price".
        """
        data = await self._make_request(
            "discounted-cash-flow", params={"symbol": ticker.upper()}
        )
        return data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}

    async def get_stock_price_quote(self, ticker: str) -> Dict[str, Any]:
        """Get real-time stock quote."""
        data = await self._make_request(
            "quote", params={"symbol": ticker.upper()}
        )
        return data[0] if data else {}

    # ── Financial statements ────────────────────────────────────────

    async def get_income_statement(
        self, ticker: str, period: str = "annual", limit: int = 10
    ) -> List[Dict[str, Any]]:
        """Get income statements."""
        return await self._make_request(
            "income-statement",
            params={"symbol": ticker.upper(), "period": period, "limit": limit},
        )

    async def get_balance_sheet(
        self, ticker: str, period: str = "annual", limit: int = 10
    ) -> List[Dict[str, Any]]:
        """Get balance sheets."""
        return await self._make_request(
            "balance-sheet-statement",
            params={"symbol": ticker.upper(), "period": period, "limit": limit},
        )

    async def get_cash_flow_statement(
        self, ticker: str, period: str = "annual", limit: int = 10
    ) -> List[Dict[str, Any]]:
        """Get cash flow statements."""
        return await self._make_request(
            "cash-flow-statement",
            params={"symbol": ticker.upper(), "period": period, "limit": limit},
        )

    # ── Revenue segmentation ─────────────────────────────────────────

    async def get_revenue_product_segmentation(
        self, ticker: str, period: str = "annual", structure: str = "flat"
    ) -> List[Dict[str, Any]]:
        """Get revenue breakdown by product segment."""
        return await self._make_request(
            "revenue-product-segmentation",
            params={
                "symbol": ticker.upper(),
                "period": period,
                "structure": structure,
            },
        )

    # ── Metrics & ratios ────────────────────────────────────────────

    async def get_key_metrics(
        self, ticker: str, period: str = "annual", limit: int = 10
    ) -> List[Dict[str, Any]]:
        """Get key financial metrics."""
        return await self._make_request(
            "key-metrics",
            params={"symbol": ticker.upper(), "period": period, "limit": limit},
        )

    async def get_financial_ratios(
        self, ticker: str, period: str = "annual", limit: int = 10
    ) -> List[Dict[str, Any]]:
        """Get financial ratios (P/E, P/B, debt-to-equity, etc.)."""
        return await self._make_request(
            "ratios",
            params={"symbol": ticker.upper(), "period": period, "limit": limit},
        )

    async def get_ratios_ttm(self, ticker: str) -> List[Dict[str, Any]]:
        """Trailing-twelve-month financial ratios.

        Returns the same field shape as `get_financial_ratios` but the
        denominators (earnings, sales, book value, FCF) sum the last 4
        reported quarters instead of the latest fiscal year-end. Use this
        for valuation card display where the user expects values that
        match Webull / Yahoo / TradingView, which all use TTM.
        """
        return await self._make_request(
            "ratios-ttm",
            params={"symbol": ticker.upper()},
        )

    async def get_key_metrics_ttm(self, ticker: str) -> List[Dict[str, Any]]:
        """TTM key metrics (per-share book value, free cash flow yield,
        ROE, ROIC, EV/EBITDA, etc.). TTM counterpart of `get_key_metrics`."""
        return await self._make_request(
            "key-metrics-ttm",
            params={"symbol": ticker.upper()},
        )

    # ── Market data ─────────────────────────────────────────────────

    async def get_historical_prices(
        self,
        ticker: str,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Get historical daily price data."""
        params: Dict[str, Any] = {"symbol": ticker.upper()}
        if from_date:
            params["from"] = from_date
        if to_date:
            params["to"] = to_date

        return await self._make_request("historical-price-eod/full", params=params)

    async def get_historical_prices_non_split_adjusted(
        self,
        ticker: str,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """RAW daily prices, with NO split adjustment applied.

        ⚠️ Rows carry ``adjOpen``/``adjHigh``/``adjLow``/``adjClose`` — NOT ``close``.
        The ``adj`` prefix is FMP's field naming, not a description: these are the
        UNadjusted prices actually printed on the tape that day.

        Paired with :meth:`get_historical_prices` (which IS adjusted) this is how stock
        splits are derived now that ``/splits`` is outside the licence — the ratio between
        the two series changes on, and only on, a corporate action. The classifier that
        turns that ratio into a split lives in ``services/corporate_actions_service.py``.
        """
        params: Dict[str, Any] = {"symbol": ticker.upper()}
        if from_date:
            params["from"] = from_date
        if to_date:
            params["to"] = to_date

        data = await self._make_request(
            "historical-price-eod/non-split-adjusted", params=params
        )
        return data if isinstance(data, list) else []

    async def get_historical_prices_dividend_adjusted(
        self,
        ticker: str,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Daily prices adjusted for DIVIDENDS as well as splits.

        Same ``adjClose`` field shape as
        :meth:`get_historical_prices_non_split_adjusted`.

        Against :meth:`get_historical_prices` the ratio steps at every ex-dividend date,
        which is how ex-dividend DATES are recovered now that ``/dividends`` is outside
        the licence. Verified exact on AAPL (11/11 ex-dates).

        ⚠️ The step SIZE implies an amount only to ~0.04-1.2%, which is not good enough
        to print as money — KO's half-cent dividends do not round to the declared value.
        Use the dates; take amounts from ``ratios`` (period=annual) instead.
        """
        params: Dict[str, Any] = {"symbol": ticker.upper()}
        if from_date:
            params["from"] = from_date
        if to_date:
            params["to"] = to_date

        data = await self._make_request(
            "historical-price-eod/dividend-adjusted", params=params
        )
        return data if isinstance(data, list) else []

    async def get_historical_market_cap(
        self,
        ticker: str,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        """Daily historical market capitalization.

        Returns ``[{"symbol", "date", "marketCap"}, ...]``. Used to compute
        POINT-IN-TIME shareholder yields (a quarter's dividends/buybacks against
        the market cap at THAT quarter's end) instead of scaling every historical
        quarter by today's cap.
        """
        params: Dict[str, Any] = {"symbol": ticker.upper(), "limit": limit}
        if from_date:
            params["from"] = from_date
        if to_date:
            params["to"] = to_date

        data = await self._make_request(
            "historical-market-capitalization", params=params
        )
        return data if isinstance(data, list) else []

    async def get_market_cap_batch(self, symbols: Sequence[str]) -> List[Dict[str, Any]]:
        """Current market caps for several symbols in ONE call (``market-capitalization-batch``).

        Returns ``[{"symbol", "date", "marketCap"}, ...]``. ⚠️ The figure is INTRADAY
        (``date`` is today while the market is open) and FMP computes it from a different
        share count than ``historical-market-capitalization`` (LLY: +9.4% vs a +3.8% price
        move, 2026-09-24), so it is for DISCOVERY only — never compare it with a dated
        close or show it beside one. The cap is in the listing's own currency, with no
        currency field.

        Symbols are upper-cased, de-duplicated and blanks dropped; an empty list makes no
        call. A bare string raises ``TypeError`` (no call is made): a ``str`` is itself a
        ``Sequence[str]``, and iterating ``"AAPL"`` would silently ask for ``A,P,L``.
        Typed FMP exceptions propagate; a non-list body raises ``FMPUnavailableException``.
        """
        if isinstance(symbols, (str, bytes)):
            raise TypeError(
                f"get_market_cap_batch: symbols must be a list of tickers, not a single "
                f"{type(symbols).__name__} ({symbols!r})"
            )
        clean: List[str] = []
        for sym in symbols or ():
            s = sym.strip().upper() if isinstance(sym, str) else ""
            if s and s not in clean:
                clean.append(s)
        if not clean:
            return []
        data = await self._make_request(
            "market-capitalization-batch", params={"symbols": ",".join(clean)}
        )
        if not isinstance(data, list):
            raise FMPUnavailableException(
                f"market-capitalization-batch ({len(clean)} symbols) returned "
                f"{type(data).__name__}, not a list"
            )
        return data

    async def get_intraday_prices(
        self,
        ticker: str,
        interval: str = "5min",
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        extended: bool = False,
        strict: bool = False,
        all_sessions: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Get intraday price data at the specified interval.

        Args:
            ticker: Symbol (e.g. "AAPL", "BTCUSD")
            interval: One of "1min", "5min", "15min", "30min", "1hour", "4hour"
            from_date: Start date YYYY-MM-DD
            to_date: End date YYYY-MM-DD
            extended: Ask FMP for the pre-market (04:00) and after-hours (to 20:00 ET)
                bars as well. ⚠️ `/stable/historical-chart/{interval}` returns the
                REGULAR session only unless this is sent — probed 2026-09-16 on
                AAPL/NVDA/GLD/SPY: 78 bars 09:30–15:55 without it, 192 bars
                04:00–19:55 with `extended=true`. Before this parameter existed the
                Extended Hours toggle on the stock chart merely skipped a filter over
                data that never contained those bars, so it was inert.
            strict: Raise `FMPUnavailableException` on a non-list body instead of
                answering ``[]``. For a caller that reads an empty window as "no older
                bars exist" (the paged chart history): an FMP error body on a 200 must
                not end a series.
            all_sessions: The ``extended`` bars PLUS the night session's (21:00-04:00
                ET), each stamped with its real calendar date. Probed 2026-12-18 on NVDA:
                every ``extended=true`` bar is in this answer unchanged, with 84 night
                bars beside them. Sent instead of ``extended``, never with it.

        Returns:
            List of price dicts with datetime stamps (e.g. "2025-03-07 10:30:00")
        """
        params: Dict[str, Any] = {"symbol": ticker.upper()}
        if from_date:
            params["from"] = from_date
        if to_date:
            params["to"] = to_date
        if all_sessions:
            params["allSessions"] = "true"
        elif extended:
            params["extended"] = "true"

        data = await self._make_request(
            f"historical-chart/{interval}", params=params
        )
        if strict and not isinstance(data, list):
            raise FMPUnavailableException(
                f"historical-chart/{interval} for {ticker.upper()} returned a "
                f"{type(data).__name__}, not a list"
            )
        return data if isinstance(data, list) else []

    async def get_analyst_estimates(
        self, ticker: str, period: str = "annual", limit: int = 10
    ) -> List[Dict[str, Any]]:
        """Get analyst estimates."""
        return await self._make_request(
            "analyst-estimates",
            params={"symbol": ticker.upper(), "period": period, "limit": limit},
        )

    # ── Analyst grades & price targets ────────────────────────────────

    async def get_grades(
        self, ticker: str, limit: int = 100
    ) -> List[Dict[str, Any]]:
        """Get individual analyst grade actions (upgrades/downgrades/initiations)."""
        return await self._make_request(
            "grades", params={"symbol": ticker.upper(), "limit": limit}
        )

    async def get_price_target_consensus(self, ticker: str) -> Dict[str, Any]:
        """Get analyst price target consensus (high, low, consensus, median)."""
        data = await self._make_request(
            "price-target-consensus", params={"symbol": ticker.upper()}
        )
        return data[0] if isinstance(data, list) and data else {}

    async def get_earnings_calendar(
        self,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Get earnings calendar."""
        params: Dict[str, Any] = {}
        if from_date:
            params["from"] = from_date
        if to_date:
            params["to"] = to_date

        return await self._make_request("earnings-calendar", params=params)

    async def get_earning_calendar_full(
        self, ticker: str, raise_errors: bool = False
    ) -> List[Dict[str, Any]]:
        """Return full earning calendar records for a ticker.

        Includes date, eps, epsEstimated, revenue, revenueEstimated.

        FMP renamed the per-symbol earnings endpoint from
        `/api/v3/earning_calendar?symbol=X` to `/stable/earnings?symbol=X`
        (returns BOTH historical and upcoming records in one call). The
        new endpoint ships `epsActual`/`revenueActual` instead of the
        legacy `eps`/`revenue`; we normalize here (keeping both names) so
        callers that still read the legacy keys keep working. The next-date
        rule (`_earnings_common.next_pending_earnings`, reached by the cache
        stamp `next_earnings_stamp`, revenue-breakdown's wrapper and the
        earnings card) reads `epsActual` / `eps` / `revenueActual`
        (`_earnings_common.has_reported_actual`).

        ``raise_errors``: by default a failure (429, 5xx, a non-list body) degrades to
        ``[]``, which is indistinguishable from "this ticker has no announcements".
        All six callers pass True. ``earnings_service`` and ``revenue_breakdown_service``
        mark a failed fetch DEGRADED; ``health_check_service``, ``profit_power_service``
        and ``signal_of_confidence_service`` use the calendar only for their cache row's
        next-earnings stamp, so a failure there becomes ``_earnings_common.CALENDAR_UNKNOWN``
        and that build is served from memory but never persisted for 24h with no
        report-day bound. ``tests/test_financials_calendar_failure_not_persisted.py`` pins
        the flag on every call in those five services. The sixth, the report collector
        (``agents/ticker_report_data_collector.py``, the price-action section's earnings
        context), settles a failure as an ``EmptyAfterFailure`` and marks a transient one
        degraded so the collection stays out of the shared caches
        (``test_ticker_report_collector_math.py``).
        """
        symbol = ticker.upper()
        try:
            data = await self._make_request(
                "earnings", params={"symbol": symbol}
            )
        except Exception as e:
            if raise_errors:
                raise
            logger.warning(f"earnings (per-symbol) failed for {symbol}: {e}")
            return []
        if not isinstance(data, list):
            logger.warning(
                "earnings (per-symbol) for %s: expected a list, got %s",
                symbol, type(data).__name__,
            )
            if raise_errors:
                raise FMPException(
                    f"earnings (per-symbol) for {symbol}: non-list body "
                    f"({type(data).__name__})"
                )
            return []
        normalized: List[Dict[str, Any]] = []
        for row in data:
            if not isinstance(row, dict):
                continue
            # Map new field names to legacy names. Keep originals too
            # so any caller that's already on the new schema works.
            if "eps" not in row and "epsActual" in row:
                row["eps"] = row.get("epsActual")
            if "revenue" not in row and "revenueActual" in row:
                row["revenue"] = row.get("revenueActual")
            normalized.append(row)
        return normalized

    async def get_earning_call_transcript(
        self, ticker: str, year: Optional[int] = None, quarter: Optional[int] = None,
    ) -> str:
        """Return the most recent earnings-call transcript text for a ticker.

        FMP exposes the transcript at `/earning_call_transcript`. The
        `year` and `quarter` params are required by the v3 endpoint, so
        when they're not supplied we list available transcripts via
        `earning-call-transcript-list` (newer endpoint) and pick the
        latest. Returns "" on any failure — the caller treats that as
        "transcript unavailable" and falls back to AI-without-transcript.

        Used by:
          - Stage A AI for TAM extraction (PR 3)
          - Stage B guidance/quote extraction (PR 6)
        """
        symbol = ticker.upper()
        # Resolve latest year/quarter when not provided.
        #
        # FMP renamed both endpoints in 2026 (underscores → dashes) and
        # changed the list endpoint's identifying field from `year` to
        # `fiscalYear`. The legacy `earning-call-transcript-list` and
        # `earning_call_transcript` paths now return HTTP 404. We accept
        # both `year` and `fiscalYear` from the listing rows just in case
        # the response shape shifts again.
        if year is None or quarter is None:
            try:
                listing = await self._make_request(
                    "earning-call-transcript-dates", params={"symbol": symbol}
                )
                if isinstance(listing, list) and listing:
                    # Newest first by (fiscalYear desc, quarter desc).
                    def _yr(row: Dict[str, Any]) -> int:
                        return int(row.get("fiscalYear") or row.get("year") or 0)
                    listing.sort(
                        key=lambda x: (_yr(x), int(x.get("quarter") or 0)),
                        reverse=True,
                    )
                    head = listing[0]
                    year = _yr(head)
                    quarter = int(head.get("quarter") or 0)
            except FMPNotEntitledException as e:
                # `earning-call-transcript-dates` is the "Earnings Call Transcripts" package,
                # not on the Order Form: `_raise_if_not_entitled` refuses it before any HTTP
                # call. A permanent, by-design condition is not a WARNING per cold
                # collection (five symbols × every pre-warm cycle in prod).
                logger.debug("earning-call-transcript-dates skipped for %s: %s", symbol, e)
                return ""
            except Exception as e:
                logger.warning(
                    f"earning-call-transcript-dates failed for {symbol}: {e}"
                )
                return ""
            if not year or not quarter:
                return ""
        try:
            data = await self._make_request(
                "earning-call-transcript",
                params={"symbol": symbol, "year": year, "quarter": quarter},
            )
            if isinstance(data, list) and data:
                # FMP returns [{symbol, quarter, year, date, content}, ...]
                content = data[0].get("content") or ""
                return content if isinstance(content, str) else ""
            if isinstance(data, dict):
                content = data.get("content") or ""
                return content if isinstance(content, str) else ""
        except Exception as e:
            logger.warning(
                f"earning-call-transcript failed for {symbol} "
                f"({year}Q{quarter}): {e}"
            )
        return ""

    async def get_historical_earnings_dates(
        self, ticker: str, raise_errors: bool = False
    ) -> List[str]:
        """Return list of earnings report dates (yyyy-MM-dd) for a specific ticker.

        Uses `/stable/earnings?symbol=X`, which returns BOTH past and
        upcoming earnings rows in a single response. Previously this
        method made two FMP calls (`historical/earning_calendar/{X}`
        + `earning_calendar?symbol=X`) — both of those paths were
        renamed in FMP's 2026 migration to `/stable` and now 404.

        ``raise_errors``: by default a failure (429, 5xx, a non-list body) degrades to
        ``[]``, which is indistinguishable from "this ticker has no earnings". The chart's
        ``/chart-events`` route passes True: its old default answered 200 with no dates, and
        the app cached that for 24 h, so a single rate-limit blip erased the E markers for
        the rest of the day (2026-12-21 chart deep check).

        Every date is normalised to ``yyyy-MM-dd`` (a stamped ``"2026-08-28 00:00:00"`` would
        sort after the day's own bar on the app, which compares strings) and must parse as a
        calendar date; duplicates collapse after the normalisation.
        """
        symbol = ticker.upper()
        try:
            data = await self._make_request(
                "earnings", params={"symbol": symbol}
            )
        except Exception as e:
            if raise_errors:
                raise
            logger.warning(f"earnings (per-symbol) failed for {symbol}: {type(e).__name__}: {e}")
            return []

        if not isinstance(data, list):
            logger.warning(
                "earnings dates for %s: expected a list, got %s", symbol, type(data).__name__,
            )
            if raise_errors:
                raise FMPException(
                    f"earnings dates for {symbol}: non-list body ({type(data).__name__})"
                )
            return []

        all_dates: set = set()
        for item in data:
            if not isinstance(item, dict):
                continue
            d = item.get("date")
            if not isinstance(d, str) or len(d) < 10:
                continue
            # Endpoint already filters by symbol, but double-check
            # in case FMP returns a noisy mixed set during plan
            # downgrades.
            if str(item.get("symbol", "") or "").upper() not in ("", symbol):
                continue
            day = d[:10]
            try:
                date.fromisoformat(day)
            except ValueError:
                continue
            all_dates.add(day)

        dates = sorted(all_dates, reverse=True)
        logger.info(f"Total earnings dates for {symbol}: {len(dates)}")
        return dates

    # ── Sector & market data ────────────────────────────────────────

    # Sector ETF tickers for fallback sector performance computation
    _SECTOR_ETFS: Dict[str, str] = {
        "Technology": "XLK",
        "Healthcare": "XLV",
        "Financial Services": "XLF",
        "Consumer Cyclical": "XLY",
        "Communication Services": "XLC",
        "Industrials": "XLI",
        "Consumer Defensive": "XLP",
        "Energy": "XLE",
        "Real Estate": "XLRE",
        "Utilities": "XLU",
        "Basic Materials": "XLB",
    }

    async def _latest_perf_snapshot(
        self, endpoint: str, max_lookback: int = 6
    ) -> List[Dict[str, Any]]:
        """Fetch a ``*-performance-snapshot`` for the latest available trading day.

        FMP changed these endpoints in two ways that broke the old param-less
        calls:
          1. ``date`` is now REQUIRED — a call without it 400s with
             ``"Invalid or missing query parameter - date"``.
          2. The value field was renamed ``changesPercentage`` → ``averageChange``.
        And a non-trading ``date`` (weekend/holiday) returns ``[]`` rather than
        the prior session. So walk back from today (UTC) to the most recent date
        that returns rows, then alias ``averageChange`` → ``changesPercentage``
        (the key downstream consumers read). Returns ``[]`` if nothing is found
        within ``max_lookback`` days — callers keep their existing fallbacks.
        """
        from datetime import timedelta

        today = datetime.now(timezone.utc).date()
        for i in range(max_lookback):
            d = (today - timedelta(days=i)).isoformat()
            data = await self._make_request(endpoint, params={"date": d})
            if isinstance(data, list) and data:
                for row in data:
                    if (
                        isinstance(row, dict)
                        and "averageChange" in row
                        and "changesPercentage" not in row
                    ):
                        row["changesPercentage"] = row["averageChange"]
                return data
        return []

    async def get_sector_performance(self) -> List[Dict[str, Any]]:
        """
        Get the latest trading day's sector performance percentages.

        Returns list of dicts with keys like:
          {"sector": "Technology", "changesPercentage": 2.13, ...}

        Falls back to sector ETF quotes if the snapshot is unavailable.
        """
        # Primary: FMP's dated sector snapshot (see _latest_perf_snapshot for the
        # date-required + field-rename migration). Passing no `date` previously
        # 400'd on every call, silently forcing the ETF fallback below.
        try:
            data = await self._latest_perf_snapshot("sector-performance-snapshot")
            if data:
                return data
        except Exception as e:
            logger.warning(f"Sector performance snapshot failed: {e}")

        # Fallback: compute from sector ETF quotes (approximate; also carries a
        # 1Y figure the snapshot lacks). The old `sectors-performance` endpoint
        # was removed by FMP (now 404) and is intentionally no longer tried.
        logger.info("Sector snapshot unavailable, using ETF fallback")
        return await self._sector_perf_from_etfs()

    async def _sector_perf_from_etfs(self) -> List[Dict[str, Any]]:
        """Compute sector performance (daily + 1Y) from sector ETF data."""
        try:
            import asyncio as _asyncio
            from datetime import datetime, timedelta
            etf_to_sector = {v: k for k, v in self._SECTOR_ETFS.items()}

            one_year_start = (datetime.utcnow() - timedelta(days=370)).strftime("%Y-%m-%d")
            one_year_end = (datetime.utcnow() - timedelta(days=360)).strftime("%Y-%m-%d")

            # The 11 sector-ETF QUOTES come from a single `batch-quote` request; only the
            # 1-year-ago history is genuinely per-symbol. Was 11 quote calls + 11 history
            # calls; now 1 + 11.
            try:
                _rows = await self.get_batch_quotes_bulk(list(self._SECTOR_ETFS.values()))
            except Exception:
                _rows = []
            _quote_by_symbol = {
                str(r.get("symbol", "")).upper(): r
                for r in (_rows or [])
                if isinstance(r, dict) and r.get("symbol")
            }

            async def _fetch_one(symbol: str):
                try:
                    quote = _quote_by_symbol.get(symbol.upper())
                    if quote is None:
                        # Missing from the batch — fall back so one absent row cannot
                        # drop a whole sector from the performance table.
                        quote = await self.get_stock_price_quote(symbol)
                    # Fetch prices around 1 year ago (10-day window for market holidays)
                    hist = await self.get_historical_prices(
                        symbol, from_date=one_year_start, to_date=one_year_end,
                    )
                    return quote, hist
                except Exception:
                    return None, None

            results = await _asyncio.gather(
                *[_fetch_one(etf) for etf in self._SECTOR_ETFS.values()]
            )
            output = []
            for quote, hist in results:
                if not quote or not isinstance(quote, dict):
                    continue
                sector = etf_to_sector.get(quote.get("symbol"))
                if not sector:
                    continue
                daily_pct = quote.get("changePercentage") or quote.get("changesPercentage") or 0.0
                # Compute 1Y return
                one_year_pct = 0.0
                current_price = quote.get("price", 0)
                # The 1Y anchor is the OLDEST close in the ~10-day window fetched around
                # this date, and the raw FMP response is NEWEST-first — so the old
                # `hist_list[0].get("close") or hist_list[-1].get("close")` read the
                # newest row of that window first, i.e. the wrong end of an
                # order-dependent list. `series_from_rows` sorts by date, so the anchor
                # is the oldest point no matter which order FMP hands back.
                from app.services.price_window import series_from_rows

                series = series_from_rows(hist)
                if series and current_price:
                    old_price = series[0][1]
                    if old_price > 0:
                        one_year_pct = round(((current_price - old_price) / old_price) * 100, 2)
                output.append({
                    "sector": sector,
                    "changesPercentage": round(float(daily_pct), 2),
                    "oneYearPerformance": one_year_pct,
                })
            return output
        except Exception as e:
            logger.warning(f"Sector ETF fallback failed: {e}")
            return []

    async def get_industry_performance(self) -> List[Dict[str, Any]]:
        """
        Get the latest trading day's industry-level performance snapshot.

        Returns list of dicts with keys like:
          {"industry": "Consumer Electronics", "changesPercentage": 1.5,
           "averageChange": 1.5, "exchange": "NASDAQ", "date": "2026-07-03"}

        NOTE: FMP's snapshot no longer includes a ``sector`` field (the param-less
        call also 400'd on every request — see _latest_perf_snapshot). Callers
        that rank an industry *within its sector* therefore need a separate
        industry→sector map; ranking off this response alone will not match.
        """
        try:
            return await self._latest_perf_snapshot("industry-performance-snapshot")
        except Exception as e:
            logger.warning(f"Industry performance snapshot failed: {e}")
            return []

    async def get_sp500_constituents(self) -> List[Dict[str, Any]]:
        """Get S&P 500 constituent list with symbol, name, sector, subSector."""
        try:
            data = await self._make_request("sp500-constituent")
            return data if isinstance(data, list) else []
        except Exception as e:
            logger.warning(f"S&P 500 constituents fetch failed: {e}")
            return []

    # ── Market movers (market-wide, single cheap calls) ──────────────
    # All three return a flat list ranked by FMP; fields:
    #   symbol, name, price, change, changesPercentage, exchange
    # (most-actives is ranked by volume but does NOT expose the volume value).
    # Non-critical → return [] on failure so the caller degrades gracefully.

    async def get_biggest_gainers(self) -> List[Dict[str, Any]]:
        """Market's biggest % gainers today (ranked desc by % change)."""
        try:
            data = await self._make_request("biggest-gainers")
            return data if isinstance(data, list) else []
        except Exception as e:
            logger.warning(f"Biggest gainers fetch failed: {e}")
            return []

    async def get_biggest_losers(self) -> List[Dict[str, Any]]:
        """Market's biggest % losers today (ranked desc by magnitude of decline)."""
        try:
            data = await self._make_request("biggest-losers")
            return data if isinstance(data, list) else []
        except Exception as e:
            logger.warning(f"Biggest losers fetch failed: {e}")
            return []

    async def get_most_actives(self) -> List[Dict[str, Any]]:
        """Most actively traded stocks today (ranked by raw volume)."""
        try:
            data = await self._make_request("most-actives")
            return data if isinstance(data, list) else []
        except Exception as e:
            logger.warning(f"Most actives fetch failed: {e}")
            return []

    async def get_index_constituents(self, symbol: str) -> List[Dict[str, Any]]:
        """Get constituent list for a given index symbol."""
        endpoint = INDEX_CONSTITUENT_PATHS.get(symbol.upper())
        if not endpoint:
            return []
        try:
            data = await self._make_request(endpoint)
            return data if isinstance(data, list) else []
        except Exception as e:
            logger.warning(f"Index constituents fetch failed for {symbol}: {e}")
            return []

    async def get_stock_news(
        self,
        ticker: Optional[str] = None,
        limit: int = 10,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        page: int = 0,
    ) -> List[Dict[str, Any]]:
        """
        Get news for one or more SYMBOLS from FMP (stable API: news/stock).

        WARNING: passing ``ticker=None`` does NOT return general market news.
        An earlier version of this docstring claimed it did; verified against the
        live API, omitting ``symbols`` makes FMP fall back to a single default
        symbol (AAPL), so the caller silently gets an all-Apple feed. For genuine
        market-wide news use :meth:`get_general_news`.

        Args:
            ticker: Stock/index symbol, or a comma-separated list of them.
            limit: Max articles to return (FMP supports up to 1000).
            from_date: Start date in YYYY-MM-DD format.
            to_date: End date in YYYY-MM-DD format.
            page: Page number for pagination (0-based).

        Returns:
            List of news article dicts with keys: symbol, publishedDate,
            publisher, title, image, site, text, url.
        """
        params: Dict[str, Any] = {"limit": limit, "page": page}
        if ticker:
            params["symbols"] = ticker.upper()
        if from_date:
            params["from"] = from_date
        if to_date:
            params["to"] = to_date

        try:
            return await self._make_request("news/stock", params=params)
        except (FMPRateLimitException, FMPAuthException):
            # Do NOT degrade these to []. Swallowing them made a quota
            # exhaustion indistinguishable from "this ticker has no news":
            # the news endpoints returned an empty feed and FMP_RATE_LIMITED
            # could never reach the user (invariant #3). The service layer
            # catches these and maps them to a structured error response.
            raise
        except Exception as e:
            logger.warning(
                "Stock news request failed (symbols=%s): %s: %s",
                params.get("symbols", "<market>"), type(e).__name__, redact_secrets(e),
            )
            return EmptyAfterFailure(f"{type(e).__name__}: {e}")

    async def get_general_news(
        self, limit: int = 50, page: int = 0
    ) -> List[Dict[str, Any]]:
        """Broad market / macro news, not tied to any one symbol.

        FMP stable endpoint: ``news/general-latest``. Rows carry ``symbol: null``
        and cover the market-wide narrative (Fed, macro data, sector rotation,
        strategist commentary) rather than single-name coverage.

        This is the correct source for a "Market" feed — ``news/stock`` without
        a ``symbols`` param returns AAPL, not general news.

        Returns the same row shape as :meth:`get_stock_news`
        (symbol / publishedDate / publisher / site / title / image / url / text).
        """
        try:
            data = await self._make_request(
                "news/general-latest", params={"limit": limit, "page": page}
            )
            return data if isinstance(data, list) else []
        except (FMPRateLimitException, FMPAuthException):
            raise  # quota must not masquerade as "no news"
        except Exception as e:
            logger.warning(
                "General news request failed: %s: %s", type(e).__name__, e
            )
            return EmptyAfterFailure(type(e).__name__)

    async def get_crypto_news(
        self,
        ticker: Optional[str] = None,
        limit: int = 10,
        page: int = 0,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Get crypto news from FMP (stable API: news/crypto).

        Uses the dedicated crypto news endpoint which properly filters
        by crypto symbols (BTCUSD, ETHUSD, etc.).

        `from_date` / `to_date` (YYYY-MM-DD) window the feed exactly as they do on
        `get_stock_news` — measured 2026-09-21: a 7-day window on ETHUSD pages 250 + 51
        rows and then empty, while an un-windowed call returns the newest 250 whatever
        their age. FMP caps a page at 250 rows (`limit=1000` comes back as 250).
        """
        params: Dict[str, Any] = {"limit": limit, "page": page}
        if ticker:
            params["symbols"] = ticker.upper()
        if from_date:
            params["from"] = from_date
        if to_date:
            params["to"] = to_date

        try:
            return await self._make_request("news/crypto", params=params)
        except (FMPRateLimitException, FMPAuthException):
            raise  # see get_stock_news — quota must not masquerade as "no news"
        except Exception as e:
            logger.warning(
                "Crypto news request failed (symbols=%s): %s: %s",
                params.get("symbols", "<all>"), type(e).__name__, redact_secrets(e),
            )
            return EmptyAfterFailure(f"{type(e).__name__}: {e}")

    async def get_social_sentiment(
        self, ticker: str, max_pages: int = 10
    ) -> List[Dict[str, Any]]:
        """
        Get social sentiment data (StockTwits / Twitter posts, comments, sentiment).

        FMP stable endpoint: social-sentiments/change?symbol=AAPL&page=N
        Returns hourly data. Paginates through up to ``max_pages`` pages
        (~100 records per page) to capture a full 14-day window.
        Returns partial data on error instead of empty list.
        """
        all_data: List[Dict[str, Any]] = []
        try:
            for page in range(max_pages):
                data = await self._make_request(
                    "social-sentiments/change",
                    params={"symbol": ticker.upper(), "page": page},
                )
                if not isinstance(data, list) or not data:
                    break
                all_data.extend(data)
                if len(data) < 100:
                    break  # Partial page = end of data
            return all_data
        except Exception as e:
            logger.warning(f"Social sentiment request failed for {ticker}: {e}")
            return all_data

    async def get_social_sentiment_historical(
        self, ticker: str, limit: int = 500
    ) -> List[Dict[str, Any]]:
        """
        Get historical daily-aggregated social sentiment data.

        FMP stable endpoint: social-sentiments/historical
        Returns daily data with stocktwitsSentiment, twitterSentiment,
        stocktwitsPosts, twitterPosts, etc.
        Supplements the hourly social-sentiments/change endpoint.
        """
        try:
            data = await self._make_request(
                "social-sentiments/historical",
                params={"symbol": ticker.upper(), "limit": limit},
            )
            return data if isinstance(data, list) else []
        except Exception as e:
            logger.warning(
                f"Historical social sentiment failed for {ticker}: {e}"
            )
            return []

    async def get_news_sentiments_rss(
        self, ticker: str, limit: int = 200
    ) -> List[Dict[str, Any]]:
        """
        Get news articles with FMP-computed sentiment scores.

        FMP stable endpoint: stock-news-sentiments-rss-feed
        Returns articles with 'sentimentScore' (float, -1 to 1)
        and 'sentiment' (Bullish/Bearish/Neutral) fields that
        the regular news/stock endpoint does NOT reliably include.
        """
        try:
            data = await self._make_request(
                "stock-news-sentiments-rss-feed",
                params={"tickers": ticker.upper(), "limit": limit},
            )
            return data if isinstance(data, list) else []
        except Exception as e:
            logger.warning(f"News sentiments RSS failed for {ticker}: {e}")
            return []

    # ── ETF-specific endpoints ───────────────────────────────────────

    async def get_etf_info(self, ticker: str) -> Dict[str, Any]:
        """
        Get ETF-specific info (expense ratio, AUM, holdings count, etc.).

        Stable API uses slash-separated path: etf/info (not etf-info).
        """
        try:
            data = await self._make_request(
                "etf/info", params={"symbol": ticker.upper()}
            )
            if isinstance(data, list) and data:
                return data[0]
            return data if isinstance(data, dict) else {}
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 404):
                logger.warning(
                    f"ETF info endpoint unavailable for {ticker}"
                )
                return {}
            raise

    async def get_etf_holders(
        self, ticker: str, limit: int = 20
    ) -> List[Dict[str, Any]]:
        """Get ETF top holdings with weights. Stable path: etf/holdings."""
        try:
            data = await self._make_request(
                "etf/holdings", params={"symbol": ticker.upper()}
            )
            if isinstance(data, list):
                return data[:limit]
            return []
        except Exception as e:
            logger.warning(f"ETF holders request failed for {ticker}: {e}")
            return []

    async def get_etf_holdings_strict(self, ticker: str) -> List[Dict[str, Any]]:
        """EVERY holding of an ETF (`etf/holdings`), raising on failure.

        `get_etf_holders` above swallows every error to `[]` and truncates to 20 rows, which
        is right for a display card and wrong for the monthly theme rotation: there a lost
        response would read as "this fund holds nothing" and silently change which stocks
        belong in a theme. Typed FMP errors propagate; a non-list body raises
        `FMPUnavailableException`. An empty list is returned as-is — the caller decides
        whether an ETF with no holdings is plausible.
        """
        data = await self._make_request("etf/holdings", params={"symbol": ticker.upper()})
        if not isinstance(data, list):
            raise FMPUnavailableException(
                f"etf/holdings for {ticker.upper()} returned {type(data).__name__}, not a list"
            )
        return data

    async def get_etf_sector_weightings(
        self, ticker: str
    ) -> List[Dict[str, Any]]:
        """Get ETF sector weightings. Stable path: etf/sector-weightings."""
        try:
            data = await self._make_request(
                "etf/sector-weightings", params={"symbol": ticker.upper()}
            )
            return data if isinstance(data, list) else []
        except Exception as e:
            logger.warning(f"ETF sector weightings failed for {ticker}: {e}")
            return []

    async def get_dividend_history(
        self, ticker: str, limit: int = 20
    ) -> List[Dict[str, Any]]:
        """Get dividend payment history for a stock/ETF.

        Uses the stable ``dividends`` endpoint (the legacy ``stock-dividend``
        path was removed after August 2025).
        """
        try:
            data = await self._make_request(
                "dividends", params={"symbol": ticker.upper()}
            )
            if isinstance(data, dict):
                historical = data.get("historical", [])
                return historical[:limit]
            if isinstance(data, list):
                return data[:limit]
            return []
        except Exception as e:
            logger.warning(f"Dividend history failed for {ticker}: {type(e).__name__}: {redact_secrets(e)}")
            return []

    # ── Batch / crypto helpers ───────────────────────────────────────

    # Max symbols per `batch-quote` request. FMP accepts long lists but a
    # very long query string risks a 414 / upstream truncation, so we chunk.
    _BATCH_QUOTE_CHUNK = 300
    # Bound on the legacy per-symbol fan-out. Unbounded gather over a 500-name
    # watchlist opened 500 concurrent sockets against a 20-connection pool
    # (`_get_client()` limits), starving every other FMP caller.
    _QUOTE_FANOUT_LIMIT = 10

    async def get_batch_quotes_bulk(
        self, symbols: List[str]
    ) -> List[Dict[str, Any]]:
        """Get quotes for many symbols using the stable ``batch-quote`` endpoint.

        Unlike ``/quote`` (one symbol per call), ``/stable/batch-quote`` DOES
        accept a comma-separated ``symbols`` list and returns one row per
        symbol in a single request — verified live: 4 symbols requested,
        4 returned. Index symbols (e.g. ``^GSPC``) ride along for free.

        Each row carries: symbol, name, price, change, changePercentage, open,
        previousClose, dayHigh, dayLow, yearHigh, yearLow, volume, marketCap,
        priceAvg50, priceAvg200, exchange, timestamp.

        VERIFIED 2026-08-21 against live FMP: that field set is **identical** to
        ``/stable/quote`` — same 17 keys, same values — across AAPL, SPY, ^GSPC,
        BTCUSD, GCUSD and BRK-B. An earlier note here claimed `batch-quote` omitted
        eps / pe / sharesOutstanding / beta / avgVolume / dividendYield; it does not,
        and neither does ``/stable/quote`` (those fields are absent from BOTH on
        /stable). That wrong note is why a `get_batch_quotes` fan-out existed
        alongside this method and why the Home dashboard was issuing ~203 individual
        quote requests on a cold build. There is no field-set reason to prefer a
        per-symbol loop; this is a drop-in replacement.

        Use this for ANY multi-symbol quote need. The former `get_batch_quotes`,
        which fanned out to N individual ``/quote`` calls despite its name, has been
        removed so the trap cannot be picked up again.

        Historically the guidance was to prefer this for any list longer than a
        couple of symbols — it turns N HTTP calls into ``ceil(N/300)``.

        Returns whatever chunks succeeded; a failed chunk is logged and
        skipped rather than failing the whole batch (callers treat a missing
        symbol as "no quote", which every one of them already handles).
        """
        if not symbols:
            return []

        # De-dup while preserving order — a repeated symbol wastes query budget
        # and yields a duplicate row the caller would have to collapse anyway.
        uniq = list(dict.fromkeys(s.strip().upper() for s in symbols if s and s.strip()))
        if not uniq:
            return []

        chunks = [
            uniq[i : i + self._BATCH_QUOTE_CHUNK]
            for i in range(0, len(uniq), self._BATCH_QUOTE_CHUNK)
        ]

        async def _fetch_chunk(chunk: List[str]) -> List[Dict[str, Any]]:
            try:
                data = await self._make_request(
                    "batch-quote", params={"symbols": ",".join(chunk)}
                )
                return data if isinstance(data, list) else []
            except Exception as e:
                logger.warning(
                    "Batch quote chunk failed (%d symbols, first=%s): %s: %s",
                    len(chunk), chunk[0], type(e).__name__, e,
                )
                return []

        results = await asyncio.gather(
            *[_fetch_chunk(c) for c in chunks], return_exceptions=True
        )

        out: List[Dict[str, Any]] = []
        for r in results:
            if isinstance(r, BaseException):
                logger.warning("Batch quote chunk raised: %s: %s", type(r).__name__, r)
                continue
            out.extend(r)

        if len(out) < len(uniq):
            logger.info(
                "Batch quote returned %d/%d symbols (missing symbols are "
                "delisted, unsupported, or came back empty)",
                len(out), len(uniq),
            )
        return out

    # ── Search ──────────────────────────────────────────────────────

    async def search_stocks(
        self,
        query: str,
        limit: int = 10,
        counts_as_symbol_match: Optional[Callable[[Dict[str, Any]], bool]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Search for stocks by name or ticker.

        Uses the stable search-symbol endpoint.  Falls back to
        search-name if the first call returns no results (handles
        cases where the user types a company name instead of a ticker).

        ``counts_as_symbol_match`` is the CALLER's rule for which rows may count as a
        ticker hit (see `_has_symbol_prefix_match`); None keeps every row eligible.
        """
        symbol_hits = await self._make_request(
            "search-symbol",
            params={"query": query, "limit": limit},
        )
        symbol_hits = symbol_hits if isinstance(symbol_hits, list) else []

        if self._has_symbol_prefix_match(query, symbol_hits, counts_as_symbol_match):
            return symbol_hits

        # No real ticker match, so this is a NAME query. Merge both sources rather than
        # returning whichever fired, because `search-symbol` may still hold a legitimate
        # (if weak) hit — and name results are the relevant ones, so they rank first.
        try:
            name_hits = await self._make_request(
                "search-name",
                params={"query": query, "limit": limit},
            )
            name_hits = name_hits if isinstance(name_hits, list) else []
        except Exception as e:
            # Degrade to the weak matches rather than failing the whole search.
            logger.warning(
                "search-name failed for %r: %s: %s — returning %d symbol match(es)",
                query, type(e).__name__, e, len(symbol_hits),
            )
            return symbol_hits

        merged: List[Dict[str, Any]] = []
        seen: set = set()
        for row in [*name_hits, *symbol_hits]:
            sym = (row.get("symbol") or "").upper()
            if not sym or sym in seen:
                continue
            seen.add(sym)
            merged.append(row)
        return merged[:limit]

    @staticmethod
    def _has_symbol_prefix_match(
        query: str,
        rows: List[Dict[str, Any]],
        counts_as_symbol_match: Optional[Callable[[Dict[str, Any]], bool]] = None,
    ) -> bool:
        """Did `search-symbol` actually match a TICKER, or just a substring of one?

        ⚠️ This predicate is the whole fix for a live bug: `search-symbol` matches
        anywhere in the symbol, not just at the start. Searching "Coca" returned exactly
        one row — the crypto `PACOCAUSD` ("Pacoca USD") — and the old code's `if results:`
        was truthy on it, so the `search-name` fallback never ran and **Coca-Cola was
        unfindable by name**. Verified live before the fix.

        A genuine ticker match starts with what the user typed. Anything else means they
        were typing a company name, so the name search has to run.

        ⚠️ A prefix hit the caller will DISCARD must not count either (2026-09-25):
        "sirius" came back as only `SIRIUSUSD` (a crypto the endpoint drops), and
        "micro" / "bank" / "3m" as only foreign `.BK` / `.L` / `.AX` rows, so the name
        search never ran and Sirius XM, Microsoft and Micron were unfindable — zero US
        results. ``counts_as_symbol_match`` lets the caller say which rows it keeps; the
        decision stays with the caller.
        """
        q = (query or "").strip().upper()
        if not q:
            return False
        return any(
            str(row.get("symbol") or "").upper().startswith(q)
            and (counts_as_symbol_match is None or counts_as_symbol_match(row))
            for row in rows
            if isinstance(row, dict)
        )

    async def get_actively_trading_list(self) -> List[Dict[str, Any]]:
        """Every actively trading symbol, all exchanges: ``[{"symbol", "name"}]``.

        One call, ~70k rows (1.2 MB gzip, ~0.8 s; measured 2026-09-25). No exchange or
        type field. Agreed 14/14 with ``profile.isActivelyTrading``, which is why it is the
        liveness source for search. Raises ``FMPUnavailableException`` on a non-list body
        rather than returning ``[]``: an empty whitelist would hide every listing, so a
        failure must stay distinguishable from an answer.
        """
        data = await self._make_request("actively-trading-list")
        if not isinstance(data, list):
            raise FMPUnavailableException(
                f"actively-trading-list returned {type(data).__name__}, not a list"
            )
        return data

    async def get_delisted_companies(self, page: int = 0, limit: int = 100) -> List[Dict[str, Any]]:
        """One page of FMP's delisted-companies list:
        ``[{"symbol", "companyName", "exchange", "ipoDate", "delistedDate"}]``.

        Newest ``delistedDate`` first, FUTURE-dated (scheduled) rows included, and it holds
        exchange MOVES as well as delistings (ET / DDS / USAC / TCBI, NYSE → TXSE on
        2026-10-05). FMP caps a page at 100 rows, so ``limit`` is clamped to 1..100.

        Thin by design: paging, parsing and every rule live in
        ``services/listing_status_service.py``. Raises ``ValueError`` on a negative or
        non-int page (no call is made), typed FMP exceptions on failure, and
        ``FMPUnavailableException`` on a non-list body — a failure must never read as an
        empty page ("not delisted").
        """
        if isinstance(page, bool) or not isinstance(page, int) or page < 0:
            raise ValueError(f"page must be a non-negative int, got {page!r}")
        try:
            size = int(limit)
        except (TypeError, ValueError):
            size = 100
        params = {"page": page, "limit": max(1, min(size, 100))}
        data = await self._make_request("delisted-companies", params=params)
        if not isinstance(data, list):
            raise FMPUnavailableException(
                f"delisted-companies page {page} returned {type(data).__name__}, not a list"
            )
        return data

    async def search_isin(self, isin: str) -> List[Dict[str, Any]]:
        """Securities for an ISIN (``search-isin``): ``[{"symbol", "name", "isin", ...}]``.

        One ISIN can return SEVERAL rows (NL0009805522 -> NBIS and the stale YNDX), so the
        caller must choose; ``[]`` means FMP has no mapping. Raises ``ValueError`` on a
        malformed ISIN (no call is made), typed FMP exceptions on failure, and
        ``FMPUnavailableException`` on a non-list body — a failure must never read as
        "no match".
        """
        norm = isin.strip().upper() if isinstance(isin, str) else ""
        if not re.fullmatch(r"[A-Z]{2}[0-9A-Z]{9}[0-9]", norm):
            raise ValueError(f"not an ISIN: {isin!r}")
        data = await self._make_request("search-isin", params={"isin": norm})
        if not isinstance(data, list):
            raise FMPUnavailableException(
                f"search-isin {norm} returned {type(data).__name__}, not a list"
            )
        return data

    async def search_cusip(self, cusip: str) -> List[Dict[str, Any]]:
        """Securities for a CUSIP or CINS (``search-cusip``): ``[{"symbol", "companyName",
        "cusip", ...}]``.

        The route for a CINS number (a foreign issuer's CUSIP, first character a letter),
        which has no ``US`` ISIN. Same contract as :meth:`search_isin`: several rows are
        possible, ``ValueError`` on a malformed CUSIP, typed exceptions on failure.
        """
        norm = cusip.strip().upper() if isinstance(cusip, str) else ""
        if not re.fullmatch(r"[0-9A-Z]{9}", norm):
            raise ValueError(f"not a CUSIP: {cusip!r}")
        data = await self._make_request("search-cusip", params={"cusip": norm})
        if not isinstance(data, list):
            raise FMPUnavailableException(
                f"search-cusip {norm} returned {type(data).__name__}, not a list"
            )
        return data

    async def get_stock_splits(self, ticker: str) -> List[Dict[str, Any]]:
        """Stock split history for a symbol (stable ``/splits``).

        Used to normalize 13F share-count changes across splits: FMP reports
        raw (unadjusted) historical 13F counts, so a split quarter's raw change
        is dominated by the split (e.g. NVDA Q2'24 = +14.2B from the 10:1).
        Rows carry ``date`` + ``numerator`` / ``denominator``. Returns [] on
        failure (caller treats as "no splits").
        """
        try:
            data = await self._make_request(
                "splits", params={"symbol": ticker.upper()}
            )
            return data if isinstance(data, list) else []
        except Exception as e:
            logger.warning(f"Splits fetch failed for {ticker}: {e}")
            return []

    # ── SEC filings (may require higher-tier subscription) ──────────

    async def get_sec_filings(
        self,
        ticker: str,
        filing_type: Optional[str] = None,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """
        Get SEC filings (10-K, 10-Q, etc.).

        NOTE: This endpoint may not be available on all FMP plans.
        """
        params: Dict[str, Any] = {"symbol": ticker.upper(), "limit": limit}
        if filing_type:
            params["type"] = filing_type

        try:
            return await self._make_request("sec_filings", params=params)
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 404):
                logger.warning(
                    "SEC filings endpoint unavailable (may require higher plan)"
                )
                return []
            raise

    # ── 13F Institutional ownership ─────────────────────────────────

    async def get_institutional_filing_dates(
        self, cik: str, *, strict: bool = False
    ) -> List[Dict[str, Any]]:
        """Get available 13F filing dates for a CIK.

        ``strict=False`` (the whale default) swallows every error to ``[]`` — which is
        byte-identical to "this CIK files no 13F". ``strict=True`` re-raises the typed FMP
        exception instead and raises ``FMPUnavailableException`` on a non-list body, so a
        caller that WRITES (the Trillion-Dollar Club builder) can tell an outage from a
        non-filer.
        """
        try:
            data = await self._make_request(
                "institutional-ownership/dates",
                params={"cik": cik},
            )
        except Exception as e:
            if strict:
                raise
            logger.warning(f"13F filing dates failed for CIK {cik}: {e}")
            return []
        if strict and not isinstance(data, list):
            raise FMPUnavailableException(
                f"institutional-ownership/dates for CIK {cik} returned "
                f"{type(data).__name__}, not a list"
            )
        return data

    async def get_institutional_holdings(
        self, cik: str, year: int, quarter: int, *, strict: bool = False
    ) -> List[Dict[str, Any]]:
        """Get raw 13F holdings for a specific CIK/quarter.

        ``strict=True`` re-raises instead of returning ``[]`` (and raises
        ``FMPUnavailableException`` on a non-list body): an empty extract for a quarter
        ``dates`` lists is then distinguishable from a failed fetch. See
        :meth:`get_institutional_filing_dates`.
        """
        try:
            data = await self._make_request(
                "institutional-ownership/extract",
                params={"cik": cik, "year": year, "quarter": quarter},
            )
        except Exception as e:
            if strict:
                raise
            logger.warning(
                f"13F holdings failed for CIK {cik} {year}Q{quarter}: {e}"
            )
            return []
        if strict and not isinstance(data, list):
            raise FMPUnavailableException(
                f"institutional-ownership/extract for CIK {cik} {year}Q{quarter} returned "
                f"{type(data).__name__}, not a list"
            )
        return data

    async def get_institutional_industry_breakdown(
        self, cik: str, year: int = 0, quarter: int = 0
    ) -> List[Dict[str, Any]]:
        """Get industry/sector allocation breakdown for a 13F holder.

        The stable API requires year and quarter parameters.
        If not provided, uses the most recent quarter.
        """
        if year == 0 or quarter == 0:
            from datetime import datetime
            now = datetime.now()
            # Most recent completed quarter
            q = (now.month - 1) // 3
            if q == 0:
                year = now.year - 1
                quarter = 4
            else:
                year = now.year
                quarter = q
        try:
            return await self._make_request(
                "institutional-ownership/holder-industry-breakdown",
                params={"cik": cik, "year": year, "quarter": quarter},
            )
        except Exception as e:
            logger.warning(f"Industry breakdown failed for CIK {cik}: {e}")
            return []

    async def get_institutional_performance(
        self, cik: str
    ) -> List[Dict[str, Any]]:
        """Get full performance history for a 13F holder.

        Returns the complete list of quarterly performance records
        (newest first) so callers can compute historical averages.
        """
        try:
            data = await self._make_request(
                "institutional-ownership/holder-performance-summary",
                params={"cik": cik},
            )
            if isinstance(data, list):
                return data
            return [data] if isinstance(data, dict) else []
        except Exception as e:
            logger.warning(f"Performance summary failed for CIK {cik}: {e}")
            return []

    async def get_stock_price_change(
        self, symbol: str
    ) -> Dict[str, Any]:
        """Get total price change percentages (1D, 5D, 1M, ..., max) for a ticker."""
        try:
            data = await self._make_request(
                "stock-price-change", params={"symbol": symbol}
            )
            if isinstance(data, list) and data:
                return data[0]
            return data if isinstance(data, dict) else {}
        except Exception as e:
            logger.warning(f"Stock price change failed for {symbol}: {e}")
            return {}

    # ── Shares float ────────────────────────────────────────────────

    class SharesFloatAfterFailure(dict):
        """An EMPTY shares-float row that remembers it is the product of a TRANSIENT failed
        fetch (429 / 5xx / network) — the dict twin of `EmptyAfterFailure`.

        Every caller keeps reading it as today's ``{}`` ("no float row"). The Holders build,
        which pins its result in a 24 h cache, checks ``fetch_failed`` and marks the build
        degraded: a 429 here used to read as "insiders own 0%" and was stored for a day
        (2026-12-21 Overview deep check). Duck-typed on purpose (``getattr(row,
        "fetch_failed", False)``), so a caller's own fake client needs no new parameter.
        `free_float.read_float_row` puts the share count into one where only the percentage
        could not be read."""

        fetch_failed = True

        def __init__(self, reason: str = ""):
            super().__init__()
            # REDACTED at construction, as `EmptyAfterFailure` does: the reason may echo the
            # request URL, apikey included.
            self.reason = redact_secrets(reason)

    async def get_shares_float(
        self, ticker: str
    ) -> Dict[str, Any]:
        """Get shares float data (freeFloat %, float shares, outstanding).

        ``{}`` when FMP has no usable row; on a TRANSIENT failure (429, 5xx, network) an
        empty `SharesFloatAfterFailure` (``fetch_failed``), so a caller that caches can tell
        "could not read" from "no row". Any other failure is ``{}`` and logged."""
        try:
            data = await self._make_request(
                "shares-float",
                params={"symbol": ticker.upper()},
            )
            if isinstance(data, list) and data:
                first = data[0]
                if isinstance(first, dict):
                    return first
                logger.warning(
                    "Shares float for %s: first row is a %s, not an object — no float row",
                    ticker, type(first).__name__,
                )
                return {}
            return data if isinstance(data, dict) else {}
        except (FMPRateLimitException, FMPUnavailableException) as e:
            logger.warning(
                "Shares float request failed for %s (transient, %s: %s) — empty row marked "
                "fetch_failed", ticker, type(e).__name__, redact_secrets(e),
            )
            return FMPClient.SharesFloatAfterFailure(f"{type(e).__name__}: {e}")
        except Exception as e:
            logger.warning(
                "Shares float request failed for %s: %s: %s", ticker, type(e).__name__,
                redact_secrets(e),
            )
            return {}

    # ── Institutional ownership summary ─────────────────────────────

    async def get_institutional_ownership_summary(
        self, ticker: str
    ) -> Dict[str, Any]:
        """Get total institutional ownership summary for a stock.

        Returns ownershipPercent (total), investorsHolding count,
        totalInvested, and position change data.

        The quarter is the newest one whose 13F filing DEADLINE has passed
        (`latest_filed_13f_quarter`, the same rule `get_institutional_holder` uses). It
        used to be picked by calendar month, so for ~45 days after each quarter-end the
        aggregate was a half-filed roll-up — amendments and late filers double-count,
        which is how AAPL read "Institutions 100.0%" on 2026-09-03 (its real figure is
        ~66%). Rate-limit / outage errors are RE-RAISED rather than folded into `{}`:
        the holders build marks this slice `critical`, and a `{}` cannot be told apart
        from "FMP has no summary", so a one-second blip pinned zeros for 24h.
        """
        year, quarter = latest_filed_13f_quarter()

        try:
            data = await self._make_request(
                "institutional-ownership/symbol-positions-summary",
                params={
                    "symbol": ticker.upper(),
                    "year": year,
                    "quarter": quarter,
                },
            )
            if isinstance(data, list) and data:
                return data[0]
            return data if isinstance(data, dict) else {}
        except (FMPRateLimitException, FMPUnavailableException):
            raise
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 404):
                logger.warning(
                    f"Institutional ownership summary unavailable for {ticker}"
                )
                return {}
            raise
        except Exception as e:
            logger.warning(f"Institutional ownership summary failed for {ticker}: {e}")
            return {}

    async def get_institutional_ownership_history(
        self, ticker: str, quarters: int = 5
    ) -> List[Dict[str, Any]]:
        """Get institutional ownership summary for the last N quarters.

        Fetches symbol-positions-summary for each quarter in parallel and
        returns a chronologically sorted list (oldest first).
        """
        now = datetime.now(timezone.utc)
        month = now.month
        if month <= 3:
            cur_year, cur_q = now.year - 1, 4
        elif month <= 6:
            cur_year, cur_q = now.year, 1
        elif month <= 9:
            cur_year, cur_q = now.year, 2
        else:
            cur_year, cur_q = now.year, 3

        # Build list of (year, quarter) going backwards
        yq_pairs = []
        y, q = cur_year, cur_q
        for _ in range(quarters):
            yq_pairs.append((y, q))
            q -= 1
            if q == 0:
                q = 4
                y -= 1

        async def _fetch_quarter(year: int, quarter: int) -> Optional[Dict[str, Any]]:
            try:
                data = await self._make_request(
                    "institutional-ownership/symbol-positions-summary",
                    params={
                        "symbol": ticker.upper(),
                        "year": year,
                        "quarter": quarter,
                    },
                )
                if isinstance(data, list) and data:
                    return data[0]
                return data if isinstance(data, dict) else None
            except Exception as e:
                logger.warning(
                    f"Institutional ownership history failed for "
                    f"{ticker} {year}Q{quarter}: {e}"
                )
                return None

        results = await asyncio.gather(
            *[_fetch_quarter(y, q) for y, q in yq_pairs]
        )
        # Filter out failures and sort chronologically (oldest first)
        valid = [r for r in results if r and r.get("date")]
        valid.sort(key=lambda r: r["date"])
        return valid

    async def get_institutional_ownership_for_quarter(
        self, ticker: str, year: int, quarter: int, *, strict: bool = False
    ) -> Optional[Dict[str, Any]]:
        """Fetch a single quarter's institutional ownership summary."""
        try:
            data = await self._make_request(
                "institutional-ownership/symbol-positions-summary",
                params={
                    "symbol": ticker.upper(),
                    "year": year,
                    "quarter": quarter,
                },
            )
            if isinstance(data, list) and data:
                return data[0]
            return data if isinstance(data, dict) else None
        except (FMPRateLimitException, FMPUnavailableException):
            # `strict` callers need to tell a transient failure apart from "FMP has no
            # row", because they decide whether the build may be pinned in a 24h cache:
            # the Holders plausibility rescue (prior-quarter summary) and the hedge-fund
            # flow builder (`holders_service._build_hedge_fund_smart_money`, whose
            # per-quarter reads are gathered with `return_exceptions=True`, so a lost
            # quarter is named rather than read as "no 13F data"). The default keeps
            # folding to None for the rest: the Holders build's main gather (the current
            # quarter's aggregate, an optional source) and the hydrate script
            # `scripts/hydrate_hedge_fund_flow.py`.
            if strict:
                raise
            logger.warning(
                f"Institutional ownership fetch failed for {ticker} {year}Q{quarter} (transient)"
            )
            return None
        except Exception as e:
            logger.warning(
                f"Institutional ownership fetch failed for "
                f"{ticker} {year}Q{quarter}: {e}"
            )
            return None

    # ── Per-ticker institutional holders (stable API) ───────────────

    async def get_institutional_holder(
        self, ticker: str, limit: int = 20
    ) -> List[Dict[str, Any]]:
        """Get top institutional holders for a stock via 13F analytics.

        Uses the stable API endpoint:
        institutional-ownership/extract-analytics/holder?symbol={ticker}

        Returns holders sorted by market value with ownership %, change data, etc.
        """
        # Newest quarter whose 13F filing deadline (quarter-end + 45 days) has
        # passed. Taking the merely-most-recently-ENDED quarter returned a
        # partially-filed roster, so the per-holder rows disagreed with the
        # positions-summary aggregate the service pairs them with.
        year, quarter = latest_filed_13f_quarter()

        try:
            data = await self._make_request(
                "institutional-ownership/extract-analytics/holder",
                params={
                    "symbol": ticker.upper(),
                    "year": year,
                    "quarter": quarter,
                    "page": 0,
                    "limit": limit,
                },
            )
            if isinstance(data, list):
                return data[:limit]
            return []
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 404):
                logger.warning(
                    f"Institutional holder analytics unavailable for {ticker} "
                    f"(tried {year}Q{quarter})"
                )
                return []
            raise
        except (FMPRateLimitException, FMPUnavailableException):
            # As the summary above: an outage read as "no holders" was stored for 24 hours, and
            # the quarter's net lost the filed price it is valued at after a split (2026-12-31).
            raise
        except Exception as e:
            logger.warning(f"Institutional holder request failed for {ticker}: {e}")
            return []

    # ── Per-ticker insider trading (stable API) ────────────────────

    async def get_insider_trading(
        self,
        ticker: str,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """The most recent ``limit`` insider (Form 4) rows for a ticker — ONE page, newest
        first. For the watchlist alerts and the insider roster, which want the latest N.

        A 12-month window is NOT this method: use the fail-closed
        ``get_insider_trades_since(since, symbol=ticker)``. The window pager that lived here
        swallowed every failure into ``[]`` (an outage read, and was cached, as "no insider
        traded"), stopped on ``transactionDate`` although the feed is ordered by
        ``filingDate``, and kept page-shift repeats; it was removed on 2026-10-03.
        """
        # A failure is an `EmptyAfterFailure`, never a bare `[]`: tracking caches "no
        # insider activity" for a measured empty answer and checks `fetch_failed` to tell
        # an outage apart (a bare [] on a 429 cached the outage as "nothing traded").
        # 403/404 stays a plain [] — the endpoint is simply not on the plan.
        try:
            data = await self._make_request(
                "insider-trading/search",
                params={"symbol": ticker.upper(), "limit": limit, "page": 0},
            )
            if isinstance(data, list):
                return data
            logger.warning(
                "Insider trading search for %s returned %s, expected list — marked as a "
                "failed fetch", ticker, type(data).__name__,
            )
            return EmptyAfterFailure(
                f"insider-trading/search returned {type(data).__name__}, expected list"
            )
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 404):
                logger.warning(
                    f"Insider trading search unavailable for {ticker}"
                )
                return []
            logger.warning(
                "Insider trading search failed for %s: %s: %s",
                ticker, type(e).__name__, redact_secrets(e),
            )
            return EmptyAfterFailure(f"{type(e).__name__}: {e}")
        except Exception as e:
            logger.warning(
                "Insider trading search failed for %s: %s: %s",
                ticker, type(e).__name__, redact_secrets(e),
            )
            return EmptyAfterFailure(f"{type(e).__name__}: {e}")

    async def get_beneficial_ownership(
        self, ticker: str
    ) -> List[Dict[str, Any]]:
        """SC 13D/G filings — true beneficial ownership for 5%+ holders.

        Bridges the Form 4 gap for founders and major holders who don't
        trade often: their Form 4 `securitiesOwned` is just one account's
        post-trade balance, while 13G `soleVotingPower` is the full
        beneficial stake (including trusts and other vehicles). For ORCL
        this is the only path that exposes Larry Ellison's 1.157B / 43%
        position.
        """
        try:
            data = await self._make_request(
                "acquisition-of-beneficial-ownership",
                params={"symbol": ticker.upper()},
            )
            return data if isinstance(data, list) else []
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 404):
                logger.warning(
                    f"Beneficial-ownership unavailable for {ticker}"
                )
                return []
            raise
        except Exception as e:
            logger.warning(
                f"Beneficial-ownership fetch failed for {ticker}: {e}"
            )
            return []

    async def get_insider_trading_statistics(
        self, ticker: str
    ) -> List[Dict[str, Any]]:
        """Get quarterly insider trading statistics for a stock ticker."""
        try:
            data = await self._make_request(
                "insider-trading/statistics",
                params={"symbol": ticker.upper()},
            )
            return data if isinstance(data, list) else []
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 404):
                logger.warning(
                    f"Insider trading statistics unavailable for {ticker}"
                )
                return []
            raise
        except Exception as e:
            logger.warning(f"Insider trading statistics failed for {ticker}: {e}")
            return []

    # ── Per-ticker insider roster (derive from trade data) ────────

    async def get_insider_roster(
        self, ticker: str
    ) -> List[Dict[str, Any]]:
        """
        Get insider roster for a stock ticker.

        Derives from insider-trading/search data since the dedicated
        insider-roster endpoint is not available on the stable API.
        """
        try:
            trades = await self.get_insider_trading(ticker, limit=100)
            if getattr(trades, "fetch_failed", False):
                return trades  # keep the failure marker; an empty roster is not "no insiders"
            # Deduplicate insiders by (name, issuer CIK). `companyCik` rides along so the
            # service can drop "insiders" of OTHER issuers: the per-symbol feed carries the
            # filings a company made as a 10% owner elsewhere (BRK-B lists Berkshire itself).
            seen = {}
            for tx in trades:
                if not isinstance(tx, dict):
                    continue
                name = str(tx.get("reportingName") or "").strip()
                key = (name, str(tx.get("companyCik") or ""))
                if not name or key in seen:
                    continue
                seen[key] = {
                    "owner": name,
                    "title": tx.get("typeOfOwner", "Officer"),
                    "numberOfShares": tx.get("securitiesOwned", 0),
                    "companyCik": tx.get("companyCik"),
                }
            return list(seen.values())
        except Exception as e:
            logger.warning(f"Insider roster derivation failed for {ticker}: {e}")
            return []

    # ── Market-wide insider trades (Form 4), fail-closed ────────────

    async def get_insider_trades_since(
        self,
        since_date: str,
        *,
        transaction_type: Optional[str] = None,
        symbol: Optional[str] = None,
        page_size: int = 1000,
        max_pages: int = 10,
        company_cik: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Insider (Form 4) rows filed on or after ``since_date``, newest-first.

        ``insider-trading/search`` with NO ``symbol`` is the market-wide feed (verified
        live 2026-09-23 against the Order Form's "10 Insider & Senate" package:
        ``transactionType=P-Purchase&limit=1000`` → 200, ~14 days per page). With
        ``symbol`` it is the per-ticker feed. With ``company_cik`` it is the per-ISSUER
        feed — every row whose issuer is that CIK, every share class and symbol spelling
        (verified live 2026-10-10: ``companyCik=0001326380`` returns only GME rows,
        ``0000320193`` only AAPL, ``0000014693`` only BF-A / BF-B). The path is already
        entitled, so this adds no manifest entry.

        Why this is NOT ``get_insider_trading``: that method swallows every failure to
        ``[]``, so an outage reads as "no insider bought anything" — and a card built on
        it would publish, and cache, that false answer. This one FAILS CLOSED, the same
        contract as ``_fetch_congress_pages``:

          * page 0 raises                       → the typed exception propagates
            (rate limit / auth / unavailable / not entitled / HTTP error);
          * page 0 answers 403/404              → ``[]`` + WARNING (the documented
            "endpoint not on this plan" case — raising would put every consumer into a
            permanent degraded loop);
          * any later page fails, or any page's body is not a list
                                                → ``FMPPartialPageException`` carrying
            the rows that did arrive (display only, never persist);
          * ``max_pages`` exhausted while the oldest row is still inside the window
                                                → WARNING + ``FMPPartialPageException``:
            the tail is contiguous but the window is NOT covered, so a total built on it
            would be an under-count;
          * MARKET-WIDE only: a short or empty page (after page 0) while the oldest row is
            still inside the window → ``FMPPartialPageException`` too. For one ticker or one
            issuer a short page is the normal end of its feed; for the whole market it means
            FMP served fewer rows than asked (e.g. a silently lowered per-page cap), and
            returning would publish a few days as "30 days".

        Pages are walked SEQUENTIALLY because each stop decision needs the previous
        page. The walk stops on an empty page, on a short page, or once a page's OLDEST
        parseable ``filingDate`` predates ``since_date`` (the feed is ordered by filing
        date, so that is the only field the bound is correct on). Rows older than
        ``since_date`` on the last page are returned as-is — windowing is the service's
        decision.

        Page-shift repeats are dropped: new filings landing mid-walk push rows of a
        newest-first feed down, so the head of page N+1 can repeat the tail of page N.
        A row identical to one from an EARLIER page is that artefact and is skipped.
        Identical rows WITHIN one page are kept — they are separate fills of the same
        size and price on one filing (FMP rows carry no line number).

        Args:
            since_date: inclusive ``YYYY-MM-DD`` lower bound on ``filingDate``.
            transaction_type: e.g. ``"P-Purchase"``; omitted when None.
            symbol: a ticker for the per-ticker feed; None = market-wide.
            company_cik: an issuer CIK (digits, e.g. ``"0001326380"``) for the per-issuer
                feed, sent as ``companyCik``; None = not filtered by issuer. A value that is
                not a digit string is a ValueError — silently dropping it would turn an
                issuer read into a market-wide one.
        """
        try:
            since = datetime.strptime(since_date, "%Y-%m-%d").date().isoformat()
        except (TypeError, ValueError) as e:
            raise ValueError(f"since_date must be YYYY-MM-DD, got {since_date!r}") from e
        cik: Optional[str] = None
        if company_cik is not None:
            cik = company_cik.strip() if isinstance(company_cik, str) else ""
            if not (cik.isascii() and cik.isdigit() and len(cik) <= 10 and int(cik) > 0):
                raise ValueError(f"company_cik must be a non-zero CIK digit string, got {company_cik!r}")

        endpoint = "insider-trading/search"
        sym = symbol.strip().upper() if isinstance(symbol, str) and symbol.strip() else None
        # A per-ticker or per-issuer read ends on a short page; only the market-wide walk
        # treats one inside the window as a lost tail.
        scoped = sym is not None or cik is not None
        scope = sym or (f"companyCik={cik}" if cik else "market-wide")
        rows: List[Dict[str, Any]] = []
        seen_before: set = set()   # row identities from EARLIER pages (see page-shift note)
        pages_done = 0
        for page in range(max(1, max_pages)):
            params: Dict[str, Any] = {"page": page, "limit": page_size}
            if transaction_type:
                params["transactionType"] = transaction_type
            if sym:
                params["symbol"] = sym
            if cik:
                params["companyCik"] = cik
            try:
                # A LITERAL path (not `endpoint`): test_fmp_entitlement_parity reads the
                # call sites to prove every reachable FMP path is on the Order Form.
                data = await self._make_request("insider-trading/search", params=params)
            except httpx.HTTPStatusError as e:
                status = getattr(getattr(e, "response", None), "status_code", None)
                if page == 0 and status in (403, 404):
                    logger.warning(
                        "%s unavailable (HTTP %s on page 0, symbol=%s) — returning empty",
                        endpoint, status, scope,
                    )
                    return []
                if page == 0:
                    raise
                raise FMPPartialPageException(
                    f"{endpoint}: page {page} failed after {len(rows)} row(s) "
                    f"({type(e).__name__}: {redact_secrets(e)}) — the window is INCOMPLETE",
                    endpoint=endpoint, pages_total=page + 1, pages_failed=1, partial=rows,
                ) from e
            except Exception as e:  # noqa: BLE001 — typed on page 0, partial after
                if page == 0:
                    raise
                raise FMPPartialPageException(
                    f"{endpoint}: page {page} failed after {len(rows)} row(s) "
                    f"({type(e).__name__}: {e}) — the window is INCOMPLETE",
                    endpoint=endpoint, pages_total=page + 1, pages_failed=1, partial=rows,
                ) from e

            if not isinstance(data, list):
                logger.warning(
                    "%s page %d returned %s, expected list — counted as a lost page",
                    endpoint, page, type(data).__name__,
                )
                raise FMPPartialPageException(
                    f"{endpoint}: page {page} returned {type(data).__name__}, expected list",
                    endpoint=endpoint, pages_total=page + 1, pages_failed=1, partial=rows,
                )

            pages_done = page + 1
            if not data:
                if not scoped and page > 0:
                    # The previous market-wide page was FULL and still inside the window;
                    # an empty next page means the feed stopped short, not that it ended.
                    raise FMPPartialPageException(
                        f"{endpoint}: market-wide page {page} was empty before reaching {since}",
                        endpoint=endpoint, pages_total=page + 1, pages_failed=0, partial=rows,
                    )
                return rows
            page_keys = []
            for r in data:
                if not isinstance(r, dict):
                    continue
                key = json.dumps(r, sort_keys=True, default=str)
                if key in seen_before:
                    continue
                rows.append(r)
                page_keys.append(key)
            seen_before.update(page_keys)

            filed = [
                str(r.get("filingDate"))[:10]
                for r in data
                if isinstance(r, dict) and _looks_like_iso_date(r.get("filingDate"))
            ]
            if filed and min(filed) < since:
                return rows
            if len(data) < page_size:
                if not scoped:
                    # Market-wide, a short page whose oldest row is still INSIDE the window is
                    # not the end of the feed (the whole market files far more than one page
                    # per month): FMP served fewer rows than asked — e.g. a silently lowered
                    # per-page cap, which `_fetch_congress_pages` records happening elsewhere.
                    # Returning would publish a days-long sample as "30 days", so fail closed.
                    logger.warning(
                        "%s: market-wide page %d returned %d < %d rows with its oldest filing "
                        "(%s) inside the window — FMP may have lowered its per-page cap",
                        endpoint, page, len(data), page_size, min(filed) if filed else "n/a",
                    )
                    raise FMPPartialPageException(
                        f"{endpoint}: short market-wide page {page} ({len(data)} < {page_size}) "
                        f"did not reach {since}",
                        endpoint=endpoint, pages_total=page + 1, pages_failed=0, partial=rows,
                    )
                return rows

        oldest = min(
            (str(r.get("filingDate"))[:10] for r in rows if _looks_like_iso_date(r.get("filingDate"))),
            default="n/a",
        )
        logger.warning(
            "%s: page cap %d hit; oldest filingDate seen %s is still >= since %s — window "
            "NOT covered (symbol=%s)", endpoint, max_pages, oldest, since, scope,
        )
        raise FMPPartialPageException(
            f"{endpoint}: {pages_done} page(s) did not reach {since} (oldest {oldest})",
            endpoint=endpoint, pages_total=pages_done, pages_failed=0, partial=rows,
        )

    # ── Congressional trading ────────────────────────────────────────

    async def _fetch_congress_pages(
        self, endpoint: str, limit: int
    ) -> List[Dict[str, Any]]:
        """Fetch multiple pages of congress trading data in parallel.

        FMP caps results at 250 per page.  Paginating captures older
        trades that would otherwise be lost (e.g. Pelosi's large AAPL
        sales on later pages).

        ⚠️ FAILS CLOSED on a lost page. This used to log a failed page and drop
        it, handing back a truncated list the caller could not distinguish from
        a complete one — which the whale hydrator then persisted OVER the good
        stored set (and, since the hash covers the member's own disclosures, the
        gap forced a full rewrite again on the next sweep).

        Contract:
          * every page OK              → the merged list
          * some pages OK, some failed → ``FMPPartialPageException`` (the rows
            that arrived ride on ``.partial``; a caller may DISPLAY them, never
            persist them)
          * every page failed with 403/404 → ``[]``. That is the documented
            "endpoint not on this plan" case the public getters already treat as
            an honest empty; raising for it would put every congressional
            surface into a permanent degraded loop.
          * every page failed for any other reason → ``FMPPartialPageException``
            with an empty ``.partial`` — an outage, not an empty filer.

        Business decisions (skip the whale / omit the card / refuse to pin a
        cache) belong to the callers; this only reports what happened.
        """
        PAGE_SIZE = 250
        max_pages = min((limit + PAGE_SIZE - 1) // PAGE_SIZE, 30)

        results = await asyncio.gather(
            *[
                self._make_request(
                    endpoint, params={"limit": PAGE_SIZE, "page": p}
                )
                for p in range(max_pages)
            ],
            return_exceptions=True,
        )

        all_trades: List[Dict[str, Any]] = []
        failures: List[BaseException] = []
        for page_no, r in enumerate(results):
            if isinstance(r, list):
                all_trades.extend(r)
            elif isinstance(r, BaseException):
                failures.append(r)
                logger.warning(
                    "%s page %d/%d fetch error: %s: %s",
                    endpoint, page_no, max_pages, type(r).__name__, r,
                )
            else:
                # A non-list, non-exception body (FMP occasionally answers an
                # error as a dict). Not usable rows, and NOT a silent skip.
                failures.append(
                    FMPException(
                        f"{endpoint} page {page_no} returned "
                        f"{type(r).__name__}, expected list"
                    )
                )
                logger.warning(
                    "%s page %d/%d returned %s, expected list — counted as a "
                    "lost page",
                    endpoint, page_no, max_pages, type(r).__name__,
                )

        # An empty 200 before a page with rows is a lost page, not the end of the feed. Read
        # as complete, it made the sync delete every stored trade that page held.
        last_full = max((i for i, r in enumerate(results) if isinstance(r, list) and r), default=-1)
        for page_no, r in enumerate(results[:max(last_full, 0)]):
            if isinstance(r, list) and not r:
                failures.append(FMPException(f"{endpoint} page {page_no} was empty mid-feed"))
                logger.warning(
                    "%s page %d/%d was empty but page %d has rows — counted as a lost page",
                    endpoint, page_no, max_pages, last_full,
                )

        if not failures:
            return all_trades

        if len(failures) == max_pages and all(
            isinstance(f, httpx.HTTPStatusError)
            and getattr(getattr(f, "response", None), "status_code", None)
            in (403, 404)
            for f in failures
        ):
            # Endpoint unavailable on this plan — every page said so. Honest
            # empty, exactly as before; the public getters' 403/404 branch means
            # the same thing.
            logger.warning(
                "%s unavailable (403/404 on all %d pages) — returning empty",
                endpoint, max_pages,
            )
            return []

        raise FMPPartialPageException(
            f"{endpoint}: {len(failures)}/{max_pages} pages failed; "
            f"{len(all_trades)} row(s) arrived but the set is INCOMPLETE "
            f"(first failure: {type(failures[0]).__name__}: {failures[0]})",
            endpoint=endpoint,
            pages_total=max_pages,
            pages_failed=len(failures),
            partial=all_trades,
        )

    async def get_senate_latest(
        self, limit: int = 1000
    ) -> List[Dict[str, Any]]:
        """Get latest senate trades (all symbols, filter client-side)."""
        try:
            return await self._fetch_congress_pages("senate-latest", limit)
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 404):
                logger.warning("Senate latest endpoint unavailable")
                return []
            raise
        except FMPPartialPageException:
            # Fail closed. `[]` here would read to the caller as "no
            # disclosures", so a partly-down feed would omit a card / pin an
            # empty 24h cache while claiming the data is complete.
            raise
        except Exception as e:
            logger.warning(f"Senate latest request failed: {e}")
            return []

    async def get_house_latest(
        self, limit: int = 1000
    ) -> List[Dict[str, Any]]:
        """Get latest house trades (all symbols, filter client-side)."""
        try:
            return await self._fetch_congress_pages("house-latest", limit)
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 404):
                logger.warning("House latest endpoint unavailable")
                return []
            raise
        except FMPPartialPageException:
            # Fail closed. `[]` here would read to the caller as "no
            # disclosures", so a partly-down feed would omit a card / pin an
            # empty 24h cache while claiming the data is complete.
            raise
        except Exception as e:
            logger.warning(f"House latest request failed: {e}")
            return []

    async def get_senate_disclosure(
        self, symbol: str
    ) -> List[Dict[str, Any]]:
        """Senate trades for one symbol, via the entitled `senate-trades` endpoint.

        ⚠️ This used to call `senate-disclosure`, which FMP has RETIRED — it answers
        404 on every request. The old code paid for that failed call and then fell
        through to pulling 1,000 rows of `senate-latest` to filter client-side, so a
        single-symbol lookup cost a full paginated sweep every time.

        It also stopped working entirely once the licence guard landed: the guard raises
        `FMPNotEntitledException` for a retired path, which the broad `except` below
        swallows into `[]` — so the 404 fallback, which keyed off `httpx.HTTPStatusError`,
        could never run again.

        `senate-trades` ("Senate Trading Activity API") is named in package 10 of the
        Order Form, filters by symbol server-side, and answers in one call. The
        paginate-and-filter path is kept below purely as a degraded fallback.
        """
        try:
            data = await self._make_request(
                "senate-trades",
                params={"symbol": symbol},
            )
            if isinstance(data, list):
                return data
            logger.warning(
                "senate-trades returned %s for %s, expected a list",
                type(data).__name__, symbol,
            )
        except (FMPRateLimitException, FMPAuthException, FMPNotEntitledException,
                FMPUnavailableException):
            # RE-RAISE. A rate limit, a bad key, a licence refusal — or a 5xx outage after
            # retries — on the one-call path is not cured by four parallel pages of
            # `senate-latest`: it multiplied a 429 into a 5-request sweep per symbol, per
            # Holders build (and a 502 into 30 requests instead of 6 across both
            # chambers), and the fallback's own `except` then swallowed the partial into
            # `[]`, which the caller's `critical=True` guard assumed could never happen.
            raise
        except Exception as e:
            logger.warning(
                "senate-trades failed for %s: %s: %s — falling back to senate-latest",
                symbol, type(e).__name__, e,
            )

        # The paginated fallback FAILS CLOSED: `_fetch_congress_pages` raises
        # `FMPPartialPageException` on a lost page (and the typed exceptions above), and
        # those propagate — a truncated sweep is not "this member holds nothing".
        all_trades = await self._fetch_congress_pages("senate-latest", 1000)
        symbol_upper = symbol.upper()
        return [
            t for t in all_trades
            if (t.get("symbol") or "").upper() == symbol_upper
        ]


    async def get_house_disclosure(
        self, symbol: str
    ) -> List[Dict[str, Any]]:
        """House trades for one symbol, via the entitled `house-trades` endpoint.

        ⚠️ This used to call `house-disclosure`, which FMP has RETIRED — it answers
        404 on every request. The old code paid for that failed call and then fell
        through to pulling 1,000 rows of `house-latest` to filter client-side, so a
        single-symbol lookup cost a full paginated sweep every time.

        It also stopped working entirely once the licence guard landed: the guard raises
        `FMPNotEntitledException` for a retired path, which the broad `except` below
        swallows into `[]` — so the 404 fallback, which keyed off `httpx.HTTPStatusError`,
        could never run again.

        `house-trades` ("House Trading Activity API") is named in package 10 of the
        Order Form, filters by symbol server-side, and answers in one call. The
        paginate-and-filter path is kept below purely as a degraded fallback.
        """
        try:
            data = await self._make_request(
                "house-trades",
                params={"symbol": symbol},
            )
            if isinstance(data, list):
                return data
            logger.warning(
                "house-trades returned %s for %s, expected a list",
                type(data).__name__, symbol,
            )
        except (FMPRateLimitException, FMPAuthException, FMPNotEntitledException,
                FMPUnavailableException):
            # RE-RAISE — same reasoning as the senate arm, including the 5xx outage case.
            raise
        except Exception as e:
            logger.warning(
                "house-trades failed for %s: %s: %s — falling back to house-latest",
                symbol, type(e).__name__, e,
            )

        # The paginated fallback FAILS CLOSED: `_fetch_congress_pages` raises
        # `FMPPartialPageException` on a lost page (and the typed exceptions above), and
        # those propagate — a truncated sweep is not "this member holds nothing".
        all_trades = await self._fetch_congress_pages("house-latest", 1000)
        symbol_upper = symbol.upper()
        return [
            t for t in all_trades
            if (t.get("symbol") or "").upper() == symbol_upper
        ]


    def _note_congress_floor(self, chamber: str, rows: List[Dict[str, Any]]) -> None:
        """Remember the oldest disclosure date in the chamber's whole feed
        (``congress_feed_floor[chamber]``). The by-name reads filter that shared window, so
        only this says which of a member's own filings may be partly aged out of it."""
        dates = [
            str(r.get("disclosureDate"))[:10]
            for r in rows if isinstance(r, dict) and r.get("disclosureDate")
        ]
        if dates:
            self.congress_feed_floor[chamber] = min(dates)

    async def get_senate_trades_by_name(
        self, name: str, limit: int = 7500
    ) -> List[Dict[str, Any]]:
        """Get senate trades by politician name.

        The stable API does not support by-name filtering, so we fetch
        from senate-latest in bulk and filter client-side by the
        ``office`` field (which matches "FirstName LastName").
        """
        try:
            all_trades = await self._fetch_congress_pages(
                "senate-latest", limit
            )
            self._note_congress_floor("senate", all_trades)
            name_lower = name.lower()
            return [
                t for t in all_trades
                if (t.get("office") or "").lower() == name_lower
                or f"{t.get('firstName', '')} {t.get('lastName', '')}".lower() == name_lower
            ]
        except FMPPartialPageException:
            # Fail closed. `[]` here would read to the caller as "no
            # disclosures", so a partly-down feed would omit a card / pin an
            # empty 24h cache while claiming the data is complete.
            raise
        except Exception as e:
            logger.warning(f"Senate trades failed for '{name}': {e}")
            return []

    async def get_house_trades_by_name(
        self, name: str, limit: int = 7500
    ) -> List[Dict[str, Any]]:
        """Get house trades by politician name.

        The stable API does not support by-name filtering, so we fetch
        from house-latest in bulk and filter client-side by the
        ``office`` field.
        """
        try:
            all_trades = await self._fetch_congress_pages(
                "house-latest", limit
            )
            self._note_congress_floor("house", all_trades)
            name_lower = name.lower()
            return [
                t for t in all_trades
                if (t.get("office") or "").lower() == name_lower
                or f"{t.get('firstName', '')} {t.get('lastName', '')}".lower() == name_lower
            ]
        except FMPPartialPageException:
            # Fail closed. `[]` here would read to the caller as "no
            # disclosures", so a partly-down feed would omit a card / pin an
            # empty 24h cache while claiming the data is complete.
            raise
        except Exception as e:
            logger.warning(f"House trades failed for '{name}': {e}")
            return []

    async def get_company_profiles_batch(
        self, tickers: List[str], failed: Optional[List[BaseException]] = None,
    ) -> List[Dict[str, Any]]:
        """Get company profiles for multiple tickers.

        The stable API's profile endpoint only supports single symbols,
        so we fetch them concurrently with a bounded semaphore.

        A symbol that fails is left out of the answer, so a rate-limited batch reads exactly
        like symbols with no profile. ``failed`` (2026-12-20): pass a list and every caught
        exception is appended to it, for a caller that stores what it builds from the answer.
        """
        if not tickers:
            return []
        sem = asyncio.Semaphore(10)
        # Collected rather than logged per-symbol: this fans out over up to 50 tickers, so
        # a rate-limited batch would otherwise emit 50 near-identical lines.
        failures: List[str] = []

        async def _fetch_one(symbol: str) -> Optional[Dict]:
            async with sem:
                try:
                    data = await self._make_request(
                        "profile", params={"symbol": symbol.upper()}
                    )
                    if isinstance(data, list) and data:
                        return _normalize_profile(data[0])
                except Exception as e:
                    # Was a bare `except Exception: pass`. That is the one thing the
                    # rulebook forbids outright, and it bites hardest exactly here: an FMP
                    # 429 (or an expired key) fails EVERY symbol, this returns `[]`, and
                    # the callers cannot tell "these tickers have no profiles" from "we
                    # could not reach FMP at all". Silent, and indistinguishable from a
                    # legitimate empty answer.
                    failures.append(f"{symbol.upper()}:{type(e).__name__}")
                    if failed is not None:
                        failed.append(e)
                return None

        results = await asyncio.gather(
            *[_fetch_one(t) for t in tickers[:50]],
            return_exceptions=True,
        )
        out = [r for r in results if isinstance(r, dict)]
        if failures:
            asked = len(tickers[:50])
            # WARNING when the batch mostly failed (a systemic upstream problem), INFO for
            # the ordinary case of a few unprofiled symbols.
            log = logger.warning if len(failures) >= max(2, asked // 2) else logger.info
            log(
                "get_company_profiles_batch: %d/%d profile fetches failed (%s%s)",
                len(failures), asked, ", ".join(failures[:8]),
                ", ..." if len(failures) > 8 else "",
            )
        return out

    # ── Stock peers ────────────────────────────────────────────────

    async def get_stock_peers(self, ticker: str) -> List[str]:
        """Get peer stock symbols for a given ticker: stripped, upper-cased, in FMP's order,
        without the ticker itself or a repeat.

        Each row is read on its own (2026-12-21 Overview deep check): only `data[0]` used to
        be checked, so ONE row with a null or missing `symbol` (or a non-object row) raised
        inside the comprehension and the broad handler turned the WHOLE rail into ``[]``. A
        malformed row is now skipped and counted in a warning; the outer handler is left for
        real transport failures."""
        try:
            data = await self._make_request(
                "stock-peers", params={"symbol": ticker.upper()}
            )
        except Exception as e:
            logger.warning(
                "Stock peers failed for %s: %s: %s", ticker, type(e).__name__,
                redact_secrets(e),
            )
            return []
        if not isinstance(data, list) or not data:
            return []

        own = ticker.strip().upper()
        candidates: List[Any] = []
        malformed = 0
        for row in data:
            if not isinstance(row, dict):
                malformed += 1
            elif isinstance(row.get("peersList"), list):
                # Legacy format: one object holding the whole list (its own `symbol` is
                # the asked ticker, skipped below anyway)
                candidates.extend(row["peersList"])
            elif "symbol" in row:
                # Stable API: a list of {symbol, companyName, ...}
                candidates.append(row.get("symbol"))
            else:
                malformed += 1

        peers: List[str] = []
        seen: Set[str] = set()
        for raw in candidates:
            if not isinstance(raw, str) or not raw.strip():
                malformed += 1
                continue
            sym = raw.strip().upper()
            if sym == own or sym in seen:
                continue
            seen.add(sym)
            peers.append(sym)
        if malformed:
            logger.warning(
                "Stock peers for %s: skipped %d malformed row(s) (kept %d peer(s))",
                ticker, malformed, len(peers),
            )
        return peers

    # ── Key executives & press releases (both entitled) ────────────
    #
    # Unlike most methods above, these two RAISE a typed `FMPException` on every failure and
    # return `[]` only when FMP answered with no rows. Their callers keep a cache, and a
    # swallowed failure would be cached as "this company has no executives / issued no press
    # release" — the outage-as-empty-answer class `EmptyAfterFailure` documents. No message
    # carries `str(httpx error)`: that is the request URL, `apikey=` included.

    async def get_key_executives(self, ticker: str) -> List[Dict[str, Any]]:
        """The company's key executives (stable ``key-executives``, package "3 Company
        Information"). Rows as FMP sends them — ``name``, ``title``, ``pay``,
        ``currencyPay``, ``gender``, ``yearBorn``, ``active`` (``titleSince`` on some rows).

        ``[]`` = FMP answered with no rows (or 404: no data for the symbol). Any other failure
        RAISES: ``FMPRateLimitException`` / ``FMPAuthException`` / ``FMPNotEntitledException``
        / ``FMPUnavailableException`` as `_make_request` raises them, and a plain
        ``FMPException`` for any other HTTP status or a non-list body.
        """
        sym = (ticker or "").strip().upper()
        if not sym:
            return []
        try:
            data = await self._make_request("key-executives", params={"symbol": sym})
        except FMPException:
            raise
        except httpx.HTTPStatusError as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status == 404:
                logger.info("FMP key-executives: no data for %s (404)", sym)
                return []
            raise FMPException(f"FMP key-executives failed for {sym}: HTTP {status}") from e
        except httpx.HTTPError as e:
            raise FMPUnavailableException(
                f"FMP key-executives failed for {sym}: {type(e).__name__}"
            ) from e
        if data is None:
            return []
        if not isinstance(data, list):
            raise FMPException(
                f"FMP key-executives for {sym} returned {type(data).__name__}, expected a list"
            )
        return [row for row in data if isinstance(row, dict)]

    async def get_press_releases(
        self, ticker: str, limit: int = 10,
    ) -> List[Dict[str, Any]]:
        """The company's own press releases, newest first (stable ``news/press-releases``,
        package "9 Market News"). Rows: ``symbol``, ``publishedDate``, ``publisher``,
        ``title``, ``image``, ``site``, ``text``, ``url``.

        ``symbols`` is ALWAYS sent: FMP's news endpoints fall back to a default symbol (AAPL)
        when it is omitted (see `get_stock_news`), so a blank ticker returns ``[]`` without a
        call. ``limit`` is clamped to 1..50. Failure contract as `get_key_executives`.
        """
        sym = (ticker or "").strip().upper()
        if not sym:
            return []
        try:
            n = int(limit) if not isinstance(limit, bool) else 10
        except (TypeError, ValueError):
            n = 10
        n = max(1, min(n, 50))
        try:
            data = await self._make_request(
                "news/press-releases", params={"symbols": sym, "limit": n, "page": 0},
            )
        except FMPException:
            raise
        except httpx.HTTPStatusError as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status == 404:
                logger.info("FMP press releases: no data for %s (404)", sym)
                return []
            raise FMPException(f"FMP press releases failed for {sym}: HTTP {status}") from e
        except httpx.HTTPError as e:
            raise FMPUnavailableException(
                f"FMP press releases failed for {sym}: {type(e).__name__}"
            ) from e
        if data is None:
            return []
        if not isinstance(data, list):
            raise FMPException(
                f"FMP press releases for {sym} returned {type(data).__name__}, expected a list"
            )
        return [row for row in data if isinstance(row, dict)]

    # ── Company outlook (may require higher-tier subscription) ──────

    async def get_company_outlook(self, ticker: str) -> Dict[str, Any]:
        """
        Get comprehensive company outlook (profile + metrics + ratios).

        NOTE: This endpoint may not be available on all FMP plans.
        """
        try:
            data = await self._make_request(
                "company-outlook", params={"symbol": ticker.upper()}
            )
            return data if isinstance(data, dict) else {}
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 404):
                logger.warning(
                    "Company outlook endpoint unavailable (may require higher plan)"
                )
                return {}
            raise


# ── Singleton ───────────────────────────────────────────────────────

_fmp_client: Optional[FMPClient] = None


def get_fmp_client() -> FMPClient:
    """Get or create global FMP client instance."""
    global _fmp_client
    if _fmp_client is None:
        _fmp_client = FMPClient()
    return _fmp_client


async def close_fmp_client():
    """Close the global FMP client. Call from app lifespan shutdown."""
    global _fmp_client
    if _fmp_client is not None:
        await _fmp_client.close()
        _fmp_client = None
