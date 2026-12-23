"""iOS `APIEndpoint.authPolicy` must agree with the backend dependency on the same route.

Why this exists. `authPolicy`'s predecessor was `requiresAuth: Bool`, ending in
`default: return true`, and that one line was WRONG for 27 of the 42 endpoints it swept up:
watchlist, tracking, every portfolio route, the nine research routes, `/users/me/credits` and
analytics were guest-capable on the backend, and two more were fully public.

(The nine research routes plus the two report routes have since moved to `.signInRequired` by
product decision — AI generation costs real money per call and its guest metering was
bypassable. They are listed under the strict set below.)

Nothing enforced the flag, so the drift was invisible. The moment `APIClient` started honouring
it — which is the whole point of the fix — a wrong `.signInRequired` would have deleted a
working feature for every signed-out user, and a wrong `.guestAllowed` would put the sign-in
prompt back to being a silently-reverted button.

This is the same guard-rail role as the schema-parity tests: a failure here is a real bug that
ships, not a style nit. Source-level on both sides, so it needs no app build and no network.
"""

import re
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_ENDPOINT_SWIFT = _REPO / "frontend/ios/ios/Core/Services/APIEndpoint.swift"
_ENDPOINTS_DIR = _REPO / "backend/app/api/v1/endpoints"

# Backend dependency → the policy iOS must declare.
#
# ⚠️ RE-CLASSIFIED 2026-09-07 (account-only). The five `*_identity` wrappers used to resolve a
# signed-out caller to a per-install guest; they now delegate to `get_current_user` and raise.
# They are STRICT, and listing them as guest-capable would make every assertion below assert
# the opposite of the truth.
#
# Two genuinely guest-capable dependencies remain:
#   • `get_identity_only_user` — analytics. The one dependency that must never raise
#     (`.claude/rules/auth.md` §4).
#   • `get_current_user_or_guest` — admin only, and those routes are gated a second time by
#     `_authorize_admin`, which is the real check.
# `get_optional_user_id` has zero call sites now; it stays listed so that its RETURN would be
# caught rather than silently re-opening a route.
_GUEST_DEPS = {
    "get_current_user_or_guest",
    "get_identity_only_user",
    "get_optional_user_id",
}
_STRICT_DEPS = {
    "get_current_user",
    "get_current_user_id",
    "get_learn_identity",
    "get_profile_identity",
    "get_research_identity",
    # `get_chat_identity` was MISSING from the old _GUEST_DEPS, which made all 7 chat routes
    # invisible to both scanners in this file. Fixed while re-classifying.
    "get_chat_identity",
    "get_watchlist_identity",
}


def _swift_source() -> str:
    assert _ENDPOINT_SWIFT.exists(), f"missing {_ENDPOINT_SWIFT}"
    return _ENDPOINT_SWIFT.read_text()


def _auth_policy_block(src: str) -> str:
    """The body of `var authPolicy`, up to the `requiresAuth` alias that follows it.

    Comment lines are stripped: the prose here deliberately quotes the old `default: true`
    it replaced, and a naive scan would read that as a live default arm.
    """
    start = src.index("var authPolicy: AuthPolicy {")
    end = src.index("var requiresAuth: Bool", start)
    return "\n".join(
        line for line in src[start:end].splitlines()
        if not line.strip().startswith("//")
    )


def _policy_by_case(src: str) -> dict[str, str]:
    """case name → "public" | "guestAllowed" | "signInRequired".

    Handles multi-line case lists: `case .a, .b,` / `     .c:` — the dominant style in this
    switch, so a line-must-start-with-`case` parser silently sees almost nothing.
    """
    block = _auth_policy_block(src)
    policies: dict[str, str] = {}
    pending: list[str] = []
    collecting = False
    for line in block.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("case "):
            collecting = True
        if collecting:
            pending += re.findall(r"\.([A-Za-z_][A-Za-z0-9_]*)", stripped)
            if stripped.endswith(":"):
                collecting = False
            continue
        m = re.search(r"return \.(public|guestAllowed|signInRequired)\b", stripped)
        if m:
            for name in pending:
                policies[name] = m.group(1)
            pending = []
    return policies


