"""Buy Credits while Apple's product answer is still out (2026-12-21 plans / credits / IAP deep check,
round 2, iOS item 6).

`BuyCreditsViewModel.load()` fetches the catalog FIRST, then asks StoreKit for the products. So on
every first load the packs are on screen before any of them has a `Product`, and the screen:

  * showed the storefront notice ("Credit packs aren't available on this device right now.", with
    a Try Again) over cards that were about to get their prices;
  * read "Price unavailable" on every card, and "Unavailable" where the Buy button goes.

Both claimed a failure that had not happened. Now, mirroring the paywall (`PlanSelectorRow`,
`PaywallViewModel.storefrontNotice(for:)`, `PaywallView`'s "Loading price…" button):

  * `BuyCreditsViewModel.storefrontNotice` is nil while `store.isLoadingProducts`, and the view
    re-reads it when the load ends because it observes the store itself;
  * a pack's price is Apple's `displayPrice` whenever there is one (a refresh never hides it), a
    spinner (spoken "Price loading") while the answer is out, and "Price unavailable" only after;
    never the catalog's own USD `priceLabel` / `priceCents`;
  * a pack with its product keeps its Buy button, refresh or not (Guideline 2.1: never hide or
    disable it for a load); a pack without one shows a non-button placeholder that reads
    "Loading price…" with a spinner while the answer is out, else "Unavailable".

Every check reads comment-stripped, brace-bound code (testing.md §3), and an in-memory mutant table
must trip each one — nothing on disk changes.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from test_ios_purchase_failure_visibility import _brace_block, _code, _once, _read

_ROOT = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_VIEW = _ROOT / "Views/Screens/BuyCreditsView.swift"
_VM = _ROOT / "ViewModels/BuyCreditsViewModel.swift"


def _block(code: str, anchor: str) -> str | None:
    """What the braces of the first `{` at/after `anchor` enclose, or None when the anchor is missing."""
    at = code.find(anchor)
    if at < 0:
        return None
    b0, b1 = _brace_block(code, at)
    return code[b0:b1]


def _arms(block: str, start: int, heads: list[str]) -> tuple[list[str], int] | None:
    """The arms of the `if … { } else if … { } else { }` chain opening at `start`, whose heads are
    exactly `heads` in order (each later head begins with the `}` closing the arm before it), and
    the offset just past the chain; None when a head is missing, reordered or reworded."""
    arms, pos = [], start
    for head in heads:
        m = re.compile(r"\s*" + re.escape(head)).match(block, pos)
        if not m:
            return None
        a0, a1 = _brace_block(block, m.end() - 1)
        arms.append(block[a0:a1])
        pos = a1                      # at the closing `}`: the next head starts with it
    return arms, pos + 1


def _chain(block: str, heads: list[str]) -> list[str] | None:
    """`_arms` for a chain that IS the whole of `block`: nothing before or after it."""
    found = _arms(block, 0, heads)
    return found[0] if found and not block[found[1]:].strip() else None


# ── The storefront notice waits for Apple's answer ────────────────────────────────────


def _vm_violations(vm_src: str) -> list[str]:
    code = _code(vm_src)
    out = []
    notice = _block(code, "var storefrontNotice: String? {")
    if notice is None:
        return ["no-storefrontNotice"]
    if not notice.lstrip().startswith("guard !store.isLoadingProducts else { return nil }"):
        out.append("a-notice-while-apple's-answer-is-still-out")
    # Apple's localized price or nothing: never the catalog's USD number (ios-display).
    price = _block(code, "func displayPrice(for pack: CreditPackDTO) -> String? {")
    if price is None or price.strip() != "store.creditPackProduct(id: pack.productId)?.displayPrice":
        out.append("displayPrice-is-not-only-apple's")
    return out


_VM_MUTANTS = {
    "N1 a notice during the first load (the shipped bug)": lambda s: _once(
        s, "        guard !store.isLoadingProducts else { return nil }\n", ""),
    "N2 a notice ONLY during a load": lambda s: _once(
        s, "guard !store.isLoadingProducts else { return nil }", "guard store.isLoadingProducts else { return nil }"),
    "N3 the catalog's USD price as a fallback": lambda s: _once(
        s, "store.creditPackProduct(id: pack.productId)?.displayPrice\n",
        "store.creditPackProduct(id: pack.productId)?.displayPrice ?? pack.priceLabel\n"),
}


def test_the_storefront_notice_waits_for_apples_answer():
    violations = _vm_violations(_read(_VM))
    assert violations == [], (
        f"{violations}. BuyCreditsViewModel.storefrontNotice must open with `guard "
        "!store.isLoadingProducts else { return nil }` (the catalog lands before the products, so "
        "every first load said the packs were unavailable), and displayPrice must be Apple's alone."
    )


@pytest.mark.parametrize("case", sorted(_VM_MUTANTS))
def test_the_vm_check_catches_each_mutant(case):
    src = _read(_VM)
    assert _vm_violations(src) == [], "the real source must pass before a mutant can mean anything"
    mutated = _VM_MUTANTS[case](src)
    assert mutated != src
    assert _vm_violations(mutated), f"{case} slipped past the check — it is vacuous"


# ── The view: the notice's one source, the price chain, the Buy button and its placeholder ──

_PRICE_HEADS = ["if let price = viewModel.displayPrice(for: pack) {",
                "} else if store.isLoadingProducts {",
                "} else {"]
_CARD_HEADS = ["if !appState.auth.isAuthenticated {",
               "} else if viewModel.isPurchasable(pack) {",
               "} else {"]


def _view_violations(view_src: str) -> list[str]:
    # Strings KEPT: the copy is what is checked. No string here holds an unbalanced brace
    # ("\u{2026}" is balanced), so the brace walk stays sound.
    code = _code(view_src, blank_strings=False)
    out = []

    # The VM does not forward the store's changes; the view re-reads the computed notice and the
    # price when the load ends ONLY because it observes the store itself.
    if not re.search(r"^\s*@ObservedObject private var store = StoreKitService\.shared$", code, re.M):
        out.append("the-view-does-not-observe-the-store")

    # 1. The one notice is the VM's computed one (nil while Apple's answer is out).
    gate = re.search(r"if let notice = viewModel\.storefrontNotice,\s*appState\.auth\.isAuthenticated \{", code)
    notices = [m.start() for m in re.finditer(r"\bInlineRetryNotice\(", code)]
    if not gate:
        out.append("the-notice-is-not-the-VM's-storefrontNotice")
    else:
        g0, g1 = _brace_block(code, gate.start())
        if len(notices) != 1 or not g0 <= notices[0] < g1:
            out.append(f"a-notice-outside-the-storefrontNotice-gate ({len(notices)} notices)")

    # 2. Apple's price, else a spinner while the answer is out, else "Price unavailable".
    price = _block(code, "private func priceLabel(_ pack: CreditPackDTO) -> some View {")
    arms = _chain(price, _PRICE_HEADS) if price is not None else None
    if arms is None:
        out.append("priceLabel-is-not-apple's-price-then-a-spinner-then-unavailable")
    else:
        apple, loading, unavailable = arms
        if not apple.strip().startswith("Text(price)"):
            out.append("apple's-price-is-not-shown")
        if not loading.strip().startswith("ProgressView()") or re.search(r"\bText\(", loading):
            out.append("no-spinner-while-the-answer-is-out")
        if '.accessibilityLabel("Price loading")' not in loading:
            out.append("the-spinner-is-not-named-for-VoiceOver")
        if not unavailable.strip().startswith('Text("Price unavailable")'):
            out.append("no-'Price unavailable'-after-the-answer")
    # Never the catalog's own price, anywhere on this screen (it is USD from our display config).
    if re.search(r"\.price(?:Label|Cents)\b", code):
        out.append("the-catalog-price-is-on-screen")

    # 3. A pack with its product keeps its Buy button, refresh or not; one without shows a
    #    non-button placeholder that says it is waiting while the answer is out.
    card = _block(code, "private func packCard(_ pack: CreditPackDTO) -> some View {") or ""
    at = card.find(_CARD_HEADS[0])
    found = _arms(card, at, _CARD_HEADS) if at >= 0 else None
    if found is None:
        return out + ["packCard-is-not-sign-in-then-buy-then-placeholder"]
    _signed_out, buy, placeholder = found[0]
    if not re.search(r"^\s*Button \{", buy, re.M):
        out.append("no-buy-button-for-a-purchasable-pack")
    if "isLoadingProducts" in buy:
        out.append("the-buy-button-waits-for-a-load (Guideline 2.1)")
    if re.search(r"\bButton\b", placeholder):
        out.append("the-placeholder-is-a-button")
    if not re.search(r'Text\(store\.isLoadingProducts \? "Loading price\\u\{2026\}" : "Unavailable"\)', placeholder):
        out.append("the-placeholder-says-'Unavailable'-while-the-answer-is-out")
    if not re.search(r"if store\.isLoadingProducts \{\s*ProgressView\(\)", placeholder):
        out.append("no-spinner-in-the-placeholder-while-the-answer-is-out")
    return out


_PRICE_LOADING_ARM = ("        } else if store.isLoadingProducts {\n"
                      "            ProgressView()\n"
                      "                .controlSize(.small)\n"
                      "                .tint(AppColors.textMuted)\n"
                      '                .accessibilityLabel("Price loading")\n')
_PLACEHOLDER_SPINNER = ("                    if store.isLoadingProducts {\n"
                        "                        ProgressView()\n"
                        "                            .controlSize(.small)\n"
                        "                            .tint(AppColors.textMuted)\n"
                        "                            .accessibilityHidden(true)\n"
                        "                    }\n")

_VIEW_MUTANTS = {
    "W1 the view stops observing the store (stale notice and price)": lambda s: _once(
        s, "    @ObservedObject private var store = StoreKitService.shared\n",
        "    private var store = StoreKitService.shared\n"),
    "W2 a notice that is not the VM's": lambda s: _once(
        s, "if let notice = viewModel.storefrontNotice,", "if let notice = store.productLoadError,"),
    "W3 a second notice outside the gate": lambda s: _once(
        s, "                            VStack(spacing: AppSpacing.md) {\n",
        "                            InlineRetryNotice(message: \"Loading\") { }\n"
        "                            VStack(spacing: AppSpacing.md) {\n"),
    "P1 'Price unavailable' during the load (the shipped bug)": lambda s: _once(
        s, _PRICE_LOADING_ARM, ""),
    "P2 the catalog's USD price while loading": lambda s: _once(
        s, _PRICE_LOADING_ARM, "        } else if store.isLoadingProducts {\n            Text(pack.priceLabel)\n"),
    "P3 a refresh hides Apple's known price behind the spinner": lambda s: _once(
        s, "if let price = viewModel.displayPrice(for: pack) {",
        "if !store.isLoadingProducts, let price = viewModel.displayPrice(for: pack) {"),
    "P4 the spinner unnamed for VoiceOver": lambda s: _once(
        s, '\n                .accessibilityLabel("Price loading")', ""),
    "B1 the Buy button hidden while loading (Guideline 2.1)": lambda s: _once(
        s, "} else if viewModel.isPurchasable(pack) {",
        "} else if viewModel.isPurchasable(pack) && !store.isLoadingProducts {"),
    "B2 the Buy button disabled while loading": lambda s: _once(
        s, ".disabled(store.isPurchasing)\n                .opacity(store.isPurchasing && !isThisPack",
        ".disabled(store.isPurchasing || store.isLoadingProducts)\n                .opacity(store.isPurchasing && !isThisPack"),
    "U1 'Unavailable' while the answer is out": lambda s: _once(
        s, 'Text(store.isLoadingProducts ? "Loading price\\u{2026}" : "Unavailable")', 'Text("Unavailable")'),
    "U2 the placeholder made a tappable button": lambda s: _once(
        s, "                HStack(spacing: AppSpacing.xs) {\n" + _PLACEHOLDER_SPINNER,
        "                Button(\"Refresh\") { }\n                HStack(spacing: AppSpacing.xs) {\n"
        + _PLACEHOLDER_SPINNER),
    "U3 no spinner in the placeholder": lambda s: _once(s, _PLACEHOLDER_SPINNER, ""),
}

_VIEW_BENIGN = {
    "K1 a comment in the Buy branch naming the load and the catalog price": lambda s: _once(
        s, "            } else if viewModel.isPurchasable(pack) {\n",
        "            } else if viewModel.isPurchasable(pack) {\n"
        "                // never gated on store.isLoadingProducts; never pack.priceLabel; no Button(\"x\")\n"),
}


def test_buy_credits_shows_a_spinner_not_a_failure_while_prices_load():
    violations = _view_violations(_read(_VIEW))
    assert violations == [], (
        f"{violations}. BuyCreditsView must observe the store, render only the VM's storefront "
        "notice, show Apple's price else a 'Price loading' spinner while products load else "
        "'Price unavailable' (never the catalog's price), keep a purchasable pack's Buy button "
        "through any load, and give an unpurchasable pack a non-button placeholder reading "
        "'Loading price…' with a spinner while the answer is out."
    )


@pytest.mark.parametrize("case", sorted(_VIEW_MUTANTS))
def test_the_view_check_catches_each_mutant(case):
    src = _read(_VIEW)
    assert _view_violations(src) == [], "the real source must pass before a mutant can mean anything"
    mutated = _VIEW_MUTANTS[case](src)
    assert mutated != src
    assert _view_violations(mutated), f"{case} slipped past the check — it is vacuous"


@pytest.mark.parametrize("case", sorted(_VIEW_BENIGN))
def test_the_view_check_ignores_comments(case):
    src = _read(_VIEW)
    mutated = _VIEW_BENIGN[case](src)
    assert mutated != src
    assert _view_violations(mutated) == [], f"{case} is not code, but the check flagged it"
