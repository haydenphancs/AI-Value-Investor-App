"""Every `_inflight` leader must resolve its shared future on EVERY exit, including cancellation.

Two distinct defects live in this pattern, and the codebase has had both:

1. **The leader is cancelled.** `asyncio.CancelledError` is a `BaseException`, so it skips
   `except Exception` entirely. A `finally` that merely pops the dict stops NEW joiners while
   leaving every joiner already parked on `await inflight` hanging for the life of the process.

2. **A JOINER is cancelled.** Awaiting the shared future directly means the joiner's
   cancellation propagates INTO the future — cancelling it. The leader's later `set_result`
   then raises `InvalidStateError`, so a request whose data loaded perfectly 500s, and the
   other joiners get a `CancelledError` they never asked for. `asyncio.shield` is the fix.

Defect 2 is demonstrated below rather than asserted, because it is counter-intuitive enough
that a source-only guard would not survive someone "simplifying" the shield away.

`profit_power_service.py` is the reference implementation for both.
"""

from __future__ import annotations

import asyncio
import inspect
import re
from pathlib import Path

import pytest

_APP = Path(__file__).resolve().parents[1] / "app"
_SERVICES = _APP / "services"

# Listed modules OUTSIDE `app/services`, named relative to `app/`. The integration layer
# keeps no Supabase tier, but `integrations/fmp.py` merges identical in-flight GETs
# (2026-12-03) with the same shared-future shape, so the same two defects apply to it.
# NOT yet listed (they use an in-flight dict too and predate this entry):
# `integrations/coingecko.py`, `finra_short_interest.py`, `openfda.py`, `uspto.py`.
_APP_RELATIVE_PREFIXES = ("integrations/",)


def _module_path(name: str) -> Path:
    if name.startswith(_APP_RELATIVE_PREFIXES):
        return _APP / name
    return _SERVICES / name

# Every module using the shared-future dedup pattern. Adding one without adding it here is
# what let three of these drift — `test_no_inflight_service_is_missing_from_this_list` catches it.
# Modules that only JOIN another service's shared future and never create one. They are
# listed in `_INFLIGHT_MODULES` so the shield-on-join guards cover them, but the
# leader-resolves-its-future proofs do not apply: there is no leader frame here. Their
# `create_task(` is unrelated (a detached refund), so the Task-shape arm must not demand an
# `add_done_callback` on it.
_INFLIGHT_JOINERS_ONLY = {"chat_market_tools.py"}