def _declared_cases(src: str) -> set[str]:
    """Every `case x` declared on the enum itself (before the `path` computed property)."""
    head = src[src.index("enum APIEndpoint: Sendable {"):src.index("nonisolated var path: String")]
    return {
        m.group(1)
        for m in re.finditer(r"^\s{4}case ([a-z][A-Za-z0-9_]*)", head, flags=re.MULTILINE)
    }


# ── the property itself ──────────────────────────────────────────────────────

def test_auth_policy_has_no_default_arm():
    """Exhaustiveness is the guard-rail: a new endpoint must not COMPILE until someone decides
    its policy. A `default:` would silently reinstate the exact bug this replaced."""
    block = _auth_policy_block(_swift_source())
    assert "default:" not in block, (
        "authPolicy must stay exhaustive — a default arm lets a new endpoint inherit a policy "
        "nobody chose, which is how 27 endpoints ended up mislabelled"
    )


def test_every_endpoint_case_has_a_policy():
    src = _swift_source()
    declared = _declared_cases(src)
    policies = _policy_by_case(src)
    missing = declared - policies.keys()
    assert not missing, f"endpoint cases with no authPolicy arm: {sorted(missing)}"


def test_policies_are_not_all_one_value():
    """Sanity check on the parser itself — if the regex silently stopped matching, every other
    assertion here would pass vacuously.

    All three values still occur after the account-only change, but only just: `.guestAllowed`
    now has exactly ONE member (`trackEvents`) and `.public` has eleven. That makes the set alone
    a weak canary — a parser that found three arms would satisfy it — so the count floor below
    is the half that actually holds.
    """
    policies = _policy_by_case(_swift_source())
    assert len(policies) >= 140, (
        f"only {len(policies)} endpoint cases parsed — the switch has ~147, so the regex has "
        "drifted and every assertion in this file is now vacuous"
    )
    values = set(policies.values())
    assert values == {"public", "guestAllowed", "signInRequired"}, values


# ── the contract with the backend ────────────────────────────────────────────

def _router_level_deps(source: str) -> set[str]:
    """Dependencies declared on the ROUTER, which apply to every route in that module.

    ⚠️ Without this, both scanners below are blind to the account-only gating. The ~56
    market-data routes are closed by `APIRouter(dependencies=[Depends(get_current_user_id)])`
    rather than per route — deliberately, so a route added tomorrow is authenticated by
    default — and a per-route `Depends(...)` scan sees none of it. When that gating landed the
    whole 8,818-test suite stayed green, which is exactly how a guard goes vacuous.
    """
    # ANCHORED at the start of a line, on the RAW source (2026-11-27, migration 216). A bare
    # `find("router = APIRouter(")` also matches `widget_holdings_router = APIRouter(` (and
    # `widget_client_router = …`) — the substring is inside the longer name — so the module
    # docstring quoting a secondary router's declaration, or that router being declared first,
    # would have every strict widget route scanned with the GRANT dependency instead.
    m = re.search(r"^router = APIRouter\(", source, re.M)
    if m is None:
        return set()
    i = m.start()
    # Paren-BALANCED, not `[^)]*`. The argument list is `dependencies=[Depends(get_current_user_id)]`,
    # which contains nested parens — a non-greedy or negated-class match stops at the FIRST `)`,
    # captures `dependencies=[Depends(get_current_user_id`, and finds no `Depends(...)` in it.
    # That is not hypothetical: it is what this helper did on its first draft, and the strict
    # floor in `test_the_guest_surface_is_only_analytics_and_admin` is what caught it (88 routes
    # scanned as strict instead of ~140). Without that floor it would have silently under-reported
    # for good.
    start = source.index("(", i + len("router = "))
    depth = 0
    for j in range(start, len(source)):
        if source[j] == "(":
            depth += 1
        elif source[j] == ")":
            depth -= 1
            if depth == 0:
                return set(re.findall(r"Depends\((\w+)\)", source[start : j + 1]))
    return set()


# ── the secondary routers (widget.py) ────────────────────────────────────────────────
#
# `_backend_strict_routes` splits on `@router.` and reads only `router = APIRouter(`, so it is
# BLIND to any other router. Two exist on purpose, both in widget.py, each authenticated by ONE
# non-session credential; pinned here so a third router — or a route added to either — cannot
# land without a test change.
_SECONDARY_ROUTERS = {
    # market widget token (auth.md §8a): the one market-wide route
    "widget_client_router": ({"get_widget_caller"}, {("get", "/market-mover")}),
    # the Holdings grant (migration 216): the data route and revoke-by-key, nothing else
    "widget_holdings_router": (
        {"get_holdings_grant_caller"},
        {("get", "/holdings-mover"), ("post", "/holdings-grant/revoke")},
    ),
}


