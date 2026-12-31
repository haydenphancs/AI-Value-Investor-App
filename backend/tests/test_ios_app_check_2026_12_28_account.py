"""The account points of the whole-app check (2026-12-27): the app half.

A1  A profile picture can be removed. The question for it hung on a long press that the photo picker's
    own button always won, so it never came up.
A2  The welcome pages name the places where the picks really are. They promised a list on Home, which
    was taken out on 2026-12-18.
A3  They count what was SAVED, not what was tapped, name what is not there, and offer it again.
A4  They, and Settings, say that the learning preferences work on Pro and Max. On Free the switch
    turned blue and nothing changed.
A5  After a deletion the sign-in page says that the account is deleted ("Welcome back" before), the
    question names the credits, and the answer to a deletion acts on the account it was started for,
    never on whoever is signed in when it arrives.
T5  A display name is not "corrected" while it is typed.

Source scans, because there is no XCTest target: comments are blanked by a scanner that knows strings,
declarations are bounded by their braces, and each guard has a mutation behind it (in memory only: other
sessions read these files). The sentences themselves run for real in
`test_ios_app_check_2026_12_28_account_swift.py`.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pytest

from app.services import entitlements as plans
from app.services.asset_class import canonical_stored_symbol

_ROOT = Path(__file__).resolve().parents[2]
_IOS = _ROOT / "frontend/ios/ios"
_PATHS = {
    "avatar": _IOS / "Views/Molecules/AvatarPickerButton.swift",
    "profile": _IOS / "Views/Screens/ProfileView.swift",
    "welcome": _IOS / "Views/Screens/OnboardingView.swift",
    "picks": _IOS / "ViewModels/OnboardingViewModel.swift",
    "client": _IOS / "Core/Services/APIClient.swift",
    "coin": _IOS / "Core/Utilities/CryptoSymbol.swift",
    "home": _IOS / "Views/Screens/HomeDashboardView.swift",
    "consent": _IOS / "ViewModels/PersonalizationConsentViewModel.swift",
    "preferences": _IOS / "Views/Screens/InvestorPreferencesView.swift",
    "settings": _IOS / "Views/Screens/AppSettingsView.swift",
    "signin": _IOS / "Views/Screens/SignInView.swift",
    "state": _IOS / "Core/State/AppState.swift",
    "support": _IOS / "Views/Screens/SupportView.swift",
    "web": _ROOT / "backend/app/templates/legal/support.html",
}
_BACKEND = _ROOT / "backend"
_Sources = dict[str, str]


def _sources() -> _Sources:
    for path in _PATHS.values():
        assert path.is_file(), f"{path} moved: update this guard, do not delete it"
    return {key: path.read_text(encoding="utf-8") for key, path in _PATHS.items()}


# ── A scanner that knows strings from code ───────────────────────────────────


def _scan(src: str) -> tuple[str, str]:
    """(text, mask), both as long as `src`: comments blanked in both, strings blanked in the mask too.
    So a brace, a `//` or a word inside a string is never read as code."""
    text, mask = list(src), list(src)

    def blank(start: int, end: int, *targets: list[str]) -> None:
        for k in range(start, end):
            if src[k] != "\n":
                for target in targets:
                    target[k] = " "

    def end_of_string(i: int) -> int:
        hashes, quote = re.compile(r'(#*)("""|")').match(src, i).groups()   # #"raw"# too
        i += len(hashes + quote)
        while not src.startswith(quote + hashes, i):
            assert i < len(src) and (len(quote) == 3 or src[i] != "\n"), "a string that never ends"
            if src.startswith("\\" + hashes + "(", i):   # an interpolation holds code, and more strings
                depth, i = 1, i + len(hashes) + 2
                while depth:
                    if starts_string(i):
                        i = end_of_string(i)
                        continue
                    depth += (src[i] == "(") - (src[i] == ")")
                    i += 1
            else:
                i += 2 if src.startswith("\\" + hashes, i) else 1
        return i + len(quote + hashes)

    def starts_string(i: int) -> bool:
        return src[i] == '"' or (src[i] == "#" and re.compile(r'#+"').match(src, i) is not None)

    i = 0
    while i < len(src):
        if src.startswith("//", i):
            end = src.find("\n", i)
            end = len(src) if end < 0 else end
            blank(i, end, text, mask)
        elif src.startswith("/*", i):
            end = src.index("*/", i) + 2
            blank(i, end, text, mask)
        elif starts_string(i):
            end = end_of_string(i)
            blank(i + 1, end - 1, mask)
        else:
            end = i + 1
        i = end
    return "".join(text), "".join(mask)


@dataclass(frozen=True)
class _Swift:
    text: str
    mask: str

    def block(self, header: str) -> "_Swift":
        """The braces that follow the ONE occurrence of `header`."""
        assert self.text.count(header) == 1, (
            f"`{header}` occurs {self.text.count(header)}x: re-derive this scan")
        start = self.mask.index("{", self.text.index(header) + len(header) - header.endswith("{"))
        depth = 0
        for i in range(start, len(self.mask)):
            depth += (self.mask[i] == "{") - (self.mask[i] == "}")
            if depth == 0:
                return _Swift(self.text[start:i + 1], self.mask[start:i + 1])
        raise AssertionError(f"unbalanced braces after `{header}`")

    @property
    def flat(self) -> str:
        return re.sub(r"\s+", " ", self.text)


