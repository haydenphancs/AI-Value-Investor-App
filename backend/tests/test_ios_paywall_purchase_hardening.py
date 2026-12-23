"""Paywall purchase hardening (2026-12-21 plans / credits / IAP deep check, iOS group E).

Verified findings on the Upgrade Plan sheet and the StoreKit service behind it, each pinned here
from the Swift source (there is no XCTest target — see `test_ios_paid_path_guards.py`):

  * ios-display:3 — a paid plan's row fell back to the catalog's USD `priceLabel` whenever Apple
    had not quoted a price, so a failed product load showed "$39.99 /mo" to a buyer the App Store
    would charge in another currency. Now: Apple's price, a spinner while products load, else
    "Price unavailable". Never our number.
  * ios-display:5 — VoiceOver read a plan as "Max, $39.99": no billing period, no credits, and
    "Free, Free" for the free plan.
  * ios-storekit:4 — after a failed product load the CTA was a dead end: every tap answered
    "Please try again" and nothing ever asked Apple again. Now a tap asks once more before
    reporting, and a notice above the plans offers a retry.
  * ios-storekit:5 — a THROWN `StoreKit.StoreKitError.userCancelled` reached the "Purchase
    Failed" alert, and a wrapped network failure read as StoreKit's generic sentence. Round 2: a
    wrapped CANCELLED `URLError` must not be unwrapped (`AppError.from` reads it as `.cancelled`,
    whose message is "", so the alert opened empty) — in the purchase AND in the restore's App
    Store sync (whose message ended in "…for your purchases: " with nothing after it) — and both
    ViewModels ignore a cancellation.
  * defensive (test idea 34/57) — `StoreKitService.purchase` refuses a second concurrent purchase
    before anything is set or awaited, and both call sites still stamp `appAccountToken`.
  * ios-storekit:1, iOS half — 409 PURCHASE_OWNER_DELETED has its own `AppError`. Round 2: it
    carries the SERVER's copy (which knows a credit pack has no renewal to cancel), the app's
    product-neutral line only when that is blank; and it is FINISHED (owner, 2026-12-21: "Finish
    it"), pinned in `test_ios_purchase_failure_visibility.py` (`_FINISHABLE`, mutant M24).
  * round 2 — 409 SANDBOX_PURCHASE_LIMIT (a never-charged TestFlight / App Review credit pack
    over its once-a-month cap) has its own `AppError`: the server's copy, no retry, FINISHED —
    only while `transaction.environment != .production` (defense in depth: a production
    transaction answered with it stays unfinished and is logged at error level; `_FINISHABLE`'s
    condition and mutants M25-M37 there). `.rateLimited` and `.purchaseAccountMismatch` stay
    unfinished (M22, M8).

ios-storekit:3 (a narrower product load dropped server-added packs) is pinned next to the other
`StoreKitService` guards, in `test_ios_purchase_failure_visibility.py` (Defect 9).

Every check reads comment-stripped, brace-bound code (testing.md §3), and every checker has an
in-memory mutant table that must trip it — a standing proof it is not vacuous. Nothing on disk
changes.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from test_ios_purchase_failure_visibility import _brace_block, _code, _once, _read

_ROOT = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_ROW = _ROOT / "Views/Molecules/PlanSelectorRow.swift"
_VIEW = _ROOT / "Views/Screens/PaywallView.swift"
_VM = _ROOT / "ViewModels/PaywallViewModel.swift"
_SERVICE = _ROOT / "Core/Services/StoreKitService.swift"
_CREDITS_VIEW = _ROOT / "Views/Screens/BuyCreditsView.swift"
_CREDITS_VM = _ROOT / "ViewModels/BuyCreditsViewModel.swift"
_ERR = _ROOT / "Core/Utilities/AppError.swift"


def _block(code: str, anchor: str) -> str | None:
    """What the braces of the first `{` at/after `anchor` enclose, or None when the anchor or a
    balanced block is missing (a checker reports that as a violation instead of crashing)."""
    at = code.find(anchor)
    if at < 0:
        return None
    try:
        b0, b1 = _brace_block(code, at)
    except (AssertionError, ValueError):
        return None
    return code[b0:b1]


def _assert_kills(check, src: str, mutant, case: str) -> None:
    assert check(src) == [], "the real source must pass before a mutant can mean anything"
    mutated = mutant(src)
    assert mutated != src, f"{case}: the mutant changed nothing"
    assert check(mutated), f"{case} slipped past {check.__name__} — the guard is vacuous"


# ── 1. A paid plan's row never shows the catalog's USD price (ios-display:3) ──────────


def _row_price_violations(src: str) -> list[str]:
    code = _code(src, blank_strings=False)
    row = _block(code, "struct PlanSelectorRow: View {")
    if row is None:
        return ["no-PlanSelectorRow"]
    out = []
    if not re.search(r"private var isPaid: Bool \{ plan\.priceCents > 0 \}", row):
        out.append("isPaid-is-not-`priceCents > 0`")
    if 'private static let priceUnavailable = "Price unavailable"' not in row:
        out.append("no-priceUnavailable-constant")

    # Every read of the catalog's label sits inside a FREE-only block.
    free = []
    for m in re.finditer(r"guard isPaid else \{|if !isPaid \{", row):
        b0, b1 = _brace_block(row, m.end() - 1)
        free.append((b0, b1))
    for m in re.finditer(r"\bplan\.priceLabel\b", row):
        if not any(b0 <= m.start() < b1 for b0, b1 in free):
            out.append(f"catalog-price-read-outside-a-free-only-block@{m.start()}")

    label = _block(row, "private var priceLabel: some View {")
    if label is None:
        return out + ["no-priceLabel"]
    order = ["if !isPaid {", "} else if let displayPrice {", "} else if isLoadingPrice {"]
    at = [label.find(a) for a in order]
    last_else = label.rfind("} else {")
    if -1 in at or at != sorted(at) or last_else < at[-1]:
        return out + [f"priceLabel-branches-drifted: {at + [last_else]}"]
    free_arm = _block(label, order[0]) or ""
    priced = _block(label, order[1]) or ""
    loading = _block(label, order[2]) or ""
    u0, u1 = _brace_block(label, last_else + 1)
    unavailable = label[u0:u1]
    if "Text(plan.priceLabel)" not in free_arm:
        out.append("the-free-plan-no-longer-shows-its-catalog-label")
    if "Text(displayPrice)" not in priced or 'Text(" /mo")' not in priced:
        out.append("a-quoted-price-is-not-Apple's-with-/mo")
    if "ProgressView(" not in loading or "Text(" in loading:
        out.append("no-spinner-while-the-price-loads")
    if "Text(Self.priceUnavailable)" not in unavailable or "/mo" in unavailable:
        out.append("no-plain-`Price unavailable`-after-the-load")
    per_month = row.count('" /mo"')
    if per_month != 1:
        out.append(f"' /mo' drawn {per_month}x (only beside Apple's price)")
    return out


_ROW_PRICE_MUTANTS = {
    "P1 the USD fallback is back (the shipped bug)": lambda s: _once(
        s, "Text(Self.priceUnavailable)", "Text(displayPrice ?? plan.priceLabel)"),
    "P2 unavailable shows the catalog price": lambda s: _once(
        s, "Text(Self.priceUnavailable)", "Text(plan.priceLabel)"),
    "P3 a $0 row counts as paid": lambda s: _once(
        s, "private var isPaid: Bool { plan.priceCents > 0 }", "private var isPaid: Bool { plan.priceCents >= 0 }"),
    "P4 no spinner while loading": lambda s: _once(
        s, "        } else if isLoadingPrice {\n            ProgressView()",
        "        } else if isLoadingPrice {\n            Text(Self.priceUnavailable)"),
    "P5 '/mo' after 'Price unavailable'": lambda s: _once(
        s, "Text(Self.priceUnavailable)", 'Text(Self.priceUnavailable + " /mo")'),
    "P6 the spoken price reads the catalog for a paid plan": lambda s: _once(
        s, '        if let displayPrice { return "\\(displayPrice) per month" }\n',
        '        if let displayPrice { return "\\(displayPrice) per month" }\n'
        "        if plan.priceCents > 0 { return plan.priceLabel }\n"),
}


def test_a_paid_row_never_shows_the_catalog_price():
    violations = _row_price_violations(_read(_ROW))
    assert violations == [], (
        f"{violations}. A paid PlanSelectorRow shows Apple's displayPrice + ' /mo', a spinner "
        "while products load, else 'Price unavailable' — never `plan.priceLabel` (USD from our "
        "own config, not what this storefront charges)."
    )


@pytest.mark.parametrize("case", sorted(_ROW_PRICE_MUTANTS))
def test_the_row_price_check_catches_each_mutant(case):
    _assert_kills(_row_price_violations, _read(_ROW), _ROW_PRICE_MUTANTS[case], case)


# ── 2. VoiceOver reads the price WITH its period, and the credits (ios-display:5) ──────


def _row_a11y_violations(src: str) -> list[str]:
    code = _code(src, blank_strings=False)
    row = _block(code, "struct PlanSelectorRow: View {")
    body = _block(row or "", "var body: some View {")
    if row is None or body is None:
        return ["no-PlanSelectorRow-body"]
    out = []
    for need in (".accessibilityElement(children: .ignore)",
                 ".accessibilityLabel(accessibilitySummary)",
                 ".accessibilityAddTraits(isSelected ? [.isButton, .isSelected] : .isButton)"):
        if need not in body:
            out.append(f"body-misses {need}")
    if row.count(".accessibilityLabel(") != 1:
        out.append("more-than-one-accessibility-label")

    summary = _block(row, "private var accessibilitySummary: Text {") or ""
    lit = re.findall(r'return Text\("([^"\n]*)"\)', summary)
    if len(lit) != 1:
        out.append(f"summary-is-not-one-Text-literal: {lit!r}")
    else:
        for need in ("\\(plan.displayName)", "\\(price)", "\\(plan.monthlyCredits) credits a month",
                     "\\(current)"):
            if need not in lit[0]:
                out.append(f"summary-misses {need}")
    # A NUMBER in a LocalizedStringKey interpolation is grouped ("4,000"), like the caption the
    # row draws. `String(...)`, `verbatim:` or `.description` would read "4000".
    if re.search(r"String\(\s*plan\.monthlyCredits|verbatim:|monthlyCredits\.description", summary):
        out.append("the-credit-count-is-ungrouped")
    if 'let current = isCurrent ? ", current plan" : ""' not in summary:
        out.append("current-plan-not-spoken")
    if 'Text("\\(plan.monthlyCredits) credits / month")' not in row:
        out.append("the-drawn-caption-changed: re-check the spoken count still matches it")

    spoken = _block(row, "private var spokenPrice: String? {") or ""
    if 'if let displayPrice { return "\\(displayPrice) per month" }' not in spoken:
        out.append("a-quoted-price-is-spoken-without-its-period")
    if 'return isLoadingPrice ? "price loading" : Self.priceUnavailable' not in spoken:
        out.append("loading/unavailable-not-spoken-as-drawn")
    free = _block(spoken, "guard isPaid else {") or ""
    if "caseInsensitiveCompare(plan.displayName)" not in free or \
            "return label.isEmpty || repeatsName ? nil : label" not in free:
        out.append("the-free-plan-is-read-`Free, Free`")
    return out


_ROW_A11Y_MUTANTS = {
    "A1 no billing period (the shipped label)": lambda s: _once(
        s, 'return "\\(displayPrice) per month"', "return displayPrice"),
    "A2 no credit count": lambda s: _once(s, "\\(plan.monthlyCredits) credits a month", "credits"),
    "A3 an ungrouped credit count": lambda s: _once(
        s, "\\(plan.monthlyCredits) credits a month", "\\(String(plan.monthlyCredits)) credits a month"),
    "A4 'Free, Free'": lambda s: _once(s, "return label.isEmpty || repeatsName ? nil : label", "return label"),
    "A5 the old name-and-price label": lambda s: _once(
        s, ".accessibilityLabel(accessibilitySummary)", '.accessibilityLabel("\\(plan.displayName)")'),
    "A6 children combined instead of one summary": lambda s: _once(
        s, ".accessibilityElement(children: .ignore)", ".accessibilityElement(children: .combine)"),
    "A7 the spoken 'unavailable' differs from the drawn one": lambda s: _once(
        s, 'return isLoadingPrice ? "price loading" : Self.priceUnavailable',
        'return isLoadingPrice ? "price loading" : "unavailable"'),
}


def test_voiceover_reads_name_price_per_month_credits_and_current():
    violations = _row_a11y_violations(_read(_ROW))
    assert violations == [], (
        f"{violations}. A plan row reads e.g. 'Max, $39.99 per month, 4,000 credits a month, "
        "current plan' — the same values the row draws."
    )


@pytest.mark.parametrize("case", sorted(_ROW_A11Y_MUTANTS))
def test_the_row_a11y_check_catches_each_mutant(case):
    _assert_kills(_row_a11y_violations, _read(_ROW), _ROW_A11Y_MUTANTS[case], case)


# ── 3. A tap with no product asks Apple once more; the retry never runs twice (ios-storekit:4)


def _vm_violations(src: str) -> list[str]:
    code = _code(src)
    out = []
    purchase = _block(code, "func purchase(tier: String, accountID: String?) async {")
    if purchase is None:
        return ["no-purchase(tier:accountID:)"]
    head = "if store.product(for: tier) == nil, store.productID(for: tier) != nil {"
    reload = _block(purchase, head)
    report = purchase.find("guard let product = store.product(for: tier) else {")
    if reload is None or report < 0 or purchase.find(head) > report:
        out.append("no-reload-before-reporting-a-missing-product")
    else:
        steps = ["guard !store.isLoadingProducts else { return }", "await store.loadProducts()",
                 "guard !store.isLoadingProducts else { return }"]
        at, pos = [], 0
        for step in steps:
            pos = reload.find(step, pos)
            at.append(pos)
            if pos < 0:
                break
            pos += len(step)
        if -1 in at:
            out.append(f"the-reload-is-not guard/await/guard: {at}")
    if "store.purchase(product, accountID: accountID)" not in purchase:
        out.append("the-tap-time-account-id-is-not-forwarded")

    retry = _block(code, "func reloadProducts() async {")
    if retry is None or not re.fullmatch(
            r"\s*guard !store\.isLoadingProducts else \{ return \}\s*await store\.loadProducts\(\)\s*", retry):
        out.append("the-retry-can-run-beside-a-load-in-flight")

    notice = _block(code, "func storefrontNotice(for plans: [PlanDTO]) -> String? {")
    if notice is None:
        return out + ["no-storefrontNotice"]
    if not notice.lstrip().startswith("guard !store.isLoadingProducts else { return nil }"):
        out.append("a-notice-over-a-load-still-in-flight")
    for need in ("plan.priceCents > 0", "store.productID(for: plan.tier) != nil",
                 "store.product(for: plan.tier) == nil"):
        if need not in notice:
            out.append(f"notice-misses {need}")
    if not re.search(r"return store\.productLoadError\s*\?\?", notice):
        out.append("the-notice-does-not-say-why")
    return out


_VM_MUTANTS = {
    "V1 the tap never asks again (the shipped dead end)": lambda s: _once(
        s, "            await store.loadProducts()\n            guard !store.isLoadingProducts else { return }\n",
        "            guard !store.isLoadingProducts else { return }\n"),
    "V2 a second request beside one in flight": lambda s: _once(
        s, "            guard !store.isLoadingProducts else { return }\n            await store.loadProducts()\n",
        "            await store.loadProducts()\n"),
    "V3 reports while an overtaking load is still out": lambda s: _once(
        s, "            await store.loadProducts()\n            guard !store.isLoadingProducts else { return }\n",
        "            await store.loadProducts()\n"),
    "V4 the retry fires a parallel request": lambda s: _once(
        s, "        guard !store.isLoadingProducts else { return }\n        await store.loadProducts()\n",
        "        await store.loadProducts()\n"),
    "V5 a notice over a load still in flight": lambda s: _once(
        s, "        guard !store.isLoadingProducts else { return nil }\n", ""),
    "V6 a notice for the free plan": lambda s: _once(
        s, "            plan.priceCents > 0\n", "            plan.priceCents >= 0\n"),
    "V7 the account id dropped": lambda s: _once(
        s, "switch try await store.purchase(product, accountID: accountID) {",
        "switch try await store.purchase(product, accountID: nil) {"),
}


def test_a_tap_with_no_product_asks_apple_once_more_before_reporting():
    violations = _vm_violations(_read(_VM))
    assert violations == [], (
        f"{violations}. PaywallViewModel.purchase must re-request products once (never beside a "
        "load in flight) before saying the plan is unavailable, so 'Please try again' is true."
    )


@pytest.mark.parametrize("case", sorted(_VM_MUTANTS))
def test_the_vm_check_catches_each_mutant(case):
    _assert_kills(_vm_violations, _read(_VM), _VM_MUTANTS[case], case)


# ── 4. The paywall: a retry above the plans, a CTA that waits but is never hidden ──────


def _view_violations(src: str) -> list[str]:
    code = _code(src)
    out = []
    body = _block(code, "var body: some View {")
    catalog = _block(body or "", "if let catalog = viewModel.catalog {")
    if catalog is None:
        return ["no-catalog-branch"]
    gate = re.search(r"if isSignedIn,\s*let notice = viewModel\.storefrontNotice\(for: visiblePlans\(catalog\)\) \{",
                     catalog)
    plans = catalog.find("planSelector(catalog)")
    if not gate or plans < 0 or gate.start() > plans:
        out.append("no-signed-in-retry-notice-above-the-plans")
    retry = _block(catalog, "InlineRetryNotice(message: notice) {") or ""
    if "viewModel.reloadProducts()" not in retry:
        out.append("the-notice's-retry-does-not-ask-Apple-again")

    selector = _block(code, "private func planSelector(_ catalog: PlanCatalog) -> some View {") or ""
    if "isLoadingPrice: store.isLoadingProducts" not in selector:
        out.append("the-rows-are-not-told-products-are-loading")

    cta = _block(code, "private func planCTA(_ plan: PlanDTO) -> some View {")
    free_at = (cta or "").find("} else if plan.priceCents == 0 {")
    if cta is None or free_at < 0:
        return out + ["no-planCTA-free-branch"]
    _, f1 = _brace_block(cta, free_at + 1)
    if not cta[f1 + 1:].lstrip().startswith("else {"):
        # The paid branch must be a plain `else`: a condition here (a missing product, a load in
        # flight) is a paid plan with NO buy button — App Review's Guideline 2.1 rejection.
        return out + ["the-paid-branch-is-conditional"]
    p0, p1 = _brace_block(cta, f1 + 1)
    paid = cta[p0:p1]
    button = paid.find("Button {")
    if button < 0 or re.search(r"^\s*if\b", paid[:button], re.M):
        out.append("the-buy-button-is-conditional")
    if not re.search(r"viewModel\.purchase\(\s*tier:\s*plan\.tier\s*,\s*accountID:\s*appState\.user\.profile\?\.id\s*\)",
                     paid):
        out.append("the-buy-call-lost-the-tap-time-account-id")
    if "let isWaitingForPrice = store.isLoadingProducts && store.product(for: plan.tier) == nil" not in paid:
        out.append("no-waiting-for-price-state")
    for need in (".disabled(store.isPurchasing)", ".disabled(isWaitingForPrice)",
                 "if isThisPlan || isWaitingForPrice {"):
        if need not in paid:
            out.append(f"cta-misses {need}")
    if not re.search(r":\s*isWaitingForPrice \?", paid):
        out.append("the-cta-does-not-say-it-is-waiting")
    return out


_I28, _I31, _I32, _I36 = " " * 28, " " * 31, " " * 32, " " * 36
_NOTICE = (f"{_I28}if isSignedIn,\n"
           f"{_I31}let notice = viewModel.storefrontNotice(for: visiblePlans(catalog)) {{\n"
           f"{_I32}InlineRetryNotice(message: notice) {{\n"
           f"{_I36}Task {{ await viewModel.reloadProducts() }}\n"
           f"{_I32}}}\n"
           f"{_I28}}}\n")
_SELECTOR = f"{_I28}planSelector(catalog)\n"

_VIEW_MUTANTS = {
    "W1 no retry notice": lambda s: _once(
        s, "viewModel.storefrontNotice(for: visiblePlans(catalog))", "Optional<String>.none"),
    "W2 the retry asks nothing": lambda s: _once(
        s, "Task { await viewModel.reloadProducts() }", "Task { }"),
    "W3 the rows never show the spinner": lambda s: _once(
        s, "                    isLoadingPrice: store.isLoadingProducts,\n", ""),
    "W4 the buy button hidden without a product (Guideline 2.1)": lambda s: _once(
        s, "        } else {\n            // Is THIS plan", "        } else if store.product(for: plan.tier) != nil {\n            // Is THIS plan"),
    "W5 the CTA live while its product is still loading": lambda s: _once(
        s, "            .disabled(isWaitingForPrice)\n", ""),
    "W6 the notice below the plans": lambda s: _once(s, _NOTICE + "\n" + _SELECTOR, _SELECTOR + _NOTICE),
    "W7 the notice for a signed-out user": lambda s: _once(
        s, f"{_I28}if isSignedIn,\n", f"{_I28}if true,\n"),
    "W8 the buy button wrapped in a condition": lambda s: _once(
        s, "            Button {\n                Task { await viewModel.purchase(tier: plan.tier,",
        "            if !isWaitingForPrice { EmptyView() }\n"
        "            Button {\n                Task { await viewModel.purchase(tier: plan.tier,"),
    "W9 the account id dropped at the tap": lambda s: _once(
        s, "accountID: appState.user.profile?.id) }", "accountID: nil) }"),
}


def test_the_paywall_offers_a_retry_and_never_hides_the_buy_button():
    violations = _view_violations(_read(_VIEW))
    assert violations == [], (
        f"{violations}. With a plan's product missing the paywall shows an InlineRetryNotice above "
        "the plans (signed in), the row a spinner or 'Price unavailable', and the CTA waits while "
        "the load is out — but the paid buy button itself is never removed."
    )


@pytest.mark.parametrize("case", sorted(_VIEW_MUTANTS))
def test_the_view_check_catches_each_mutant(case):
    _assert_kills(_view_violations, _read(_VIEW), _VIEW_MUTANTS[case], case)


# ── 5. StoreKitService.purchase: one at a time, cancel is not an error, the token stays ──


_PURCHASE_SIG = "func purchase(_ product: Product, accountID: String? = nil) async throws -> PurchaseOutcome {"


def _service_purchase_violations(src: str) -> list[str]:
    # Strings KEPT: the log's `ns.domain` / `ns.code` live inside its string. No string in this
    # function holds an unbalanced brace, so the brace walk stays sound.
    code = _code(src, blank_strings=False)
    body = _block(code, _PURCHASE_SIG)
    if body is None:
        return ["no-purchase(_:accountID:)"]
    out = []

    # One purchase at a time, decided before anything is set or awaited.
    if not body.lstrip().startswith("guard !isPurchasing else {"):
        out.append("the-first-statement-is-not-the-one-at-a-time-guard")
    guard_at = body.find("guard !isPurchasing else {")
    guard = _block(body, "guard !isPurchasing else {") or ""
    if not re.search(r"^\s*return \.cancelled$", guard, re.M) or \
            re.search(r"\bthrow\b|\bawait\b|isPurchasing\s*=|purchasingProductID\s*=", guard):
        out.append("the-guard-does-more-than-return-.cancelled")
    for later in ("isPurchasing = true", "defer {", "await "):
        j = body.find(later)
        if guard_at < 0 or j < 0 or j < guard_at:
            out.append(f"the-guard-is-not-before `{later.strip()}`")

    # The cross-account token, stamped from the tap-time id, and the sheet asked WITH it.
    token = _block(body, "if let accountID, let token = UUID(uuidString: accountID) {")
    if token is None or token.strip() != "options.insert(.appAccountToken(token))":
        out.append("appAccountToken-not-stamped")
    ask = body.find("result = try await product.purchase(options: options)")
    if ask < 0:
        return out + ["the-sheet-is-not-asked-with-the-options"]

    catch_kw = body.find("} catch {", ask)
    if catch_kw < 0:
        return out + ["no-catch-around-the-sheet"]
    c0, c1 = _brace_block(body, catch_kw + 1)
    catch = body[c0:c1]
    cancel = re.search(r"if case \.userCancelled\? = error as\? StoreKit\.StoreKitError \{", catch)
    first_throw = re.search(r"\bthrow\b", catch)
    if not cancel:
        out.append("a-thrown-cancel-is-not-.cancelled")
    else:
        k0, k1 = _brace_block(catch, cancel.start())
        if not re.search(r"^\s*return \.cancelled$", catch[k0:k1], re.M):
            out.append("the-cancel-arm-does-not-return-.cancelled")
        if first_throw and first_throw.start() < cancel.start():
            out.append("something-is-thrown-before-the-cancel-check")
    net = re.search(r"if case \.networkError\(let urlError\)\? = error as\? StoreKit\.StoreKitError"
                    r"(?P<cond>[^{]*)\{", catch)
    if not net:
        out.append("a-wrapped-network-failure-is-not-unwrapped")
    else:
        # Never a CANCELLED one: unwrapped, `AppError.from` reads it as `.cancelled`, whose message
        # is "", and the "Purchase Failed" alert opened with no text. It stays StoreKit's error.
        if re.sub(r"\s+", " ", net.group("cond")).strip() != ", urlError.code != .cancelled":
            out.append(f"a-cancelled-URLError-is-unwrapped-too: {net.group('cond').strip()!r}")
        n0, n1 = _brace_block(catch, net.start())
        if catch[n0:n1].strip() != "throw urlError":
            out.append("the-network-arm-does-not-rethrow-the-URLError")
    if not catch.rstrip().endswith("throw error"):
        out.append("the-catch-does-not-end-by-rethrowing")
    log = re.search(r'Self\.log\.error\("[^"\n]*\\\(ns\.domain[^"\n]*\\\(ns\.code', catch)
    if not log:
        out.append("no-release-log-of-domain-and-code")
    elif any(m.start() <= log.start() < m.end() for m in re.finditer(r"#if DEBUG.*?#endif", catch, re.S)):
        out.append("the-log-is-DEBUG-only")
    return out


_GUARD = ("        guard !isPurchasing else {\n"
          '            Self.log.info("purchase of \\(product.id, privacy: .public) ignored: another purchase is in flight")\n'
          "            return .cancelled\n"
          "        }\n")
_ARM = ("        isPurchasing = true\n"
        "        purchasingProductID = product.id\n"
        "        defer {\n"
        "            isPurchasing = false\n"
        "            purchasingProductID = nil\n"
        "        }\n")

_SERVICE_MUTANTS = {
    "S1 no one-at-a-time guard": lambda s: _once(s, "        guard !isPurchasing else {\n", "        if false {\n"),
    "S2 the guard after the defer (re-entry clears the live purchase's flags)": lambda s: _once(
        s, _GUARD + _ARM, _ARM + _GUARD),
    "S3 the guard throws": lambda s: _once(
        s, "            return .cancelled\n        }\n        isPurchasing = true",
        "            throw CancellationError()\n        }\n        isPurchasing = true"),
    "S4 a thrown cancel reaches the alert (the shipped bug)": lambda s: _once(
        s, "if case .userCancelled? = error as? StoreKit.StoreKitError {",
        "if case .unknown? = error as? StoreKit.StoreKitError {"),
    "S5 rethrown before the cancel check": lambda s: _once(
        s, "        } catch {\n            // Apple can also report",
        "        } catch {\n            if Bool.random() { throw error }\n            // Apple can also report"),
    "S6 the network failure stays wrapped": lambda s: _once(s, "                throw urlError\n", "                throw error\n"),
    "S7 the log is DEBUG-only": lambda s: _once(
        s, '            Self.log.error("purchase sheet failed', '            #if DEBUG\n            Self.log.error("purchase sheet failed'),
    "S8 appAccountToken dropped": lambda s: _once(s, "options.insert(.appAccountToken(token))", "_ = token"),
    "S9 the sheet asked without the token": lambda s: _once(
        s, "result = try await product.purchase(options: options)", "result = try await product.purchase()"),
    # Round 2: a wrapped cancel unwrapped to `URLError(.cancelled)` → `.cancelled` → an empty alert.
    "S10 a cancelled URLError is unwrapped too (the alert opens empty)": lambda s: _once(
        s, "StoreKit.StoreKitError,\n               urlError.code != .cancelled {\n                throw urlError",
        "StoreKit.StoreKitError {\n                throw urlError"),
    "S11 only a cancelled URLError is unwrapped": lambda s: _once(
        s, "urlError.code != .cancelled {\n                throw urlError",
        "urlError.code == .cancelled {\n                throw urlError"),
}


def test_the_service_purchase_is_one_at_a_time_cancel_safe_and_token_stamped():
    violations = _service_purchase_violations(_read(_SERVICE))
    assert violations == [], (
        f"{violations}. StoreKitService.purchase must open with `guard !isPurchasing` (before any "
        "flag, defer or await), stamp appAccountToken, answer a thrown userCancelled with "
        ".cancelled, unwrap networkError to its URLError (never a cancelled one) and log domain + "
        "code in release."
    )


@pytest.mark.parametrize("case", sorted(_SERVICE_MUTANTS))
def test_the_service_purchase_check_catches_each_mutant(case):
    _assert_kills(_service_purchase_violations, _read(_SERVICE), _SERVICE_MUTANTS[case], case)


# ── 5b. The restore's App Store sync skips a cancelled URLError too (round 2) ───────────
#
# `syncAndRestore` unwraps a wrapped network failure the same way. A wrapped `URLError(.cancelled)`
# unwrapped there read as `.cancelled` (message ""), so the restore said "Couldn't check the App
# Store for your purchases: " with nothing after it.

_SYNC_SIG = "func syncAndRestore() async -> RestoreResult {"


def _sync_unwrap_violations(src: str) -> list[str]:
    body = _block(_code(src), _SYNC_SIG)
    if body is None:
        return ["no-syncAndRestore"]
    net = re.search(r"if case \.networkError\(let urlError\)\? = error as\? StoreKit\.StoreKitError"
                    r"(?P<cond>[^{]*)\{", body)
    if not net:
        return ["the-sync-failure-is-not-unwrapped"]
    out = []
    if re.sub(r"\s+", " ", net.group("cond")).strip() != ", urlError.code != .cancelled":
        out.append(f"a-cancelled-URLError-is-unwrapped-too: {net.group('cond').strip()!r}")
    n0, n1 = _brace_block(body, net.start())
    if body[n0:n1].strip() != "syncError = urlError":
        out.append("the-unwrap-does-not-keep-the-URLError")
    other = re.match(r"\s*else\s*\{", body[n1 + 1:])
    if not other:
        return out + ["no-else-keeping-any-other-error"]
    e0, e1 = _brace_block(body, n1 + 1 + other.start())
    if body[e0:e1].strip() != "syncError = error":
        out.append("any-other-error-is-not-kept-as-is")
    return out


_SYNC_ARM = "urlError.code != .cancelled {\n                syncError = urlError"
_SYNC_MUTANTS = {
    "R1 a cancelled URLError unwrapped (an empty restore message)": lambda s: _once(
        s, "StoreKit.StoreKitError,\n               " + _SYNC_ARM,
        "StoreKit.StoreKitError {\n                syncError = urlError"),
    "R2 only a cancelled URLError unwrapped": lambda s: _once(
        s, _SYNC_ARM, "urlError.code == .cancelled {\n                syncError = urlError"),
    "R3 the URLError dropped": lambda s: _once(
        s, _SYNC_ARM, "urlError.code != .cancelled {\n                syncError = error"),
}


def test_the_restore_sync_never_unwraps_a_cancelled_urlerror():
    violations = _sync_unwrap_violations(_read(_SERVICE))
    assert violations == [], (
        f"{violations}. syncAndRestore must unwrap a wrapped network failure to its URLError "
        "(never a cancelled one) and keep any other error as it is."
    )


@pytest.mark.parametrize("case", sorted(_SYNC_MUTANTS))
def test_the_restore_sync_check_catches_each_mutant(case):
    _assert_kills(_sync_unwrap_violations, _read(_SERVICE), _SYNC_MUTANTS[case], case)


def _call_site_violations(paywall_view: str, credits_view: str, credits_vm: str) -> list[str]:
    """Both purchase BUTTONS pass the tap-time account id, and both ViewModels forward it."""
    out = []
    card = _block(_code(credits_view), "private func packCard(_ pack: CreditPackDTO) -> some View {") or ""
    if not re.search(r"viewModel\.purchase\(\s*pack\s*,\s*accountID:\s*appState\.user\.profile\?\.id\s*\)", card):
        out.append("Buy Credits' pack button lost the tap-time account id")
    vm = _block(_code(credits_vm), "func purchase(_ pack: CreditPackDTO, accountID: String?) async {") or ""
    if "store.purchase(product, accountID: accountID)" not in vm:
        out.append("BuyCreditsViewModel no longer forwards the account id")
    out += [v for v in _view_violations(paywall_view) if "account-id" in v]
    return out


def test_both_purchase_buttons_stamp_the_signed_in_account():
    """Test idea 57: a refactor must not silently drop the cross-account token at either door.
    The paywall half is `_view_violations` (W9) + `_vm_violations` (V7); this adds Buy Credits."""
    violations = _call_site_violations(_read(_VIEW), _read(_CREDITS_VIEW), _read(_CREDITS_VM))
    assert violations == [], violations


@pytest.mark.parametrize("which,old,new", [
    ("view", "viewModel.purchase(pack,", "viewModel.purchase(pack, accountID: nil); _ = ("),
    ("vm", "switch try await store.purchase(product, accountID: accountID) {",
     "switch try await store.purchase(product) {"),
])
def test_the_call_site_check_catches_each_mutant(which, old, new):
    view, credits_view, credits_vm = _read(_VIEW), _read(_CREDITS_VIEW), _read(_CREDITS_VM)
    assert _call_site_violations(view, credits_view, credits_vm) == []
    if which == "view":
        credits_view = _once(credits_view, old, new)
    else:
        credits_vm = _once(credits_vm, old, new)
    assert _call_site_violations(view, credits_view, credits_vm), f"{which}: the drop slipped past"


# ── 6. 409 PURCHASE_OWNER_DELETED gets its own AppError (ios-storekit:1, iOS half) ──────
#
# Round 2 (2026-12-21 review): the branch used to IGNORE the server's `user_message` and always
# show the app's subscription copy ("cancel it in Settings…"), which is wrong for a credit pack —
# the server sends a pack its own sentence. Now the server's copy passes through, and the app's
# product-neutral line stands in only when the server's is blank.

_OWNER_COPY = ("This purchase belongs to a Caydex account that was deleted, so it can't be added here. "
               "For a refund, ask Apple or contact support.")
_OWNER_BUILD = re.compile(r"\.purchaseOwnerDeleted\(\s*message\s*:")


def _pass_through_violations(code: str, backend_code: str, case: str, fallback: str) -> list[str]:
    """`if code == "<backend_code>" { return .<case>(message: <server's message, or the app's
    fallback when it is blank>) }`, exactly once, inside `mapAPIError`. Read on comment-stripped
    code with strings KEPT, so the fallback's literal text can be compared."""
    sig = code.find("private static func mapAPIError(")
    if sig < 0:
        return ["no-mapAPIError"]
    f0, f1 = _brace_block(code, sig)
    gates = list(re.finditer(rf'^[ \t]*if code == "{backend_code}" \{{', code, re.M))
    if len(gates) != 1 or not f0 <= gates[0].start() < f1:
        return [f"mapped-{len(gates)}x-or-outside-mapAPIError (falls through to .apiError → .retry)"]
    g0, g1 = _brace_block(code, gates[0].start())
    built = re.fullmatch(
        rf"\s*return \.{case}\(\s*message:\s*message\.trimmingCharacters\(in: \.whitespacesAndNewlines\)"
        rf'\.isEmpty\s*\?\s*(?P<fallback>(?:"[^"\n]*"\s*\+?\s*)+):\s*message\s*\)\s*',
        code[g0:g1])
    if not built:
        return ["the-branch-does-not-pass-the-server's-message-through-with-a-blank-fallback"]
    if "".join(re.findall(r'"([^"\n]*)"', built.group("fallback"))) != fallback:
        return ["the-fallback-copy-drifted-from-the-decided-text"]
    return []