def _strip_py_comments(source: str) -> str:
    return "\n".join(re.sub(r"(^|\s)#.*$", "", line) for line in source.splitlines())


def _secondary_routers(source: str) -> dict[str, tuple[set[str], set[tuple[str, str]]]]:
    """{name: (router-level deps, {(method, path)})} for every `<name> = APIRouter(` that is not
    the plain `router`, on comment-stripped source."""
    code = _strip_py_comments(source)
    out: dict[str, tuple[set[str], set[tuple[str, str]]]] = {}
    for m in re.finditer(r"^(\w+) = APIRouter\((.*)$", code, re.M):
        name = m.group(1)
        if name == "router":
            continue
        deps = set(re.findall(r"Depends\((\w+)\)", m.group(2)))
        routes = {
            (rm.group(1), rm.group(2))
            for rm in re.finditer(
                rf"^@{name}\.(get|post|put|patch|delete)\(\s*['\"]([^'\"]*)['\"]", code, re.M)
        }
        out[name] = (deps, routes)
    return out


def test_the_secondary_routers_are_exactly_the_two_widget_extension_routers():
    found: dict[str, tuple[set[str], set[tuple[str, str]]]] = {}
    for py in sorted(_ENDPOINTS_DIR.glob("*.py")):
        for name, spec in _secondary_routers(py.read_text()).items():
            assert name not in found, f"{name} declared twice"
            found[name] = spec
            assert py.name == "widget.py", f"a secondary router in {py.name}: {name}"
    assert found == _SECONDARY_ROUTERS, found


def test_the_plain_router_is_declared_before_the_secondary_ones():
    """On the RAW source (docstrings are not comments): the strict router must be the first
    `router = APIRouter(` line, ahead of both secondary declarations."""
    src = (_ENDPOINTS_DIR / "widget.py").read_text()
    strict = re.search(r"^router = APIRouter\(", src, re.M)
    assert strict is not None
    for name in _SECONDARY_ROUTERS:
        sec = re.search(rf"^{name} = APIRouter\(", src, re.M)
        assert sec is not None and strict.start() < sec.start(), name
    assert _router_level_deps(src) == {"get_current_user_id"}


def test_the_router_scan_survives_a_secondary_declaration_quoted_in_the_docstring():
    """The mutation the anchor exists for: paste the holdings router's declaration into the
    module docstring (above the strict router). The un-anchored `find` matched it as `router =
    APIRouter(` and reported the GRANT dependency for every strict widget route."""
    src = (_ENDPOINTS_DIR / "widget.py").read_text()
    pasted = src.replace(
        '"""\nHome-screen widget endpoints',
        '"""\nwidget_holdings_router = APIRouter(dependencies=[Depends(get_holdings_grant_caller)])\n'
        'Home-screen widget endpoints', 1,
    )
    assert pasted != src, "mutation anchor drifted"
    assert _router_level_deps(pasted) == {"get_current_user_id"}
    # The old, un-anchored scan is fooled by exactly this paste — the reason for the anchor.
    i = pasted.find("router = APIRouter(")
    assert "get_holdings_grant_caller" in pasted[i:i + 120]


@pytest.mark.parametrize("label,old,new", [
    ("a third route on the holdings router",
     '@router.put("/push-token"',
     '@widget_holdings_router.get("/extra")\nasync def _x():\n    return {}\n\n\n@router.put("/push-token"'),
    ("a session dependency on the holdings router",
     "widget_holdings_router = APIRouter(dependencies=[Depends(get_holdings_grant_caller)])",
     "widget_holdings_router = APIRouter(dependencies=[Depends(get_holdings_grant_caller), "
     "Depends(get_current_user_id)])"),
    ("a third secondary router",
     "widget_client_router = APIRouter(dependencies=[Depends(get_widget_caller)])",
     "widget_client_router = APIRouter(dependencies=[Depends(get_widget_caller)])\n"
     "widget_extra_router = APIRouter()"),
])
def test_the_secondary_router_pin_catches_each_mutation(label, old, new):
    src = (_ENDPOINTS_DIR / "widget.py").read_text()
    assert old in src, f"mutation anchor drifted: {label}"
    assert _secondary_routers(src.replace(old, new, 1)) != _SECONDARY_ROUTERS, label


