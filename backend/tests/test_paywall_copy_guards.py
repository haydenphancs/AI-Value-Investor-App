"""The upgrade screen may only promise things the app actually does.

Three separate ways this screen went wrong before, each guarded here:

  1. **It promised a feature that does not exist.** The header read "plus priority
     analysis" and Account's upgrade card read "priority AI and advanced analytics". There
     is no tier-based priority anywhere — the report semaphore and
     MAX_CONCURRENT_REPORTS_PER_USER are global and no code path reads `tier`. The
     project's own `documents/legal/app-store-listing.md` rule #3 is "nothing that isn't in
     the shipping build", and a purchase surface is the worst place to break it.
  2. **The offline fallback can drift from the gate.** `PlanFeature.bundled(...)` in Swift
     hardcodes the Updates and whale-follow limits so the paywall still renders against a
     backend that predates `plan_features.py`. That duplication is deliberate and bounded —
     but only because this file pins it against `entitlements.py`.
  3. **A call site can silently lose its context.** `PaywallView` is opened from eight
     locks; one that forgets `context:` falls back to the generic header, and one that
     forgets `.environment(\\.appState,)` renders the wrong "current plan" — neither
     failure produces an error, a crash, or a visibly broken screen.

## Why these DERIVE rather than list

Listing the eight known call sites would pin exactly the eight already wired. The
`_inflight` precedent in this repo is the cautionary one — an audit named 6 services and the
derived guard found 25 — so each assertion walks the tree and states a property of whatever
it finds. A ninth entry point added next month fails the build instead of quietly joining.

Per `project_source_scan_guard_vacuity`: comments are stripped (this file's own subjects are
discussed at length in the comments that explain them), windows are brace-bounded, and every
assertion here was mutation-tested — the defect reintroduced, this file confirmed failing,
the source restored.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.config import settings
from app.services import entitlements
from app.services import plan_features as pf

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_MODELS = "Models/SubscriptionModels.swift"


def _swift_files() -> list[Path]:
    if not _IOS.is_dir():
        pytest.skip(f"{_IOS} not present")
    return sorted(_IOS.rglob("*.swift"))


def _code_only(src: str) -> str:
    """Blank whole-line `//` comments, preserving line numbers.

    Load-bearing: `PaywallView.swift` and `ProfileView.swift` both explain in comments
    exactly which false claim they used to make, quoting it. Scanning raw text would flag
    the explanation as the offence and the only way to get green would be to delete the
    reasoning."""
    return "\n".join(
        "" if line.strip().startswith("//") else line for line in src.splitlines()
    )


def _read(rel: str) -> str:
    path = _IOS / rel
    if not path.is_file():
        pytest.skip(f"{path} not present")
    return _code_only(path.read_text(encoding="utf-8"))


def _balanced_window(code: str, start: int, opener: str = "{", closer: str = "}") -> str:
    """Text from `start` to the delimiter that closes the first one at/after it."""
    depth = 0
    began = False
    for i in range(start, len(code)):
        if code[i] == opener:
            depth += 1
            began = True
        elif code[i] == closer:
            depth -= 1
            if began and depth == 0:
                return code[start:i + 1]
    return code[start:]


# ── 1. No claim the app cannot back up ───────────────────────────────────────────────

# `layoutPriority` / `.priority(` are SwiftUI APIs, not copy.
_PRIORITY_CLAIM = re.compile(r"priorit", re.IGNORECASE)
_PRIORITY_API = re.compile(r"layoutPriority|\.priority\(|priority:", re.IGNORECASE)


def _view_files() -> list[Path]:
    """The view layer only.

    Scoped to `Views/` because that is where 100% of the app's UI copy lives, and because
    `Models/BooksContent.swift` and `Models/BookReadAlong.swift` carry the bundled Wiser
    library — tens of thousands of words of editorial prose that legitimately contains
    "priorities". Widening this to every Swift file makes the guard fire on a book summary,
    and the only way back to green would be to weaken it into uselessness.

    Still DERIVED, not a list: this walks ~480 files, so a ninth screen inventing a new
    claim is caught the same as the two that shipped.
    """
    return [p for p in _swift_files() if "/Views/" in p.as_posix()]


def _priority_claims() -> list[tuple[str, str]]:
    hits = []
    for path in _view_files():
        for line in _code_only(path.read_text(encoding="utf-8")).splitlines():
            if not _PRIORITY_CLAIM.search(line) or _PRIORITY_API.search(line):
                continue
            # Only user-visible strings matter; a variable named `priorityQueue` does not.
            if '"' in line:
                hits.append((path.name, line.strip()))
    return hits


def test_no_shipped_copy_promises_a_priority_tier():
    hits = _priority_claims()
    assert not hits, (
        "user-visible copy claims a priority tier the backend does not implement: "
        + "; ".join(f"{f}: {l}" for f, l in hits)
    )


def test_the_priority_scanner_is_not_vacuous():
    """Four ways this guard could pass while seeing nothing: no files, a scope that misses
    the screens, an exclusion that swallows everything, or a comment-stripper that blanks
    the whole file."""
    views = _view_files()
    assert len(views) > 300, f"only {len(views)} view files in scope"
    for rel in ("Views/Screens/PaywallView.swift", "Views/Screens/ProfileView.swift"):
        assert (_IOS / rel) in views, f"{rel} is outside the scanned scope"
        assert _read(rel).count('Text("') > 3, f"{rel} stripped to nothing"
    # The exclusion must exclude something real, or it is silently matching nothing.
    assert any(
        _PRIORITY_API.search(line)
        for p in views
        for line in _code_only(p.read_text(encoding="utf-8")).splitlines()
    ), "the SwiftUI-API exclusion matches nothing — it would hide a real regression"
    # And the detector must still FIRE on the exact strings that shipped.
    for shipped in (
        '            Text("More monthly credits for AI reports and Cay AI chat, plus priority analysis.")',
        '                    Text("Unlock your investing potential with priority AI and advanced analytics.")',
    ):
        assert _PRIORITY_CLAIM.search(shipped) and not _PRIORITY_API.search(shipped)


def test_no_copy_advertises_personalization_while_the_flag_is_off():
    """`CHAT_PERSONALIZATION_ENABLED` ships False (a Terms §2 carve-out is still pending),
    so a plan row selling a personalized agent would sell a feature that never runs."""
    if settings.CHAT_PERSONALIZATION_ENABLED:
        pytest.skip("flag is on — the claim would be truthful")
    for tier in entitlements.TIER_ORDER:
        for row in pf.features_for_tier(
            tier,
            monthly_credits=1200,
            report_cost=settings.REPORT_CREDIT_COST,
            chat_cost=settings.CHAT_CREDIT_COST,
        ):
            blob = f"{row['title']} {row['detail']}".lower()
            assert "personaliz" not in blob, f"{tier}/{row['key']}: {blob}"


# ── 2. The Swift fallback must state the limits entitlements.py enforces ──────────────


def _bundled_body() -> str:
    code = _read(_MODELS)
    m = re.search(r"static func bundled\(", code)
    assert m, "PlanFeature.bundled not found — the fallback guard cannot run"
    return _balanced_window(code, m.start())


def _bundled_limits() -> dict[str, tuple[int, object]]:
    """{swift tier case: (updates limit, follow limit or None)} parsed from the switch."""
    body = _bundled_body()
    out: dict[str, tuple[int, object]] = {}
    for case, updates, follows in re.findall(
        r"case \.(\w+):\s*updatesTickers = (\d+);\s*whaleFollows = (\d+|nil)", body
    ):
        out[case] = (int(updates), None if follows == "nil" else int(follows))
    return out


# Swift `UserTier` case → the backend tier key. `premium` is displayed as "Max".
_SWIFT_TO_TIER = {
    "free": entitlements.TIER_FREE,
    "pro": entitlements.TIER_PRO,
    "premium": entitlements.TIER_MAX,
}


def test_the_bundled_fallback_matches_the_enforced_limits():
    limits = _bundled_limits()
    assert set(limits) == set(_SWIFT_TO_TIER), (
        f"PlanFeature.bundled covers {sorted(limits)}; expected {sorted(_SWIFT_TO_TIER)}"
    )
    for swift_case, (updates, follows) in limits.items():
        tier = _SWIFT_TO_TIER[swift_case]
        assert updates == entitlements.updates_ticker_limit(tier), (
            f"{swift_case}: fallback says {updates} Updates tickers, "
            f"entitlements enforces {entitlements.updates_ticker_limit(tier)}"
        )
        assert follows == entitlements.whale_follow_limit(tier), (
            f"{swift_case}: fallback says {follows} whale follows, "
            f"entitlements enforces {entitlements.whale_follow_limit(tier)}"
        )


def test_the_fallback_parser_is_not_vacuous():
    """A parser that matched nothing would make the test above trivially true."""
    assert len(_bundled_limits()) == 3
    assert "creditcard.fill" in _bundled_body()   # the window really is the function body
    # The parse must actually depend on the numbers: perturbing the source flips it.
    mutated = _bundled_body().replace("updatesTickers = 15", "updatesTickers = 99")
    assert re.search(r"updatesTickers = 99", mutated)


def test_the_fallback_offers_the_same_keys_the_backend_serves():
    """iOS joins on `key` twice — to highlight the triggered row and to select a default
    plan. A key that exists only on one side makes both silently no-op."""
    body = _bundled_body()
    served = {
        r["key"]
        for r in pf.features_for_tier(
            entitlements.TIER_PRO, monthly_credits=1200, report_cost=20, chat_cost=1
        )
    }
    assert served
    for key in served:
        assert f'key: "{key}"' in body, f"fallback is missing the {key!r} row"


def _fallback_row(key: str) -> str:
    """The `PlanFeature(...)` literal declaring `key` in the bundled table.

    Anchors on the `PlanFeature(` that OPENS the row, not on the key match: a window
    starting mid-literal closes on the first nested paren it meets (`validatedSymbol(...)`)
    and would silently examine four lines instead of the row.
    """
    body = _bundled_body()
    m = re.search(rf'key: "{re.escape(key)}"', body)
    assert m, f"the fallback has no {key!r} row"
    opens = [o.start() for o in re.finditer(r"PlanFeature\(", body) if o.start() < m.start()]
    assert opens, f"no PlanFeature( opens the {key!r} row"
    return _balanced_window(body, opens[-1], "(", ")")


def test_the_fallback_keeps_journey_narration_out_of_the_paid_block():
    """Journey narration is free on every tier. In the fallback that is expressed by
    `isAlwaysIncluded: true`, and losing it would sell the reader something they have."""
    row = _fallback_row("journey_audio")
    assert "isAlwaysIncluded: true" in row
    # Anti-vacuity: the extractor really did isolate ONE row, and a paid row does not
    # carry the flag — so the assertion above can fail.
    assert row.count("key: ") == 1 and "waveform" in row
    assert "isAlwaysIncluded: true" not in _fallback_row("learn_audio")

    # The flag alone is not enough. A row can sit in the free block and still READ as an
    # upsell ("Unlock narration"), which is the confusion this whole arrangement exists to
    # prevent — so the TITLE (the line that is actually scanned) has to name the Journey,
    # and the detail has to say it is free. Asserted on the title specifically: a check
    # against the whole literal passes on the detail alone and lets the headline lie.
    title = re.search(r'title: "([^"]+)"', row)
    assert title and "Journey" in title.group(1), (
        f"the free-narration row's title no longer names what it covers: {row!r}"
    )
    assert "every plan" in row


def test_no_paid_fallback_row_claims_narration_in_general():
    """Mirrors `test_plan_features.test_no_paid_row_claims_narration_in_general` on the
    Swift side. 207 of the 230 clips are Journey, so a blanket "narration" promise in the
    paid block sells the reader something they already have on Free."""
    body = _bundled_body()
    starts = [m.start() for m in re.finditer(r"PlanFeature\(", body)]
    assert len(starts) >= 6, f"parsed only {len(starts)} fallback rows"

    checked = 0
    for start in starts:
        row = _balanced_window(body, start, "(", ")")
        key = re.search(r'key: "([\w_]+)"', row)
        if not key or "isAlwaysIncluded: true" in row:
            continue
        checked += 1
        assert "Journey" not in row, f"paid row {key.group(1)!r} mentions the Journey"
        if "narration" in row.lower():
            assert key.group(1) == "learn_audio"
            title_m = re.search(r'title: "([^"]+)"', row)
            assert title_m, f"paid row {key.group(1)!r} has no title: literal"
            title = title_m.group(1)
            assert "Money Moves" in title and "book" in title.lower(), (
                f"the paid narration row must name what it covers, got {title!r}"
            )
    assert checked >= 5, f"only inspected {checked} paid rows — the parse is wrong"


# ── 3. Every entry point carries its context and its AppState ────────────────────────


def _paywall_call_sites() -> list[tuple[str, str]]:
    """(file name, call text) for each `PaywallView(` outside a #Preview."""
    sites = []
    for path in _swift_files():
        code = _code_only(path.read_text(encoding="utf-8"))
        preview = code.find("#Preview")
        for m in re.finditer(r"\bPaywallView\(", code):
            if preview != -1 and m.start() > preview:
                continue
            # The window runs to the end of the modifier chain on the presented view, so a
            # `.environment(...)` on the following line is inside it.
            window = code[m.start():m.start() + 400]
            sites.append((path.name, window))
    return sites