def _swift(src: str) -> _Swift:
    """The shipped code: no comments, no previews."""
    text, mask = _scan(src.split("\n#Preview")[0])
    return _Swift(text, mask)


def _in_order(flat: str, *parts: str) -> None:
    at = -1
    for part in parts:
        found = flat.find(part, at + 1)
        assert found >= 0, f"missing, or out of order: `{part}`"
        at = found


def _one(flat: str, part: str, why: str) -> None:
    assert flat.count(part) == 1, f"{why} (`{part}` occurs {flat.count(part)}x)"


def test_the_scanner_knows_a_string_from_code():
    code = _swift(
        'func f() { // } not here\n'
        '    let a = "https://x.y { // \\(g("}") + "\\"") /* no */"\n'
        '    /* } */ let b = """\n    } "quoted"\n    """\n'
        '    let c = #"a "}" \\(no) \\#(yes("}"))"#\n'
        '}\nlet after = 1\n#Preview { f() }\n')
    body = code.block("func f()")
    assert "https://x.y" in body.text and "not here" not in body.text and "https" not in body.mask
    assert body.mask.rstrip().endswith("}") and "after" not in body.text
    assert "Preview" not in code.text
    with pytest.raises(AssertionError):
        _swift('let a = "never closed\n')


# ── A1. A picture can be removed ─────────────────────────────────────────────


def _a1_a_picture_can_be_removed(src: _Sources) -> None:
    avatar = _swift(src["avatar"])
    for gone, why in (("LongPressGesture", "the picker's own button wins that touch"),
                      ("PhotosPicker(", "a picker that is itself the button leaves no room for a second action"),
                      ("confirmationDialog", "a question that nothing opens")):
        assert gone not in avatar.mask, f"`{gone}` is back: {why}"
    body = avatar.block("var body: some View").flat
    _one(body, ".photosPicker( isPresented: $showPicker, selection: $pickedItem, matching: .images",
         "the one system picker both controls open")
    _in_order(body, "{ control ", ".disabled(isBusy)", ".photosPicker(", ".onChange(of: pickedItem)",
              "defer { pickedItem = nil }", "await item.loadTransferable(type: Data.self)", "onPicked(jpeg)")
    # A photo that still loads counts: "Remove Photo" in between lost it, or was undone by it.
    assert "private var isBusy: Bool { isUploading || pickedItem != nil }" in avatar.flat
    assert avatar.block("private var uploadingOverlay: some View").flat.startswith("{ if isBusy {")

    control = avatar.block("private var control: some View")
    with_picture, without = control.block("if hasAvatar"), control.block("} else")
    assert with_picture.block("Menu").flat == (
        '{ Button { showPicker = true } label: { Label("Choose New Photo", systemImage: "photo") } '
        'Button(role: .destructive, action: onRemove) { Label("Remove Photo", systemImage: "trash") } }'), (
        "the menu no longer offers both, or a row does something else")
    assert '.accessibilityLabel("Profile picture. Change or remove")' in with_picture.flat
    assert "onRemove" not in without.text and "Remove" not in without.text, (
        "Remove is offered with no picture to remove")
    assert "Button { showPicker = true } label: { picture }" in without.flat
    assert '.accessibilityLabel("Add a profile picture")' in without.flat
    _one(_swift(src["profile"]).flat, "onRemove: { viewModel.removeAvatar() }", "the row removes nothing")


# ── A2. The welcome pages name real places ───────────────────────────────────


def _a2_the_pages_name_real_places(src: _Sources) -> None:
    welcome, picks = _swift(src["welcome"]), _swift(src["picks"])
    for code in (welcome, picks):
        assert not re.search(r"\bHome\b", code.text), "Home has shown no watchlist since 2026-12-18"
    _one(welcome.block("private var tickerPage: some View").flat,
         "\"Pick a few. You'll find them in Tracking, and they shape the news and alerts you get.\"",
         "the page that asks for the picks no longer says where they go")
    summary = picks.block("nonisolated struct OnboardingPickSummary: Equatable").block("var text: String").flat
    assert summary.count("in the Tracking tab") == 2, "the last page no longer says where the picks are"

    # The plan rule is written out, so the sentence is held to the real limits.
    limits = plans.UPDATES_TICKER_LIMITS
    assert "Updates has news for one ticker on Free, more on Pro and Max." in summary
    assert limits[plans.TIER_FREE] == 1, "not one ticker on Free any more: change the last welcome page"
    assert min(limits[plans.TIER_PRO], limits[plans.TIER_MAX]) > 1

    home = re.sub(r'" \+ "', "", _swift(src["home"]).flat)
    assert ('headline: "Sign in to see your dashboard", subtitle: "Your watchlist, reports and settings are '
            'saved to your account, so they follow you across devices."') in home, (
        "the signed-out Home names something that no account keeps, or keeps silent")


# ── A3. Saved, not tapped ────────────────────────────────────────────────────