def _backend_strict_routes() -> set[tuple[str, str]]:
    """(method, path-with-{params}) for every route taking a STRICT auth dependency."""
    strict: set[tuple[str, str]] = set()
    for py in sorted(_ENDPOINTS_DIR.glob("*.py")):
        text = py.read_text()
        router_deps = _router_level_deps(text)
        # Split on the decorator so each chunk is one handler.
        for chunk in re.split(r"(?=@router\.)", text):
            m = re.match(r'@router\.(get|post|put|patch|delete)\(\s*[\'"]([^\'"]*)[\'"]', chunk)
            if not m:
                continue
            method, path = m.group(1).upper(), m.group(2)
            signature = chunk[: chunk.find("):") + 2] if "):" in chunk else chunk[:2000]
            deps_used = set(re.findall(r"Depends\((\w+)\)", signature)) | router_deps
            if deps_used & _STRICT_DEPS:
                strict.add((method, path))
    return strict


def test_backend_strict_routes_are_discoverable():
    """Guards the scanner: if the decorator regex drifts, the parity assertion below would
    pass by finding nothing."""
    strict = _backend_strict_routes()
    assert len(strict) >= 10, f"expected the known strict-auth routes, found {sorted(strict)}"
    # The reported bug's route must be in there.
    assert ("POST", "/{whale_id}/follow") in strict



# The report's two routes, each paired with the backend route its APIEndpoint path names
# (2026-12-21). The cached read is a path of its OWN — never a flag on the paid route, which a
# server that does not know it would ignore and bill — so it must be a strict route itself.
_REPORT_PAIRS = [
    ("getTickerReport", "/api/v1/stocks/\\(ticker)/report", "/{ticker}/report"),
    ("getCachedTickerReport", "/api/v1/stocks/\\(ticker)/report/cached", "/{ticker}/report/cached"),
]


def _swift_paths(src: str) -> dict[str, str]:
    """case name → the literal its `path` arm returns, for `case .x(let ticker, _):` arms."""
    block = src[src.index("nonisolated var path: String {"):src.index("nonisolated var method: HTTPMethod {")]
    block = "\n".join(line for line in block.splitlines() if not line.strip().startswith("//"))
    return dict(re.findall(r'case \.(\w+)\(let ticker, _\):\s*return "([^"]+)"', block))


@pytest.mark.parametrize("case_name,swift_path,backend_path", _REPORT_PAIRS)
def test_each_report_route_the_app_calls_is_a_strict_backend_route(case_name, swift_path, backend_path):
    assert _swift_paths(_swift_source()).get(case_name) == swift_path, (
        f"{case_name} calls another path — re-pair it with its backend route")
    # The route is declared on the report router (mounted under /stocks) AND takes a strict
    # dependency: a signed-out caller is refused before any read, matching `.signInRequired`.
    ticker_report = (_ENDPOINTS_DIR / "ticker_report.py").read_text()
    assert f'@router.get("{backend_path}")' in ticker_report, f"no GET {backend_path} on the report router"
    api = (_ENDPOINTS_DIR.parent / "api.py").read_text()
    assert re.search(r'include_router\(ticker_report\.router, prefix="/stocks"', api), "the report router moved"
    assert ("GET", backend_path) in _backend_strict_routes(), (
        f"GET {backend_path} takes no strict auth dependency, but {case_name} is `.signInRequired`")