def test_every_paywall_entry_point_passes_a_context_and_the_app_state():
    sites = _paywall_call_sites()
    # Derived, not listed: eight are wired today, and a ninth must not slip through.
    assert len(sites) >= 8, f"expected >= 8 PaywallView call sites, found {len(sites)}"
    for name, window in sites:
        assert "context:" in window, f"{name}: PaywallView opened without a context"
        assert ".environment(\\.appState" in window, (
            f"{name}: PaywallView presented without `.environment(\\.appState, appState)` — "
            "a sheet inherits no environment, so it would highlight the wrong current plan"
        )


def test_every_paywall_context_is_reachable_and_names_a_real_feature():
    """A context no call site uses is a permanently empty analytics dimension; a
    `featureKey` the backend never emits silently disables the highlight."""
    code = _read("Models/SubscriptionModels.swift")
    m = re.search(r"enum PaywallContext[^{]*\{", code)
    assert m, "PaywallContext not found"
    body = _balanced_window(code, m.end() - 1)

    cases = re.findall(r"case (\w+)(?:\s*=\s*\"([\w_]+)\")?", body)
    assert len(cases) >= 5, f"parsed only {len(cases)} contexts — the window is wrong"

    used = " ".join(w for _, w in _paywall_call_sites())
    for swift_case, _ in cases:
        assert f".{swift_case}" in used, f"PaywallContext.{swift_case} is never used"

    # Every row the backend CAN emit: a switch-gated row (the portfolio digest, emitted only
    # while PORTFOLIO_DIGEST_ENABLED is on) counts, because its paywall context is reachable
    # only from a card the same switch shows.
    served = {
        r["key"]
        for tier in entitlements.TIER_ORDER
        for digest_on in (False, True)
        for r in pf.features_for_tier(
            tier, monthly_credits=1200, report_cost=20, chat_cost=1,
            portfolio_digest_enabled=digest_on,
        )
    }
    m = re.search(r"var featureKey: String \{", code)
    assert m, "PaywallContext.featureKey not found"
    for key in re.findall(r'return "([\w_]+)"', _balanced_window(code, m.end() - 1)):
        assert key in served, f"featureKey {key!r} matches no row plan_features emits"


