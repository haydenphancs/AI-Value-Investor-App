"""The app half of "Build both parts" (owner 2026-12-18): a dollar amount follows the price, and
the two portfolio cards refresh quietly.

1. EXECUTED: the REAL Swift of the holdings sheet's row, the save payload, the holding-status
   decoder and the two quiet-refresh rules, cut from the app and run. What must hold:
     * the Dollars field opens on today's value, but saving without touching it sends back the
       amount AS TYPED with no flag. Sending today's value would restart the holding at today's
       price on every unrelated save;
     * an amount the user typed goes out with `entered_now: true`, the same number as before
       included (it is worth that much NOW);
     * an answer about another amount, or an older server's, never fills the field.
2. SOURCE SCAN (comments stripped, brace-bound, each with a mutation): the quiet refresh never
   shows a spinner, never bumps a card's token, never runs for a signed-out, loading or
   snapshot screen, and keeps the old numbers when the new answer is worse.

⚠️ The test with "executed" in its name compiles Swift and needs a build slot on the owner's Mac
(CLAUDE.md "Machine safety"); a subagent runs `-k "not executed"`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_VM = _IOS / "ViewModels/TrackingViewModel.swift"
_VIEW = _IOS / "Views/Screens/TrackingView.swift"
_MODELS = _IOS / "Models/TrackingModels.swift"
_ENDPOINT = _IOS / "Core/Services/APIEndpoint.swift"
_PORTFOLIO_MODELS = _IOS / "Models/PortfolioModels.swift"


def _decl(src: str, opener: str) -> str:
    """The whole declaration starting at `opener`, braces balanced."""
    assert src.count(opener) == 1, f"{opener!r}: found {src.count(opener)} times, this guard has drifted"
    at = src.index(opener)
    depth = 0
    for i in range(src.index("{", at), len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[at:i + 1]
    raise AssertionError(f"unbalanced braces after {opener!r}")


def _flat(src: str) -> str:
    """Comments stripped, whitespace collapsed."""
    return re.sub(r"\s+", " ", re.sub(r"^[ \t]*//.*$", "", src, flags=re.M))


# ── 1. The real code, executed ───────────────────────────────────────────────────────────

_HARNESS = r"""
// What the two rules below read of the Snapshots answer.
struct PortfolioQualityDTO { var snapshotAxes: [Int]?; var isIncomplete: Bool }
// What the Diversification rule reads: the fund status, with the app's own three cases.
struct PortfolioLookThrough { enum Status: Equatable { case complete, partial, other(String) }; let status: Status }
struct DiversificationScore { var lookThrough: PortfolioLookThrough? }
func score(_ status: PortfolioLookThrough.Status?) -> DiversificationScore {
    DiversificationScore(lookThrough: status.map { PortfolioLookThrough(status: $0) })
}

func row(_ json: String) -> PortfolioHoldingStatus? {
    do { return try JSONDecoder().decode(PortfolioHoldingStatusDTO.self, from: Data(json.utf8)).toStatus() }
    catch { return nil }
}
func payload(_ row: PortfolioConfigRow) -> String {
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys]
    return String(data: try! encoder.encode(row.toUpdateItem()), encoding: .utf8)!
}
func open(shares: Double? = nil, amount: Double? = nil, today: Double? = nil) -> PortfolioConfigRow {
    PortfolioConfigRow(item: PortfolioItem(ticker: "INTC", shares: shares, marketValue: amount),
                       companyName: "Intel", valueToday: today)
}
var out: [String: Any] = [:]

// ── The holdings sheet's row ──
let moved = open(amount: 1000, today: 1038.27)
out["moved_field"] = moved.dollarsInput
out["moved_payload"] = payload(moved)
out["moved_behind"] = moved.enteredAmountBehindTodaysValue ?? -1
out["moved_follows"] = moved.followsPrice
out["moved_preview_value"] = moved.enteredValue(price: 1) ?? -1