@pytest.mark.parametrize("label,swift,server", [
    ("the app calls the paid route's path",
     ('return "/api/v1/stocks/\\(ticker)/report/cached"', 'return "/api/v1/stocks/\\(ticker)/report"'), None),
    ("the server's cached read is not strict", None,
     ("    user: dict = Depends(get_current_user),  # account-only, exactly like the report door\n",
      "    user: dict = Depends(get_current_user_or_guest),\n")),
    ("the server mounts it elsewhere", None, ('@router.get("/{ticker}/report/cached")', '@router.get("/{ticker}/cached")')),
])
def test_the_report_pairing_kills_its_mutants(monkeypatch, label, swift, server):
    """Anti-vacuity, in memory (no file on disk changes): each mutation fails the pairing."""
    test_each_report_route_the_app_calls_is_a_strict_backend_route(*_REPORT_PAIRS[1])  # the real pair passes
    real_read = Path.read_text
    targets = {_ENDPOINT_SWIFT.resolve(): swift, (_ENDPOINTS_DIR / "ticker_report.py").resolve(): server}
    for path, change in targets.items():
        if change:
            assert real_read(path).count(change[0]) == 1, f"mutation anchor drifted: {label}"

    def _read(self, *a, **k):
        text = real_read(self, *a, **k)
        change = targets.get(self.resolve())
        return text.replace(change[0], change[1]) if change else text

    monkeypatch.setattr(Path, "read_text", _read)
    with pytest.raises(AssertionError):
        test_each_report_route_the_app_calls_is_a_strict_backend_route(*_REPORT_PAIRS[1])


@pytest.mark.parametrize(
    "case_name",
    [
        # The 15 genuinely strict-auth endpoints. Listed explicitly rather than derived, so a
        # backend route that LOSES its auth dependency is caught too.
        "followWhale", "unfollowWhale", "getWhaleActivity",
        "getCurrentUser", "updateProfile", "deleteAccount", "claimGuestData",
        "getMySubscription", "getMySettings", "updateMySettings",
        "registerDevice", "unregisterDevice", "verifyPurchase",
        "signOut", "changePassword",
        # AI generation moved here from guest-capable: metering keyed on a client-supplied
        # X-Guest-Id, so rotating the header bought unlimited ~17-Gemini-call reports. BOTH
        # generation paths must be listed (`/research/generate` and `GET /stocks/{t}/report`)
        # or the gate leaks through the one that isn't.
        "generateResearch", "getResearchStatus", "getResearchReport",
        "getResearchReportPDF", "regenerateResearchReportPDF", "getResearchTickerReport",
        "getMyReports", "rateReport", "deleteReport",
        "getTickerReport", "prewarmReportCollection",
        # The report's free cached read (`GET /stocks/{ticker}/report/cached`, 2026-12-21): the
        # plan-change re-read of a report with no saved row. A strict route of its own, paired
        # below (`test_each_report_route_the_app_calls_is_a_strict_backend_route`).
        "getCachedTickerReport",
        # The app's WidgetKit push-token upload (PUT /widget/push-token, migration 216): a strict
        # `get_current_user` route; the holdings-mover / revoke routes have NO APIEndpoint case
        # (the extension calls them with its grant key, outside APIClient).
        "registerWidgetPushToken",
        # The Saturday summary's record (PUT /portfolios/digest/schedule, migration 220): the
        # account's own setting on the strict `get_watchlist_identity` route (2026-12-13).
        "setPortfolioDigestSchedule",
    ],
)
def test_strict_endpoints_are_signInRequired(case_name):
    policies = _policy_by_case(_swift_source())
    assert policies.get(case_name) == "signInRequired", (
        f"{case_name} hits a strict `get_current_user(_id)` route; marking it anything else "
        f"means a tokenless tap spends a round trip to be refused and then fails silently"
    )


