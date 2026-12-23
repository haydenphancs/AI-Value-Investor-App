"""Every per-caller rate limiter is ATTACHED to the route it was written for.

WHY THIS FILE EXISTS
--------------------
`ReportRateLimit`, `ChatRateLimit`, `ProfileRateLimit` and `AvatarRateLimit` appeared in
**zero** test files (`WidgetRateLimit` only in comments). Each one is a keyword default on a
handler — `_rate: None = ReportRateLimit` — so deleting that one parameter is a diff of one
line that the whole suite waves through green. And `ReportRateLimit`'s own docstring says it
is "the ONLY per-caller control on GET /stocks/{ticker}/report — it was previously completely
ungated": ~17 Gemini + ~20 FMP calls per cache miss, keyed (ticker, persona) so a ticker loop
never hits cache. That is the denial-of-wallet surface the limiter closed, and the closure
was unpinned.

`test_public_ai_endpoint_guards.py::_has_rate_limit_dependency` already had the right shape —
inspect the signature for a `Depends` whose `.dependency` is a limiter instance — but its
isinstance tuple named only `RateLimitChecker` and `IdentityRateLimitChecker`.
`WidgetRateLimitChecker` is a SEPARATE class, not a subclass (`issubclass` is False for
both), so that helper answers **False** for the widget route. This file extends the tuple to
every checker class `app/dependencies.py` defines and pins each guarded route.

Four halves, because a guard that only proves presence is half a guard:
  1. the helper itself — recognises every checker class, returns False on a bare handler;
  2. attachment — the handler exists, is mounted, and carries the NAMED limiter instance;
  3. behaviour — each checker class permits up to its cap and then REFUSES with 429, and a
     missing / blank identity falls CLOSED onto the shared bucket instead of skipping;
  4. configuration — every exported identity limiter (scanned, not listed) has a unique
     bucket that is not `guest`/`widget` (the prefixes the other two checker classes key
     on), and the report window is tighter than chat.

Pure: the checkers are driven with explicit kwargs, so no `get_current_user*` dependency runs
and nothing touches Supabase. The process-wide `rate_limiter` is cleared around every test.
"""
from __future__ import annotations

import inspect

import pytest
from fastapi import Depends, HTTPException
from fastapi.params import Depends as DependsParam

import app.dependencies as deps
from app.api.v1.endpoints import (
    chat, commodities, crypto, etfs, indices, search, stocks, ticker_report, tracking, updates,
    users, watchlist, widget,
)
from app.core.security import rate_limiter
from app.schemas.news import MAX_NEWS_OFFSET
from app.dependencies import (
    GUEST_USER_ID,
    AnalyticsRateLimit,
    AvatarRateLimit,
    ChatRateLimit,
    IdentityOnlyRateLimitChecker,
    IdentityRateLimitChecker,
    ProfileRateLimit,
    RateLimitChecker,
    ReportRateLimit,
    SearchPickRateLimit,
    SearchTrendingRateLimit,
    StandardRateLimit,
    WidgetHoldingsRateLimit,
    WidgetHoldingsRateLimitChecker,
    WidgetRateLimit,
    WidgetRateLimitChecker,
    MarketFanoutHeavyRateLimit,
    MarketFanoutRateLimit,
    MarketRateLimit,
    NewsEnrichRateLimit,
    NewsHistoryRateLimit,
    NewsHistoryRateLimitChecker,
    UserIdRateLimitChecker,
)

# Every per-caller checker class in app/dependencies.py. `WidgetRateLimitChecker` and
# `WidgetHoldingsRateLimitChecker` are listed explicitly because neither is a subclass of the
# other two; `IdentityOnlyRateLimitChecker` is a subclass of `IdentityRateLimitChecker` and is
# listed anyway so the intent is legible.
_LIMITER_CLASSES = (
    RateLimitChecker,
    IdentityRateLimitChecker,
    WidgetRateLimitChecker,
    WidgetHoldingsRateLimitChecker,
    IdentityOnlyRateLimitChecker,
    UserIdRateLimitChecker,
)

