"""iOS price alerts: the sheet, the store and the row never claim something untrue.

Five notification-audit defects (2026-12-19), each pinned here by source scan because there is no
XCTest target:

* #37: index and commodity rules were accepted and drawn as live, but have no live quote.
* #38: a SHIB rule at $0.00002 was listed as "$0.00".
* #39: the sheet drew its failures behind itself, and offered Add at the account cap.
* #42: a list fetched across a toggle / delete / create was published over it, and a failed
  mutation restored a whole-array snapshot that undid the neighbouring one.
* #61: rules showed as active while "My Price Alerts" was off, with nothing saying so.

Comments are stripped and every check is bound to its declaration. `_MUTANTS` reverts each fix in
memory and the matching check must go red, so no guard here can pass vacuously.
"""

import math
import re
from pathlib import Path
from typing import Callable, Dict, Tuple

import pytest

from app.services.price_alert_service import format_alert_price

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_FILES = {
    "store": _IOS / "Core/Services/PriceAlertStore.swift",
    "models": _IOS / "Models/NotificationModels.swift",
    "row": _IOS / "Views/Molecules/PriceAlertRuleRow.swift",
    "sheet": _IOS / "Views/Screens/PriceAlertsSheet.swift",
    "vm": _IOS / "ViewModels/PriceAlertsViewModel.swift",
    **{s: _IOS / f"Views/Screens/{s}DetailView.swift"
       for s in ("Ticker", "ETF", "Crypto", "Index", "Commodity")},
}
_SCREENS = ("Ticker", "ETF", "Crypto", "Index", "Commodity")


def _sources() -> Dict[str, str]:
    return {k: p.read_text(encoding="utf-8") for k, p in _FILES.items()}


def _code(text: str) -> str:
    return "\n".join("" if ln.strip().startswith("//") else ln for ln in text.splitlines())


def _block(text: str, decl: str) -> str:
    """The brace-balanced body of the ONE declaration starting with `decl`, whitespace folded."""
    src = _code(text)
    assert src.count(decl) == 1, f"{decl!r} found {src.count(decl)} times; re-derive this guard"
    start = src.index("{", src.index(decl) + len(decl) - 1)
    depth = 0
    for i in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return " ".join(src[start:i + 1].split())
    raise AssertionError(f"unbalanced braces after {decl!r}")


# ── #42 the store ────────────────────────────────────────────────────────────

_MUTATIONS = {
    "func create(": "createPriceAlert(",
    "func toggleActive(_ alert: PriceAlertDTO) async {": "updatePriceAlert(",
    "func delete(_ alert: PriceAlertDTO) async {": "deletePriceAlert(",
}


def _check_every_mutation_is_counted(src: Dict[str, str]) -> None:
    for decl, call in _MUTATIONS.items():
        body = _block(src["store"], decl)
        counted = body.find("beginMutation() defer { endMutation() }")
        assert counted != -1, f"{decl} does not mark its start and settle"
        assert counted < body.index(call), f"{decl} is counted only after its request"
    for helper, step in (("beginMutation", "+="), ("endMutation", "-=")):
        body = _block(src["store"], f"private func {helper}() {{")
        assert "mutationGeneration &+= 1" in body and f"mutationsInFlight {step} 1" in body
    # A pending `defer` from the ended session still runs: zeroing here would go negative.
    assert "mutationsInFlight" not in _block(src["store"], "func reset() {")


def _check_an_overtaken_page_is_discarded(src: Dict[str, str]) -> None:
    load = _block(src["store"], "private func performLoad() async {")
    fetch = load.index("fetchPriceAlerts(ticker: nil)")
    assert "let generation = mutationGeneration" in load[:fetch], "captured after the request"
    discard = load.find("if epoch == identityEpoch, state == .loaded, "
                        "generation != mutationGeneration || mutationsInFlight > 0 "
                        "{ reloadOwed = true return }")
    assert fetch < discard < load.index("alerts = page.items") < load.index("lastLoadedAt = Date()"), (
        "a page overtaken by a mutation is published, or stamped fresh")


def _check_the_refetch_is_bounded(src: Dict[str, str]) -> None:
    load = _block(src["store"], "func load() async {")
    assert ("for _ in 0..<Self.maxLoadPasses { self.reloadOwed = false await self.performLoad() "
            "guard self.reloadOwed, !Task.isCancelled else { return } }") in load
    assert re.search(r"static let maxLoadPasses = [2-5]\n", _code(src["store"]))