def _owner_deleted_violations(err_src: str, others: dict[str, str] | None = None) -> list[str]:
    code = _code(err_src, blank_strings=False)
    out = []
    if not re.search(r"^\s*case purchaseOwnerDeleted\(message: String\)$", code, re.M):
        out.append("no-typed-case")
    out += _pass_through_violations(code, "PURCHASE_OWNER_DELETED", "purchaseOwnerDeleted", _OWNER_COPY)
    if len(_OWNER_BUILD.findall(code)) != 1:
        out.append(f"built-{len(_OWNER_BUILD.findall(code))}x-in-AppError")
    elsewhere = sorted(p for p, s in (others or {}).items() if _OWNER_BUILD.search(_code(s)))
    if elsewhere:
        out.append(f"built-outside-AppError: {elsewhere}")

    arms = {
        "var id: String {": r'case \.purchaseOwnerDeleted: return "purchase_owner_deleted"',
        "var title: String {": r'case \.purchaseOwnerDeleted:\s*return "Can\'t add this purchase"',
        "var message: String {": r"case \.purchaseOwnerDeleted\(let message\):\s*return message",
        # NOT .retry (the owning account is gone: every attempt fails the same) and NOT .signIn
        # (there is no account left to sign in to).
        "var suggestedAction: ErrorAction {": r"case \.purchaseOwnerDeleted:\s*return \.contactSupport\b",
        "var analyticsCode: String {": r'case \.purchaseOwnerDeleted:\s*return "purchase_owner_deleted"',
    }
    for prop, arm in arms.items():
        if not re.search(arm, _block(code, prop) or ""):
            out.append(f"{prop.split(':')[0]}-arm-missing-or-wrong")
    return out