_INFLIGHT_MODULES = [
    # The universe sweep is ~1.5 s and every tile on screen shares it, so a burst of
    # requests must collapse to ONE upstream call — and a caller that times out must not
    # cancel the shared fetch out from under the others.
    "price_service.py",
    # The close map is a 63-request / ~6.6 s sweep shared by every scanner and every
    # sector strip, so concurrent callers must collapse to one — and a caller that times
    # out must not cancel it out from under the rest.
    "market_movers_service.py",
    # A whale profile fans out over every suspect ticker at once and they collide on the
    # same symbol constantly, so the derivation (two ~24 KB price pulls) must collapse to
    # one — and a caller that times out must not cancel it for the rest.
    "corporate_actions_service.py",
    "profit_power_service.py",
    "growth_service.py",
    "earnings_service.py",
    "holders_service.py",
    "news_cache_service.py",
    "whale_service.py",
    "news_insight_service.py",
    "ticker_data_cache.py",
    "research_service.py",
    # Task-based rather than Future-based, and in a SUBPACKAGE — which is why it was
    # invisible twice over: the enumeration check below only looked for
    # `create_future()`, and `_source` silently skipped nested paths.
    "agents/ticker_report_data_collector.py",
    "commodity_service.py",
    # Added 2026-08-21 with the commodity cache pass: N concurrent viewers of the same
    # cold ticker each ran their own 600-day fetch AND their own pandas indicator pass.
    "technical_analysis_service.py",
    # Added with the ETF/index cache decomposition: neither had ANY dedup, so N concurrent
    # viewers of a cold SPY each ran the whole ~10-call fan-out including the 1.1 MB history.
    "etf_service.py",
    "index_service.py",
    # Added 2026-08-26 when index/ETF stopped awaiting Gemini inline and adopted crypto's
    # background-refresh shape. Crypto's own `create_task` had no owner and no done
    # callback at all, so a collected task left the snapshot defaults cached with nothing
    # logged. It is Task-based, not Future-based: `_ai_refresh_inflight` holds SYMBOLS, no
    # caller ever awaits the task, so the join/resolve arms below are trivially satisfied
    # and the arm that matters is `add_done_callback` — the in-flight entry must clear
    # from the task's own completion, which is what its `finally` does.
    "crypto_service.py",
    # Added 2026-09-17 with F15-3: the Tracking feed build (sparkline + insider fan-out over
    # the whole watchlist) is deduped per USER behind a shared future, so two clients of one
    # account (or a DELETE-driven invalidation storm) collapse to one build — and a joiner
    # that gives up must not cancel it for the leader's own client.
    "tracking_service.py",
    # Added 2026-12-18 with the dollar amounts that follow the price: split lookups are shared
    # between portfolios. Task-based; callers wait in `asyncio.wait` under a budget, which never
    # cancels the read when one of them gives up.
    "portfolio_live_amounts.py",
    # Added 2026-09-10 with the rotating chat starters. TWO shared futures, not one: the
    # editorial POOL (hourly) and the composed RESPONSE (15 min). The response build is the
    # one that matters — it is fronted by a 2.5 s `wait_for`, so without the shield the
    # first caller to hit that deadline would cancel the build every other caller is joined
    # to, and the leader's `set_result` would then raise InvalidStateError.
    "chat_starters_service.py",
    # Added 2026-09-23 with the Emerging Frontiers rotation + insights. The insights read is
    # joined by every Home build and every theme detail; the fit verdict dedups concurrent
    # checks of the same (ticker, theme) during a rotation run; the review read model is
    # shared by the cards and the detail screen.
    "theme_insights_service.py",
    "theme_rotation/llm_gate.py",
    "theme_rotation/read_model.py",
    # Added 2026-09-24 with Trillion-Dollar Club Bets. The Home group is joined by every
    # dashboard build behind a 6 s `wait_for`, so a joiner that gives up must not cancel the
    # shared read; a cancelled leader hands its joiners `TrillionClubBuildCancelled`.
    "trillion_club_service.py",
    # Added 2026-12-21 with the report's competitor map ("10-K first, then AI"). Task-based:
    # every report collection of one ticker joins one build behind COMPETITOR_MAP_TIMEOUT_SECONDS,
    # and a caller that gives up (or is cancelled) must leave the build running, so it is
    # stored for the next report; a task left by a closed event loop is dropped, never awaited.
    "competitor_map_service.py",
    # Added 2026-12-21 with the chart's E-marker cache (`/stocks/{t}/chart-events`): every
    # device opening one cold ticker joins one FMP `earnings` read; a joiner that gives up
    # must not cancel it, and a cancelled leader hands its joiners a normal exception.
    "chart_events_service.py",
    # The 2026-08-07 audit named only the six above. The anti-vacuity check at the bottom of
    # this file found sixteen more already using the same shared-future dedup, which is the
    # whole reason that check exists.
    "growth_snapshot_service.py",
    "health_check_service.py",
    "health_snapshot_service.py",
    "home_dashboard_service.py",
    "ip_intel_service.py",
    "journey_content_service.py",
    "money_moves_content_service.py",
    "ownership_snapshot_service.py",
    "profitability_snapshot_service.py",
    "revenue_breakdown_service.py",
    "signal_of_confidence_service.py",
    "signals_service.py",
    "valuation_snapshot_service.py",
    "widget_movers_service.py",
    # Added 2026-09-25 with the search listing rules. Task-based and never joined: search
    # is a keystroke, so no caller awaits the active-listing refresh — `_inflight` only
    # stops a burst of keystrokes starting duplicate 70k-row fetches, and the entry must
    # clear from the task's own completion (`add_done_callback`).
    "stock_search_service.py",
    # Added 2026-11-27 with the Insights move cards. Task-based and never joined: the jump
    # search's second-provider lookup runs as ONE detached task per process
    # (`fallback_inflight` on the episode), so a slow lookup never holds the sweep; the flag
    # clears from the task's own completion (`add_done_callback`) and `aclose` cancels it.
    "jump_web_search_service.py",
    # Added 2026-11-13 with the "Delisted" label. Task-based: ONE delisted-companies window
    # load, one EOD read per symbol and one resolution per (symbol, ET day), each held in
    # `_inflight` and cleared from the task's own completion (`add_done_callback`). Callers
    # wait with `asyncio.wait` (never cancels) and joins go through `asyncio.shield`, so a
    # screen that gives up after its 1.5 s budget never cancels the load the others share.
    "listing_status_service.py",
    # Added 2026-09-26 with the search-screen chips. Future-based: the first search sheet to
    # open computes the two lists and every concurrent opener joins it under `shield`, so a
    # sheet dismissed mid-fetch cannot cancel the computation the others are waiting on.
    "search_trending_service.py",
    # Added 2026-09-27 with the Updates news-tone chart. Future-based, profit_power shape: a
    # tab switch that cancels one viewer's request must not cancel the RPC another viewer of
    # the same (scope, window, ET day) is waiting on.
    "news_sentiment_trend_service.py",
    # Added 2026-09-25 with the Caydex Fair Value Estimate (model dcf-v1). Future-based,
    # profit_power shape: the leader resolves or fails the shared future, a cancelled leader
    # hands joiners a RuntimeError, and joiners attach through asyncio.shield.
    "dcf_fair_value_service.py",
    # Added 2026-09-01 with the Apple/Google set-password work. Reads the
    # `account_auth_methods` RPC on the `GET /users/me` path, which runs on every session
    # restore — so a cold cache with several restores in flight would fan out one RPC each.
    "auth_methods_service.py",
    # Added 2026-09-20 with the Insights earnings-window cap boost: ONE market-wide
    # `earnings-calendar` call per ET day PER PROCESS, behind a future keyed on the
    # ET date so a second in-process caller during the fetch joins it rather than
    # firing another (a future cannot dedup across Railway instances — each makes
    # its own single daily call). The joiner is shielded; the leader resolves the
    # future on every exit, including cancellation (`fut.cancel()` in the
    # BaseException arm), and `test_earnings_window_service.py` proves both at
    # runtime.
    "earnings_window_service.py",
    # Added 2026-10-29 with live earnings results: the live loop's single-day calendar
    # refresh (the previous trading day and today) sits behind a future keyed on
    # (round, ET date), so a second round started while one is fetching joins it rather than
    # firing another. Same shape as `earnings_window_service._run_once`: the joiner is
    # shielded and the leader resolves the future on every exit, including cancellation.
    "earnings_live_service.py",
    # Added 2026-10-01 with the zero-placeholder self-heal: one bounded live TAM compute
    # per (industry, sector) is shared by every report collecting that industry, and a
    # report cancelled mid-collect must not cancel it for the rest
    # (`test_industry_dossier_self_heal.py` proves leader- and joiner-cancel at runtime).
    "industry_dossier_service.py",
    # Added 2026-10-02 with report chat's live web search. Future-based leader per (user,
    # query, recency): two turns of ONE account asking the same thing join one Brave call and
    # one budget unit; a cancelled leader settles the future (and refunds in a detached task),
    # and joiners attach through `asyncio.shield`. Its per-turn guard is a Task joined the same
    # shielded way. Never shared across users (Brave allows transient storage only).
    "chat_web_search_service.py",
    # Added 2026-10-07 with the ownership tool's single-flight freshness check (review F4):
    # one probe-and-rebuild per ticker; concurrent questions join it under `asyncio.shield`
    # (the tool runs under a timeout), and a cancelled leader settles the future in `finally`.
    "chat_ownership_tool.py",
    # Added 2026-10-09 with Ask Cay AI's data tools. All four are Task-based (no bare
    # Future): every caller joins through `asyncio.shield`, the in-flight entry is cleared by
    # the task's own `add_done_callback` (never the caller's frame), and a caller that gives
    # up — a tool timeout, a cancelled chat turn — leaves the build running to warm its caches.
    # * the company profile + key executives, one upstream load per symbol (a profile-only
    #   and a full load are keyed apart, and a profile-only caller may join a full one);
    "company_facts_service.py",
    # * the company's own press releases, one fetch per symbol, waited on with a bound
    #   (`asyncio.wait`, which never cancels the task it waits on);
    "press_release_service.py",
    # * the financials tool, one build per (symbol, section) plus shared source reads;
    "chat_financials_tool.py",
    # * the Overview's fundamentals bundle (~15 upstream calls cold), one build per ticker
    #   shared by the screen, the key-facts read and every chat section that needs it.
    "stock_overview_service.py",
    # Added 2026-10-09 with Company Weekly (marketing Drop 2a): the ONE allow-listing FMP adapter
    # memoizes its upstream walks (the insider feed, profiles, 13F builds, logos) behind shared
    # futures — two series of one template build share the insider walk, and a series whose budget
    # runs out leaves the walk running to warm the memo instead of cancelling it for the others.
    "marketing/company_news_adapter.py",
    # Added 2026-10-20 with the paged chart history: ONE shared-build map behind the full
    # daily histories, the bucketed series, the intraday windows, the crypto hourly series
    # and `fetch_chart_data`'s result cache. Builds run as their own tasks, so a viewer
    # who leaves cannot cancel a multi-page history every other viewer is waiting on.
    "price_history_service.py",
    # Added 2026-10-22 with the Signal of Confidence buyback check. Future-based,
    # profit_power shape, keyed on (cik, sorted tags): concurrent chart builds for one
    # company share one round of SEC XBRL fetches; joiners attach through `asyncio.shield`,
    # and a cancelled leader fails the future with a RuntimeError before re-raising.
    "sec_concept_service.py",
    # Added 2026-10-22 with the Wiser weekly engine (migration 204): the Learn-only SEC reads
    # (submissions, annual XBRL facts, filing text) dedupe one weekly build's concurrent reads per
    # (cik[, accession]) through the same shielded-join shape.
    "learn_weekly/sec_facts.py",
    # Added 2026-12-03 with FMP request merging: identical concurrent GETs share ONE leader
    # task per (endpoint, query without the key). Every caller waits through
    # `asyncio.shield`, a cancelled leader fails the future with FMPUnavailableException,
    # and the task's own done callback settles a leader cancelled before its first step.
    "integrations/fmp.py",
    # Added 2026-12-03 with stale-while-revalidate on the seven stock-detail sections.
    # Task-based and never joined: a background rebuild is ONE task per (service, key) in a
    # strongly held registry, cleared from the task's own completion (`add_done_callback`)
    # and cancelled by the lifespan's `shutdown_revalidations`. It reads the owning
    # service's `_inflight` only to skip a rebuild already being built; the rebuild itself
    # is the service's strict getter, so the joins stay that service's shielded ones.
    "_stale_while_revalidate.py",
    # Added 2026-12-08 with the detail screens' after-hours line and 1D gray tail.
    # Future-based, profit_power shape, keyed on (symbol, session tag): every viewer of one
    # symbol in pre/after-hours shares ONE extended-bars read; joiners attach through
    # `asyncio.shield`, and a cancelled leader fails the future with a RuntimeError.
    "extended_hours_service.py",
    # Added 2026-12-10 with the weekly AI portfolio digest: one Task per (user, portfolio,
    # week, holdings hash), joined via asyncio.shield inside wait_for; the entry is cleared by
    # the task's own done callback and the lifespan cancels leaders at shutdown. The real join
    # guard is test_portfolio_digest_service.py::
    # test_a_caller_out_of_time_answers_generating_and_leaves_the_task_running.
    "portfolio_digest_service.py",
    # Added 2026-12-10 with the PORTFOLIO chat context: the grounding block is memoised 60 s
    # per (user, portfolio, fingerprint of entered rows) behind an _inflight dedup; outage
    # builds are never memoised.
    "portfolio_chat_context.py",
    # Added 2026-12-25 with the whole-company market cap. Task-based: every card of one stock page
    # asks about the same company at once and joins one read of its filing. Callers wait in
    # `asyncio.wait` under a budget, which never cancels the read; the entry is cleared by the
    # task's own done callback.
    "company_shares_service.py",
]