# (module, handler name, router attribute on that module, the limiter it must carry).
# The router attribute matters for the widget: `widget.py` keeps TWO routers and the
# market-mover route must live on the client one (auth.md §8a point 3).
GUARDED_ROUTES = [
    (ticker_report, "get_ticker_report", "router", ReportRateLimit),
    # The report's cached read (2026-12-21): the SAME instance, so one `report:` window per
    # caller covers both routes, and the free read cannot be looped past the paid door's bound.
    (ticker_report, "get_cached_ticker_report", "router", ReportRateLimit),
    # (ticker_report.chat_with_ticker_report was deleted 2026-09-11 — no client called it.)
    (chat, "create_chat_session", "router", ChatRateLimit),
    (chat, "send_chat_message", "router", ChatRateLimit),
    (chat, "stream_chat_message", "router", ChatRateLimit),
    (users, "get_my_investor_profile", "router", ProfileRateLimit),
    (users, "update_my_investor_profile", "router", ProfileRateLimit),
    (users, "upload_my_avatar", "router", AvatarRateLimit),
    (users, "delete_my_avatar", "router", AvatarRateLimit),
    (widget, "get_market_mover", "widget_client_router", WidgetRateLimit),
    # The extension's HOLDINGS route (migration 216): its own per-GRANT limiter, on the THIRD
    # router. Moved onto the strict `router` it would 401 every WidgetKit wake; given a
    # `UserIdRateLimitChecker` it would 401 too (that one depends on a session).
    (widget, "get_holdings_mover", "widget_holdings_router", WidgetHoldingsRateLimit),
    # The app's widget push-token upload: strict router, its own per-account bucket.
    (widget, "register_widget_push_token", "router", widget.WidgetPushTokenRateLimit),
    # F15-3: the Tracking feed fans out one FMP call per watchlist ticker (sparkline +
    # insider) on every cache miss, and every watchlist add costs a profile call and grows
    # that fan-out. Neither route carried a limiter; a scripted free account could burn
    # the shared FMP window from one identity.
    (tracking, "get_tracking_assets", "router", StandardRateLimit),
    (watchlist, "add_to_watchlist", "router", StandardRateLimit),
    # S04-3: the handlers that cost ~5 FMP calls on a cache miss carry the tighter
    # per-account fan-out bound on top of the router-level market ceiling (below). One free
    # account requesting 150 uncached symbols a minute exhausted the plan-wide FMP window.
    (stocks, "get_growth", "router", MarketFanoutRateLimit),
    (stocks, "get_profit_power", "router", MarketFanoutRateLimit),
    (stocks, "get_health_check", "router", MarketFanoutRateLimit),
    (stocks, "get_stock_fundamentals", "router", MarketFanoutRateLimit),
    (stocks, "get_stock_financials_full", "router", MarketFanoutRateLimit),
    (stocks, "get_revenue_breakdown", "router", MarketFanoutRateLimit),
    # FIN-X-2 (2026-12-21): Earnings (~4 calls on a miss) and Signal of Confidence (~9) had
    # only the router ceiling — ~2,700 FMP calls a minute from one account. Their own bucket.
    (stocks, "get_earnings", "router", MarketFanoutHeavyRateLimit),
    (stocks, "get_signal_of_confidence", "router", MarketFanoutHeavyRateLimit),
    # The search-screen chips and the pick counter. The pick limit is one of three bounds on
    # how far one account can push "Trending searches" (with the service's de-dup and cap).
    (search, "get_search_trending", "router", SearchTrendingRateLimit),
    (search, "record_search_pick", "router", SearchPickRateLimit),
    # r4-contract-1: a DEEP news page (offset > 0) on a cold scope reaches back into FMP's
    # history — up to 3 FMP calls per request, and a loop over distinct tickers defeats the
    # per-scope dedup. Under the 300/min market ceiling alone that was ~900 FMP calls/min
    # from one account. Its own bucket, spent only when offset > 0 (page 0 never pays).
    (stocks, "get_stock_news", "router", NewsHistoryRateLimit),
    (etfs, "get_etf_news", "router", NewsHistoryRateLimit),
    (crypto, "get_crypto_news", "router", NewsHistoryRateLimit),
    (indices, "get_index_news", "router", NewsHistoryRateLimit),
    (commodities, "get_commodity_news", "router", NewsHistoryRateLimit),
    # The Updates timeline's deep page reaches back the same way for a ticker scope; it
    # shares the bucket, so paging both surfaces never doubles the ceiling.
    (updates, "get_updates_feed", "router", NewsHistoryRateLimit),
    # r5-contract-enrich-1: the six news-enrich routes have their OWN bucket. A row the
    # server holds as unsummarisable is answered bare at once; an app build that re-sends
    # it on every scroll pass spent the shared StandardRateLimit window, so the account's
    # next feed read / pull-to-refresh / report request was a 429.
    (stocks, "enrich_stock_news", "router", NewsEnrichRateLimit),
    (etfs, "enrich_etf_news", "router", NewsEnrichRateLimit),
    (crypto, "enrich_crypto_news", "router", NewsEnrichRateLimit),
    (indices, "enrich_index_news", "router", NewsEnrichRateLimit),
    (commodities, "enrich_commodity_news", "router", NewsEnrichRateLimit),
    (updates, "enrich_updates_news", "router", NewsEnrichRateLimit),
]

#: Every market-data router carries the per-account ceiling at ROUTER level, so a new route
#: on any of them is bounded the moment it is mounted.
_MARKET_ROUTERS = [stocks, etfs, indices, crypto, commodities]
_ROUTE_IDS = [f"{m.__name__.rsplit('.', 1)[-1]}.{h}" for m, h, _r, _l in GUARDED_ROUTES]


@pytest.fixture(autouse=True)
def _reset_limiter():
    """`rate_limiter` is one process-wide instance. Without this, a window filled by one
    test is inherited by the next, and the "permits up to the cap" assertions below would
    fail — or, worse, the "refuses" assertions would pass off someone else's exhaustion."""
    rate_limiter.clear()
    yield
    rate_limiter.clear()


def _has_rate_limit_dependency(func) -> bool:
    """True when any parameter's default is a FastAPI `Depends` wrapping one of the
    per-caller checkers. Same shape as `test_public_ai_endpoint_guards.py:38`, with the
    tuple extended to every checker class."""
    for param in inspect.signature(func).parameters.values():
        dep = getattr(param.default, "dependency", None)
        if isinstance(dep, _LIMITER_CLASSES):
            return True
    return False


def _limiter_instances_on(func):
    """Every limiter instance a handler carries, for the identity assertions."""
    return [
        getattr(p.default, "dependency", None)
        for p in inspect.signature(func).parameters.values()
        if isinstance(getattr(p.default, "dependency", None), _LIMITER_CLASSES)
    ]