def _in_branch(e: str, backend_code: str, old: str, new: str) -> str:
    """`old` → `new` inside the one `if code == "<backend_code>" { … }` branch of the raw source."""
    at = e.index(f'if code == "{backend_code}" {{')
    end = e.index("\n            }\n", at)
    seg = e[at:end]
    assert seg.count(old) == 1, f"anchor drifted: {old!r} found {seg.count(old)}x in the {backend_code} branch"
    return e[:at] + seg.replace(old, new) + e[end:]


def _build_replaced(e: str, backend_code: str, case: str, new_message: str) -> str:
    """The branch's whole `return .<case>(…)` rebuilt with `message: <new_message>`."""
    at = e.index(f'if code == "{backend_code}" {{')
    end = e.index("\n            }\n", at)
    seg, n = re.subn(rf"return \.{case}\(\s*message:.*?\n\s*\)", f"return .{case}(message: {new_message})",
                     e[at:end], count=1, flags=re.S)
    assert n == 1, f"anchor drifted: no `return .{case}(` in the {backend_code} branch"
    return e[:at] + seg + e[end:]


_OWNER_MUTANTS = {
    "O1 unmapped (falls through to .apiError)": lambda e: _once(
        e, 'if code == "PURCHASE_OWNER_DELETED" {', 'if code == "PURCHASE_OWNER_DELETED_" {'),
    # The round-1 build: always the app's subscription copy, the server's message discarded.
    "O2 the server's message discarded": lambda e: _in_branch(
        e, "PURCHASE_OWNER_DELETED", ": message\n",
        ': "This purchase belongs to a Caydex account that was deleted, so it can\'t be added here. '
        'For a refund, ask Apple or contact support."\n'),
    "O7 the fallback shown over the server's message (test inverted)": lambda e: _in_branch(
        e, "PURCHASE_OWNER_DELETED", ".isEmpty\n", ".isEmpty == false\n"),
    "O8 no fallback for a blank server message (an empty alert)": lambda e: _build_replaced(
        e, "PURCHASE_OWNER_DELETED", "purchaseOwnerDeleted", "message"),
    "O3 suggests a retry": lambda e: _once(
        e, "case .purchaseOwnerDeleted:\n            return .contactSupport",
        "case .purchaseOwnerDeleted:\n            return .retry"),
    "O4 suggests signing in to a deleted account": lambda e: _once(
        e, "case .purchaseOwnerDeleted:\n            return .contactSupport",
        "case .purchaseOwnerDeleted:\n            return .signIn"),
    "O5 mapped to the mismatch case ('nothing has been lost')": lambda e: _once(
        e, "return .purchaseOwnerDeleted(\n", "return .purchaseAccountMismatch(\n"),
    "O6 the copy promises the old remedy": lambda e: _once(
        e, "For a refund, ask Apple or contact support.", "Sign in with that account and it will be applied."),
}