def _a3_a_failed_save_is_checked_then_marked(src: _Sources) -> None:
    picks = _swift(src["picks"])
    add = picks.block("private func add(_ symbol: String, assetType: String?)")
    _in_order(add.flat, "declaredTypes[symbol] = assetType", "saveStates[symbol] = .saving",
              "let earlier = writes[symbol]", "let ours = await earlier?.value",
              "saveStates[symbol] = .saving", "endpoint: .addToWatchlist(stockId: symbol, assetType: assetType)",
              "saveStates[symbol] = .saved", "} catch {",
              # Remembered before the list is asked: that can fail as well.
              "if Self.mayHaveLanded(error) { unconfirmed[symbol] = error }",
              "if holds(await activeTickers(), symbol) == true { saveStates[symbol] = .saved return ours }",
              "saveStates[symbol] = .failed(error)", ".track(.backgroundSyncFailed", "return ours")
    # Two early endings, one per answer, and no third that leaves a pick on "Saving your picks…".
    assert len(re.findall(r"\breturn\b", add.mask)) == 3
    read = picks.block("private func activeTickers() async -> [String]?").flat
    _in_order(read, "guard await store.loadPortfolios() else { return nil }",
              "return store.activePortfolio?.tickers")
    held = picks.block("private func holds(_ tickers: [String]?, _ symbol: String) -> Bool?").flat
    _in_order(held, "let isCoin = declaredTypes[symbol] == nil && Self.coinSuggestions.contains(symbol)",
              "return tickers?.contains(isCoin ? CryptoSymbol.pair(symbol) : symbol)")


def _a3_the_coins_are_the_servers(src: _Sources) -> None:
    """BTC is stored as BTCUSD and a bare BTC is an ETF: the check has to look for what the server wrote."""
    picks = _swift(src["picks"])
    chips = re.findall(r'OnboardingTicker\(symbol: "(\w+)", name:', picks.text)
    assert len(chips) >= 10, "the suggestions moved: re-derive this scan"
    named = re.search(r"private static let coinSuggestions: Set<String> = \[([^\]]*)\]", picks.text)
    coins = set(re.findall(r'"(\w+)"', named.group(1)))
    stored = {chip: canonical_stored_symbol(chip, None) for chip in chips}
    assert coins == {chip for chip, kept in stored.items() if kept != chip}, stored
    assert {stored[c] for c in coins} == {c + "USD" for c in coins}
    assert _swift(src["coin"]).block("static func pair(_ symbol: String) -> String").flat == (
        '{ bare(symbol) + "USD" }')


def _a3_only_real_picks_are_counted(src: _Sources) -> None:
    picks = _swift(src["picks"])
    flat = picks.flat
    assert "private var notSaved: [String] { selected.filter { failure(of: $0) != nil } }" in flat, (
        "a pick that was un-ticked is still called missing")
    assert "var keptCount: Int { selected.count - notSaved.count }" in flat
    summary = picks.block("var pickSummary: OnboardingPickSummary").flat
    _in_order(summary, "let isSaving = selected.contains { symbol in",
              "if case .saving? = saveStates[symbol] { return true } return false }",
              "return OnboardingPickSummary(picked: selected.count, notSaved: notSaved, isSaving: isSaving)")
    assert picks.block("private func failure(of symbol: String) -> Error?").flat == (
        "{ if case .failed(let error)? = saveStates[symbol] { return error } return nil }")
    for event in ("func trackCompleted()", "func trackSkipped()"):
        assert '"count": .int(keptCount)' in picks.block(event).flat, f"{event} counts taps"


def _a3_try_again_sends_the_same_pick(src: _Sources) -> None:
    picks, welcome = _swift(src["picks"]), _swift(src["welcome"])
    assert picks.block("func retryNotSaved()").flat == (
        "{ for symbol in notSaved { self.add(symbol, assetType: declaredTypes[symbol]) } }"), (
        "a searched stock would be sent again undeclared, and could come back as a coin")
    page = welcome.block("private var readyPage: some View")
    assert ("{ let summary = viewModel.pickSummary return ViewThatFits(in: .vertical) { readyContent(summary) "
            "ScrollView(showsIndicators: false) { readyContent(summary) } }") in page.flat, (
        "at the largest text sizes the button slides out of the page")
    content = welcome.block("private func readyContent(_ summary: OnboardingPickSummary) -> some View")
    _in_order(content.flat, "Text(summary.text)",
              "if summary.offersRetry { Button { viewModel.retryNotSaved() } label: {", '"Try Again"',
              ".frame(minWidth: 44, minHeight: 44)")
    assert ".disabled(" not in content.mask
    assert "selected.count" not in welcome.mask, "a page counts taps again"
    for later in (page, content, welcome.block("private func finish(skipped: Bool)")):
        assert "viewModel.selected" not in later.mask, "taps are taken for saved picks"


def _a3_a_failure_after_leaving_is_said(src: _Sources) -> None:
    picks, welcome = _swift(src["picks"]), _swift(src["welcome"])
    finish = welcome.block("private func finish(skipped: Bool)").flat
    _in_order(finish, "viewModel.savePreferences()",
              "if !skipped, viewModel.keptCount > 0 { PushNotificationManager.shared.requestAuthorization() }",
              "hasCompletedOnboarding = true")
    # The pages cover the toast, so it comes after them, and on both exits.
    assert finish.endswith("hasCompletedOnboarding = true viewModel.reportFailuresAfterLeaving() }"), (
        "a pick that failed after leaving, or by Skip, is lost without a word")
    report = picks.block("func reportFailuresAfterLeaving()").flat
    _in_order(report, "let account = AppActions.shared.currentAccountId", "Task {",
              "for write in writes.values { _ = await write.value }",
              "let preferencesError = await preferencesSave?.value",
              "let notAdded = notSaved.filter { holds(tickers, $0) != true }",
              "guard AppActions.shared.currentAccountId == account else { return }",
              "if !notAdded.isEmpty {", "if preferencesError != nil {",
              "AppActions.shared.reportMutationFailure(error, action: missed.joined(separator: \" or \"))")
    assert report.count("reportMutationFailure(") == 1, "two toasts: the second replaces the first"
    assert "preferencesSave = Task { await self.putProfile(body) }" in picks.block("func savePreferences()").flat
    put = picks.block("private func putProfile(_ body: UpdateInvestorProfileBody) async -> Error?").flat
    _in_order(put, "return nil", "} catch {", "return error")
    assert "reconciles on the next" not in src["picks"], "the header promises a sync that does not exist"