def _check_a_failure_reverts_one_row(src: Dict[str, str]) -> None:
    for decl in _MUTATIONS:
        body = _block(src["store"], decl)
        assert "snapshot" not in body and not re.search(r"\balerts = ", body), (
            f"{decl} restores the whole array, undoing any other change made meanwhile")
    toggle = _block(src["store"], "func toggleActive(_ alert: PriceAlertDTO) async {")
    assert "applyIsActive(alert.isActive, to: alert.id)" in toggle.split("} catch {")[1]
    ok, failed = _block(src["store"], "func delete(_ alert: PriceAlertDTO) async {").split("} catch {")
    assert ok.index("let removedAt") < ok.index("alerts.removeAll")
    assert ok.count("alerts.removeAll { $0.id == alert.id }") == 2, (
        "a first load landing mid-delete leaves the deleted rule on screen")
    assert ("if let removedAt, !alerts.contains(where: { $0.id == alert.id }) "
            "{ alerts.insert(alert, at: min(removedAt, alerts.count)) }") in failed
    create = _block(src["store"], "func create(")
    assert create.index("alerts.removeAll { $0.id == created.id }") < create.index(
        "alerts.insert(created, at: 0)"), "a created rule can be listed twice"


# ── #37 index / commodity ────────────────────────────────────────────────────


def _check_index_and_commodity_get_a_notice(src: Dict[str, str]) -> None:
    body = _block(src["sheet"], "var body: some View {")
    assert re.search(r"if hasNoLivePrice \{ noLivePriceNotice \} else \{ .*createSection \}", body), (
        "the add form is offered for a market whose alerts can never fire")
    assert "existingSection" in body, "saved rules must stay listed so they can be deleted"
    notice = _block(src["sheet"], "private var noLivePriceNotice: some View {")
    assert "Price alerts aren't available for indexes and commodities." in notice
    assert "onRetry" not in notice
    rule = _block(src["models"], "static func hasNoLivePrice(ticker: String, assetType: String) -> Bool {")
    assert ('["index", "commodity"].contains(assetType.lowercased()) '
            '|| ticker.hasPrefix("^")') in rule


def _check_a_dead_rule_does_not_look_live(src: Dict[str, str]) -> None:
    caption = _block(src["models"], "var pausedCaption: String? {")
    assert "return hasNoLivePrice ? Self.noLivePriceCaption : nil" in caption
    assert "guard !hasNoLivePrice else { return nil }" in _block(
        src["models"], "var quietReason: String? {"), "it still promises to re-arm"
    assert ".filter { !$0.hasNoLivePrice }" in _block(
        src["store"], "func hasActiveAlerts(ticker: String, assetType: String? = nil) -> Bool {")
    assert "alert.isPausedForDelisting || alert.hasNoLivePrice" in _block(
        src["row"], "private var isPaused: Bool {")


# ── #38 the threshold label ──────────────────────────────────────────────────


def _check_the_label_mirrors_the_backend(src: Dict[str, str]) -> None:
    assert "Self.priceLabel(threshold)" in _block(src["models"], "var thresholdLabel: String {")
    label = _block(src["models"], "static func priceLabel(_ price: Double) -> String {")
    assert "var places = 2" in label
    assert "if price > 0 && price < 1 { places = min(max(5 - Int(floor(log10(price))), 2), 18) }" in label
    assert 'Locale(identifier: "en_US")' in label, "the device locale would disagree with the push"
    assert ".precision(.fractionLength(2...places))" in label


# ── #39 visible failures and the account cap ─────────────────────────────────


def _check_the_sheet_hosts_its_errors(src: Dict[str, str]) -> None:
    for screen in _SCREENS:
        flat = " ".join(_code(src[screen]).split())
        assert re.search(
            r"PriceAlertsSheet\([^)]*\) \.errorPresentationHost\(\) "
            r"\.environment\(\\\.appState, appState\) \}", flat), (
            f"{screen}DetailView: failures in the alert sheet are drawn behind it")
        assert re.search(r"@Environment\((?:\\\.appState|AppState\.self)\) private var appState", flat)


def _check_add_is_off_at_the_account_cap(src: Dict[str, str]) -> None:
    assert "store.activeCount() >= store.maxPerUser" in _block(src["vm"], "var atAccountCap: Bool {")
    assert "!atCap && !atAccountCap" in _block(src["vm"], "var canSave: Bool {")
    assert re.search(r"else if viewModel\.atAccountCap \{ Text\(",
                     _block(src["sheet"], "private var createCard: some View {")), (
        "Add is disabled at the account cap with no reason given")


# ── #61 the master toggle ────────────────────────────────────────────────────


def _check_the_off_preference_is_admitted(src: Dict[str, str]) -> None:
    flat = " ".join(_code(src["sheet"]).split())
    assert ('@AppStorage("notify_price_alerts") private var priceAlertsEnabled: Bool = '
            'NotificationsSettingsView.preferenceDefaults["notify_price_alerts"] ?? true') in flat
    assert "if !priceAlertsEnabled { preferenceOffNotice }" in _block(
        src["sheet"], "var body: some View {")
    assert "onRetry: turnOnPriceAlerts" in _block(
        src["sheet"], "private var preferenceOffNotice: some View {")
    turn_on = _block(src["sheet"], "private func turnOnPriceAlerts() {")
    write = turn_on.index('UserDefaults.standard.set(true, forKey: "notify_price_alerts")')
    assert write < turn_on.index("SettingsSyncManager.shared.push()"), (
        "the notice would clear while the server still suppresses the alerts")
    # Never flipped behind the user's back: the one write sits behind the button.
    assert flat.count('forKey: "notify_price_alerts"') == 1
    assert "turnOnPriceAlerts()" not in flat.replace("func turnOnPriceAlerts()", "")