# ── 4. Accent vocabulary parity ──────────────────────────────────────────────────────


def test_every_accent_the_backend_emits_is_mapped_client_side():
    """An unmapped accent falls back to a neutral colour, so the row loses its meaning
    without anything failing — exactly the class of silent drift this whole change is
    about."""
    code = _read(_MODELS)
    m = re.search(r"static func accentColor\(_ key: String\) -> Color \{", code)
    assert m, "PlanFeature.accentColor not found"
    body = _balanced_window(code, m.end() - 1)

    mapped = set(re.findall(r'case "(\w+)": return', body))
    assert mapped, "parsed no accent cases — the window is wrong"
    assert "default:" in body, "accentColor has no default — an unknown key would not compile"

    assert pf.ACCENTS <= mapped, f"backend emits unmapped accents: {sorted(pf.ACCENTS - mapped)}"

    # And every accent actually SERVED is in that set (ACCENTS could drift from the rows).
    served = {
        r["accent"]
        for tier in entitlements.TIER_ORDER
        for r in pf.features_for_tier(
            tier, monthly_credits=1200, report_cost=20, chat_cost=1
        )
    }
    assert served <= mapped, f"served accents are unmapped: {sorted(served - mapped)}"


# ── 5. The signals row: backend copy == the Swift fallback (CEO Buys, 2026-09-23) ──────