def _a3_a_pick_that_stays_after_an_untick_is_said(src: _Sources) -> None:
    """COST was stored but its answer got lost, or its removal failed: it stayed in Tracking, with news
    and alerts, and nobody was told."""
    picks = _swift(src["picks"])
    _in_order(picks.block("private func remove(_ symbol: String)").flat,
              "guard let added = await earlier?.value else { removeErrors[symbol] = unconfirmed[symbol] return nil }",
              "endpoint: .removeFromWatchlist(stockId: added.ticker, assetType: added.assetType)",
              "removeErrors[symbol] = nil return nil } catch {", "removeErrors[symbol] = error",
              ".track(.backgroundSyncFailed", "return added")
    report = picks.block("func reportFailuresAfterLeaving()").flat
    # Ticked again, it is a pick again. Gone after all, or not to be read: see the comment there.
    _in_order(report, "for write in writes.values { _ = await write.value }",
              "let untapped = removeErrors.keys.sorted().filter { !isSelected($0) }",
              "let notRemoved = untapped.filter { holds(tickers, $0) != false }",
              "guard AppActions.shared.currentAccountId == account else { return }", 'missed.append("add ',
              'if !notRemoved.isEmpty { missed.append("remove \\(OnboardingPickSummary.names(notRemoved)) '
              'from your watchlist") }', "if preferencesError != nil {",
              "let pickError = notAdded.last.flatMap { failure(of: $0) }",
              "let removeError = notRemoved.last.flatMap { removeErrors[$0] }",
              "guard let error = pickError ?? removeError ?? preferencesError else { return }")
    # The refusal of a ticker that is there already carries plain words, and arrives as `.unknown`.
    client = _swift(src["client"])
    assert ("throw APIError.unknown( message: Self.detailMessage(from: data) ?? "
            '"HTTP \\(response.statusCode)" )') in client.flat
    route = (_BACKEND / "app/api/v1/endpoints/watchlist.py").read_text(encoding="utf-8")
    assert 'raise HTTPException(status_code=409, detail=f"{ticker} is already in your watchlist")' in route


# ── A4. Which plans use the learning preferences ─────────────────────────────


def _a4_the_plan_is_said_first(src: _Sources) -> None:
    consent = _swift(src["consent"])
    status = consent.block("var statusText: String").flat
    _in_order(status, 'if phase == .checking { return "Checking…" }', "if hasLoadFailed { return",
              'if pendingValue != nil { return "Saving…" }',
              'if requiredTier != nil { return isOn ? "Saved, but not used on Free. Works with Pro or Max" '
              ': "Off — works with Pro or Max" }',
              "if !isOn {", "if !hasPreferences {", "if !wouldPersonalize {", "if !isApplied {",
              # The owner's words, 2026-11-15.
              'return "On — Cay AI explains things just for you" }')
    assert "available on" not in consent.text and ".capitalized" not in consent.mask, (
        "the plan by the server's word for it: Max is \"premium\" there")


def _a4_the_questions_say_which_plans_use_them(src: _Sources) -> None:
    assert plans.SIGNALS_UNLOCKED_TIERS == {plans.TIER_PRO, plans.TIER_MAX}, (
        "other plans use the preferences now: change these sentences")
    welcome = _swift(src["welcome"])

    def scrolled(page: str) -> str:
        """Beside the scroll area instead of in it, the sentence is cut short at the largest text sizes."""
        return welcome.block(f"private var {page}: some View").block("ScrollView(showsIndicators: false)").flat

    said = {
        "explain page": (scrolled("experiencePage"),
                         "Used on Pro and Max, after you turn on Personalized Explanations in Settings. "
                         "It changes how answers are written, never the numbers."),
        "topics page": (scrolled("topicsPage"),
                        "On Pro and Max, Cay AI can cover these first once Personalized Explanations is on "
                        "in Settings. It's never about what you should own."),
        "Learning Preferences": (_swift(src["preferences"]).flat,
                                 "Cay AI uses them on Pro and Max, when Personalized Explanations is on in "
                                 "Settings."),
    }
    for page, (flat, sentence) in said.items():
        assert sentence in flat, f"{page}: the answers look like they are used on every plan"
    for stale in ("Cay AI will lead with these", "This only changes how answers are written for you"):
        assert stale not in welcome.text
    # The switch is really called that, in Settings.
    assert 'Text("Personalized Explanations")' in _swift(src["settings"]).block(
        "private struct PersonalizedExplanationsRow: View").flat


# ── A5. A deleted account ────────────────────────────────────────────────────

_CREDITS_GO = (
    "This action is permanent and cannot be undone. All your research reports, watchlists, and settings will "
    "be deleted, along with any credits you have left, including credits you bought.")