# ── Defect 2, demonstrated ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_an_unshielded_joiner_cancellation_breaks_the_leader():
    """The behaviour the shield exists to prevent. If this ever stops holding, asyncio has
    changed and the shields can be revisited."""
    loop = asyncio.get_running_loop()
    fut = loop.create_future()

    async def joiner():
        return await fut          # UNSHIELDED — the bug

    t = asyncio.create_task(joiner())
    await asyncio.sleep(0)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    await asyncio.sleep(0)

    assert fut.cancelled(), "the joiner's cancellation propagated into the SHARED future"
    with pytest.raises(asyncio.InvalidStateError):
        fut.set_result("data loaded fine")   # the leader, 500ing for no reason


@pytest.mark.asyncio
async def test_a_shielded_joiner_cancellation_leaves_the_leader_alone():
    loop = asyncio.get_running_loop()
    fut = loop.create_future()

    async def joiner():
        return await asyncio.shield(fut)

    t = asyncio.create_task(joiner())
    await asyncio.sleep(0)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    await asyncio.sleep(0)

    assert not fut.cancelled()
    fut.set_result("data loaded fine")       # must not raise
    assert fut.result() == "data loaded fine"


# ── Defect 1 + 2, pinned in source ───────────────────────────────────────────

def _source(name: str) -> str:
    """Read one listed module.

    `name` may carry a subdirectory (`agents/ticker_report_data_collector.py`). It used
    to be a bare filename joined onto `app/services`, so a module living in a subpackage
    resolved to a path that does not exist and the whole parametrised case SKIPPED —
    silently, and skips are not failures. Anything listed here must therefore exist:
    a typo or a move now fails loudly instead of quietly dropping coverage.
    """
    path = _module_path(name)
    assert path.exists(), (
        f"{name} is listed in _INFLIGHT_MODULES but does not exist at {path}. "
        f"If it moved, fix the path — do not let it skip."
    )
    return path.read_text()