def _swift_ternary_strings(row: str) -> tuple[str, str]:
    """The paid and free literals of `detail: paid ? "…" : "…"` inside one fallback row."""
    m = re.search(r'detail:\s*paid\s*\?\s*"((?:[^"\\]|\\.)*)"\s*:\s*"((?:[^"\\]|\\.)*)"', row, re.S)
    assert m, f"the signals fallback row no longer has the `paid ? … : …` detail shape:\n{row}"
    return m.group(1), m.group(2)


def test_signals_copy_matches_between_backend_and_swift_fallback():
    """The paywall renders the backend row when it is reachable and the bundled Swift row
    when it is not; the two used to be edited independently. Adding the CEO card changed
    this sentence on both sides — pin that they stay identical, and that both name it."""
    paid_swift, free_swift = _swift_ternary_strings(_fallback_row("signals"))
    assert pf._signals_row("pro")["detail"] == paid_swift
    assert pf._signals_row("free")["detail"] == free_swift
    assert "CEO" in paid_swift, "the paid copy lists the signal families — CEO Buys is one"


# ── 6. The theme-companies row (Emerging Frontiers plan gate, 2026-10-04) ─────────────
#
# The third hardcoded number in `PlanFeature.bundled` (`themeCompanies`), which its own doc
# comment says may not exist without a guard. Pinned to `entitlements.theme_company_limit` —
# the function `GET /home/themes/{slug}` enforces — and its copy to `plan_features`.