@pytest.mark.parametrize(
    "case_name",
    [
        # ⚠️ THIS LIST WAS INVERTED 2026-09-07. Every name below used to be pinned as
        # `.guestAllowed`, with a comment explaining that gating it "removes a working feature
        # from every signed-out user". That was true, and it is now the intended cost: FMP's
        # signed Order Form grants End-User Display Rights only — their data may be shown
        # solely "through the Licensee's authenticated platform" — and Public External Display
        # was declined on 2026-09-04.
        #
        # The list is KEPT rather than deleted because its job simply reversed. It used to stop
        # these drifting closed; it now stops them drifting back OPEN, one plausible-looking
        # commit at a time. Every name here is a route that worked signed-out within living
        # memory, so each is a candidate for a well-meaning "restore guest access" change.
        "getWatchlist", "addToWatchlist", "removeFromWatchlist",
        "getTrackingAssets", "bulkUpdateHoldings", "getPortfolioInsights",
        "getPortfolios", "createPortfolio", "renamePortfolio", "deletePortfolio",
        "setPortfolioTickers", "setPortfolioHoldings", "reorderPortfolios",
        "getPortfolioInsightsForPortfolio", "activatePortfolio",
        # The holdings' quality mix (2026-12): FMP-derived ratings of the user's own book.
        "getPortfolioQuality",
        # The weekly AI portfolio summary (2026-12-10): FMP-derived weekly moves of the user's
        # own holdings, written by the model — both the read and the explicit-tap generate.
        "getPortfolioDigest", "generatePortfolioDigest",
        "getUserCredits",
        # Whales / 13F — FMP's Institutional Ownership package plus congress disclosures.
        "getWhaleList", "getWhaleProfile",
        "getWhaleTradeGroups", "getWhaleTradeGroupDetail", "getSignalDetail",
        # Trillion-Dollar Club Bets: the same FMP 13F extract plus FMP market caps
        # (2026-09-24). New, not re-gated — listed so it can never be born open.
        "getTrillionClubDetail",
        # Learn. Note this content is OURS — `learn.py` imports no FMP — so the licence does
        # not compel these three; the hard wall does. Recorded so a future reader knows Learn
        # can be re-opened without touching the FMP contract, if the wall is ever softened.
        "getJourney", "getMoneyMoves", "getBooksAudio",
        # Investor profile. Captured during onboarding, which NOW runs after sign-in — the
        # gate order in `iosApp.swift` is disclaimer → sign-in → onboarding. Reverse that and
        # `APIClient` refuses the PUT before it leaves the device and every onboarding answer
        # is dropped silently. That ordering is the precondition for this pair being here.
        "getMyInvestorProfile", "updateMyInvestorProfile",
        # Market data that took NO backend dependency at all before the redesign, and so was
        # correctly `.public` here. These two are the plainest statement of the licence
        # problem: `/stocks/{t}/holders` and `/stocks/{t}/news/enrich` served FMP data to
        # anyone on the internet.
        "getHoldersData", "enrichStockNews",
        # The search-screen chips (2026-09-26): FMP-derived names, and a pick needs an account
        # by product decision — born gated.
        "getSearchTrending", "recordSearchPick",
        # The chart scroll-back pages (`/{asset}/{symbol}/chart/history`, all five routers)
        # and the crypto range-switch chart (`/crypto/{symbol}/chart`), 2026-10-20: FMP /
        # CoinGecko price history behind the router-level strict dependency — born gated.
        "getChartHistory", "getCryptoChart",
        # The ETF / index / commodity bars-only chart (`/{asset}/{symbol}/chart`, 2026-10-21):
        # the same licensed price bars as their detail payloads — born gated.
        "getAssetChart",
        # The detail header's after-hours line + 1D gray tail
        # (`/{asset}/{symbol}/extended-hours`, 2026-12-08): licensed intraday bars — born gated.
        "getExtendedHours",
    ],
)
def test_account_only_endpoints_are_gated(case_name):
    """Was `test_guest_capable_endpoints_are_not_gated` — same list, opposite assertion."""
    policies = _policy_by_case(_swift_source())
    assert policies.get(case_name) == "signInRequired", (
        f"{case_name} is {policies.get(case_name)!r}, but it serves FMP data or the caller's "
        "own data to a signed-out caller. End-User Display Rights permit neither."
    )


def _routes_by_dep(deps: set[str]) -> set[tuple[str, str, str]]:
    """(module, method, path) for every route whose signature uses one of `deps`.

    The MODULE is part of the key deliberately: decorator paths are router-relative, and
    several routers declare `@router.get("")` for their collection endpoint. Keying on
    (method, path) alone collapses watchlist's `GET ""` onto every other `GET ""`, which
    made an earlier version of the overlap check below report a phantom conflict.
    """
    found: set[tuple[str, str, str]] = set()
    for py in sorted(_ENDPOINTS_DIR.glob("*.py")):
        text = py.read_text()
        router_deps = _router_level_deps(text)
        for chunk in re.split(r"(?=@router\.)", text):
            m = re.match(r'@router\.(get|post|put|patch|delete)\(\s*[\'"]([^\'"]*)[\'"]', chunk)
            if not m:
                continue
            signature = chunk[: chunk.find("):") + 2] if "):" in chunk else chunk[:2000]
            if (set(re.findall(r"Depends\((\w+)\)", signature)) | router_deps) & deps:
                found.add((py.stem, m.group(1).upper(), m.group(2)))
    return found