def test_purchase_owner_deleted_has_its_own_case_with_the_servers_copy():
    err_path = _ERR
    others = {str(p.relative_to(_ROOT)): p.read_text() for p in sorted(_ROOT.rglob("*.swift")) if p != err_path}
    assert len(others) > 100, f"the iOS tree scan found only {len(others)} Swift files"
    violations = _owner_deleted_violations(_read(err_path), others)
    assert violations == [], (
        f"{violations}. 409 PURCHASE_OWNER_DELETED maps in AppError.mapAPIError to "
        ".purchaseOwnerDeleted carrying the server's message (the app's product-neutral line only "
        "when it is blank; title \"Can't add this purchase\", action .contactSupport) — never the "
        "mismatch copy ('sign in with that account') or .apiError's retry. It is FINISHED: "
        "test_ios_purchase_failure_visibility.py pins that."
    )


@pytest.mark.parametrize("case", sorted(_OWNER_MUTANTS))
def test_the_owner_deleted_check_catches_each_mutant(case):
    _assert_kills(_owner_deleted_violations, _read(_ERR), _OWNER_MUTANTS[case], case)


def test_the_owner_deleted_check_catches_a_build_in_another_file():
    """`AppError.from` passes an AppError through unchanged, so a service throwing the case
    directly would bypass the code gate in `mapAPIError`."""
    err = _read(_ERR)
    assert _owner_deleted_violations(err) == []
    assert _owner_deleted_violations(err, {"Core/Services/X.swift": "throw AppError.purchaseOwnerDeleted(message: m)\n"})