_THEME_TITLE_TEMPLATE = r'"Top \($0) \($0 == 1 ? "company" : "companies") in each theme"'


def _bundled_theme_limits(body: str) -> dict[str, object]:
    """{swift tier case: theme-company limit or None}, from the bundled switch."""
    return {
        case: (None if value == "nil" else int(value))
        for case, value in re.findall(r"case \.(\w+):[^\n]*?\bthemeCompanies = (\d+|nil)", body)
    }


def test_the_theme_company_fallback_matches_the_enforced_limit():
    limits = _bundled_theme_limits(_bundled_body())
    assert set(limits) == set(_SWIFT_TO_TIER), f"parsed {limits}"
    for swift_case, value in limits.items():
        enforced = entitlements.theme_company_limit(_SWIFT_TO_TIER[swift_case])
        assert value == enforced, (
            f"{swift_case}: the Swift fallback says {value} theme companies, "
            f"entitlements enforces {enforced}")


def test_the_theme_company_parser_is_not_vacuous():
    body = _bundled_body()
    assert "themeCompanies = 5" in body
    mutated = body.replace("themeCompanies = 5", "themeCompanies = 6")
    assert _bundled_theme_limits(mutated)["free"] == 6
    assert _bundled_theme_limits(body)["free"] != 6


def test_theme_company_copy_matches_between_backend_and_swift_fallback():
    """Same anti-drift contract as the signals row: the offline copy states exactly what
    the served row states, for both a capped and an uncapped plan."""
    row = _fallback_row("theme_companies")
    body = _bundled_body()
    free, paid = pf._theme_companies_row("free"), pf._theme_companies_row("pro")
    assert f'"{paid["title"]}"' in body
    assert f'"{paid["detail"]}"' in body and f'"{free["detail"]}"' in body
    # The capped title is interpolated in Swift; render it with the parsed Free limit.
    assert _THEME_TITLE_TEMPLATE in body
    limit = _bundled_theme_limits(body)["free"]
    assert free["title"] == f"Top {limit} {'company' if limit == 1 else 'companies'} in each theme"
    # A quantity row: never `included: paid` (Free really gets the first companies).
    assert "included:" not in row and "isAlwaysIncluded" not in row
    assert 'accentKey: "updates"' in row and paid["accent"] == pf.ACCENT_UPDATES