_APPLE_KEEPS_BILLING = (
    "Deleting your account does not cancel a Pro or Max subscription billed by Apple. Cancel it first under "
    "Manage Subscription, or in Settings › your name › Subscriptions.")
_NO_SECOND_GIFT = (
    "A new account made with the same email, Apple ID or Google account within 90 days won't get the free "
    "welcome credits again.")


def _a5_the_question_names_the_credits(src: _Sources) -> None:
    settings = _swift(src["settings"])
    asked = settings.flat[settings.flat.index('.alert("Delete Account", isPresented: $showDeleteConfirmation)'):]
    message = re.search(r'\} message: \{ Text\("([^"]*)"\) \}', asked).group(1)
    assert message.split("\\n\\n") == [_CREDITS_GO, _APPLE_KEEPS_BILLING, _NO_SECOND_GIFT]


def _a5_the_flag_belongs_to_one_deletion(src: _Sources) -> None:
    state = _swift(src["state"])
    writes = re.findall(r"showsAccountDeleted = (\w+)", state.mask)
    assert sorted(writes) == ["false", "false", "false", "true"], f"another writer: {writes}"
    assert "private(set) var showsAccountDeleted = false" in state.flat
    deleted = state.block("func signOutAfterAccountDeletion()").flat
    _in_order(deleted, "endingDeletedAccount = true", "SocialSignInService.disconnectGoogleGrant()", "signOut()",
              "endingDeletedAccount = false", "EndedLearnProgress.drop(for: deletedUserId)",
              # Last: the sign-out runs the funnel that clears it.
              "showsAccountDeleted = true }")
    funnel = state.block("private func discardDataForEndedSession()").flat
    _one(funnel, "showsAccountDeleted = false", "the note outlives the next session")
    _in_order(funnel, "LearnIdentityEpoch.bump()", "if !endingDeletedAccount {", "showsAccountDeleted = false")
    _one(state.block("func applyProfile(_ profile: UserProfile)").flat, "showsAccountDeleted = false",
         "somebody signed in and the note stays")
    for path in sorted(_IOS.rglob("*.swift")):
        if path not in (_PATHS["state"], _PATHS["signin"]):
            assert "showsAccountDeleted" not in path.read_text(encoding="utf-8"), f"{path.name} reads it too"


def _a5_the_answer_acts_on_its_own_account_only(src: _Sources) -> None:
    moved = _swift(src["state"]).block("func hasMovedOn(from accountId: String?) -> Bool").flat
    assert moved == (
        "{ guard let accountId else { return false } "
        "if auth.status != .authenticated, !signInsInFlight.isEmpty { return true } "
        "let owner: String? switch auth.status { "
        "case .authenticated: owner = user.profile?.id "
        "case .unauthenticated: owner = endedSessionUserId ?? accountId "
        "case .unknown, .loading, .restoring: owner = adoptedSessionOwner ?? user.profile?.id } "
        "guard let here = owner else { return true } "
        "return here.caseInsensitiveCompare(accountId) != .orderedSame }"), (
        "whose session this is, is judged another way: re-derive the cases")
    settings = _swift(src["settings"])
    delete = settings.block("private func deleteAccount(reauthToken: String)").flat
    _in_order(delete, "guard !isDeleting else { return } isDeleting = true",
              # Before the first wait.
              "let account = appState.user.profile?.id Task {",
              "request(endpoint: .deleteAccount(reauthToken: reauthToken)) "
              "if leftBeforeDeletion(of: account) { return } appState.signOutAfterAccountDeletion() } catch {",
              "if isUnconfirmed, await accountIsGone() { "
              "if leftBeforeDeletion(of: account) { return } appState.signOutAfterAccountDeletion() return }",
              "guard !appState.hasMovedOn(from: account) else {", "appState.showToast(", "return }",
              "guard isOnScreen else {")
    assert delete.count("signOutAfterAccountDeletion()") == 2
    moved_on = settings.block("guard !appState.hasMovedOn(from: account) else").flat
    assert ("We couldn't confirm the account deletion you started. Sign in to that account to check." in moved_on
            and "Self.log.warning(" in moved_on and "reportMutationFailure" not in moved_on), (
        "a failed deletion is silent, or is reported about the account signed in now")
    assert settings.block("private func leftBeforeDeletion(of account: String?) -> Bool").flat == (
        '{ guard appState.hasMovedOn(from: account) else { return false } '
        'Self.log.notice("a deletion was answered after another account took over this phone") '
        'EndedLearnProgress.drop(for: account) return true }'), "more than the deleted account's own is touched"


def _a5_every_way_to_end_a_deleted_session_is_known(src: _Sources) -> None:
    """The second door, `ProfileViewModel.deleteAccount()`, has no caller and no check. Whoever wires it to a
    button has to add the check first."""
    def files_calling(call: str) -> set[str]:
        raw = {path: path.read_text(encoding="utf-8") for path in _IOS.rglob("*.swift")}
        return {path.name for path, text in raw.items() if call in text and call in _swift(text).mask}

    callers = files_calling(".signOutAfterAccountDeletion()")
    assert "AppSettingsView.swift" in callers and callers <= {"AppSettingsView.swift", "ProfileViewModel.swift"}, (
        callers)
    door = _IOS / "ViewModels/ProfileViewModel.swift"
    if door.name in callers and "hasMovedOn(from:" not in _swift(door.read_text(encoding="utf-8")).mask:
        assert not files_calling(".deleteAccount()"), (
            "a button deletes through ProfileViewModel, which signs out whoever is here")