# ── 7. 409 SANDBOX_PURCHASE_LIMIT gets its own AppError (round 2, 2026-12-21) ────────────
#
# Owner: "1 of each pack/month". A TestFlight / App Review (Sandbox) credit pack on the Production
# server is granted once per pack per account per ET month; a later one is refused with 409
# SANDBOX_PURCHASE_LIMIT, recording nothing. Sandbox purchases are never charged. As `.apiError`
# it would offer `.retry` against a refusal that holds until the month turns, so it is its own
# case: the server's copy (the app's identical sentence only when that is blank), no retry. It is
# FINISHED only when Apple's signed payload says the transaction is not `.production`; a production
# one stays unfinished and is logged at error level — `test_ios_purchase_failure_visibility.py`
# (`_FINISHABLE`'s condition, mutant M25 and `_ENV_MUTANTS`).

_SANDBOX_COPY = ("Test purchases add credits once per credit pack each month. This test purchase "
                 "wasn't added, and TestFlight purchases are never charged.")
_SANDBOX_BUILD = re.compile(r"\.sandboxPurchaseLimit\(\s*message\s*:")


def _sandbox_limit_violations(err_src: str, others: dict[str, str] | None = None) -> list[str]:
    code = _code(err_src, blank_strings=False)
    out = []
    if not re.search(r"^\s*case sandboxPurchaseLimit\(message: String\)$", code, re.M):
        out.append("no-typed-case")
    out += _pass_through_violations(code, "SANDBOX_PURCHASE_LIMIT", "sandboxPurchaseLimit", _SANDBOX_COPY)
    if len(_SANDBOX_BUILD.findall(code)) != 1:
        out.append(f"built-{len(_SANDBOX_BUILD.findall(code))}x-in-AppError")
    elsewhere = sorted(p for p, s in (others or {}).items() if _SANDBOX_BUILD.search(_code(s)))
    if elsewhere:
        out.append(f"built-outside-AppError: {elsewhere}")
    arms = {
        "var id: String {": r'case \.sandboxPurchaseLimit: return "sandbox_purchase_limit"',
        "var title: String {": r'case \.sandboxPurchaseLimit:\s*return "Test Purchase Limit"',
        "var message: String {": r"case \.sandboxPurchaseLimit\(let message\):\s*return message",
        # NOT .retry: the same pack is refused until the month turns.
        "var suggestedAction: ErrorAction {": r"case \.sandboxPurchaseLimit:\s*return \.goBack\b",
        "var analyticsCode: String {": r'case \.sandboxPurchaseLimit:\s*return "sandbox_purchase_limit"',
    }
    for prop, arm in arms.items():
        if not re.search(arm, _block(code, prop) or ""):
            out.append(f"{prop.split(':')[0]}-arm-missing-or-wrong")
    # The ONE literal the backend emits (`ErrorCode.SANDBOX_PURCHASE_LIMIT`): a typo here never
    # matches, and the refusal falls through to `.apiError`'s retry, unfinished.
    if "SANDBOX_PURCHASE_LIMIT" not in _BACKEND_CODES:
        out.append("the-backend-no-longer-emits-SANDBOX_PURCHASE_LIMIT")
    return out