# ── 1. The helper itself ─────────────────────────────────────────────────────
#
# Anti-vacuity for the attachment tests: if the helper answered True for everything, every
# route below would pass with its limiter deleted.

@pytest.mark.parametrize(
    "checker",
    [
        RateLimitChecker(1, 60),
        IdentityRateLimitChecker("t-identity", 1, 60),
        WidgetRateLimitChecker(1, 60),
        WidgetHoldingsRateLimitChecker(1, 60),
        IdentityOnlyRateLimitChecker("t-identity-only", 1, 60),
    ],
    ids=lambda c: type(c).__name__,
)
def test_helper_recognises_every_checker_class(checker):
    async def handler(_rate: None = Depends(checker)) -> None:  # pragma: no cover - shape only
        return None

    assert _has_rate_limit_dependency(handler) is True


def test_helper_returns_false_for_a_bare_handler():
    """The refused case for the helper: a handler with no `Depends` at all."""

    async def handler(ticker: str) -> None:  # pragma: no cover - shape only
        return None

    assert _has_rate_limit_dependency(handler) is False
    assert _limiter_instances_on(handler) == []


def test_helper_returns_false_for_a_non_limiter_depends():
    """A `Depends` on something that is not a checker (an auth dependency, say) must not
    count — otherwise swapping `ReportRateLimit` for `Depends(get_current_user)` would still
    read as rate-limited."""

    async def _not_a_limiter() -> None:  # pragma: no cover - shape only
        return None

    async def handler(user: None = Depends(_not_a_limiter)) -> None:  # pragma: no cover
        return None

    assert _has_rate_limit_dependency(handler) is False


def test_the_two_class_tuple_would_have_missed_the_widget_route():
    """Documents WHY the tuple was extended. `WidgetRateLimitChecker` is a standalone class,
    so the older helper's `(RateLimitChecker, IdentityRateLimitChecker)` tuple does not
    match it — and would report the widget route as unguarded (or, inverted, would let it
    lose its limiter unnoticed once someone "fixed" the false negative by skipping it)."""
    assert not issubclass(WidgetRateLimitChecker, (RateLimitChecker, IdentityRateLimitChecker))
    assert isinstance(WidgetRateLimit.dependency, WidgetRateLimitChecker)


def test_the_tuple_covers_every_checker_class_dependencies_defines():
    """A fifth checker class added to `app/dependencies.py` must be added here too, or a
    route guarded by it would read as unguarded — and the natural "fix" is to drop the
    route from the list. Fail on the class instead."""
    checkers = {
        name: obj
        for name, obj in vars(deps).items()
        if inspect.isclass(obj)
        and name.endswith("RateLimitChecker")
        and obj.__module__ == deps.__name__
    }
    assert len(checkers) >= 4, f"expected the four known checker classes, found {sorted(checkers)}"
    missing = [n for n, c in checkers.items() if not issubclass(c, _LIMITER_CLASSES)]
    assert not missing, (
        f"checker class(es) {missing} are not in _LIMITER_CLASSES — a route guarded by one of "
        "them would be reported as unguarded by this file's helper"
    )


# ── 2. Attachment — the half that was missing ────────────────────────────────

@pytest.mark.parametrize("module,handler,router_attr,expected", GUARDED_ROUTES, ids=_ROUTE_IDS)
def test_guarded_handler_still_exists(module, handler, router_attr, expected):
    """Fails LOUDLY by name if a handler is renamed or removed. Without this, the tests
    below would be pointed at nothing — a renamed handler must update this list, not
    silently drop out of it."""
    assert getattr(module, handler, None) is not None, (
        f"{module.__name__}.{handler} no longer exists — rename it in GUARDED_ROUTES, or if "
        "the route was removed, delete its row here deliberately"
    )
    assert getattr(module, router_attr, None) is not None, (
        f"{module.__name__}.{router_attr} no longer exists"
    )


@pytest.mark.parametrize("module,handler,router_attr,expected", GUARDED_ROUTES, ids=_ROUTE_IDS)
def test_guarded_handler_is_rate_limited(module, handler, router_attr, expected):
    """🔴 The money assertion. Deleting `_rate: None = XRateLimit` from any of these handlers
    passed the whole suite before this file."""
    func = getattr(module, handler)
    assert _has_rate_limit_dependency(func), (
        f"{module.__name__}.{handler} lost its rate limit — the per-caller window that bounds "
        f"this route is gone and nothing else throttles it"
    )


@pytest.mark.parametrize("module,handler,router_attr,expected", GUARDED_ROUTES, ids=_ROUTE_IDS)
def test_guarded_handler_carries_its_named_limiter(module, handler, router_attr, expected):
    """Presence is not enough: the widget route must NOT carry `StandardRateLimit` (it would
    bucket every widget on Earth on one shared guest key — see `WidgetRateLimitChecker`'s
    docstring), and the chat routes must share ONE `ChatRateLimit` instance so a caller
    cannot dodge the window by alternating endpoints. Identity, not equality — the same
    object the dependencies module exports."""
    func = getattr(module, handler)
    carried = _limiter_instances_on(func)
    assert any(dep is expected.dependency for dep in carried), (
        f"{module.__name__}.{handler} carries {[type(d).__name__ for d in carried]} but not the "
        f"{type(expected.dependency).__name__} instance exported as the route's named limiter"
    )