def _a5_the_sign_in_page_says_it(src: _Sources) -> None:
    page = _swift(src["signin"])
    assert page.block("private var accountWasDeleted: Bool").flat == (
        "{ appState.showsAccountDeleted && appState.auth.status == .unauthenticated }")
    assert page.block("private var pageTitle: String").flat == (
        '{ guard mode == .signIn else { return "Create account" } '
        'return accountWasDeleted ? "Your account is deleted" : "Welcome back" }')
    assert page.block("private var pageSubtitle: String").flat == (
        "{ guard mode == .signIn else { return accountWasDeleted "
        f'? "{_NO_SECOND_GIFT}" : "New accounts start with 50 free credits." }} '
        'return accountWasDeleted ? "Your account and its data are gone. Want to come back? You can create a '
        'new account below." : "Sign in to access your research and credits." }')
    body = page.block("var body: some View").flat
    _in_order(body, "Text(pageTitle)", ".accessibilityAddTraits(.isHeader)",
              ".onChange(of: accountWasDeleted, initial: true) { _, deleted in guard deleted else { return }",
              "AccessibilityNotification.Announcement(line).post()", "Text(pageSubtitle)")
    for once in ("Welcome back", "Your account is deleted"):
        _one(page.text, once, "a second title that does not ask about the deletion")


def _a5_both_support_pages_name_the_credits(src: _Sources) -> None:
    web = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", src["web"])))
    question = "How do I delete my account and data?"
    answers = []
    for flat, end in ((web, "I did not receive a confirmation"), (_swift(src["support"]).flat, '", "I did not')):
        start = flat.index(question)
        answer = flat[start + len(question):flat.index(end, start)]
        answers.append(re.sub(r"\s+([.,])", r"\1", answer).strip())
    assert answers[0] == answers[1], "the website and the app say different things about a deletion"
    assert ("This permanently removes your account, watchlists, portfolios, saved reports, chat history, learning "
            "progress and any remaining credits, including ones you bought. It cannot be undone") in answers[0]


# ── T5. A name is not a misspelled word ──────────────────────────────────────


def _t5_a_name_is_left_as_typed(src: _Sources) -> None:
    field = _swift(src["signin"]).block('labeled("Display name")').flat
    _in_order(field, 'TextField("", text: $displayName)', ".textContentType(.name)", ".autocorrectionDisabled()")


_GUARDS: dict[str, Callable[[_Sources], None]] = {
    guard.__name__.lstrip("_"): guard for guard in (
        _a1_a_picture_can_be_removed,
        _a2_the_pages_name_real_places,
        _a3_a_failed_save_is_checked_then_marked,
        _a3_the_coins_are_the_servers,
        _a3_only_real_picks_are_counted,
        _a3_try_again_sends_the_same_pick,
        _a3_a_failure_after_leaving_is_said,
        _a3_a_pick_that_stays_after_an_untick_is_said,
        _a4_the_plan_is_said_first,
        _a4_the_questions_say_which_plans_use_them,
        _a5_the_question_names_the_credits,
        _a5_the_flag_belongs_to_one_deletion,
        _a5_the_answer_acts_on_its_own_account_only,
        _a5_every_way_to_end_a_deleted_session_is_known,
        _a5_the_sign_in_page_says_it,
        _a5_both_support_pages_name_the_credits,
        _t5_a_name_is_left_as_typed,
    )
}


@pytest.mark.parametrize("guard", _GUARDS)
def test_account(guard):
    _GUARDS[guard](_sources())


# ── Mutations: each puts one original mistake back, in memory ────────────────