def _backend_guest_routes() -> set[tuple[str, str, str]]:
    """Every route taking a GUEST-capable identity dependency."""
    return _routes_by_dep(_GUEST_DEPS)


# The only routes allowed to resolve an identity without requiring one. Both are argued for
# at their definition; anything else appearing here is a re-opened route.
_ALLOWED_GUEST_MODULES = {"analytics", "admin"}


def test_the_guest_surface_is_only_analytics_and_admin():
    """Inverted 2026-09-07. Was `>= 15 guest routes`; now the guest surface must be tiny.

    ⚠️ The floor on the STRICT side is not decoration — it is the half that stops this test
    going vacuous. "Zero guest routes" is trivially satisfied by a scanner that finds nothing
    at all, which is precisely the failure the original docstring warned about, and precisely
    what happened before `_router_level_deps` existed: the ~56 market-data routes were gated
    and every scanner in this file kept reporting the pre-change numbers.
    """
    guest = _backend_guest_routes()
    offenders = sorted(r for r in guest if r[0] not in _ALLOWED_GUEST_MODULES)
    assert not offenders, (
        "these routes still resolve a guest identity, which End-User Display Rights do not "
        f"permit for FMP data: {offenders}"
    )

    strict = _routes_by_dep(_STRICT_DEPS)
    assert len(strict) >= 120, (
        f"only {len(strict)} routes scan as strict — the app has ~165 and nearly all of them "
        "are account-only now, so the scanner has drifted and the assertion above is vacuous"
    )


def test_no_route_takes_both_a_guest_and_a_strict_dependency():
    """A route holding both is ambiguous: iOS must pick ONE policy for it, and whichever
    it picks is wrong half the time — either a guest is locked out or a tokenless tap
    spends a round trip to be refused."""
    overlap = _backend_guest_routes() & _routes_by_dep(_STRICT_DEPS)
    assert not overlap, f"routes with conflicting auth dependencies: {sorted(overlap)}"


def test_the_public_surface_is_exactly_eleven_cases():
    """An allow-list, so re-opening a route requires editing this test and saying why.

    Was `..._exactly_ten_cases` until 2026-11-26, when `confirmEmail` joined: confirming a new
    account's address with its emailed code is what produces that account's FIRST session
    (`POST /auth/confirm-email` → TokenResponse), so it is pre-session by construction. Without
    it every new email/password account was stuck — the email carried a code and nothing in the
    app could redeem one. It serves no FMP data and no user data before the code checks out.

    `getHoldersData` and `enrichStockNews` used to be pinned here — they took no backend auth
    dependency at all. They are FMP data, so they are now the plainest example of what the
    licence forbids, and they are pinned in `test_account_only_endpoints_are_gated` instead.
    """
    policies = _policy_by_case(_swift_source())
    public = sorted(name for name, policy in policies.items() if policy == "public")
    assert public == sorted([
        # The nine pre-session auth flows — gating any of them is an unbreakable loop.
        "signIn", "signUp", "refreshToken", "forgotPassword", "resetPassword",
        "resendConfirmation", "oauthSignIn", "sessionExchange",
        # Confirm a new account's email with its code; mints the account's first session.
        "confirmEmail",
        # The two price catalogues: no FMP data, no user data, and the paywall renders
        # from them before an account exists.
        "getPlanCatalog", "getCreditPackCatalog",
    ]), public


def test_the_guest_allowed_surface_is_only_analytics():
    """`trackEvents` is the single remaining `.guestAllowed` case, and deliberately so.

    `get_identity_only_user` is the one backend dependency that must never raise
    (`.claude/rules/auth.md` §4). Gating it would also delete the pre-sign-up funnel — the only
    instrument that can measure what the sign-in wall costs in installs, which is a number
    someone will want within a week of launch.
    """
    policies = _policy_by_case(_swift_source())
    guest = sorted(name for name, policy in policies.items() if policy == "guestAllowed")
    assert guest == ["trackEvents"], guest