@pytest.mark.parametrize("module,handler,router_attr,expected", GUARDED_ROUTES, ids=_ROUTE_IDS)
def test_guarded_handler_is_mounted_on_its_router(module, handler, router_attr, expected):
    """A limited handler nobody routes to is dead code, not a guard. Pins the ROUTER too:
    the widget route must sit on `widget_client_router`, the one that accepts the 90-day
    widget token; on the strict `router` it would 401 every WidgetKit wake."""
    func = getattr(module, handler)
    router = getattr(module, router_attr)
    mounted = [r for r in router.routes if getattr(r, "endpoint", None) is func]
    assert mounted, (
        f"{module.__name__}.{handler} is not mounted on {module.__name__}.{router_attr} — "
        "either the decorator was removed or the route moved routers"
    )


# ── 3. Behaviour — the limiter permits, then REFUSES ─────────────────────────
#
# Every checker is driven through its own `__call__` with explicit kwargs, so the auth
# sub-dependencies never run and nothing touches Supabase. Gutting `rate_limiter.is_allowed`
# to `return True`, or any `__call__` to `return None`, fails these.

async def _drive(call, n: int) -> list:
    """`n` calls; each entry is "ok" or the (status, Retry-After) of the refusal."""
    out = []
    for _ in range(n):
        try:
            await call()
            out.append("ok")
        except HTTPException as exc:
            out.append((exc.status_code, (exc.headers or {}).get("Retry-After")))
    return out


@pytest.mark.asyncio
async def test_identity_limiter_permits_to_the_cap_then_refuses():
    checker = IdentityRateLimitChecker("t-bucket", 2, 60)
    seen = await _drive(lambda: checker(user={"id": "u1"}, x_guest_id=None), 3)
    assert seen == ["ok", "ok", (429, "60")]


@pytest.mark.asyncio
async def test_identity_only_limiter_refuses_too():
    """The subclass OVERRIDES `__call__` (to resolve identity without a DB read), so a
    gutted override would be invisible to the base-class test above."""
    checker = IdentityOnlyRateLimitChecker("t-identity-only", 1, 60)
    req = _request_from("203.0.113.9")
    seen = await _drive(lambda: checker(request=req, user={"id": "u1"}, x_guest_id=None), 2)
    assert seen == ["ok", (429, "60")]


def _request_from(ip: str):
    """A Request-shaped object carrying the edge-appended forwarded address."""
    from types import SimpleNamespace
    return SimpleNamespace(headers={"x-forwarded-for": f"198.51.100.1, {ip}"})


@pytest.mark.asyncio
async def test_identity_only_limiter_also_bounds_the_source_address():
    """The identity bucket is keyed on the client-chosen `X-Guest-Id`: rotating that header
    per request minted a fresh bucket every time and `POST /events` — which has no
    credential — was unbounded from one address. A second, wider ceiling keys on the one
    value a caller cannot forge (`trusted_client_ip`), and it counts identity-rotating
    requests together."""
    checker = IdentityOnlyRateLimitChecker("t-identity-ip", 1, 60)
    checker.ip_multiplier = 3     # 1 per identity, 3 per address
    req = _request_from("203.0.113.10")
    seen = []
    for i in range(5):
        seen.extend(await _drive(
            lambda i=i: checker(request=req, user={"id": f"guest-{i}", "is_guest": True},
                                x_guest_id=f"install-{i}"), 1))
    assert seen == ["ok", "ok", "ok", (429, "60"), (429, "60")], seen
    # Another address is untouched.
    other = _request_from("203.0.113.11")
    assert await _drive(lambda: checker(request=other, user={"id": "guest-x", "is_guest": True},
                                        x_guest_id="install-x"), 1) == ["ok"]


@pytest.mark.asyncio
async def test_plain_limiter_refuses_with_no_identity_at_all():
    """`RateLimitChecker` with neither a user id nor a guest header must still bucket (on
    the shared guest key) and refuse — "no identity" is not "no limit"."""
    checker = RateLimitChecker(1, 60)
    seen = await _drive(lambda: checker(user_id=None, x_guest_id=None), 2)
    assert seen == ["ok", (429, "60")]


@pytest.mark.asyncio
async def test_widget_limiter_refuses_per_caller_not_globally():
    """Per-caller is the entire reason the class exists: `a` exhausting its window must
    not touch `b`'s. (The inverse — one shared window for every widget on Earth — is the
    `StandardRateLimit` failure its docstring describes.)"""
    checker = WidgetRateLimitChecker(1, 60)
    assert await _drive(lambda: checker(caller_id="a"), 2) == ["ok", (429, "60")]
    assert await _drive(lambda: checker(caller_id="b"), 1) == ["ok"]


@pytest.mark.asyncio
async def test_holdings_limiter_refuses_per_grant_not_per_account():
    """The Holdings route (migration 216) buckets on the server's GRANT id: one device's tiles
    share a window, and a stolen key exhausting its own window leaves the owner's other devices
    (other grants of the same account) untouched."""
    from app.dependencies import HoldingsGrantCaller

    checker = WidgetHoldingsRateLimitChecker(1, 60)
    a = HoldingsGrantCaller(user_id="u1", grant_id="g-a")
    b = HoldingsGrantCaller(user_id="u1", grant_id="g-b")
    assert await _drive(lambda: checker(caller=a), 2) == ["ok", (429, "60")]
    assert await _drive(lambda: checker(caller=b), 1) == ["ok"]
    # Its key space is its own: never the market widget's `widget:` prefix.
    assert checker.bucket == "widget_holdings"
    assert WidgetHoldingsRateLimit.dependency.max_requests == 30
    assert WidgetHoldingsRateLimit.dependency.window_seconds == 60