var retyped = moved; retyped.dollarsInput = "1000"
out["retyped_payload"] = payload(retyped)
out["retyped_behind"] = retyped.enteredAmountBehindTodaysValue ?? -1
var edited = moved; edited.dollarsInput = "2500"
out["edited_payload"] = payload(edited)
var restored = edited; restored.dollarsInput = "1038.27"
out["restored_payload"] = payload(restored)
var cleared = moved; cleared.dollarsInput = ""
out["cleared_payload"] = payload(cleared)

let unknown = open(amount: 1000)                         // an older server, or no answer yet
out["unknown_field"] = unknown.dollarsInput
out["unknown_payload"] = payload(unknown)
out["unknown_follows"] = unknown.followsPrice
let unmoved = open(amount: 1000, today: 1000)
out["unmoved_behind"] = unmoved.enteredAmountBehindTodaysValue ?? -1
let cents = open(amount: 1234.56, today: 1234.56)
out["cents_field"] = cents.dollarsInput
out["cents_payload"] = payload(cents)

var toShares = moved; toShares.setInputMode(.shares, price: 10)
out["to_shares_payload"] = payload(toShares)
// Looking at Shares and back, nothing typed: still the amount as typed. (0.3116 shares x 3331.70
// is 1038.16, so converting back would have changed it.)
var looked = moved; looked.setInputMode(.shares, price: 3331.7); out["looked_shares"] = looked.sharesInput
looked.setInputMode(.dollars, price: 3331.7)
out["looked_field"] = looked.dollarsInput
out["looked_payload"] = payload(looked)
var lookedLater = moved; lookedLater.setInputMode(.shares, price: 10); lookedLater.setInputMode(.dollars, price: 12)
out["looked_later_payload"] = payload(lookedLater)
var typedShares = moved; typedShares.setInputMode(.shares, price: 10); typedShares.sharesInput = "50"
typedShares.setInputMode(.dollars, price: 10)
out["typed_shares_payload"] = payload(typedShares)
var sharesLooked = open(shares: 12.3456); sharesLooked.setInputMode(.dollars, price: 0.37)
sharesLooked.setInputMode(.shares, price: 0.37)
out["shares_looked_payload"] = payload(sharesLooked)
// 100 dollars = 50 shares; then "50" typed in the DOLLARS field is 25 shares, not the old 50.
var same = open(amount: 100); same.setInputMode(.shares, price: 2); same.setInputMode(.dollars, price: 2)
same.dollarsInput = "50"; same.setInputMode(.shares, price: 2)
out["same_text_payload"] = payload(same)
let shares = open(shares: 12, amount: 500, today: 99)     // shares win; the amount is ignored
out["shares_payload"] = payload(shares)
var sharesToDollars = open(shares: 12); sharesToDollars.setInputMode(.dollars, price: 10)
out["shares_to_dollars_payload"] = payload(sharesToDollars)
out["empty_payload"] = payload(open())
var firstAmount = open(); firstAmount.setInputMode(.dollars, price: nil); firstAmount.dollarsInput = "50"
out["first_amount_payload"] = payload(firstAmount)