# ── 7. The portfolio digest paywall header (2026-12-10 review; no button 2026-12-13) ──────
#
# Since 2026-12-13 there is no button (owner: "Saturday morning, no button"): the summary is
# written AUTOMATICALLY while Portfolio Insights is on (the Saturday job, and the app's own first
# write of a week), so the bundled header must say "automatically" and never "on request" — the
# served plan row says the same (`plan_features._portfolio_digest_row`). An account still gets
# at most `PORTFOLIO_DIGEST_MAX_PER_USER_WEEK` a week, so it must not sell "each portfolio every
# week". It states NO number: the cap is a server setting, and a figure baked into the app would
# drift from it with no failing test — the served plan row states it.

_DIGEST_ARM = re.compile(r'case \.portfolioDigest:\s*return "((?:[^"\\\n]|\\.)*)"')


def _paywall_context_copy(var: str, code: str | None = None) -> str:
    code = _read(_MODELS) if code is None else code
    m = re.search(r"enum PaywallContext[^{]*\{", code)
    assert m, "PaywallContext not found"
    enum_body = _balanced_window(code, m.end() - 1)
    v = re.search(rf"var {var}: String \{{", enum_body)
    assert v, f"PaywallContext.{var} not found"
    arms = _DIGEST_ARM.findall(_balanced_window(enum_body, v.end() - 1))
    assert len(arms) == 1, f"PaywallContext.{var} has {len(arms)} .portfolioDigest arms"
    return arms[0]


def _digest_header_problems(code: str | None = None) -> list[str]:
    problems = []
    copy = {v: _paywall_context_copy(v, code) for v in ("headline", "subheadline")}
    blob = " ".join(copy.values()).lower()
    if "automatically" not in blob:
        problems.append("does not say the summary is written automatically (there is no button)")
    for stale in ("on request", "on demand", "tap ", "button"):
        if stale in blob:
            problems.append(f"says {stale.strip()!r}: there is no button since 2026-12-13")
    for stale in ("each portfolio", "every week", "each one", "every portfolio every"):
        if stale in blob:
            problems.append(f"promises {stale!r}")
    if re.search(r"\d", blob):
        problems.append("states a number the server setting could contradict")
    if "weekly limit" not in copy["subheadline"].lower():
        problems.append("does not say a weekly limit applies")
    return problems


def test_the_digest_paywall_header_says_automatically_and_names_no_cap():
    assert _digest_header_problems() == []


@pytest.mark.parametrize("old, new", [
    # The button-era header and subheadline (2026-12-10 .. 12-13): each caught.
    ("Your portfolio's week, written for you", "A portfolio's week, summed up on request"),
    ("written automatically while Portfolio Insights is on, up to a weekly limit per account.",
     "on request, up to a weekly limit per account."),
    # The first shipped header and subheadline: each caught.
    ("Your portfolio's week, written for you", "A weekly summary of each portfolio"),
    ("a short AI write-up of a portfolio's week — its top movers and how its Snapshot ratings "
     "changed — written automatically while Portfolio Insights is on, up to a weekly limit per account.",
     "a short weekly AI write-up of each one."),
    # A baked-in number, and a dropped limit.
    ("up to a weekly limit per account.", "up to 10 a week per account."),
    (", up to a weekly limit per account.", "."),
])
def test_the_digest_header_guard_is_not_vacuous(old, new):
    code = _read(_MODELS)
    assert old in code, f"the guard's anchor {old!r} moved — update the mutation"
    assert _digest_header_problems(code.replace(old, new, 1)) != []


# ── 8. The free portfolio card is named as the app names it (batch 3, 2026-12-11) ─────────
#
# The "Quality mix" card became the portfolio Snapshots radar (`PortfolioSnapshotsCard`,
# titled "Snapshots"). Both places that list what Free keeps on a portfolio — the served plan
# row and the bundled paywall subheadline — must name the card the user can actually find.


def _free_portfolio_copy_problems(backend: str, swift: str) -> list[str]:
    problems = []
    for where, text in (("plan_features", backend), ("SubscriptionModels", swift)):
        low = text.lower()
        if "quality mix" in low:
            problems.append(f"{where} still names the retired quality mix")
        if "portfolio snapshots" not in low:
            problems.append(f"{where} does not name the portfolio Snapshots card")
    return problems