_MUTATIONS = [
    ("remove-does-nothing", "avatar", "Button(role: .destructive, action: onRemove) {",
     "Button(role: .destructive, action: {}) {", _a1_a_picture_can_be_removed),
    ("remove-without-a-picture", "avatar", "        if hasAvatar {\n", "        if true {\n",
     _a1_a_picture_can_be_removed),
    ("long-press-again", "avatar", "            .disabled(isBusy)\n",
     "            .disabled(isBusy)\n            .onLongPressGesture { onRemove() }\n",
     _a1_a_picture_can_be_removed),
    ("tapped-while-uploading", "avatar", "            .disabled(isBusy)\n", "", _a1_a_picture_can_be_removed),
    ("tapped-while-the-photo-loads", "avatar", "{ isUploading || pickedItem != nil }", "{ isUploading }",
     _a1_a_picture_can_be_removed),
    ("no-sign-while-the-photo-loads", "avatar", "        if isBusy {\n", "        if isUploading {\n",
     _a1_a_picture_can_be_removed),
    ("home-promised-again", "welcome",
     "Pick a few. You'll find them in Tracking, and they shape the news and alerts you get.",
     "Pick a few. This shapes your Home, your Updates feed, and the alerts you'll get.",
     _a2_the_pages_name_real_places),
    ("last-page-says-home", "picks", 'return "\\(picks) in the Tracking tab. Updates has news',
     'return "\\(picks) on Home. Updates has news', _a2_the_pages_name_real_places),
    ("home-card-says-markets", "home", "Your watchlist, reports and settings are saved to your ",
     "Your watchlist, your markets and your signals are saved to your ", _a2_the_pages_name_real_places),
    ("a-failure-counts-as-saved", "picks", "                saveStates[symbol] = .failed(error)\n",
     "                saveStates[symbol] = .saved\n", _a3_a_failed_save_is_checked_then_marked),
    ("already-there-is-a-failure", "picks",
     "                if holds(await activeTickers(), symbol) == true {\n"
     "                    saveStates[symbol] = .saved\n"
     "                    return ours\n"
     "                }\n", "", _a3_a_failed_save_is_checked_then_marked),
    ("lost-answer-forgotten", "picks", "                if Self.mayHaveLanded(error) { unconfirmed[symbol] = error }\n",
     "", _a3_a_failed_save_is_checked_then_marked),
    ("nothing-of-ours-to-take-back", "picks",
     "                removeErrors[symbol] = unconfirmed[symbol]\n", "",
     _a3_a_pick_that_stays_after_an_untick_is_said),
    ("failed-removal-silent", "picks", "                removeErrors[symbol] = error\n", "",
     _a3_a_pick_that_stays_after_an_untick_is_said),
    ("removed-in-the-end", "picks", "                removeErrors[symbol] = nil\n", "",
     _a3_a_pick_that_stays_after_an_untick_is_said),
    ("ticked-again-still-named", "picks", "removeErrors.keys.sorted().filter { !isSelected($0) }",
     "removeErrors.keys.sorted()", _a3_a_pick_that_stays_after_an_untick_is_said),
    ("gone-after-all-still-named", "picks", "untapped.filter { holds(tickers, $0) != false }",
     "untapped", _a3_a_pick_that_stays_after_an_untick_is_said),
    ("an-unread-list-clears-it", "picks", "untapped.filter { holds(tickers, $0) != false }",
     "untapped.filter { holds(tickers, $0) == true }", _a3_a_pick_that_stays_after_an_untick_is_said),
    ("there-after-all-still-named", "picks", "notSaved.filter { holds(tickers, $0) != true }",
     "notSaved", _a3_a_failure_after_leaving_is_said),
    ("only-a-failed-removal-says-nothing", "picks", "pickError ?? removeError ?? preferencesError",
     "pickError ?? preferencesError", _a3_a_pick_that_stays_after_an_untick_is_said),
    ("found-in-a-failed-read", "picks", "guard await store.loadPortfolios() else { return nil }",
     "_ = await store.loadPortfolios()", _a3_a_failed_save_is_checked_then_marked),
    ("bitcoin-looked-up-as-the-fund", "picks", 'private static let coinSuggestions: Set<String> = ["BTC"]',
     "private static let coinSuggestions: Set<String> = []", _a3_the_coins_are_the_servers),
    ("unticked-still-missing", "picks",
     "private var notSaved: [String] { selected.filter { failure(of: $0) != nil } }",
     "private var notSaved: [String] { saveStates.keys.filter { failure(of: $0) != nil } }",
     _a3_only_real_picks_are_counted),
    ("taps-counted", "picks", "var keptCount: Int { selected.count - notSaved.count }",
     "var keptCount: Int { selected.count }", _a3_only_real_picks_are_counted),
    ("retry-forgets-the-class", "picks", "self.add(symbol, assetType: declaredTypes[symbol])",
     'self.add(symbol, assetType: "stock")', _a3_try_again_sends_the_same_pick),
    ("page-counts-taps", "welcome", "            Text(summary.text)\n",
     '            Text("\\(viewModel.selected.count) added")\n', _a3_try_again_sends_the_same_pick),
    ("button-out-of-reach", "welcome", "            ScrollView(showsIndicators: false) { readyContent(summary) }\n", "",
     _a3_try_again_sends_the_same_pick),
    ("failure-after-leaving-silent", "welcome", "        viewModel.reportFailuresAfterLeaving()\n", "",
     _a3_a_failure_after_leaving_is_said),
    ("skip-says-nothing", "welcome", "        viewModel.reportFailuresAfterLeaving()\n",
     "        if !skipped { viewModel.reportFailuresAfterLeaving() }\n", _a3_a_failure_after_leaving_is_said),
    ("asked-to-notify-about-nothing", "welcome", "        if !skipped, viewModel.keptCount > 0 {\n",
     "        if !skipped, !viewModel.selected.isEmpty {\n", _a3_a_failure_after_leaving_is_said),
    ("told-to-the-next-account", "picks",
     "            guard AppActions.shared.currentAccountId == account else { return }\n", "",
     _a3_a_failure_after_leaving_is_said),
    ("lost-answers-silent", "picks", "            #endif\n            return error\n",
     "            #endif\n            return nil\n", _a3_a_failure_after_leaving_is_said),
    ("plan-said-last", "consent",
     "        if requiredTier != nil {\n"
     '            return isOn ? "Saved, but not used on Free. Works with Pro or Max" : "Off — works with Pro or Max"\n'
     "        }\n", "", _a4_the_plan_is_said_first),
    ("plan-before-the-answer", "consent", '        if phase == .checking { return "Checking…" }\n', "",
     _a4_the_plan_is_said_first),
    ("explain-page-silent", "welcome",
     "Used on Pro and Max, after you turn on Personalized Explanations in Settings. It changes how answers are "
     "written, never the numbers.",
     "This only changes how answers are written for you — never what the numbers say.",
     _a4_the_questions_say_which_plans_use_them),
    ("topics-page-silent", "welcome",
     "On Pro and Max, Cay AI can cover these first once Personalized Explanations is on in Settings. It's never "
     "about what you should own.",
     "Cay AI will lead with these. It's about what we cover first, not what you should own.",
     _a4_the_questions_say_which_plans_use_them),
    ("preferences-silent", "preferences",
     " Cay AI uses them on Pro and Max, when Personalized Explanations is on in Settings.", "",
     _a4_the_questions_say_which_plans_use_them),
    ("credits-not-named", "settings", ", along with any credits you have left, including credits you bought.", ".",
     _a5_the_question_names_the_credits),
    ("note-cleared-by-its-own-sign-out", "state",
     "        endingDeletedAccount = true\n", "        showsAccountDeleted = true\n        endingDeletedAccount = true\n",
     _a5_the_flag_belongs_to_one_deletion),
    ("note-set-by-every-sign-out", "state",
     "        // One funnel. The settings clear used to be a second call here",
     "        showsAccountDeleted = true\n        // One funnel. The settings clear used to be a second call here",
     _a5_the_flag_belongs_to_one_deletion),
    ("note-greets-the-next-account", "state",
     "        // Somebody is signed in here again.\n        showsAccountDeleted = false\n", "",
     _a5_the_flag_belongs_to_one_deletion),
    ("note-outlives-a-session", "state",
     "        // The note about a deleted account is that account's, never the next session's.\n"
     "        showsAccountDeleted = false\n", "", _a5_the_flag_belongs_to_one_deletion),
    ("whoever-is-here-signed-out", "settings",
     "                if leftBeforeDeletion(of: account) { return }\n"
     "                // Revokes this device's Google grant, then signs out (SOC-04).\n",
     "                // Revokes this device's Google grant, then signs out (SOC-04).\n",
     _a5_the_answer_acts_on_its_own_account_only),
    ("whoever-is-here-signed-out-late", "settings",
     "                if isUnconfirmed, await accountIsGone() {\n"
     "                    if leftBeforeDeletion(of: account) { return }\n",
     "                if isUnconfirmed, await accountIsGone() {\n",
     _a5_the_answer_acts_on_its_own_account_only),
    ("account-read-when-answered", "settings",
     "        let account = appState.user.profile?.id\n        Task {\n            defer { isDeleting = false }\n",
     "        Task {\n            defer { isDeleting = false }\n            let account = appState.user.profile?.id\n",
     _a5_the_answer_acts_on_its_own_account_only),
    ("their-lessons-dropped", "settings", "        EndedLearnProgress.drop(for: account)\n",
     "        EndedLearnProgress.drop(for: appState.user.profile?.id)\n",
     _a5_the_answer_acts_on_its_own_account_only),
    ("a-running-sign-in-ended", "state",
     "        if auth.status != .authenticated, !signInsInFlight.isEmpty { return true }\n", "",
     _a5_the_answer_acts_on_its_own_account_only),
    ("the-last-to-leave-forgotten", "state", "owner = endedSessionUserId ?? accountId", "owner = accountId",
     _a5_the_answer_acts_on_its_own_account_only),
    ("welcome-back-after-a-deletion", "signin",
     'return accountWasDeleted ? "Your account is deleted" : "Welcome back"', 'return "Welcome back"',
     _a5_the_sign_in_page_says_it),
    ("deleted-title-over-create-account", "signin", 'guard mode == .signIn else { return "Create account" }',
     'guard mode == .signIn || accountWasDeleted else { return "Create account" }', _a5_the_sign_in_page_says_it),
    ("fifty-credits-promised", "signin", f'? "{_NO_SECOND_GIFT}"\n',
     '? "New accounts start with 50 free credits."\n', _a5_the_sign_in_page_says_it),
    ("not-said-aloud", "signin", ".onChange(of: accountWasDeleted, initial: true)",
     ".onChange(of: accountWasDeleted)", _a5_the_sign_in_page_says_it),
    ("app-support-without-credits", "support",
     "chat history, learning progress and any remaining credits, including ones you bought.",
     "chat history and learning progress.", _a5_both_support_pages_name_the_credits),
    ("web-support-without-credits", "web",
     "chat history, learning progress and any\n      remaining credits, including ones you bought.",
     "chat history and learning progress.", _a5_both_support_pages_name_the_credits),
    ("a-name-corrected", "signin",
     "                                // A name is not a misspelled word (2026-12-28).\n"
     "                                .autocorrectionDisabled()\n", "", _t5_a_name_is_left_as_typed),
]


@pytest.mark.parametrize("key,old,new,guard", [m[1:] for m in _MUTATIONS], ids=[m[0] for m in _MUTATIONS])
def test_each_mutation_is_killed(key, old, new, guard):
    sources = _sources()
    assert sources[key].count(old) == 1, (
        f"`{old[:60]!r}` occurs {sources[key].count(old)}x in {_PATHS[key].name}: re-derive this mutation")
    guard(sources)
    sources[key] = sources[key].replace(old, new, 1)
    with pytest.raises(AssertionError):
        guard(sources)


def test_a_new_door_out_of_an_account_is_noticed(monkeypatch):
    """That guard reads the whole app from disk, so its mistake is planted in the reading."""
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: real(self, *a, **k).replace(
        "viewModel.removeAvatar()", "appState.signOutAfterAccountDeletion()"))
    with pytest.raises(AssertionError):
        _a5_every_way_to_end_a_deleted_session_is_known(_sources())