_BACKEND_CODES = set(re.findall(
    r'^\s+([A-Z][A-Z0-9_]+) = "\1"$',
    (Path(__file__).resolve().parents[1] / "app/api/error_response.py").read_text(), re.M))

_SANDBOX_MUTANTS = {
    "X1 unmapped (falls through to .apiError → .retry)": lambda e: _once(
        e, 'if code == "SANDBOX_PURCHASE_LIMIT" {', 'if code == "SANDBOX_PURCHASE_LIMITED" {'),
    "X2 the server's message discarded": lambda e: _in_branch(
        e, "SANDBOX_PURCHASE_LIMIT", ": message\n", ': "Test purchase limit reached."\n'),
    "X3 no fallback for a blank server message (an empty alert)": lambda e: _build_replaced(
        e, "SANDBOX_PURCHASE_LIMIT", "sandboxPurchaseLimit", "message"),
    "X4 suggests a retry": lambda e: _once(
        e, "case .sandboxPurchaseLimit:\n            return .goBack",
        "case .sandboxPurchaseLimit:\n            return .retry"),
    "X5 built as .apiError (no case of its own)": lambda e: _once(
        e, "return .sandboxPurchaseLimit(\n", "return .apiError(code: code,\n"),
    "X6 the fallback copy drifted": lambda e: _once(
        e, '"purchase wasn\'t added, and TestFlight purchases are never charged."',
        '"purchase wasn\'t added. Please try again later."'),
    "X7 no title arm of its own": lambda e: _once(
        e, 'case .sandboxPurchaseLimit:\n            return "Test Purchase Limit"',
        'case .sandboxPurchaseLimit:\n            return "Something Went Wrong"'),
}