@pytest.mark.asyncio
async def test_a_missing_identity_falls_closed_onto_the_shared_bucket():
    """A degraded identity dict (no `id`) with no `X-Guest-Id` must still be throttled.
    The failure this prevents: a limiter that reads "unknown caller" as "skip"."""
    checker = IdentityRateLimitChecker("t-missing", 2, 60)
    seen = await _drive(lambda: checker(user={}, x_guest_id=None), 3)
    assert seen == ["ok", "ok", (429, "60")]


@pytest.mark.asyncio
async def test_a_blank_guest_header_cannot_mint_a_fresh_window():
    """Garbage input falls CLOSED: a whitespace `X-Guest-Id` resolves to the SAME shared
    guest bucket as no header at all (`guest_user_id_for` strips and falls back), so
    exhausting one exhausts the other. A blank header is not a new identity."""
    checker = IdentityRateLimitChecker("t-blank", 1, 60)
    guest = {"id": GUEST_USER_ID}
    assert await _drive(lambda: checker(user=guest, x_guest_id=None), 1) == ["ok"]
    assert await _drive(lambda: checker(user=guest, x_guest_id="   "), 1) == [(429, "60")]


@pytest.mark.asyncio
async def test_the_production_report_limiter_refuses_on_request_n_plus_one():
    """Drives the very instance `get_ticker_report` carries, at its configured cap, so this
    fails if `ReportRateLimit` is re-pointed at a permissive checker as well as if the
    limiter core is gutted. Reads the cap off the instance, so a config change re-tunes
    the loop rather than breaking it."""
    checker = ReportRateLimit.dependency
    cap = checker.max_requests
    assert 0 < cap <= 60, f"REPORT_RATE_LIMIT_PER_MINUTE={cap} is outside any sane per-minute window"
    seen = await _drive(lambda: checker(user={"id": "acct"}, x_guest_id=None), cap + 1)
    assert seen[:cap] == ["ok"] * cap
    assert seen[cap] == (429, str(checker.window_seconds))


# ── 4. Configuration invariants the docstrings promise ───────────────────────

def _exported_identity_limiters() -> dict[str, IdentityRateLimitChecker]:
    """Every `Depends(...)` in `app/dependencies.py` that wraps an identity checker, by
    export name. Scanned, not listed: a SIXTH instance added with a copy-pasted bucket is
    exactly the regression the uniqueness test exists for, and a hand-written list would
    not know about it."""
    return {
        name: obj.dependency
        for name, obj in vars(deps).items()
        if isinstance(obj, DependsParam)
        and isinstance(obj.dependency, IdentityRateLimitChecker)
    }


# Key-space prefixes the OTHER checker classes already own. `RateLimitChecker` keys an
# unauthenticated caller as `guest:{guest_user_id_for(x_guest_id)}`, and `identity_key`
# resolves the same caller to the same uuid5 — so `IdentityRateLimitChecker("guest", …)`
# would produce byte-identical keys and share `StandardRateLimit`'s window. Likewise
# `WidgetRateLimitChecker` keys `widget:{user_id}` and `get_widget_caller` returns the
# account's user id, which is what `identity_key` returns for a signed-in account.
_RESERVED_BUCKET_PREFIXES = {"guest", "widget"}


def test_every_identity_bucket_is_unique_per_limiter_instance():
    """`AvatarRateLimit`'s docstring: "The bucket string must stay unique across limiters or
    two features share a counter." Chat's routes deliberately share ONE instance; that is
    fine — it is two INSTANCES with one bucket that silently merges two features."""
    instances = _exported_identity_limiters()
    known = {
        "ChatRateLimit": ChatRateLimit.dependency,
        "ReportRateLimit": ReportRateLimit.dependency,
        "AnalyticsRateLimit": AnalyticsRateLimit.dependency,
        "ProfileRateLimit": ProfileRateLimit.dependency,
        "AvatarRateLimit": AvatarRateLimit.dependency,
    }
    # Anti-vacuity for the scan: it must find at least the five this file imports, and find
    # the SAME objects — otherwise an empty/mis-typed scan would pass the uniqueness check
    # on nothing.
    for name, inst in known.items():
        assert instances.get(name) is inst, (
            f"scan of app.dependencies did not find {name} (found {sorted(instances)})"
        )
    buckets = {name: inst.bucket for name, inst in instances.items()}
    assert all(buckets.values()), f"a limiter has an empty bucket: {buckets}"
    assert len(set(buckets.values())) == len(buckets), f"two limiters share a bucket: {buckets}"
    reserved = {n: b for n, b in buckets.items() if b in _RESERVED_BUCKET_PREFIXES}
    assert not reserved, (
        f"{reserved} would collide with the key space RateLimitChecker / "
        "WidgetRateLimitChecker already write into"
    )


def test_the_report_window_is_tighter_than_chat():
    """`config.py` next to `REPORT_RATE_LIMIT_PER_MINUTE`: "this sits far below
    CHAT_RATE_LIMIT_PER_MINUTE" — a report is ~20x the cost of a chat turn. A settings
    edit that inverts that is a cost regression, not a tuning choice."""
    report, chat_ = ReportRateLimit.dependency, ChatRateLimit.dependency
    assert report.window_seconds == chat_.window_seconds == 60
    assert report.max_requests < chat_.max_requests, (
        f"report window {report.max_requests}/min is not tighter than chat's {chat_.max_requests}/min"
    )