_CHECKS: Dict[str, Callable[[Dict[str, str]], None]] = {
    f.__name__[len("_check_"):]: f for f in (
        _check_every_mutation_is_counted, _check_an_overtaken_page_is_discarded,
        _check_the_refetch_is_bounded, _check_a_failure_reverts_one_row,
        _check_index_and_commodity_get_a_notice, _check_a_dead_rule_does_not_look_live,
        _check_the_label_mirrors_the_backend, _check_the_sheet_hosts_its_errors,
        _check_add_is_off_at_the_account_cap, _check_the_off_preference_is_admitted)
}

_HOST = "                .errorPresentationHost()\n"
_MUTANTS: Tuple[Tuple[str, str, str, str], ...] = (
    ("every_mutation_is_counted", "store", "        beginMutation()\n        defer { endMutation() }\n", ""),
    ("every_mutation_is_counted", "store", "        mutationsInFlight -= 1\n", ""),
    ("an_overtaken_page_is_discarded", "store", "                reloadOwed = true\n", ""),
    ("an_overtaken_page_is_discarded", "store", " || mutationsInFlight > 0", ""),
    ("an_overtaken_page_is_discarded", "store", "        let generation = mutationGeneration\n", ""),
    ("the_refetch_is_bounded", "store", "for _ in 0..<Self.maxLoadPasses", "while true"),
    ("a_failure_reverts_one_row", "store",
     "            applyIsActive(alert.isActive, to: alert.id)\n", "            alerts = snapshot\n"),
    ("a_failure_reverts_one_row", "store", "            alerts.removeAll { $0.id == created.id }\n", ""),
    ("a_failure_reverts_one_row", "store",
     "            alerts.removeAll { $0.id == alert.id }\n        } catch", "        } catch"),
    ("index_and_commodity_get_a_notice", "sheet", "if hasNoLivePrice {", "if false {"),
    ("index_and_commodity_get_a_notice", "models", '["index", "commodity"]', '["index"]'),
    ("a_dead_rule_does_not_look_live", "models", "        guard !hasNoLivePrice else { return nil }\n", ""),
    ("a_dead_rule_does_not_look_live", "store", "            .filter { !$0.hasNoLivePrice }\n", ""),
    ("a_dead_rule_does_not_look_live", "row", " || alert.hasNoLivePrice", ""),
    ("the_label_mirrors_the_backend", "models", "Self.priceLabel(threshold)",
     'String(format: "$%.2f", threshold)'),
    *(("the_sheet_hosts_its_errors", s, _HOST, "") for s in _SCREENS),
    ("add_is_off_at_the_account_cap", "vm", " && !atAccountCap", ""),
    ("add_is_off_at_the_account_cap", "sheet", "} else if viewModel.atAccountCap {", "} else if false {"),
    ("the_off_preference_is_admitted", "sheet", "if !priceAlertsEnabled {", "if false {"),
    ("the_off_preference_is_admitted", "sheet", "        SettingsSyncManager.shared.push()\n", ""),
)


@pytest.mark.parametrize("name", _CHECKS)
def test_price_alerts_stay_honest(name: str):
    _CHECKS[name](_sources())


@pytest.mark.parametrize("name,key,old,new", _MUTANTS, ids=[f"{m[0]}-{i}" for i, m in enumerate(_MUTANTS)])
def test_each_guard_fails_when_its_fix_is_reverted(name: str, key: str, old: str, new: str):
    src = _sources()
    assert old in src[key], "the mutation no longer applies; re-derive it"
    src[key] = src[key].replace(old, new, 1)
    with pytest.raises((AssertionError, ValueError)):
        _CHECKS[name](src)


def _swift_label(price: float) -> str:
    """`PriceAlertDTO.priceLabel` in Python: 2...places fraction digits, en_US grouping."""
    places = 2
    if 0 < price < 1:
        places = min(max(5 - int(math.floor(math.log10(price))), 2), 18)
    whole, _, frac = f"{price:,.{places}f}".partition(".")
    return f"${whole}.{frac.rstrip('0').ljust(2, '0')}"


@pytest.mark.parametrize("price,label", [
    (0.00002, "$0.00002"), (0.0000085, "$0.0000085"), (0.0042, "$0.0042"), (0.5, "$0.50"),
    (0.123456, "$0.123456"), (0.99, "$0.99"), (1.0, "$1.00"), (147.5, "$147.50"),
    (78984.0, "$78,984.00"), (1e-12, "$0.000000000001"), (0.9999999, "$1.00"),
])
def test_the_row_and_the_push_print_the_same_price(price: float, label: str):
    """The Swift digits rule (pinned above) against the LIVE backend formatter, so a change to
    either side alone fails here."""
    assert _swift_label(price) == label
    assert format_alert_price(price) == label