def test_sandbox_purchase_limit_has_its_own_case_with_the_servers_copy():
    err_path = _ERR
    others = {str(p.relative_to(_ROOT)): p.read_text() for p in sorted(_ROOT.rglob("*.swift")) if p != err_path}
    assert len(others) > 100, f"the iOS tree scan found only {len(others)} Swift files"
    violations = _sandbox_limit_violations(_read(err_path), others)
    assert violations == [], (
        f"{violations}. 409 SANDBOX_PURCHASE_LIMIT maps in AppError.mapAPIError to "
        ".sandboxPurchaseLimit carrying the server's message (the app's own sentence only when it "
        "is blank; title \"Test Purchase Limit\", action .goBack) — never .apiError's retry."
    )


@pytest.mark.parametrize("case", sorted(_SANDBOX_MUTANTS))
def test_the_sandbox_limit_check_catches_each_mutant(case):
    _assert_kills(_sandbox_limit_violations, _read(_ERR), _SANDBOX_MUTANTS[case], case)


def test_the_sandbox_limit_check_catches_a_build_in_another_file():
    err = _read(_ERR)
    assert _sandbox_limit_violations(err) == []
    assert _sandbox_limit_violations(err, {"Core/Services/X.swift": "throw AppError.sandboxPurchaseLimit(message: m)\n"})