# ── S04-3: the market-data routers are bounded per account at router level ──────────


@pytest.mark.parametrize("module", _MARKET_ROUTERS, ids=[m.__name__.rsplit(".", 1)[-1] for m in _MARKET_ROUTERS])
def test_every_market_router_carries_the_market_ceiling(module):
    deps_on_router = [getattr(d, "dependency", None) for d in module.router.dependencies]
    assert any(d is MarketRateLimit.dependency for d in deps_on_router), (
        f"{module.__name__}.router lost MarketRateLimit — every route on it is unbounded per "
        "account again"
    )
    # And still account-only: the token dependency did not get dropped in the edit.
    assert any(d is deps.get_current_user_id for d in deps_on_router)


@pytest.mark.asyncio
async def test_the_user_id_limiter_keys_on_the_token_id_and_refuses_at_the_cap():
    """No database read: the market routers already resolve the token-only user id, and a
    detail screen fires ~15 of these at once."""
    checker = UserIdRateLimitChecker("t-market", 2, 60)
    seen = []
    for uid in ("u1", "u1", "u1", "u2"):
        try:
            await checker(user_id=uid)
            seen.append("ok")
        except HTTPException as e:
            seen.append((e.status_code, e.headers.get("Retry-After")))
    assert seen == ["ok", "ok", (429, "60"), "ok"], seen


def test_the_fanout_bound_is_tighter_than_the_ceiling_and_both_come_from_settings():
    from app.config import settings

    assert MarketFanoutRateLimit.dependency.max_requests == settings.MARKET_FANOUT_RATE_LIMIT_PER_MINUTE
    assert MarketRateLimit.dependency.max_requests == settings.MARKET_RATE_LIMIT_PER_MINUTE
    assert settings.MARKET_FANOUT_RATE_LIMIT_PER_MINUTE < settings.MARKET_RATE_LIMIT_PER_MINUTE
    # A TickerDetailView open fires ~12-15 stocks routes in parallel; iOS intercepts a 429,
    # so the ceiling must sit far above a human's browsing rate.
    assert settings.MARKET_RATE_LIMIT_PER_MINUTE >= 200


# ── r4-contract-1: the deep-news-page bound ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_news_history_limiter_spends_only_on_a_deep_page():
    """Drives the very instance the five `/news` routes carry. Page 0 (every detail screen's
    first read) never touches the bucket; a deep page is refused past the cap, per account,
    and the bucket is its OWN (the fan-out routes a detail open fires keep theirs)."""
    checker = NewsHistoryRateLimit.dependency
    assert isinstance(checker, NewsHistoryRateLimitChecker)
    assert checker.bucket == "news_history" and checker.window_seconds == 60
    cap = checker.max_requests
    assert 0 < cap <= 60, f"{cap} deep pages/min x 3 FMP calls is past the fan-out budget"
    assert await _drive(lambda: checker(user_id="acct", offset=0), cap + 5) == ["ok"] * (cap + 5)
    seen = await _drive(lambda: checker(user_id="acct", offset=50), cap + 1)
    assert seen[:cap] == ["ok"] * cap and seen[cap] == (429, "60"), seen
    assert await _drive(lambda: checker(user_id="acct", offset=MAX_NEWS_OFFSET), 1) == [(429, "60")]
    assert await _drive(lambda: checker(user_id="acct", offset=0), 1) == ["ok"]
    assert await _drive(lambda: checker(user_id="other", offset=450), 1) == ["ok"]
    assert await _drive(lambda: MarketFanoutRateLimit.dependency(user_id="acct"), 1) == ["ok"]


def _news_route(module, handler):
    fn = getattr(module, handler)
    [route] = [r for r in module.router.routes if getattr(r, "endpoint", None) is fn]
    return route


def _offset_bounds(params):
    [offset] = [q for q in params if q.name == "offset"]
    meta = {type(m).__name__: m for m in offset.field_info.metadata}
    return offset.field_info.default, meta["Ge"].ge, meta["Le"].le


_NEWS_ROUTES = [row for row in GUARDED_ROUTES if row[3] is NewsHistoryRateLimit]


@pytest.mark.parametrize("module,handler,router_attr,expected", _NEWS_ROUTES,
                         ids=[f"{m.__name__.rsplit('.', 1)[-1]}.{h}" for m, h, _r, _l in _NEWS_ROUTES])
def test_the_limiter_reads_the_routes_own_offset_with_exactly_its_bounds(
    module, handler, router_attr, expected,
):
    """FastAPI reads `offset` for the handler AND for the limiter. Bounds that differed would
    let a request pass one check and fail the other with a different 422 — or spend a deep
    token on a request the handler then refuses."""
    route = _news_route(module, handler)
    [sub] = [d for d in route.dependant.dependencies if d.call is expected.dependency]
    assert _offset_bounds(sub.query_params) == _offset_bounds(route.dependant.query_params) \
        == (0, 0, MAX_NEWS_OFFSET)


