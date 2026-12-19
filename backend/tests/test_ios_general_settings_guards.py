"""General Settings deep check (2026-12-19): source guards over the Swift tree.

Owner: the Personalized Explanations switch "is moving, it turns on … keep it turn on or turn off,
no moving unless users turn it". The consent lives on the server, so the switch opened at `false`
and slid to On when the answer landed. The same review found the other defects pinned here.

Comments are stripped, every check is bounded to its declaration, and each one has a mutation that
must turn it red WITH ITS OWN MESSAGE (in memory only; the Swift files are never written).
"""

from __future__ import annotations

import pathlib
import re
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_SETTINGS = _IOS / "Views/Screens/AppSettingsView.swift"
_PROFILE = _IOS / "Views/Screens/ProfileView.swift"
_PREFS_VIEW = _IOS / "Views/Screens/InvestorPreferencesView.swift"
_PASSWORD = _IOS / "Views/Screens/ChangePasswordView.swift"
_LOCK_VIEW = _IOS / "Views/Screens/AppLockView.swift"
_CONSENT_VM = _IOS / "ViewModels/PersonalizationConsentViewModel.swift"
_PREFS_VM = _IOS / "ViewModels/InvestorPreferencesViewModel.swift"
_CREDITS_VM = _IOS / "ViewModels/BuyCreditsViewModel.swift"
_STORE = _IOS / "Core/Services/PersonalizationConsentStore.swift"
_SYNC = _IOS / "Core/Services/SettingsSyncManager.swift"
_LOCK = _IOS / "Core/Services/AppLockManager.swift"
_STOREKIT = _IOS / "Core/Services/StoreKitService.swift"
_ENDPOINT = _IOS / "Core/Services/APIEndpoint.swift"
_APP_STATE = _IOS / "Core/State/AppState.swift"
_SETTINGS_MODELS = _IOS / "Models/AccountSettingsModels.swift"
_PROFILE_MODELS = _IOS / "Models/InvestorProfileModels.swift"