def test_the_ios_fallback_matches_the_backends_default_copy():
    """The app's blank-message fallback is the backend's own default `user_message`, so a client
    that falls back says the same sentence the server would have sent."""
    from app.api import error_response as er

    assert er._USER_MESSAGES[er.ErrorCode.SANDBOX_PURCHASE_LIMIT] == _SANDBOX_COPY, (
        "the backend's default SANDBOX_PURCHASE_LIMIT copy and the app's blank-message fallback "
        "drifted apart — change both together"
    )


# ── 8. A cancelled purchase never opens the "Purchase Failed" alert (round 2) ────────────
#
# `AppError.from` reads a CancellationError or a `URLError(.cancelled)` as `.cancelled`, whose
# message is "". Setting `purchaseError` to it opened the alert with no text. Both ViewModels now
# ignore a cancellation and report everything else through the AppError message.

_PAYWALL_PURCHASE = "func purchase(tier: String, accountID: String?) async {"
_CREDITS_PURCHASE = "func purchase(_ pack: CreditPackDTO, accountID: String?) async {"


def _vm_cancel_violations(src: str, sig: str) -> list[str]:
    body = _block(_code(src), sig)
    if body is None:
        return ["no-purchase"]
    ask = body.find("try await store.purchase(product, accountID: accountID)")
    catch_kw = body.find("} catch {", ask) if ask >= 0 else -1
    if catch_kw < 0:
        return ["no-catch-around-the-purchase"]
    c0, c1 = _brace_block(body, catch_kw + 1)
    catch = body[c0:c1]
    out = []
    if not catch.strip().startswith("let appError = AppError.from(error)"):
        out.append("the-catch-does-not-start-from-AppError.from(error)")
    guard = re.search(r"^\s*guard !appError\.isCancellation else \{", catch, re.M)
    report = re.search(r"^\s*purchaseError = appError\.message$", catch, re.M)
    if not guard:
        out.append("a-cancel-is-not-ignored")
    else:
        g0, g1 = _brace_block(catch, guard.start())
        arm = catch[g0:g1]
        if not re.search(r"(?:^|\n|\{)\s*return\s*$", arm.rstrip() + "\n") or "purchaseError" in arm:
            out.append("the-cancel-arm-reports-or-does-not-return")
        if report and report.start() < guard.start():
            out.append("the-error-is-reported-before-the-cancel-check")
    if len(re.findall(r"\bpurchaseError\s*=", catch)) != 1 or not report:
        out.append("the-catch-does-not-report-the-AppError-message-once")
    return out


_CREDITS_CATCH = (
    "            let appError = AppError.from(error)\n"
    "            // A cancel is not a failure: `.cancelled` has no message, and the \"Purchase Failed\"\n"
    "            // alert would open with no text in it.\n"
    "            guard !appError.isCancellation else {\n"
    "                Self.log.info(\"credit pack purchase \\(pack.productId, privacy: .public) cancelled\")\n"
    "                return\n"
    "            }\n"
    "            purchaseError = appError.message\n")

_VM_CANCEL_MUTANTS = {
    ("paywall", "C1 the cancel guard removed (the empty alert)"): lambda s: re.sub(
        r"\n            guard !appError\.isCancellation else \{\n.*?\n            \}\n", "\n", s, count=1, flags=re.S),
    ("paywall", "C2 the guard negated"): lambda s: _once(
        s, "guard !appError.isCancellation else {", "guard appError.isCancellation else {"),
    ("paywall", "C3 reported before the guard"): lambda s: _once(
        s, "            let appError = AppError.from(error)\n",
        "            let appError = AppError.from(error)\n            purchaseError = appError.message\n"),
    ("credits", "C1 the cancel guard removed (the empty alert)"): lambda s: _once(
        s, _CREDITS_CATCH, "            let appError = AppError.from(error)\n            purchaseError = appError.message\n"),
    ("credits", "C2 the guard negated"): lambda s: _once(
        s, "guard !appError.isCancellation else {", "guard appError.isCancellation else {"),
    ("credits", "C3 reported before the guard"): lambda s: _once(
        s, "            let appError = AppError.from(error)\n",
        "            let appError = AppError.from(error)\n            purchaseError = appError.message\n"),
    ("credits", "C4 the raw AppError message, no guard (the round-1 catch)"): lambda s: _once(
        s, _CREDITS_CATCH, "            purchaseError = AppError.from(error).message\n"),
}


def test_a_cancelled_purchase_never_opens_the_alert():
    for name, path, sig in (("paywall", _VM, _PAYWALL_PURCHASE), ("credits", _CREDITS_VM, _CREDITS_PURCHASE)):
        violations = _vm_cancel_violations(_read(path), sig)
        assert violations == [], (
            f"{name}: {violations}. The purchase catch must build `AppError.from(error)`, return on "
            "`isCancellation` without touching purchaseError, then set `purchaseError = "
            "appError.message` — a cancel's message is \"\", and the alert opened empty."
        )


@pytest.mark.parametrize("which,case", sorted(_VM_CANCEL_MUTANTS))
def test_the_vm_cancel_check_catches_each_mutant(which, case):
    path, sig = {"paywall": (_VM, _PAYWALL_PURCHASE), "credits": (_CREDITS_VM, _CREDITS_PURCHASE)}[which]
    _assert_kills(lambda s: _vm_cancel_violations(s, sig), _read(path), _VM_CANCEL_MUTANTS[(which, case)], case)