class _NewsStub:
    """The two service reads the five routes make; one bare row per page."""

    _ROW = {
        "id": "6f1c9d64-0000-4000-8000-000000000001", "headline": "Story", "summary": "",
        "summary_bullets": [], "sentiment": None, "sentiment_confidence": None,
        "source_name": "Wire", "source_logo_url": None,
        "published_at": "2026-12-21T14:00:00+00:00", "thumbnail_url": None,
        "article_url": "https://n/1", "related_tickers": [], "ai_processed": False,
    }

    def _page(self, key, offset):
        return {"articles": [dict(self._ROW)], "ticker": key, "cached": True,
                "cache_age_seconds": 5, "offset": offset, "has_more": True}

    async def get_ticker_news(self, ticker, limit=50, is_crypto=False, offset=0):
        return self._page(ticker, offset)

    async def get_index_news(self, symbol, limit=50, news_tickers="", offset=0):
        return self._page(symbol, offset)


@pytest.mark.parametrize("module,path", [
    (stocks, "/JOBY/news"), (etfs, "/SPY/news"), (crypto, "/BTC/news"),
    (indices, "/^GSPC/news"), (commodities, "/GC/news"),
], ids=["stocks", "etfs", "crypto", "indices", "commodities"])
def test_through_the_router_page_zero_is_free_and_a_deep_page_is_capped(monkeypatch, module, path):
    """The real router, the real dependency graph (only the token and the service stubbed):
    an out-of-range offset is a 422 that spends nothing, page 0 never counts, and the deep
    page past the cap is a 429."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import app.services.news_cache_service as ncs

    monkeypatch.setattr(ncs, "get_news_cache_service", lambda: _NewsStub())
    monkeypatch.setattr(NewsHistoryRateLimit.dependency, "max_requests", 2)
    api = FastAPI()
    api.include_router(module.router)
    api.dependency_overrides[deps.get_current_user_id] = lambda: "acct"
    client = TestClient(api)

    assert [client.get(path, params={"offset": MAX_NEWS_OFFSET + 1}).status_code
            for _ in range(3)] == [422, 422, 422]
    assert [client.get(path, params={"offset": 0}).status_code for _ in range(4)] == [200] * 4
    assert [client.get(path).status_code for _ in range(2)] == [200] * 2
    assert [client.get(path, params={"offset": 50}).status_code for _ in range(3)] == [200, 200, 429]
    assert client.get(path, params={"offset": 0}).status_code == 200




def test_the_updates_feed_shares_the_news_history_bucket(monkeypatch):
    """Review #4 follow-up: the Updates timeline's deep page spends the SAME token as the
    detail News tabs; page 0 never does, and an out-of-range offset is a 422 for nothing.
    The limiter runs before the handler body, so the body is not exercised (any answer but
    429 means the limiter let it through)."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import app.api.v1.endpoints.updates as updates_endpoint

    def _refuse():
        raise RuntimeError("handler body not under test")

    monkeypatch.setattr(updates_endpoint, "get_news_cache_service", _refuse)
    monkeypatch.setattr(NewsHistoryRateLimit.dependency, "max_requests", 2)
    monkeypatch.setattr(StandardRateLimit.dependency, "max_requests", 1000)
    api = FastAPI()
    api.include_router(updates_endpoint.router, prefix="/updates")
    api.include_router(stocks.router, prefix="/stocks")
    api.dependency_overrides[deps.get_current_user_id] = lambda: "acct"
    client = TestClient(api, raise_server_exceptions=False)

    def feed(offset=None):
        params = {"scope": "JOBY"} if offset is None else {"scope": "JOBY", "offset": offset}
        return client.get("/updates/feed", params=params).status_code

    assert feed(MAX_NEWS_OFFSET + 1) == 422
    assert all(feed() != 429 for _ in range(4)) and all(feed(0) != 429 for _ in range(2))
    assert feed(30) != 429                                         # token 1 of 2
    import app.services.news_cache_service as ncs
    monkeypatch.setattr(ncs, "get_news_cache_service", lambda: _NewsStub())
    assert client.get("/stocks/JOBY/news", params={"offset": 50}).status_code == 200  # token 2
    assert feed(60) == 429                                          # the shared bucket is spent
    assert feed(0) != 429