# A local bound from an in-flight container:  `inflight = self._inflight.get(key)`,
# `fut = _AGENT_INFLIGHT[key]`, `shared = _whale_profile_inflight.get(id)` …
_INFLIGHT_BIND = re.compile(
    r"^\s*(\w+)\s*=\s*(?:await\s+)?[\w\.]*inflight\w*\s*(?:\.get\(|\[)",
    re.IGNORECASE,
)
# The direct-subscript join: `await self._inflight[key]`.
_SUBSCRIPT_JOIN = re.compile(r"await\s+(self\.)?_?\w*inflight\w*\[", re.IGNORECASE)


def _unshielded_joins(src: str) -> list:
    """Line numbers of `await <shared future>` with no `asyncio.shield`.

    Catches BOTH shapes. The original version matched only the direct SUBSCRIPT form,
    which meant it never saw a single real join in this repo: every site binds the
    future to a local first (`inflight = self._inflight.get(k)` … `return await
    inflight`), so the `[` the pattern required never appeared on the await line. All
    81 assertions passed while THIRTEEN unshielded joins across eight of the modules
    listed above were live — the exact defect this file is named for. Bind-then-await is
    the normal way to write it, so the narrow pattern was guaranteed to be vacuous.
    """
    bare = []
    bound = set()
    for i, line in enumerate(src.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        m = _INFLIGHT_BIND.match(line)
        if m:
            bound.add(m.group(1))
            continue
        if "shield" in line:
            continue
        if _SUBSCRIPT_JOIN.search(line):
            bare.append(i)
            continue
        for name in bound:
            if re.search(r"await\s+" + re.escape(name) + r"\b", line):
                bare.append(i)
                break
    return bare


@pytest.mark.parametrize("module", _INFLIGHT_MODULES)
def test_every_join_is_shielded(module):
    bare = _unshielded_joins(_source(module))
    assert not bare, (
        f"{module}: unshielded join at line(s) {bare}. A joiner that gives up would cancel "
        f"the SHARED future and make the leader's set_result raise InvalidStateError."
    )


def test_the_join_detector_is_not_vacuous():
    """Anti-vacuity for `_unshielded_joins` itself.

    The previous detector was green against a codebase where every join was unshielded,
    so the detector — not just the assertions — has to be pinned. Both shapes must be
    caught, and a shielded join of either shape must not be.
    """
    assert _unshielded_joins(
        "inflight = self._inflight.get(k)\nreturn await inflight\n"
    ) == [2], "bind-then-await (the shape every real site uses) must be caught"
    assert _unshielded_joins("return await self._inflight[k]\n") == [1], \
        "direct subscript must still be caught"
    assert _unshielded_joins(
        "inflight = self._inflight.get(k)\nreturn await asyncio.shield(inflight)\n"
    ) == [], "a shielded bind-then-await must pass"
    assert _unshielded_joins("return await asyncio.shield(self._inflight[k])\n") == [], \
        "a shielded subscript must pass"
    assert _unshielded_joins(
        "inflight = self._inflight.get(k)\n# return await inflight\n"
    ) == [], "a commented-out join is not a join"


@pytest.mark.parametrize("module", _INFLIGHT_MODULES)
def test_every_resolve_is_guarded(module):
    """A bare `set_result` / `set_exception` raises InvalidStateError if anything already
    resolved the future — which, before the shields, a cancelled joiner could do."""
    src = _source(module)
    offenders = []
    lines = src.splitlines()
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if re.search(r"\b\w*fut\w*\.set_(result|exception)\(", stripped):
            # 10 lines back, not 3: these sites routinely put a multi-line comment between
            # the `if not fut.done():` guard and the call it guards (explaining the
            # `_has_waiters` split), and a tight window reads those as unguarded.
            window = "\n".join(lines[max(0, i - 10): i + 1])
            if ".done()" not in window:
                offenders.append(i + 1)
    assert not offenders, (
        f"{module}: unguarded future resolution at line(s) {offenders} — wrap in "
        f"`if not <fut>.done():`"
    )


@pytest.mark.asyncio
async def test_a_cancelled_leader_does_not_strand_its_joiners():
    """The EXECUTABLE proof behind the source rule above. Not a regex — a real hang.

    This exists because the source rule is only as good as its correspondence to runtime
    behaviour, and the previous version of that rule had none: it matched a `.done()`-guarded
    `set_exception` that lives inside `except Exception`, an arm `CancelledError` skips.

    Drives the real `price_service._get_universe` — the hottest shared fetch in the app, which
    Home, the watchlist and the movers strip all block on. A leader is cancelled mid-fetch
    (a client disconnect, a timeout, a task-group teardown) while a joiner is already parked
    on `asyncio.shield(future)`. Before the fix the joiner waited forever AND the `finally`
    had already popped the key, so no later caller could adopt or re-settle it.
    """
    from app.services import price_service as ps

    started = asyncio.Event()

    async def _blocks_forever():
        started.set()
        await asyncio.sleep(3600)
        return []

    svc = ps.PriceService()
    svc._fetch_universe_pages = _blocks_forever
    ps._cache.clear()
    ps._inflight.clear()
    try:
        leader = asyncio.create_task(svc._get_universe())
        await asyncio.wait_for(started.wait(), timeout=2.0)
        joiner = asyncio.create_task(svc._get_universe())
        await asyncio.sleep(0.05)          # let the joiner park on the shared future

        leader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leader

        # The joiner must reach SOME terminal state. Cancelled or raising is fine — the
        # defect is waiting forever on a future nothing will ever settle.
        try:
            await asyncio.wait_for(joiner, timeout=2.0)
        except (asyncio.CancelledError, Exception) as exc:
            assert not isinstance(exc, asyncio.TimeoutError), (
                "the joiner is still parked on a future the cancelled leader never "
                "settled — every request sharing this fetch hangs for the life of the "
                "process, and the in-flight key is already gone so nothing can recover it"
            )
        finally:
            joiner.cancel()
    finally:
        ps._cache.clear()
        ps._inflight.clear()


@pytest.mark.parametrize("module", _INFLIGHT_MODULES)
def test_cancellation_cannot_leave_a_future_pending(module):
    """A joiner must never be left waiting on something that will never settle.

    There are TWO shapes here and they need different proofs, because the hazard is
    different:

    * **Bare `Future`** — nothing settles it but the leader, so the leader must resolve
      it on EVERY exit including cancellation: an explicit `except asyncio.CancelledError`
      arm, or a tail that resolves it while still pending. Popping the dict is not
      enough — that stops new joiners and strands the existing ones forever.

    * **`Task` / `ensure_future`** — a Task always settles itself (result, exception, or
      cancelled), so a joiner can never hang. What CAN go wrong is the map entry
      outliving nothing or, worse, being removed while the task still runs, so the next
      caller starts a duplicate fan-out. The proof there is that the entry is cleared
      from the task's own completion, not from the leader's frame.

    Asserting the Future proof against a Task module is a category error — that is what
    this arm previously did to `agents/ticker_report_data_collector.py` the moment it
    was listed.
    """
    src = _source(module)
    creates_future = "create_future()" in src
    creates_task = "ensure_future(" in src or "create_task(" in src
    if not (creates_future or creates_task):
        pytest.skip(f"{module} does not create shared awaitables")

    if creates_future:
        # Two valid shapes, and the previous version of this check conflated them:
        #
        #   (a) an explicit `except asyncio.CancelledError` / `except BaseException` arm, or
        #   (b) a `finally:` block that settles a still-pending future — `finally` DOES run
        #       on cancellation, so this is equally correct and is what 10 of the services
        #       here actually use.
        #
        # ⚠️ The old rule accepted a third thing, and that made the whole file vacuous:
        #
        #     re.search(r"if not \w*fut\w*\.done\(\):\s*\n\s*\w*fut\w*\.set_...", src)
        #
        # unanchored, so it matched that line inside `except Exception` — an arm
        # `CancelledError` skips, because it is a `BaseException`. Every leader has that
        # line, so the assertion passed for all of them, including the three that genuinely
        # strand their joiners. Anchoring shape (b) to the `finally` BODY is the whole fix;
        # `test_a_cancelled_leader_does_not_strand_its_joiners` is the executable proof.
        settles_in_finally = any(
            re.search(r"if not \w+\.done\(\):", body)
            and re.search(r"\.set_(result|exception)\(", body)
            for body in re.findall(r"finally:\n((?:[ \t]+[^\n]*\n)+)", src)
        )
        settles = (
            "except asyncio.CancelledError" in src
            or "except BaseException" in src
            or settles_in_finally
        )
        assert settles, (
            f"{module} creates a shared future but settles it only in `except Exception`, "
            f"an arm `CancelledError` skips. A cancelled leader (client disconnect, "
            f"timeout, task-group teardown) leaves every joiner parked on "
            f"`asyncio.shield(future)` waiting for the life of the process, and "
            f"`finally: pop` has already removed the key so no later caller can adopt or "
            f"re-settle it. Add the arm (index_service.py) or settle in `finally` "
            f"(auth_methods_service.py)."
        )

    if creates_task and not creates_future and module not in _INFLIGHT_JOINERS_ONLY:
        assert "add_done_callback(" in src, (
            f"{module} shares a Task but never clears its in-flight entry from the "
            f"task's own completion. Clearing it in the LEADER's `finally` drops a "
            f"still-running task from the map when the leader is cancelled, so the next "
            f"caller starts a duplicate fan-out."
        )


# A CONCURRENCY CEILING is not a shared future. `settings.MAX_GLOBAL_INFLIGHT_REPORTS`
# is an integer that bounds how many reports may run at once; it is never awaited by
# anyone. Testing for the bare substring "inflight" swept
# `research_reconciliation_service.py` in on that name alone the moment it grew an
# unrelated `create_task`, and listing a module here that does not participate is worse
# than leaving it out — every parametrized assertion above would pass vacuously over it
# while reading as coverage.
#
# Deliberately narrow: only a `settings.` reference is discounted. The real shapes stay
# in, and they vary a lot — a dict (`self._inflight[k]`), a SET of keys
# (`_ai_refresh_inflight.add(symbol)`), and a single-slot class attribute
# (`JourneyContentService._inflight = future`) are all this pattern. Matching the
# container's *syntax* instead lost all three, which is what the reverse-direction
# assertion below now catches.
_SETTINGS_CEILING = re.compile(r"\bsettings\.\w*INFLIGHT\w*", re.IGNORECASE)


def _uses_inflight_pattern(src: str) -> bool:
    body = "\n".join(
        "" if line.strip().startswith("#") else line for line in src.splitlines()
    )
    body = _SETTINGS_CEILING.sub("", body)
    if "inflight" not in body.lower():
        return False
    # A shared awaitable is a shared awaitable: `loop.create_future()` and
    # `asyncio.ensure_future(...)` / `asyncio.create_task(...)` have the SAME
    # cancellation hazard — a joiner that gives up cancels the object everyone else
    # is waiting on. Looking only for `create_future()` is what hid
    # `agents/ticker_report_data_collector.py` from this check entirely.
    return any(tok in body for tok in
               ("create_future()", "ensure_future(", "create_task("))


def test_no_inflight_service_is_missing_from_this_list():
    """Anti-vacuity. A new service adopting the pattern must be added above, or it is
    unguarded and this file silently says nothing about it."""
    found = set()
    for path in _SERVICES.rglob("*.py"):
        if _uses_inflight_pattern(path.read_text()):
            found.add(str(path.relative_to(_SERVICES)))
    # Modules listed from outside `app/services` are held to the reverse direction below
    # (still detected); the forward sweep stays over `app/services` only.
    for name in _INFLIGHT_MODULES:
        if name.startswith(_APP_RELATIVE_PREFIXES):
            path = _module_path(name)
            if path.exists() and _uses_inflight_pattern(path.read_text()):
                found.add(name)
    missing = found - set(_INFLIGHT_MODULES)
    assert not missing, (
        f"services using the in-flight pattern but absent from _INFLIGHT_MODULES: "
        f"{sorted(missing)}"
    )
    # THE OTHER DIRECTION, and the one the tightening above could break. A detector that
    # stops recognising the pattern makes every parametrized assertion in this file pass
    # over a shrinking set while still reading green, which is precisely the vacuity the
    # `_unshielded_joins` rewrite was needed for.
    undetected = set(_INFLIGHT_MODULES) - found
    assert not undetected, (
        f"listed as in-flight services but no longer DETECTED as such: "
        f"{sorted(undetected)} — the detector has been narrowed too far and this file's "
        f"coverage is silently shrinking"
    )


def test_the_inflight_detector_distinguishes_a_ceiling_from_a_shared_future():
    """Anti-vacuity for the detector itself.

    Every shape below is real: the first two are `research_reconciliation_service.py`
    after it grew a fire-and-forget notice task, and the last three are the dict, set and
    single-slot forms actually used in `_INFLIGHT_MODULES`.
    """
    assert not _uses_inflight_pattern(
        "backlog = settings.MAX_GLOBAL_INFLIGHT_REPORTS - slots\n"
        "loop.create_task(notify())\n"
    ), "a settings CEILING plus an unrelated task is not the shared-future pattern"
    assert not _uses_inflight_pattern(
        "# waits for ~MAX_GLOBAL_INFLIGHT_REPORTS to drain\nloop.create_task(notify())\n"
    ), "a comment mentioning the word is not the pattern either"
    assert _uses_inflight_pattern(
        "fut = self._inflight.get(k)\nfut = loop.create_future()\n"
    ), "the dict form must still be detected"
    assert _uses_inflight_pattern(
        "_ai_refresh_inflight.add(symbol)\nasyncio.create_task(refresh())\n"
    ), "the SET-of-keys form must still be detected"
    assert _uses_inflight_pattern(
        "JourneyContentService._inflight = future\nfuture = loop.create_future()\n"
    ), "the single-slot class-attribute form must still be detected"