def _code(path: Path) -> str:
    """Source without comments. A `//` inside a string literal stays."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        quoted = False
        i = 0
        while i < len(line):
            if line[i] == "\\":
                i += 2
                continue
            if line[i] == '"':
                quoted = not quoted
            elif not quoted and line.startswith("//", i):
                line = line[:i]
                break
            i += 1
        out.append(line.rstrip())
    return "\n".join(out)


def _block(src: str, anchor: str) -> str:
    assert src.count(anchor) >= 1, f"anchor not found: {anchor}"
    start = src.index("{", src.index(anchor) + len(anchor) - (1 if anchor.endswith("{") else 0))
    depth = 0
    for i in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start:i + 1]
    raise AssertionError(f"unbalanced block: {anchor}")


def _ordered(body: str, *needles: str) -> bool:
    at = 0
    for needle in needles:
        at = body.find(needle, at)
        if at < 0:
            return False
        at += len(needle)
    return True


# ── the Personalized Explanations switch ─────────────────────────────────────

def test_the_switch_is_drawn_only_once_its_position_is_known():
    row = _block(_code(_SETTINGS), "private struct PersonalizedExplanationsRow: View")
    trailing = _block(row, "private var trailing: some View")
    assert row.count("Toggle(") == 1 and _ordered(trailing, "case .known:", "Toggle("), (
        "a switch is drawn before the consent is known, so it opens Off and then moves")
    assert "ProgressView()" in trailing[:trailing.index("case .failed:")], (
        "an unknown consent no longer shows that it is being checked")
    assert "get: { viewModel.switchValue }" in trailing and "viewModel.requestConsent($0)" in trailing
    assert ".id(viewModel.switchIdentity)" in trailing, (
        "a server answer slides the switch instead of redrawing it in place")
    assert ".disabled(" not in row, "the switch dims by itself while a request runs"


def test_the_first_frame_already_holds_the_last_answer():
    vm = _code(_CONSENT_VM)
    init = _block(vm, "init(apiClient: APIClient = .shared, store: PersonalizationConsentStore? = nil)")
    assert "store.$snapshot.sink" in init, "the first frame no longer has the stored answer"
    assert not re.search(r"receive\(on:|Task|async|await", init), (
        "the stored answer arrives a frame late, so the switch moves after it is drawn")
    adopt = _block(vm, "private func adopt(")
    assert re.search(r"if next != isOn, pendingValue != next \{ switchIdentity \+= 1 \}", adopt), (
        "an answer that is not the reader's own tap animates the switch")
    assert _ordered(adopt, "switchIdentity += 1", "isOn = next"), "the identity moves too late"
    phase = _block(vm, "var phase: Phase")
    assert "isKnown ? .known : .checking" in phase, "an unknown consent is drawn as a position"


def test_a_tap_moves_the_switch_at_once_and_the_server_has_the_last_word():
    vm = _code(_CONSENT_VM)
    request = _block(vm, "func requestConsent(_ granted: Bool)")
    assert _ordered(request, "guard !isSaving else { return }", "isSaving = true",
                    "pendingValue = granted", "Task {"), (
        "the tap is recorded after a hop, so the switch jumps back before it moves")
    send = _block(vm, "private func send(_ granted: Bool) async")
    failed = send[send.index("} catch {"):]
    assert _ordered(failed, "try? await read()", "guard confirmed, isOn == granted else",
                    "reportMutationFailure("), (
        "a lost answer is reported as a failure without asking what the server holds")
    assert not re.search(r"\bisOn = ", send), "the consent is shown before the server stored it"


def test_a_late_read_never_overwrites_a_tap_or_the_next_account():
    store = _code(_STORE)
    for fn in ("func recordRead(", "func recordWrite("):
        assert "guard token == generation else { return false }" in _block(store, fn), (
            f"{fn} stores an answer that a tap or a sign-out overtook")
    assert "generation &+= 1" in _block(store, "func beginWrite()"), "a tap no longer ages the reads"
    clear = _block(store, "func clearForEndedSession()")
    assert all(x in clear for x in ("generation &+= 1", "snapshot = nil",
                                    "defaults.removeObject(forKey: Self.key)")), (
        "the ended account's consent stays on the device")
    assert "PersonalizationConsentStore.shared.clearForEndedSession()" in _block(
        _code(_APP_STATE), "func discardDataForEndedSession("), (
        "a session end no longer clears the stored consent")


def test_the_screen_before_settings_asks_first():
    profile = _code(_PROFILE)
    fetch = _block(profile, "private func prefetchPersonalizationConsent()")
    assert _ordered(fetch, "guard appState.auth.status == .authenticated", "prefetchIfUnknown()")
    assert profile.count("prefetchPersonalizationConsent()") == 3, (
        "the first visit to Settings has no answer to draw")


# ── Learning Preferences ─────────────────────────────────────────────────────

def test_un_answering_a_question_is_sent():
    models = _code(_PROFILE_MODELS)
    body = _block(models, "struct UpdateInvestorProfileBody")
    assert '"cleared_fields"' in body, "a cleared answer is never sent, so the old one comes back"
    assert "clearedFields" in _block(_code(_PREFS_VM), "func save() async -> Bool"), (
        "the save drops the answers the reader un-selected")


def test_the_preferences_screen_closes_only_after_a_real_save():
    vm = _code(_PREFS_VM)
    save = _block(vm, "func save() async -> Bool")
    failed = save[save.index("catch"):]
    assert "reportMutationFailure(" in failed and "return false" in failed, (
        "a failed save closes the screen as if it had worked")
    assert re.search(r"if await viewModel\.save\(\)\s*\{\s*dismiss\(\)", _code(_PREFS_VIEW)), (
        "the screen closes whether or not the save worked")


# ── settings sync ────────────────────────────────────────────────────────────

def test_a_push_sends_only_what_this_device_changed():
    push = _block(_code(_SYNC), "func push()")
    assert _ordered(push, "pendingKeys.formUnion(changedKeysVsServer())", "let outbound = pendingKeys",
                    "guard !outbound.isEmpty else", "pushTask = Task"), (
        "closing a settings screen still sends a request when nothing changed")
    assert "for (key, value) in currentBlob() where outbound.contains(key)" in push, (
        "a push overwrites another device's newer settings with this device's old copy")


def test_a_whole_number_speed_is_not_a_change():
    models = _code(_SETTINGS_MODELS)
    equals = _block(models, "nonisolated static func == (")
    assert len(re.findall(r"\(\.int\(|\(\.double\(", equals)) >= 3 and "Double(" in equals, (
        "1 and 1.0 count as different, so playback_speed is unsent forever")


def test_the_device_claims_its_own_time_zone_after_each_hydrate():
    sync = _code(_SYNC)
    hydrate = _block(sync, "func hydrate()")
    assert _ordered(hydrate, "apply(prefs)", "applyLocalOverrides(",
                    'claimDeviceTimezone(serverHolds: prefs["notify_timezone"])',
                    "hasHydrated = true", "deferredPushPending ||", "push()"), (
        "another device's time zone keeps running this device's quiet hours")
    claim = _block(sync, "private func claimDeviceTimezone(")
    assert _ordered(claim, 'defaults.set(current, forKey: "notify_timezone")',
                    "guard server != .string(current) else { return }",
                    'pendingKeys.insert("notify_timezone")', "deferredPushPending = true"), (
        "a zone the server does not hold is never sent")


# ── picker rows, App Lock, account actions ───────────────────────────────────

def test_the_whole_picker_row_opens_its_menu():
    row = _block(_code(_SETTINGS), "private func settingsPickerRow<Value: Hashable>(")
    label = _block(row[row.index("label: {\n            ViewThatFits"):], "label: {")
    assert "settingsLabel(title: title" in label and ".contentShape(Rectangle())" in label, (
        "only the small value text opens the menu")
    assert label.count("pickerValue(current)") == 2, "a long analyst name has no stacked layout"
    tail = row[row.index(label) + len(label):]
    assert all(x in tail for x in (".accessibilityLabel(title)", ".accessibilityValue(current)")), (
        "VoiceOver reads a picker without its setting's name")


def test_app_lock_takes_one_change_at_a_time_and_shows_what_is_in_force():
    binding = _block(_code(_SETTINGS), "private var appLockChoice: Binding<Bool>")
    assert _ordered(binding, "guard !isChangingAppLock", "isChangingAppLock = true", "Task {",
                    "AppLockManager.shared.setEnabled(newValue)",
                    "appLockEnabled = AppLockManager.shared.isEnabled", "isChangingAppLock = false"), (
        "a second tap can leave the lock on behind a switch that reads Off")


def test_the_lock_window_is_rebuilt_when_its_scene_is_gone():
    lock = _code(_LOCK)
    present = _block(lock, "private func presentLockWindow()")
    assert _ordered(present, "window.windowScene", "connectedScenes.contains(scene) { return }",
                    "lockWindow = nil", "UIWindow(windowScene:"), (
        "a window on a disconnected scene counts as a lock, and the app opens uncovered")
    assert present.count("accessibilityViewIsModal = true") == 2, (
        "VoiceOver can read what the lock covers")
    label = _block(lock, "var biometryLabel: String")
    assert _ordered(label, "canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics",
                    'return "passcode"', "biometryType"), (
        "a phone without an enrolled face is told to use Face ID")


def test_the_unlock_prompt_waits_for_the_foreground_and_shows_once():
    view = _code(_LOCK_VIEW)
    prompt = _block(view, "private func promptIfOwed() async")
    assert _ordered(prompt, "applicationState != .background", "isCovering", "!isAuthenticating",
                    "takePendingPrompt()", "await authenticate()"), (
        "the prompt is spent in the background, where iOS never shows it")
    assert "didBecomeActiveNotification" in _block(view, "var body: some View"), (
        "returning to a locked app shows no prompt")
    lock = _code(_LOCK)
    assert "isPromptPending = false" in _block(lock, "func takePendingPrompt() -> Bool"), (
        "a cancelled prompt comes straight back")
    relock = _block(lock, "func lockIfEnabled()")
    assert _ordered(relock, "isPromptPending = true", "setLocked(true)"), (
        "a relock owes no prompt")


def test_a_deletion_the_server_finished_is_not_called_a_failure():
    settings = _code(_SETTINGS)
    delete = _block(settings, "private func deleteAccount(reauthToken: String)")
    assert _ordered(delete, "} catch {", "if isUnconfirmed, await accountIsGone()",
                    "signOutAfterAccountDeletion()", "guard isOnScreen else",
                    'reportMutationFailure(error, action: "delete your account")', "deleteError ="), (
        "a timed-out deletion that worked is reported as a failure, or a failure is silent")
    gone = _block(settings, "private func accountIsGone() async -> Bool")
    # A 401 with a code decodes to `.authError`; `.businessError` never matched.
    assert re.search(r'catch APIError\.authError\(let code, _\) \{\s*return code == "AUTH_ACCOUNT_NOT_FOUND"',
                     gone), "the one answer that proves the account is gone is not recognised"
    assert gone.count("return false") == 2, "an unclear answer signs the user out"
    timeout = _block(_code(_ENDPOINT), "nonisolated var timeout: TimeInterval")
    m = re.search(r"case \.deleteAccount:\s*return (\d+)", timeout)
    assert m and int(m.group(1)) >= 60, "a deletion is cut off before the server can finish"


def test_a_failure_after_leaving_is_still_reported():
    settings = _code(_SETTINGS)
    assert _ordered(_block(settings, "private func signOutEverywhere()"), "guard isOnScreen else",
                    'reportMutationFailure(error, action: "sign out of all devices")',
                    "signOutEverywhereError ="), "a failed sign-out is silent once the screen is left"
    assert "isOnScreen = true" in _block(settings, ".onAppear")
    assert "isOnScreen = false" in _block(settings, ".onDisappear")


def test_only_the_newest_cache_size_is_shown():
    settings = _code(_SETTINGS)
    size = _block(settings, "private func calculateCacheSize()")
    assert _ordered(size, "cacheSizeRequest += 1", "DispatchQueue.main.async",
                    "guard request == cacheSizeRequest else { return }", "cacheSize = formatted"), (
        "the size from before a Clear can land last")
    assert _block(settings, "private func clearCache()").count("calculateCacheSize()") == 1


def test_set_a_password_keeps_its_wording_after_success():
    view = _code(_PASSWORD)
    assert "@State private var mode: Mode" in view and "_mode = State(initialValue: mode)" in view, (
        "saving a first password turns the screen into Change Password")


# ── restore and late profile answers ─────────────────────────────────────────

def test_a_purchase_found_twice_is_counted_once():
    result = _block(_code(_STOREKIT), "struct RestoreResult")
    assert "drained.seenIDs.union(restored.seenIDs)" in result, (
        "a purchase in both sweeps is counted twice")
    last = _block(result, "var lastError: Error?")
    assert last.count("lastError(excluding: done)") == 2, (
        "a failure the second sweep put right is still shown")
    restore = _block(_code(_CREDITS_VM), "func restore() async")
    assert "result.seen" in restore and "packs.seen +" not in restore


def test_a_cancelled_restore_does_not_claim_there_are_no_purchases():
    service = _code(_STOREKIT)
    message = _block(_block(service, "struct RestoreResult"), "var subscriptionMessage: String")
    assert _ordered(message, "if seen > 0 {", "if syncCancelled { return Self.cancelledMessage }",
                    "No previous purchases found"), (
        "Cancel says there are no purchases, which nobody checked")
    assert "syncCancelled = true" in _block(service, "catch StoreKit.StoreKitError.userCancelled")
    restore = _block(_code(_CREDITS_VM), "func restore() async")
    assert _ordered(restore, "seen > 0 {", "result.syncCancelled", "cancelledMessage"), (
        "Buy Credits' Cancel says there are no purchases")


def test_a_late_profile_answer_never_lands_after_sign_out():
    app = _code(_APP_STATE)
    for fn in ("func refreshEntitlement() async", "func refreshProfile() async"):
        body = _block(app, fn)
        assert _ordered(body, "let identity = identityGeneration", "try await",
                        "guard isStillSignedIn(as: identity) else { return }",
                        "applyProfile(profile)"), (
            f"{fn} puts an ended account's plan and email back")
    check = _block(app, "private func isStillSignedIn(as identity: Int) -> Bool")
    assert "identity == identityGeneration" in check and "!= .unauthenticated" in check


# ── mutations ────────────────────────────────────────────────────────────────

_MUTATIONS = [
    ("switch-while-checking", _SETTINGS, "        case .known:\n            Toggle(", "        case .checking2, .known2:\n            Toggle(",
     test_the_switch_is_drawn_only_once_its_position_is_known, "opens Off and then moves"),
    ("switch-slides", _SETTINGS, ".id(viewModel.switchIdentity)", "",
     test_the_switch_is_drawn_only_once_its_position_is_known, "slides the switch"),
    ("snapshot-late", _CONSENT_VM, "store.$snapshot.sink", "store.$snapshot.receive(on: RunLoop.main).sink",
     test_the_first_frame_already_holds_the_last_answer, "first frame|a frame late"),
    ("identity-always-same", _CONSENT_VM, "if next != isOn, pendingValue != next { switchIdentity += 1 }", "",
     test_the_first_frame_already_holds_the_last_answer, "animates the switch"),
    ("tap-after-hop", _CONSENT_VM, "        pendingValue = granted\n        Task { await send(granted) }",
     "        Task { pendingValue = granted; await send(granted) }",
     test_a_tap_moves_the_switch_at_once_and_the_server_has_the_last_word, "jumps back"),
    ("read-overtakes", _STORE, "guard token == generation else { return false }\n        store(dto)", "store(dto)",
     test_a_late_read_never_overwrites_a_tap_or_the_next_account, "overtook"),
    ("consent-survives-signout", _APP_STATE, "PersonalizationConsentStore.shared.clearForEndedSession()", "",
     test_a_late_read_never_overwrites_a_tap_or_the_next_account, "no longer clears"),
    ("no-prefetch", _PROFILE, "                viewModel.loadData()\n                prefetchPersonalizationConsent()",
     "                viewModel.loadData()", test_the_screen_before_settings_asks_first, "no answer to draw"),
    ("clear-not-sent", _PROFILE_MODELS, '"cleared_fields"', '"cleared"',
     test_un_answering_a_question_is_sent, "the old one comes back"),
    ("close-anyway", _PREFS_VIEW, "if await viewModel.save() {", "_ = await viewModel.save(); do {",
     test_the_preferences_screen_closes_only_after_a_real_save, "whether or not"),
    ("push-empty", _SYNC, "guard !outbound.isEmpty else", "guard true else",
     test_a_push_sends_only_what_this_device_changed, "nothing changed"),
    ("push-whole-blob", _SYNC, " where outbound.contains(key) {", " {",
     test_a_push_sends_only_what_this_device_changed, "another device"),
    ("no-zone-claim", _SYNC, 'claimDeviceTimezone(serverHolds: prefs["notify_timezone"])', "",
     test_the_device_claims_its_own_time_zone_after_each_hydrate, "quiet hours"),
    ("zone-not-sent", _SYNC, "guard server != .string(current) else { return }\n        pendingKeys",
     "guard server == .string(current) else { return }\n        pendingKeys",
     test_the_device_claims_its_own_time_zone_after_each_hydrate, "never sent"),
    ("lock-double-tap", _SETTINGS, "guard !isChangingAppLock, newValue", "guard newValue",
     test_app_lock_takes_one_change_at_a_time_and_shows_what_is_in_force, "reads Off"),
    ("lock-dead-scene", _LOCK, "connectedScenes.contains(scene) { return }", "connectedScenes.isEmpty == false { return }",
     test_the_lock_window_is_rebuilt_when_its_scene_is_gone, "opens uncovered"),
    ("lock-voiceover", _LOCK, "        window.accessibilityViewIsModal = true\n", "",
     test_the_lock_window_is_rebuilt_when_its_scene_is_gone, "VoiceOver"),
    ("prompt-in-background", _LOCK_VIEW, "guard UIApplication.shared.applicationState != .background,\n", "guard\n",
     test_the_unlock_prompt_waits_for_the_foreground_and_shows_once, "spent in the background"),
    ("prompt-loops", _LOCK, "defer { isPromptPending = false }", "",
     test_the_unlock_prompt_waits_for_the_foreground_and_shows_once, "comes straight back"),
    ("gone-wrong-case", _SETTINGS, "catch APIError.authError(let code, _)", "catch APIError.businessError(let code, _)",
     test_a_deletion_the_server_finished_is_not_called_a_failure, "not recognised"),
    ("delete-default-timeout", _ENDPOINT, "        case .deleteAccount:\n            // Purges", "        case .logout2:\n            // Purges",
     test_a_deletion_the_server_finished_is_not_called_a_failure, "cut off"),
    ("silent-signout-failure", _SETTINGS, 'reportMutationFailure(error, action: "sign out of all devices")', "noop()",
     test_a_failure_after_leaving_is_still_reported, "silent"),
    ("stale-size", _SETTINGS, "guard request == cacheSizeRequest else { return }", "",
     test_only_the_newest_cache_size_is_shown, "land last"),
    ("password-mode-live", _PASSWORD, "@State private var mode: Mode", "let mode: Mode",
     test_set_a_password_keeps_its_wording_after_success, "Change Password"),
    ("double-count", _STOREKIT, "drained.seenIDs.union(restored.seenIDs).count", "drained.seen + restored.seen",
     test_a_purchase_found_twice_is_counted_once, "counted twice"),
    ("cancel-claims-none", _STOREKIT, "if syncCancelled { return Self.cancelledMessage }", "",
     test_a_cancelled_restore_does_not_claim_there_are_no_purchases, "nobody checked"),
    ("late-profile", _APP_STATE, "            guard isStillSignedIn(as: identity) else { return }\n            applyProfile(profile)",
     "            applyProfile(profile)", test_a_late_profile_answer_never_lands_after_sign_out, "back"),
    ("picker-value-only", _SETTINGS, "            .background(AppColors.cardBackground)\n            .contentShape(Rectangle())\n        }\n        .buttonStyle(.plain)",
     "            .background(AppColors.cardBackground)\n        }\n        .buttonStyle(.plain)",
     test_the_whole_picker_row_opens_its_menu, "only the small value"),
]


@pytest.mark.parametrize("label,path,old,new,guard,message", _MUTATIONS, ids=[m[0] for m in _MUTATIONS])
def test_each_mutation_is_killed(monkeypatch, label, path, old, new, guard, message):
    original = path.read_text(encoding="utf-8")
    assert old in original, f"{label}: the mutation anchor drifted"
    mutated = original.replace(old, new, 1)
    real = pathlib.Path.read_text
    guard()
    monkeypatch.setattr(pathlib.Path, "read_text", lambda self, *a, **k: (
        mutated if Path(self).resolve() == path.resolve() else real(self, *a, **k)))
    with pytest.raises(AssertionError, match=message):
        guard()