def test_enrich_re_sends_never_spend_the_feeds_bucket(monkeypatch):
    """Review #5 (r5-contract-enrich-1): 60 enrich POSTs for a held row (each answered bare
    at once, no model call) used to spend the account's shared StandardRateLimit window, so
    the next GET /updates/feed was a 429. Enrich now spends only its own bucket: past its
    cap it 429s ITSELF, and the feed still answers."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import app.api.v1.endpoints.updates as updates_endpoint

    def _refuse():
        raise RuntimeError("handler body not under test")

    monkeypatch.setattr(updates_endpoint, "get_news_cache_service", _refuse)
    monkeypatch.setattr(NewsEnrichRateLimit.dependency, "max_requests", 3)
    monkeypatch.setattr(StandardRateLimit.dependency, "max_requests", 2)
    api = FastAPI()
    api.include_router(updates_endpoint.router, prefix="/updates")
    api.dependency_overrides[deps.get_current_user_id] = lambda: "acct"
    api.dependency_overrides[deps.get_optional_user_id] = lambda: "acct"
    client = TestClient(api, raise_server_exceptions=False)

    def enrich():
        return client.post("/updates/news/enrich",
                           json={"scope": "__MARKET__", "article_ids": ["row-1"]}).status_code

    assert [enrich() != 429 for _ in range(3)] == [True] * 3
    assert enrich() == 429, "enrich is still capped — by its own bucket"
    assert client.get("/updates/feed", params={"scope": "__MARKET__"}).status_code != 429
    assert client.get("/updates/feed", params={"scope": "__MARKET__"}).status_code != 429
    assert client.get("/updates/feed", params={"scope": "__MARKET__"}).status_code == 429, (
        "the feed's own window is untouched by enrich and still capped"
    )


_ENRICH_ROUTES = [
    (module, handler) for module, handler, _, expected in GUARDED_ROUTES
    if expected is NewsEnrichRateLimit
]


def _walk(routes, endpoint):
    """Every dependency callable of the ONE route in `routes` whose endpoint is `endpoint`,
    flattened the way FastAPI resolves them (sub-dependencies included)."""
    from fastapi.routing import APIRoute

    found = [r for r in routes if isinstance(r, APIRoute) and r.endpoint is endpoint]
    assert len(found) == 1, f"{getattr(endpoint, '__name__', endpoint)} is mounted {len(found)} time(s)"
    calls, todo = [], list(found[0].dependant.dependencies)
    while todo:
        dep = todo.pop()
        calls.append(dep.call)
        todo.extend(dep.dependencies)
    return calls


def _flat_calls(module, handler):
    """Every dependency callable the route runs AS MOUNTED IN THE APP — the handler's own
    parameters, the decorator's and the module router's `dependencies=[...]` (which
    `_limiter_instances_on` cannot see), and anything `include_router(..., dependencies=...)`
    in api.py or `FastAPI(dependencies=...)` in main.py adds. Review #8: walking the module
    router's own route missed the last two — FastAPI merges them only into the NEW route the
    parent builds."""
    from app.main import app

    return _walk(app.routes, getattr(module, handler))


@pytest.mark.parametrize("module,handler", _ENRICH_ROUTES,
                         ids=[f"{m.__name__.rsplit('.', 1)[-1]}.{h}" for m, h in _ENRICH_ROUTES])
def test_enrich_routes_never_spend_the_shared_standard_bucket(module, handler):
    """Review #6 (r6-contract-enrich-2): the presence check above passes with
    `StandardRateLimit` added BESIDE `NewsEnrichRateLimit` — exactly the round-5 regression
    (a held row's re-sends drained the account's shared window the feed, report generation
    and watchlist adds use). All six enrich routes, every attachment point."""
    calls = _flat_calls(module, handler)
    assert any(c is NewsEnrichRateLimit.dependency for c in calls), (
        f"{module.__name__}.{handler} no longer runs NewsEnrichRateLimit"
    )
    assert not any(c is StandardRateLimit.dependency for c in calls), (
        f"{module.__name__}.{handler} spends the shared StandardRateLimit bucket — a held row's "
        f"re-sends 429 the account's feed, reports and watchlist adds"
    )


def test_the_enrich_route_walk_sees_every_attachment_point():
    """Anti-vacuity for the walk: a limiter attached through a decorator's, a router's, an
    `include_router(...)`'s or the app's `dependencies=[...]` is found on the mounted route."""
    from fastapi import APIRouter, FastAPI

    async def handler(_r: None = NewsEnrichRateLimit):
        return None

    child = APIRouter(dependencies=[StandardRateLimit])
    child.add_api_route("/x", handler, methods=["POST"], dependencies=[MarketRateLimit])
    parent = APIRouter()
    parent.include_router(child, prefix="/c", dependencies=[MarketFanoutRateLimit])
    app = FastAPI(dependencies=[NewsHistoryRateLimit])
    app.include_router(parent, prefix="/api")
    calls = _walk(app.routes, handler)
    for limiter in (StandardRateLimit, MarketRateLimit, NewsEnrichRateLimit,
                    MarketFanoutRateLimit, NewsHistoryRateLimit):
        assert any(c is limiter.dependency for c in calls), limiter
    # …and the real walk reads the app's mounted routes, not a module router's copy.
    assert "app.routes" in inspect.getsource(_flat_calls)


def test_the_enrich_routes_are_resolved_in_the_running_app():
    """The six handlers are each mounted exactly once in the app (the walk's `len == 1`), and
    the app adds no app-wide dependency of its own today."""
    from app.main import app

    assert not app.router.dependencies, "FastAPI(dependencies=...) now runs on every route"
    for module, handler in _ENRICH_ROUTES:
        _flat_calls(module, handler)


@pytest.mark.parametrize("module,handler", _ENRICH_ROUTES,
                         ids=[f"{m.__name__.rsplit('.', 1)[-1]}.{h}" for m, h in _ENRICH_ROUTES])
def test_enrich_routes_spend_exactly_their_own_bucket_and_the_market_ceiling(module, handler):
    """Review #7: the "never StandardRateLimit" pin passed with ANY other shared bucket added.
    Exactly: `NewsEnrichRateLimit` on all six, plus — on the five market-data routers only —
    the router's `MarketRateLimit` ceiling (auth.md §1a: never shorten that router call; a
    refused enrich still spends a market token, which the design doc says)."""
    carried = [c for c in _flat_calls(module, handler) if isinstance(c, _LIMITER_CLASSES)]
    expected = [NewsEnrichRateLimit.dependency]
    if module is not updates:
        expected.append(MarketRateLimit.dependency)
    assert sorted(map(id, carried)) == sorted(map(id, expected)), (
        f"{module.__name__}.{handler} spends {[type(c).__name__ for c in carried]} — enrich "
        f"re-sends must spend only their own bucket (and the market router's ceiling)"
    )