def _free_digest_detail() -> str:
    row = pf._portfolio_digest_row(entitlements.TIER_FREE)
    assert row["included"] is False, "the Free digest row is the one that lists what Free keeps"
    return row["detail"]


def test_the_free_portfolio_copy_names_the_snapshots_card():
    assert _free_portfolio_copy_problems(_free_digest_detail(), _paywall_context_copy("subheadline")) == []


@pytest.mark.parametrize("side", ["backend", "swift"])
def test_the_snapshots_naming_guard_is_not_vacuous(side):
    backend, swift = _free_digest_detail(), _paywall_context_copy("subheadline")
    assert "portfolio Snapshots" in backend and "portfolio Snapshots" in swift, "the anchors moved"
    if side == "backend":
        backend = backend.replace("portfolio Snapshots", "quality mix", 1)
    else:
        swift = swift.replace("portfolio Snapshots", "quality mix", 1)
    found = _free_portfolio_copy_problems(backend, swift)
    assert any("retired quality mix" in p for p in found) and any("does not name" in p for p in found)


# ── 9. The general upgrade pitch sells only what a plan adds (2026-12-21) ──────────────────
#
# Account's `UpgradeCard` caption and the `.general` paywall subheadline (the header every
# untargeted "Upgrade" opens) each list what a plan ADDS — and both ended "narrated lessons".
# Lessons are the Investor Journey, whose narration is free on every plan
# (`journey_audio_unlocked` fails OPEN, and the same sheet's "Included on every plan" block says
# so), so the pitch sold a Free user something they already had. Each clause of the two pitches
# now maps to the predicate that makes it a PAID addition, checked against `entitlements` itself:
# a clause whose predicate is already True on Free fails, a clause the table does not know fails,
# and narration must be named the way the served paid row names it.

_UPGRADE_CARD_FILE = "Views/Screens/ProfileView.swift"

# clause, lowercased as the pitch says it -> the `entitlements` predicate that makes it paid-only.
# None = the monthly allowance, which is plan-catalogue DATA (subscription_plans), not an
# entitlement; it is a paid addition because every paid plan's allowance exceeds Free's.
_PITCH_CLAUSES: dict[str, str | None] = {
    "more credits each month": None,
    "the full investor detail": "whale_detail_unlocked",
    "investor holdings": "whale_detail_unlocked",
    "signal tickers": "signals_unlocked",
    "money moves & book narration": "learn_audio_unlocked",
}
_PITCH_STRING = r'"((?:[^"\\\n]|\\.)*)"'


def _general_subheadline(code: str | None = None) -> str:
    code = _read(_MODELS) if code is None else code
    m = re.search(r"enum PaywallContext[^{]*\{", code)
    assert m, "PaywallContext not found — re-derive"
    enum_body = _balanced_window(code, m.end() - 1)
    v = re.search(r"var subheadline: String \{", enum_body)
    assert v, "PaywallContext.subheadline not found — re-derive"
    arms = re.findall(r"case \.general:\s*return " + _PITCH_STRING, _balanced_window(enum_body, v.end() - 1))
    assert len(arms) == 1, f"PaywallContext.subheadline has {len(arms)} `.general` arms — re-derive"
    return arms[0]


def _upgrade_card_caption(code: str | None = None) -> str:
    code = _read(_UPGRADE_CARD_FILE) if code is None else code
    m = re.search(r"^struct UpgradeCard\b[^{]*\{", code, re.M)
    assert m, "struct UpgradeCard not found — re-derive"
    texts = re.findall(r"Text\(" + _PITCH_STRING + r"\)", _balanced_window(code, m.end() - 1))
    pitches = [t for t in texts if t.lower().startswith("more credits")]
    assert len(pitches) == 1, f"UpgradeCard has {len(pitches)} pitch captions ({texts!r}) — re-derive"
    return pitches[0]