def test_auth_flow_endpoints_are_public():
    """Password recovery in particular exists FOR people who cannot sign in — gating it would
    make the recovery path unreachable exactly when it is needed."""
    policies = _policy_by_case(_swift_source())
    for name in (
        "signIn", "signUp", "refreshToken", "forgotPassword", "resetPassword",
        "resendConfirmation", "confirmEmail", "oauthSignIn", "sessionExchange",
        "getPlanCatalog", "getCreditPackCatalog",
    ):
        assert policies.get(name) == "public", f"{name} -> {policies.get(name)}"


def _switch_arm_names(src: str, header: str, until: str) -> set[str]:
    """Case names listed in the arm(s) of a `switch self` that `return true` — for the
    `isAuthEndpoint` switch, whose shape is one multi-line `case …:` list then `return true`."""
    start = src.index(header)
    block = src[start:src.index(until, start)]
    block = "\n".join(l for l in block.splitlines() if not l.strip().startswith("//"))
    arm = block[block.index("case ."):block.index("return true")]
    return set(re.findall(r"\.([A-Za-z_][A-Za-z0-9_]*)", arm))


def test_confirm_email_skips_the_refresh_interceptor_and_the_device_proof():
    """`confirmEmail` is an auth FLOW: a 401 there is a verdict on the request, never a cue to
    refresh-and-replay (the code is single-use), so it sits in `isAuthEndpoint`. And it must NOT
    attach the lockout exemption: the backend limits it per email WITHOUT the device-proof
    relaxation, because its secret is an emailed code and a proof would widen the guessing
    budget for it."""
    src = _swift_source()
    flows = _switch_arm_names(src, "nonisolated var isAuthEndpoint: Bool {", "// MARK: - Auth Policy")
    assert "confirmEmail" in flows and "resetPassword" in flows, sorted(flows)
    start = src.index("nonisolated var deviceProofEmail: String? {")
    arm = src[start:src.index("nonisolated var authPolicy: AuthPolicy {", start)]
    assert "resetPassword" in arm, "deviceProofEmail scan drifted"
    assert "confirmEmail" not in arm, (
        "confirmEmail attaches X-Device-Token — a device proof must never relax the per-email "
        "limit on a route whose secret is an emailed code"
    )
    path = src[src.index("case .confirmEmail:", src.index("nonisolated var path: String")):]
    assert path.split("\n", 2)[1].strip() == 'return "/api/v1/auth/confirm-email"', path[:120]


# ── MUTATION_LOG — the account-only inversion ────────────────────────────────────────
#
# Hand-run 2026-09-07, when this file was inverted from "these 27 cases must be guest-allowed"
# to "these 29 must be gated". Each mutation applied, the file run, then reverted.
#
#  1. Three Learn cases moved back to `.guestAllowed` in the Swift switch — the shape of a
#     plausible "restore guest access to the education content" commit.
#       -> 4 FAILED (test_account_only_endpoints_are_gated ×3 +
#          test_the_guest_allowed_surface_is_only_analytics)  ✅
#  2. `getThemeDetail` moved back to `.public`.
#       -> test_the_public_surface_is_exactly_ten_cases FAILED  ✅
#     (renamed `..._eleven_cases` on 2026-11-26 when `confirmEmail` joined; re-run then:
#     `confirmEmail` moved to `.signInRequired` -> it FAILED, and so did
#     test_auth_flow_endpoints_are_public  ✅)
#  3. `_router_level_deps` stubbed to return an empty set — i.e. the scanner blind to
#     router-level gating again, which is the state this file was in before today.
#       -> test_the_guest_surface_is_only_analytics_and_admin FAILED on the strict floor
#          (142 -> 88)  ✅
#     This mutation is the reason the floor exists, and it is not hypothetical: the FIRST
#     draft of `_router_level_deps` used `[^)]*`, which stops at the paren inside
#     `Depends(...)` and silently found nothing. The floor caught it. Without the floor the
#     helper would have shipped inert and every guest/strict number here would have been wrong.
#
# ⚠️ What these mutations do NOT cover, deliberately: un-gating one backend router. Removing
# `dependencies=[Depends(get_current_user_id)]` from, say, `indices.py` drops the strict count
# by 5 — not enough to breach the floor — and this file would stay green. That case is covered
# behaviourally by `tests/test_account_only_licence_gate.py`, which actually issues the request
# and asserts 401. Neither file is sufficient alone; the licence gate is the one that proves
# the app is closed, and this one proves the two SIDES agree about it.