// ── The decoder ──
let good = row(#"{"ticker":"intc","status":"scored","weight":12.5,"entered_amount":1000,"value_now":1038.27}"#)!
out["good_today"] = good.valueToday(of: 1000) ?? -1
out["good_other_amount"] = good.valueToday(of: 1500) ?? -1
out["good_no_amount"] = good.valueToday(of: nil) ?? -1
let old = row(#"{"ticker":"INTC","status":"scored"}"#)!
out["old_server"] = old.valueToday(of: 1000) ?? -1
for (name, value) in [("null", "null"), ("text", #""1038""#), ("zero", "0"), ("negative", "-5"), ("list", "[1]")] {
    let bad = row(#"{"ticker":"INTC","status":"scored","weight":12.5,"entered_amount":1000,"value_now":\#(value)}"#)
    out["bad_\(name)"] = bad.map { "\($0.weight ?? -1) \($0.valueToday(of: 1000) ?? -1)" } ?? "row lost"
}
out["bad_status"] = row(#"{"ticker":"INTC","entered_amount":1000}"#) == nil

// ── The two rules of the quiet refresh ──
let noon = Date(timeIntervalSince1970: 1_800_000_000)
out["due"] = [nil, 0, 299, 300, 301, -60, -1e12].map { (age: Double?) -> Bool in
    Rules.isDue(age.map { noon.addingTimeInterval(-$0) }, every: 300, now: noon)
}
let full = PortfolioQualityDTO(snapshotAxes: [1], isIncomplete: false)
let loading = PortfolioQualityDTO(snapshotAxes: [1], isIncomplete: true)
let noRadar = PortfolioQualityDTO(snapshotAxes: nil, isIncomplete: true)
out["replaces"] = [
    Rules.quietQualityReplaces(full, with: full), Rules.quietQualityReplaces(full, with: loading),
    Rules.quietQualityReplaces(loading, with: loading), Rules.quietQualityReplaces(loading, with: full),
    Rules.quietQualityReplaces(full, with: noRadar), Rules.quietQualityReplaces(loading, with: nil),
]
out["score_replaces"] = [
    Rules.quietInsightsReplaces(score(.complete), with: score(.partial)),
    Rules.quietInsightsReplaces(score(.complete), with: nil),
    Rules.quietInsightsReplaces(score(.complete), with: score(.complete)),
    Rules.quietInsightsReplaces(score(.partial), with: score(.partial)),
    Rules.quietInsightsReplaces(score(.partial), with: score(.complete)),
    Rules.quietInsightsReplaces(score(nil), with: score(.partial)),      // the on-device estimate
    Rules.quietInsightsReplaces(score(.complete), with: score(nil)),     // the fund was sold
    Rules.quietInsightsReplaces(nil, with: nil), Rules.quietInsightsReplaces(nil, with: score(.partial)),
]
print(String(data: try! JSONSerialization.data(withJSONObject: out), encoding: .utf8)!)
"""


def _program() -> str:
    view, models, vm = (p.read_text(encoding="utf-8") for p in (_VIEW, _MODELS, _VM))
    parts = [
        "import Foundation", "import os",
        'let insightsDecodeLog = Logger(subsystem: "test", category: "test")',
        _decl(_PORTFOLIO_MODELS.read_text(encoding="utf-8"), "struct PortfolioItem: Identifiable, Equatable {"),
        _decl(_ENDPOINT.read_text(encoding="utf-8"), "struct HoldingUpdateItem: Encodable, Sendable {"),
        _decl(view, "enum HoldingInputMode: String, CaseIterable {"),
        _decl(view, "enum HoldingsNumberField {"),
        _decl(view, "struct PortfolioConfigRow: Identifiable {"),
        _decl(models, "struct PortfolioHoldingStatus: Identifiable, Equatable {"),
        _decl(models, "struct PortfolioHoldingStatusDTO: Codable {"),
        "enum Rules {",
        _decl(vm, "static func isDue("), _decl(vm, "static func quietQualityReplaces("),
        _decl(vm, "static func quietInsightsReplaces("),
        "}",
        _HARNESS,
    ]
    return "\n\n".join(parts)


def _run(program: str) -> dict:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable: Swift cannot be executed on this host")
    try:
        # en_US fixes the decimal separator the sheet renders with.
        proc = subprocess.run(["xcrun", "swift", "-", "-AppleLocale", "en_US"], input=program, text=True,
                              encoding="utf-8", capture_output=True, timeout=300, env={**os.environ})
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    assert proc.returncode == 0, f"swift failed:\n{proc.stdout[-2000:]}\n{proc.stderr[-6000:]}"
    return json.loads(proc.stdout)


@pytest.fixture(scope="module")
def ran() -> dict:
    return _run(_program())


def test_the_holdings_sheet_executed(ran):
    sent = {k[:-8]: json.loads(v) for k, v in ran.items() if k.endswith("_payload")}
    typed = {"ticker": "INTC", "market_value": 1000}

    # Today's value on screen, the typed amount on the wire, no flag.
    assert ran["moved_field"] == "1038.27" and ran["moved_preview_value"] == 1038.27
    assert ran["moved_behind"] == 1000 and ran["moved_follows"] is True
    assert sent["moved"] == sent["unknown"] == sent["restored"] == typed

    # Typed in this save: worth that much now. The old number typed again included.
    assert sent["retyped"] == {**typed, "entered_now": True} and ran["retyped_behind"] == -1
    assert sent["edited"] == {"ticker": "INTC", "market_value": 2500, "entered_now": True}
    assert sent["shares_to_dollars"] == {"ticker": "INTC", "market_value": 120, "entered_now": True}
    assert sent["first_amount"] == {"ticker": "INTC", "market_value": 50, "entered_now": True}

    # A clear and a shares row never carry the flag.
    assert sent["cleared"] == sent["empty"] == {"ticker": "INTC"}
    assert sent["shares"] == {"ticker": "INTC", "shares": 12}
    assert sent["to_shares"] == {"ticker": "INTC", "shares": 103.827}

    # Looking at the other unit types nothing; typing in it does.
    assert ran["looked_shares"] == "0.3116" and ran["looked_field"] == "1038.27"
    assert sent["looked"] == sent["looked_later"] == typed
    assert sent["typed_shares"] == {"ticker": "INTC", "market_value": 500, "entered_now": True}
    assert sent["shares_looked"] == {"ticker": "INTC", "shares": 12.3456}
    assert sent["same_text"] == {"ticker": "INTC", "shares": 25}

    # Nothing known, or nothing moved: the sheet reads as before.
    assert ran["unknown_field"] == "1000" and ran["unknown_follows"] is False
    assert ran["unmoved_behind"] == -1
    assert ran["cents_field"] == "1234.56" and sent["cents"]["market_value"] == 1234.56


@pytest.mark.parametrize("old, new, case, wrong", [
    ("if !isUntouchedConversion, let price,", "if let price,", "looked",
     {"ticker": "INTC", "market_value": 1038.16, "entered_now": True}),
    ("converted?.mode == inputMode && converted?.text == source", "converted?.text == source", "same_text",
     {"ticker": "INTC", "shares": 50}),
    ("return answer.lookThrough?.status != .partial || shown", "return true || shown", "score_replaces",
     [True, False, True, True, True, True, True, True, True]),
])
def test_the_run_catches_the_planted_mistake_executed(old, new, case, wrong):
    program = _program()
    assert program.count(old) == 1
    got = _run(program.replace(old, new))
    assert (got[case] if case in got else json.loads(got[f"{case}_payload"])) == wrong


def test_the_status_decoder_executed(ran):
    assert ran["good_today"] == 1038.27
    assert ran["good_other_amount"] == ran["good_no_amount"] == ran["old_server"] == -1
    for name in ("null", "text", "zero", "negative", "list"):
        assert ran[f"bad_{name}"] == "12.5 -1.0", f"{name}: a malformed value cost the row its status"
    assert ran["bad_status"] is True, "a row with no status must still be dropped"


def test_the_quiet_refresh_rules_executed(ran):
    assert ran["due"] == [True, False, False, True, True, True, True]
    assert ran["replaces"] == [True, False, True, True, False, False]
    assert ran["score_replaces"] == [False, False, True, True, True, True, True, True, True]


def test_the_server_reads_the_flag_the_app_sends():
    from app.api.v1.endpoints.portfolios import HoldingItem

    assert HoldingItem(ticker="INTC", market_value=1000, entered_now=True).entered_now is True
    assert 'case enteredNow = "entered_now"' in _ENDPOINT.read_text(encoding="utf-8")


# ── 2. The wiring ────────────────────────────────────────────────────────────────────────


def _check_due(vm: str) -> None:
    due = _flat(_decl(vm, "func refreshPortfolioCardsIfDue("))
    for need in ("isInsightsEnabled", "hasLoadedOnce", "loadTask == nil", "hasLiveHoldings", "!portfolioInsightsIsGated"):
        assert need in due[:due.index("else { return }")], f"the quiet refresh runs without {need}"
    assert "if Self.isDue(insightsAskedAt, every: Self.insightsRefreshSeconds, now: now) { refreshPortfolioInsightsQuietly(now: now) }" in due
    assert "if Self.isDue(qualityAskedAt, every: Self.qualityRefreshSeconds, now: now) { refreshPortfolioQualityQuietly(now: now) }" in due
    assert "static let insightsRefreshSeconds: TimeInterval = 5 * 60" in vm
    assert "static let qualityRefreshSeconds: TimeInterval = 60 * 60" in vm


def _check_quiet_insights(vm: str) -> None:
    body = _flat(_decl(vm, "private func refreshPortfolioInsightsQuietly("))
    for never in ("insightsRequestToken &+=", "markPortfolioInsightsResolving", "portfolioInsightsPhase = ", "portfolioInsights = "):
        assert never not in body, f"the quiet refresh touches the card before an answer ({never})"
    assert "guard quietInsightsTask == nil" in body and "portfolioInsightsPortfolioId == portfolioId" in body
    assert body.index("insightsAskedAt = now") < body.index("quietInsightsTask = Task {"), "a failure is re-asked at once"
    assert body.index("let token = insightsRequestToken") < body.index("quietInsightsTask = Task {")
    assert body.index("guard !Task.isCancelled else { return }") < body.index("self.quietInsightsTask = nil")
    assert "guard Self.quietInsightsReplaces(self.portfolioInsights, with: score) else" in body, (
        "an empty answer, or one that could not read every fund, replaces the score"
    )
    failed = body[body.index("case .failed("):body.index("case .noPortfolio")]
    assert "publish" not in failed and "Self.log.warning(" in failed, "a failed quiet refresh reaches the card, or is silent"


def _check_quiet_quality(vm: str) -> None:
    body = _flat(_decl(vm, "private func refreshPortfolioQualityQuietly("))
    for never in ("qualityRequestToken &+=", "portfolioQualityPhase = ", "portfolioQuality = nil", "invalidatePortfolioQuality"):
        assert never not in body, f"the quiet refresh blanks the Snapshots ({never})"
    assert "guard quietQualityTask == nil, displayedPortfolioQuality != nil" in body
    assert body.index("qualityAskedAt = now") < body.index("quietQualityTask = Task {")
    assert body.index("await self.portfolioStore.waitForQueuedWrites(in: portfolioId)") < body.index(".getPortfolioQuality(")
    settle = body[body.rindex("self.quietQualityTask = nil"):]
    for need in ("token == self.qualityRequestToken", "let shown = self.displayedPortfolioQuality",
                 "Self.quietQualityReplaces(shown, with: answer)"):
        assert need in settle[:settle.index("else { return }")], f"an answer lands without {need}"
    failed = body[body.index("} catch {"):body.rindex("guard !Task.isCancelled else { return }")]
    assert "Self.log.warning(" in failed and "portfolioQuality =" not in failed


def _check_triggers(vm: str) -> None:
    back = _flat(_decl(vm, "func loadIfNeeded() async"))
    early = back[:back.index("return }")]
    assert "refreshPortfolioCardsIfDue()" in early, "returning to the tab no longer refreshes the cards"
    timer = _flat(_decl(vm, "func startPriceRefreshTimer()"))
    gate = timer[timer.index("MarketHoursUtil.shouldRefreshPrices("):timer.index("} else if")]
    assert timer.count("self.refreshPortfolioCardsIfDue()") == 1 and "self.refreshPortfolioCardsIfDue()" in gate, (
        "the 30 s poll no longer refreshes the cards, or does it while prices cannot move"
    )
    pull = _flat(_decl(vm, "func refresh() async"))
    assert "{ Task { await self.loadPortfolioQuality() } } else { refreshPortfolioQualityQuietly() }" in pull, (
        "pull to refresh keeps old Snapshots, or blanks good ones"
    )
    assert pull.index("await loadData()") < pull.index("refreshPortfolioQualityQuietly()")


def _check_asked_at_is_stamped(vm: str) -> None:
    publish = _flat(_decl(vm, "private func publishPortfolioInsights("))
    answered = publish[publish.index("case .answered("):publish.index("case .failed(")]
    failed = publish[publish.index("case .failed("):]
    assert "insightsAskedAt = Date()" in answered and "insightsAskedAt = Date()" in failed
    assert "lastLiveStatuses = (portfolioId," in answered and "lastLiveStatuses" not in failed
    load = _flat(_decl(vm, "func loadPortfolioQuality() async"))
    assert "qualityAskedAt = Date()" in load


def _check_identity(vm: str) -> None:
    ended = _flat(_decl(vm, "func handleIdentityChange("))
    ended = ended[:ended.index("await prepareSnapshot()")]
    for gone in ("lastLiveStatuses = nil", "quietInsightsTask?.cancel()", "quietInsightsTask = nil",
                 "quietQualityTask?.cancel()", "quietQualityTask = nil", "insightsAskedAt = nil", "qualityAskedAt = nil"):
        assert gone in ended, f"the previous account's state survives an identity change ({gone})"


def _check_amount_today(vm: str) -> None:
    today = _flat(_decl(vm, "func amountToday("))
    assert "last.portfolioId == portfolioId" in today, "another portfolio's values fill the sheet"
    assert "(item.shares ?? 0) <= 0" in today and "valueToday(of: item.marketValue)" in today
    estimate = _flat(_decl(vm, "var portfolioDiversificationScore: DiversificationScore?"))
    assert "effectiveMarketValue = amountToday(for: item, in: active.id) ?? mv" in estimate, (
        "the offline estimate counts an amount as typed while the score moved it with the price"
    )


def _check_retyped_amount_reweighs(vm: str) -> None:
    save = _flat(_decl(vm, "func savePortfolioHoldings("))
    assert save.index("let holdingsBefore = qualitySignature(for: portfolioId)") < save.index("setHoldings(items, in: portfolioId)")
    assert ("else if holdingsBefore == qualitySignature(for: portfolioId), "
            "items.contains(where: { $0.enteredNow == true }) { refreshPortfolioQualityQuietly() }") in save


def _check_foreground(view: str) -> None:
    body = _flat(view)
    at = body.index("UIApplication.didBecomeActiveNotification")
    hook = body[at:at + 260]
    assert "viewModel.expireSnapshotIfStale() guard isActiveTab else { return } viewModel.refreshPortfolioCardsIfDue() viewModel.refreshWhalesIfDue() }" in hook, (
        "coming back to the app no longer refreshes the cards, or refreshes them behind another tab"
    )


def _check_sheet(view: str) -> None:
    sync = _flat(_decl(view, "private func syncRows()"))
    assert "valueToday: viewModel.amountToday(for: item, in: lockedPortfolioId)" in sync, (
        "the sheet reads another portfolio's values"
    )
    intro = _flat(_decl(view, "private var introText: String"))
    assert "guard rows.contains(where: \\.followsPrice) else { return base }" in intro, (
        "the sheet promises moving amounts over a server that keeps them as typed"
    )
    preview = _flat(_decl(view, "private var previewText: String?"))
    assert "if let entered = row.enteredAmountBehindTodaysValue" in preview
    assert "Today's value · you entered" in preview and "of the total" in preview


_CHECKS: list[tuple[str, Path, Callable[[str], None], str, str]] = [
    ("due-without-insights-on", _VM, _check_due, "guard isInsightsEnabled, hasLoadedOnce,", "guard hasLoadedOnce,"),
    ("due-during-a-load", _VM, _check_due, "hasLoadedOnce, loadTask == nil, hasLiveHoldings", "hasLoadedOnce, hasLiveHoldings"),
    ("due-every-tick", _VM, _check_due, "insightsRefreshSeconds: TimeInterval = 5 * 60", "insightsRefreshSeconds: TimeInterval = 5"),
    ("snapshots-every-5-minutes", _VM, _check_due, "qualityRefreshSeconds: TimeInterval = 60 * 60", "qualityRefreshSeconds: TimeInterval = 5 * 60"),
    ("quiet-insights-bumps-the-token", _VM, _check_quiet_insights, "        insightsAskedAt = now\n", "        insightsAskedAt = now\n        insightsRequestToken &+= 1\n"),
    ("quiet-insights-not-stamped", _VM, _check_quiet_insights, "        insightsAskedAt = now\n", ""),
    ("quiet-insights-clears-on-null", _VM, _check_quiet_insights, "guard Self.quietInsightsReplaces(self.portfolioInsights, with: score) else", "guard true else"),
    ("quiet-insights-publishes-a-failure", _VM, _check_quiet_insights,
     '                Self.log.warning("tracking: the quiet insights refresh failed', '                _ = self.publishPortfolioInsights(fetch, token: token)\n                Self.log.warning("tracking: the quiet insights refresh failed'),
    ("quiet-quality-blanks", _VM, _check_quiet_quality, "        qualityAskedAt = now\n", "        qualityAskedAt = now\n        portfolioQuality = nil\n"),
    ("quiet-quality-over-nothing", _VM, _check_quiet_quality, "guard quietQualityTask == nil, displayedPortfolioQuality != nil,", "guard quietQualityTask == nil,"),
    ("quiet-quality-any-answer", _VM, _check_quiet_quality, "                  Self.quietQualityReplaces(shown, with: answer) else { return }", "                  shown.considered >= 0 else { return }"),
    ("quiet-quality-superseded", _VM, _check_quiet_quality, "guard token == self.qualityRequestToken, let shown", "guard let shown"),
    ("no-refresh-on-return", _VM, _check_triggers, "            retryFailedLoadIfNeeded()\n            refreshPortfolioCardsIfDue()\n", "            retryFailedLoadIfNeeded()\n"),
    ("no-refresh-from-the-poll", _VM, _check_triggers, "                    self.refreshPortfolioCardsIfDue()\n", ""),
    ("pull-keeps-old-snapshots", _VM, _check_triggers, "        } else {\n            refreshPortfolioQualityQuietly()\n        }", "        }"),
    ("answer-not-stamped", _VM, _check_asked_at_is_stamped, "            portfolioInsightsPhase = .known\n            insightsAskedAt = Date()\n", "            portfolioInsightsPhase = .known\n"),
    ("snapshots-load-not-stamped", _VM, _check_asked_at_is_stamped, "        qualityAskedAt = Date()\n", ""),
    ("values-survive-sign-out", _VM, _check_identity, "        lastLiveStatuses = nil\n", ""),
    ("quiet-ask-survives-sign-out", _VM, _check_identity, "        quietInsightsTask?.cancel()\n", ""),
    ("another-portfolios-values", _VM, _check_amount_today, "last.portfolioId == portfolioId,\n              (item", "true,\n              (item"),
    ("estimate-as-typed", _VM, _check_amount_today, "amountToday(for: item, in: active.id) ?? mv", "mv"),
    ("retyped-keeps-old-weights", _VM, _check_retyped_amount_reweighs, "items.contains(where: { $0.enteredNow == true })", "items.isEmpty"),
    ("foreground-behind-another-tab", _VIEW, _check_foreground, "            guard isActiveTab else { return }\n            viewModel.refresh", "            viewModel.refresh"),
    ("sheet-reads-the-active-portfolio", _VIEW, _check_sheet, "amountToday(for: item, in: lockedPortfolioId)", "amountToday(for: item, in: viewModel.portfolioStore.activePortfolioId)"),
    ("sheet-promises-over-an-old-server", _VIEW, _check_sheet, "        guard rows.contains(where: \\.followsPrice) else { return base }\n", ""),
]


@pytest.mark.parametrize("label, path, check, old, new", _CHECKS, ids=[c[0] for c in _CHECKS])
def test_the_wiring_holds_and_each_guard_fails_on_its_mutation(label, path, check, old, new):
    raw = path.read_text(encoding="utf-8")
    check(raw)
    assert raw.count(old) == 1, f"[{label}] the mutation anchor moved: update the mutation, not the guard"
    with pytest.raises((AssertionError, ValueError)):
        check(raw.replace(old, new))