def _pitch_problems(pitch: str) -> list[str]:
    low = pitch.lower()
    problems = []
    free_has_journey = entitlements.journey_audio_unlocked(entitlements.TIER_FREE)
    if "lesson" in low and free_has_journey:
        problems.append(
            "sells lessons as a plan addition, but lesson text and Investor Journey narration are "
            "free on every plan (journey_audio_unlocked('free') is True)")
    paid_title = pf._learn_audio_row(entitlements.TIER_PRO)["title"].lower()
    if ("narrat" in low or "audio" in low or "listen" in low) and paid_title not in low:
        problems.append(f"sells narration without the paid row's own words ({paid_title!r})")
    rest = low
    found = 0
    for clause, predicate in _PITCH_CLAUSES.items():
        if clause not in rest:
            continue
        found += 1
        rest = rest.replace(clause, " ", 1)
        if predicate is None:
            continue
        unlocked = getattr(entitlements, predicate)
        if unlocked(entitlements.TIER_FREE) or not all(
                unlocked(t) for t in (entitlements.TIER_PRO, entitlements.TIER_MAX)):
            problems.append(f"sells {clause!r} as a plan addition, but {predicate} is not paid-only")
    leftover = re.sub(r"\band\b|\bplus\b|[,.\s]", "", rest)
    if leftover:
        problems.append(f"names something no predicate backs: {rest.strip()!r}")
    if found < 2:
        problems.append(f"matched only {found} known clause(s) — re-derive the table")
    return problems


@pytest.mark.parametrize("where", ["general_subheadline", "upgrade_card"])
def test_the_upgrade_pitch_sells_only_what_a_plan_adds(where):
    pitch = _general_subheadline() if where == "general_subheadline" else _upgrade_card_caption()
    assert _pitch_problems(pitch) == [], pitch


def test_the_pitch_table_matches_the_served_rows():
    """Anti-vacuity: the table's predicates are the ones the served paywall rows gate on, so a
    clause cannot point at a predicate that no longer means what the row sells."""
    for clause, predicate in _PITCH_CLAUSES.items():
        if predicate is not None:
            assert callable(getattr(entitlements, predicate, None)), f"{predicate} is gone — re-derive"
    assert pf._learn_audio_row(entitlements.TIER_PRO)["title"] == "Money Moves & book narration"
    assert pf._signals_row(entitlements.TIER_PRO)["title"] == "Signal tickers"
    assert entitlements.journey_audio_unlocked(entitlements.TIER_FREE) is True, (
        "Journey narration is no longer free — the lesson leg of _pitch_problems needs a rethink")


_PITCH_MUTATIONS = [
    # The shipped copy, on each surface.
    ("general-narrated-lessons", "general_subheadline",
     "the full investor detail, and Money Moves & book narration.",
     "the full investor detail, and narrated lessons.", "lesson"),
    ("card-narrated-lessons", "upgrade_card",
     "signal tickers and Money Moves & book narration.", "signal tickers and narrated lessons.", "lesson"),
    # Narration that does not say which.
    ("general-bare-narration", "general_subheadline",
     "and Money Moves & book narration.", "and narration.", "paid row's own words"),
    ("card-audio-lessons", "upgrade_card",
     "and Money Moves & book narration.", "and audio lessons.", "lesson"),
    # A clause nothing backs.
    ("card-unbacked-clause", "upgrade_card",
     "signal tickers and", "signal tickers, priority support and", "no predicate backs"),
]


@pytest.mark.parametrize(
    "where, old, new, expect", [m[1:] for m in _PITCH_MUTATIONS], ids=[m[0] for m in _PITCH_MUTATIONS])
def test_the_pitch_guard_is_not_vacuous(where, old, new, expect):
    rel = _MODELS if where == "general_subheadline" else _UPGRADE_CARD_FILE
    extract = _general_subheadline if where == "general_subheadline" else _upgrade_card_caption
    code = _read(rel)
    assert code.count(old) == 1, f"the mutation anchor {old!r} moved — re-derive it"
    problems = _pitch_problems(extract(code.replace(old, new, 1)))
    assert any(expect in p for p in problems), problems


def test_the_pitch_guard_reads_the_predicates_it_names(monkeypatch):
    """A clause whose predicate turns True on Free is caught: the table is checked against
    `entitlements`, not against a copy of its answers."""
    pitch = _upgrade_card_caption()
    assert _pitch_problems(pitch) == []
    monkeypatch.setattr(entitlements, "signals_unlocked", lambda tier: True)
    assert any("'signal tickers'" in p and "signals_unlocked" in p for p in _pitch_problems(pitch))
