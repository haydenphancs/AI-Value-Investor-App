"""Source-scan guards over the app half of the Saturday summary's record (2026-12-13, owner:
"Saturday morning, no button"; "this will apply for the users who turn on the portfolio
insights"; "Yes, keep it on the server"): `Core/Services/PortfolioDigestScheduleSync.swift`, its
`APIEndpoint` case, the per-account Portfolio Insights switch (`TrackingViewModel`) and the
places that report to it. A written summary costs ~2 model calls, so an OFF must land.

What is pinned, and why each one matters:

* **ON needs both**: the account's Insights switch AND the current Cay AI permission (v5, the
  sheet that says the summary is written each Saturday). An ON without the permission would be
  refused by the server anyway; an ON without Insights would write summaries nobody turned on.
* **WHOSE event** (review A): the signed-in profile, else — in the cold-launch `.restoring`
  window, before `/users/me` answers — the stored credential's account
  (`AppActions.restoringAccountId`, the launch read's `sub`, exposed only while restoring and
  cleared when a session ends). With neither, only a log: an OFF made while reconnecting used to
  be dropped, and the server kept writing paid summaries after the user withdrew.
* **Kept OFFs are per account** (review C): `[account: sequence]` in UserDefaults with a
  monotonic counter, written SYNCHRONOUSLY in `send` before anything is queued (an OFF behind a
  hung request survives process death). An ON drops only its own account's entry; a success
  drops an entry only if its sequence is unchanged; a failure leaves it.
* **Warm resend** (review B): `sessionReady()` also runs on every foreground and network
  restore, so a failed OFF does not wait days for the next sign-in.
* **Re-check before sending** (review D): a delivery queued behind another sends nothing unless
  the session is still signed in AS its account (the kept OFF stays for its owner, no report).
* **Newest state wins** (review E): a kept OFF is dropped, and ON healed, when that account's
  Insights is on again with the permission held.
* **OFF only from the user**: a session that becomes ready never sends OFF on its own — a second
  phone where Insights was never turned on must not stop the account's summaries — except to
  resend an OFF the user asked for that did not land.
* **The switch is per account** (review F): `TrackingView.isInsightsEnabled.<accountId>`; the
  first account to read its switch after the update adopts the old device-wide value and that key
  is removed. A RELOAD of the stored value (account change) never reports and never opens the
  config sheet; only the user's toggle (`setInsightsEnabled(_:byUser: true)`) does.
* **Sign-out sends nothing** and clears neither the kept OFFs nor the switches: both are the
  account's own.
* **Failures are loud** where the user acted; a heal or resend is logged only.
* **The route**: PUT, strict sign-in, the `{enabled}` body — one record per account.

Comments are stripped and declarations brace-bound; `test_each_guard_fails_on_its_mutation`
runs every check against an in-memory mutation of the real source (testing.md, rule 3).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from test_ios_portfolio_digest_guards import _block, _code, _resub, _sub

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_SYNC = _IOS / "Core/Services/PortfolioDigestScheduleSync.swift"
_ENDPOINT = _IOS / "Core/Services/APIEndpoint.swift"
_MODELS = _IOS / "Models/PortfolioDigestModels.swift"
_SCREEN = _IOS / "Views/Screens/TrackingView.swift"
_TRACKING_VM = _IOS / "ViewModels/TrackingViewModel.swift"
_SETTINGS = _IOS / "Views/Screens/AppSettingsView.swift"
_DIGEST_VM = _IOS / "ViewModels/PortfolioDigestViewModel.swift"
_CHAT_VM = _IOS / "ViewModels/ChatViewModel.swift"
_APP_STATE = _IOS / "Core/State/AppState.swift"
_ACTIONS = _IOS / "Core/State/AppActions.swift"

_DELIVER = "private func deliver(enabled: Bool, account: String, sequence: Int?, userInitiated: Bool) async"
_SEND = "private func send(enabled: Bool, account: String, userInitiated: Bool)"
_SET_SWITCH = "func setInsightsEnabled(_ isOn: Bool, byUser: Bool)"
_STORED = "static func isInsightsEnabledStored(accountId: String?, defaults: UserDefaults = .standard) -> Bool"
_ASSETS = "struct AssetsTabContent: View"
_ARMED = r"guard AppActions\.shared\.isSignedIn, AppActions\.shared\.currentAccountId == account else \{"
_EVENTS = ("func insightsTurnedOn()", "func insightsTurnedOff()", "func permissionGranted()",
           "func permissionWithdrawn()")


def _after(src: str, token: str) -> str:
    at = src.find(token)
    return "" if at < 0 else src[at + len(token):]


def _block_or_empty(src: str, opener: str) -> str:
    """`_block`, or "" when the opener is gone (a mutation removed it): the check then reports
    a problem instead of raising."""
    return _block(src, opener) if opener in src else ""


def check_on_needs_both(sync: str) -> list[str]:
    problems = []
    on = _block(sync, "func insightsTurnedOn()")
    gate = on.find("guard consentStore.hasConsented else {")
    if gate < 0 or gate > on.find("send(enabled: true, account: account, userInitiated: true)"):
        problems.append("Insights on sends ON only with the current Cay AI permission")
    granted = _block(sync, "func permissionGranted()")
    if not re.search(r"guard TrackingViewModel\.isInsightsEnabledStored\(accountId: account, defaults: defaults\) "
                     r"else \{ return \}\s*send\(enabled: true, account: account, userInitiated: true\)", granted):
        problems.append("a granted permission sends ON only while THIS account's Insights is on")
    ready = _block(sync, "func sessionReady()")
    if not re.search(r"let wantsOn = TrackingViewModel\.isInsightsEnabledStored\(accountId: account, defaults: defaults\)"
                     r"\s*&& consentStore\.hasConsented\n", ready):
        problems.append("a session-ready heal wants ON only while this account's Insights is on with the permission")
    tail = _after(ready, "guard wantsOn else { return }")
    if "enqueue(enabled: true, account: account, sequence: nil, userInitiated: false)" not in tail:
        problems.append("the ON heal must follow `guard wantsOn else { return }`")
    if ready.count("enabled: true") != 1:
        problems.append("session-ready sends ON from exactly one place (after the wantsOn gate)")
    if not re.search(r"Date\(\)\.timeIntervalSince\(last\.at\) < Self\.healInterval \{\s*return\s*\}\s*"
                     r"lastHealOn = \(account, Date\(\)\)", tail):
        problems.append("the ON heal is throttled per account by healInterval")
    return problems


def check_whose_event(sync: str, actions: str, app_state: str) -> list[str]:
    problems = []
    resolver = _block(sync, "private func eventAccount(_ event: String) -> String?")
    whose = re.search(r"guard let account = AppActions\.shared\.currentAccountId \?\? "
                      r"AppActions\.shared\.restoringAccountId else \{", resolver)
    if not whose:
        problems.append("an event's account is the profile, else the reconnecting credential's account")
    else:
        orelse = _block(resolver, whose.group(0))
        if "Self.log.warning(" not in orelse or "return nil" not in orelse or "send(" in orelse or "keepOff(" in orelse:
            problems.append("with no account an event is logged only — never kept or sent for nobody")
    for opener in _EVENTS:
        body = _block(sync, opener)
        if not re.match(r"\{\s*guard let account = eventAccount\(", body):
            problems.append(f"{opener} must first resolve whose event it is (eventAccount)")
        if "send(" in body and "account: account" not in body:
            problems.append(f"{opener} must send for the account it resolved")
    launch = _block(actions, "var launchAccountId: String?")
    if not re.fullmatch(r"\{\s*appState\?\.launchCredentialSubject\s*\}", launch):
        # 2026-12-14 check: anything else (the signed-in profile) lets any account adopt the old
        # device-wide switch.
        problems.append("AppActions.launchAccountId is exactly the launch credential's subject")
    restoring = _block(actions, "var restoringAccountId: String?")
    if not re.fullmatch(r"\{\s*guard isRestoringSession else \{ return nil \}\s*"
                        r"return appState\?\.launchCredentialSubject\s*\}", restoring):
        problems.append("AppActions.restoringAccountId exposes the launch subject ONLY while restoring")
    if not re.search(r"^\s*private var launchCredentialRead: \(subject: String, generation: UInt64\)\?\s*$",
                     app_state, flags=re.M):
        problems.append("the launch read is private state: (subject, credentialGeneration)")
    if re.search(r"\blaunchCredentialSubject\s*=(?!=)", app_state):
        problems.append("launchCredentialSubject is written directly — it must be derived from the launch read")
    subject = _block(app_state, "var launchCredentialSubject: String?")
    if not re.fullmatch(r"\{\s*guard let read = launchCredentialRead, read\.generation == credentialGeneration "
                        r"else \{ return nil \}\s*return read\.subject\s*\}", subject):
        # 2026-12-14 check: a sign-in as B inside A's cold-launch `.restoring` window bumps the
        # generation; B's choices must never be recorded as A's.
        problems.append("the launch subject is void once another credential is installed (generation fence)")
    writes = re.findall(r"\blaunchCredentialRead = (.+)", app_state)
    if sorted(w.strip() for w in writes) != [
            "accountSnapshotOwner.map { (subject: $0, generation: launchGeneration) }", "nil"]:
        problems.append(f"launchCredentialRead has exactly two writers (launch, session end), found {writes}")
    if not re.search(r"if launchGeneration == credentialGeneration \{\s*launchCredentialRead = accountSnapshotOwner",
                     app_state):
        problems.append("the launch subject is taken only for the credential this launch read")
    ended = _block(app_state, "private func discardDataForEndedSession()")
    if "launchCredentialRead = nil" not in ended:
        problems.append("a session end clears the launch subject (no stale 'whose' for the next account)")
    for name, src in (("the sync", sync), ("AppActions", actions)):
        if re.search(r"getStoredToken|loadStoredToken|[Kk]eychain|WidgetJWT", src):
            problems.append(f"{name} reads the credential itself — use the launch subject (auth.md §8)")
    return problems


def check_kept_offs_per_account(sync: str) -> list[str]:
    problems = []
    if "pendingOffAccount" in sync:
        problems.append("the ONE-slot pendingOffAccount is back: another account's ON/OFF overwrote it")
    if not re.search(r'static let keptOffs = "PortfolioDigestScheduleSync\.keptOffs"', sync) or \
            not re.search(r'static let offSequence = "PortfolioDigestScheduleSync\.offSequence"', sync):
        problems.append("kept OFFs live under their own keys: [account: sequence] + a monotonic counter")
    send = _block(sync, _SEND)
    record = re.search(r"if enabled \{\s*removeKeptOff\(for: account\)\s*sequence = nil\s*\} else \{\s*"
                       r"sequence = keepOff\(for: account\)", send)
    armed = re.search(_ARMED, send)
    queued = send.find("enqueue(")
    if not record:
        problems.append("send records the newest intent: ON drops THIS account's kept OFF, OFF keeps one")
    if not (record and armed and queued >= 0 and record.end() < armed.start() < queued):
        problems.append("the intent is persisted synchronously BEFORE the armed-session check and the queue")
    keep = _block(sync, "private func keepOff(for account: String) -> Int")
    for token in ("let sequence = defaults.integer(forKey: Keys.offSequence) &+ 1",
                  "defaults.set(sequence, forKey: Keys.offSequence)", "kept[account] = sequence",
                  "defaults.set(kept, forKey: Keys.keptOffs)"):
        if token not in keep:
            problems.append(f"keepOff lost `{token}`")
    remove = _block(sync, "private func removeKeptOff(for account: String, ifSequence sequence: Int? = nil)")
    fence = remove.find("if let sequence, current != sequence { return }")
    drop = remove.find("kept.removeValue(forKey: account)")
    if fence < 0 or drop < 0 or fence > drop:
        problems.append("a kept OFF is removed only while it still carries the expected sequence")
    deliver = _block(sync, _DELIVER)
    do_part = deliver[deliver.find("do {"): deliver.find("} catch {")]
    if not re.search(r"try await apiClient\.request\(endpoint: \.setPortfolioDigestSchedule\(enabled: enabled\)\)\s*"
                     r"if !enabled, let sequence \{\s*removeKeptOff\(for: account, ifSequence: sequence\)\s*\}", do_part):
        problems.append("a landed OFF clears its kept entry only if the sequence is unchanged")
    if deliver.count("removeKeptOff(") != 1 or "keepOff(" in deliver:
        problems.append("deliver writes the kept OFFs only on a landed OFF")
    catch = deliver[deliver.find("} catch {"):]
    if re.search(r"removeKeptOff\(|keepOff\(|defaults\.", catch):
        problems.append("a failed report leaves the kept OFFs exactly as send() left them")
    if re.search(r"removeObject\(forKey: Keys\.keptOffs\)", sync):
        problems.append("the kept OFFs are never wiped wholesale (each is its account's)")
    return problems


def check_off_only_from_the_user(sync: str) -> list[str]:
    problems = []
    ready = _block(sync, "func sessionReady()")
    if not re.match(r"\{\s*guard AppActions\.shared\.isSignedIn, let account = AppActions\.shared\.currentAccountId "
                    r"else \{ return \}", ready):
        problems.append("session-ready acts only for the SIGNED-IN account (never the reconnecting one)")
    kept = _block_or_empty(ready, "if let kept = keptOffSequence(for: account) {")
    resend = _block_or_empty(kept, "guard wantsOn else {")
    if not resend or not re.fullmatch(r"\{\s*enqueue\(enabled: false, account: account, sequence: kept, userInitiated: false\)\s*"
                        r"return\s*\}", resend):
        problems.append("session-ready resends THIS account's kept OFF (as no user action) while ON is not wanted")
    if not kept or ready.replace(kept, "{}", 1).count("enabled: false") != 0:
        problems.append("session-ready sends OFF on its own: a second phone would stop the summaries")
    rest = _after(kept, resend) if resend else ""
    if not re.search(r"removeKeptOff\(for: account, ifSequence: kept\)\s*lastHealOn = nil", rest):
        problems.append("Insights on again with the permission: the newer state drops the kept OFF and heals ON")
    for opener in ("func insightsTurnedOff()", "func permissionWithdrawn()"):
        if "send(enabled: false, account: account, userInitiated: true)" not in _block(sync, opener):
            problems.append(f"{opener} must send OFF as the user's own action")
    return problems


def check_deliver_rechecks(sync: str) -> list[str]:
    problems = []
    deliver = _block(sync, _DELIVER)
    armed = re.match(r"\{\s*" + _ARMED, deliver)
    if not armed:
        problems.append("deliver must OPEN by re-checking the session is still signed in as its account")
    else:
        orelse = _block(deliver, "AppActions.shared.currentAccountId == account else {")
        if "return" not in orelse or re.search(r"reportMutationFailure|removeKeptOff|apiClient", orelse):
            problems.append("a delivery for another account sends nothing, keeps the OFF and reports nothing")
    skip = re.search(r"if !enabled, !userInitiated, keptOffSequence\(for: account\) != sequence \{[^}]*return\s*\}",
                     deliver)
    req = deliver.find("apiClient.request(")
    if not skip or req < 0 or skip.end() > req:
        problems.append("a resend whose kept OFF already landed or was superseded is skipped before the request")
    return problems


def check_failures_are_loud(sync: str) -> list[str]:
    problems = []
    deliver = _block(sync, _DELIVER)
    catch = deliver[deliver.index("} catch {"):]
    if "Self.log.error(" not in catch:
        problems.append("every failed report is logged")
    if not re.search(r"guard userInitiated, !appError\.isCancellation else \{ return \}\s*"
                     r"AppActions\.shared\.reportMutationFailure\(", catch):
        problems.append("a failed report the user made goes through reportMutationFailure")
    if "try?" in sync or re.search(r"\bprint\(", sync):
        problems.append("no try? and no print( in the sync")
    return problems


def check_warm_resend(app_state: str) -> list[str]:
    problems = []
    active = _block(app_state, "forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main")
    if "PortfolioDigestScheduleSync.shared.sessionReady()" not in active:
        problems.append("a foreground resends a kept OFF / heals ON (a warm app reaches no sign-in)")
    back = _block(app_state, "forName: NetworkMonitor.didRestoreNotification, object: nil, queue: .main")
    restore = back.find('await self?.restoreSessionIfNeeded(trigger: "network-restored")')
    ready = back.find("PortfolioDigestScheduleSync.shared.sessionReady()")
    if restore < 0 or ready < 0 or ready < restore:
        problems.append("the network coming back resends a kept OFF, after the restore it may heal")
    return problems


def check_switch_per_account(tvm: str, sync: str, app_state: str) -> list[str]:
    problems = []
    if not re.search(r'private static let legacyInsightsEnabledKey = "TrackingView\.isInsightsEnabled"', tvm):
        problems.append("the old device-wide key is named, so it can be migrated")
    if not re.search(r'"\\\(legacyInsightsEnabledKey\)\.\\\(accountId\)"',
                     _block(tvm, "private static func insightsEnabledKey(for accountId: String) -> String")):
        problems.append("one key PER ACCOUNT: TrackingView.isInsightsEnabled.<accountId>")
    if _STORED not in tvm:
        problems.append("isInsightsEnabledStored lost its signature (account, defaults, launch account)")
        return problems
    stored = _block(tvm, _STORED)
    if not re.match(r"\{\s*guard let accountId else \{ return false \}", stored):
        problems.append("no account → the switch reads off (never another account's)")
    migrate = re.search(r"if defaults\.object\(forKey: key\) == nil, defaults\.object\(forKey: legacyInsightsEnabledKey\) "
                        r"!= nil \{", stored)
    if not migrate:
        problems.append("the legacy value is adopted only by an account with no key of its own")
    else:
        body = _block(stored, migrate.group(0))
        # 2026-12-14 check: the old value was the LAUNCH account's; anyone else reads off and the
        # old key goes, adopted by nobody.
        gate = re.match(r"\{\s*guard accountId == AppActions\.shared\.launchAccountId else \{", body)
        other = _block(body, gate.group(0)[1:].strip()) if gate else ""
        adopt = body[body.index(other) + len(other):] if gate else body
        for token in ("defaults.set(adopted, forKey: key)", "defaults.removeObject(forKey: legacyInsightsEnabledKey)"):
            if token not in adopt:
                problems.append(f"the legacy migration lost `{token}` (a second account would inherit it)")
        if not gate:
            problems.append("only the account this launch found (launchAccountId) may adopt the old value")
        else:
            if "defaults.removeObject(forKey: legacyInsightsEnabledKey)" not in other or \
                    "return false" not in other or "defaults.set(" in other:
                problems.append("another account removes the old key, adopts nothing and reads off")
    if len(re.findall(r"\bAppActions\.shared\.launchAccountId\b", tvm)) != 1:
        problems.append("the launch account is read once, for the legacy migration only")
    if not re.search(r"return defaults\.bool\(forKey: key\)\s*\}$", stored):
        problems.append("the switch reads the account's own key")
    if re.search(r"\.set\([^)]*forKey: legacyInsightsEnabledKey\)", tvm):
        problems.append("the legacy device-wide key is written again")
    store = _block(tvm, "private static func storeInsightsEnabled(_ isOn: Bool, accountId: String, "
                        "defaults: UserDefaults = .standard)")
    if "defaults.set(isOn, forKey: insightsEnabledKey(for: accountId))" not in store:
        problems.append("a user change is saved under the account's own key")
    if not re.search(r"static func insightsAccountId\(\) -> String\? \{\s*AppActions\.shared\.currentAccountId \?\? "
                     r"AppActions\.shared\.restoringAccountId\s*\}", tvm):
        problems.append("whose switch: the profile, else the reconnecting credential's account")
    if "self.isInsightsEnabled = Self.isInsightsEnabledStored(accountId: Self.insightsAccountId())" not in tvm:
        problems.append("the ViewModel starts on the current account's switch")
    if "isInsightsEnabledStored(defaults:" in sync or \
            sync.count("TrackingViewModel.isInsightsEnabledStored(accountId: account, defaults: defaults)") != 2:
        problems.append("the sync reads the switch of the account it reports for (permissionGranted, sessionReady)")
    if re.search(r"TrackingView\.isInsightsEnabled|insightsEnabledKey", app_state):
        problems.append("a session end must not clear the switches: each is its account's own")
    return problems


def check_reload_never_reports(tvm: str, screen: str) -> list[str]:
    problems = []
    if not re.search(r"@Published private\(set\) var isInsightsEnabled: Bool\n", tvm):
        problems.append("isInsightsEnabled is read-only outside the ViewModel (one writer)")
    writers = re.findall(r"(?<![\w.])(?:self\.)?isInsightsEnabled = ", tvm)
    if len(writers) != 2:
        problems.append(f"isInsightsEnabled has exactly two writers (init, setInsightsEnabled), found {len(writers)}")
    setter = _block(tvm, _SET_SWITCH)
    gate = setter.find("guard byUser else { return }")
    assign = setter.find("isInsightsEnabled = isOn")
    if gate < 0 or assign < 0 or assign > gate:
        problems.append("setInsightsEnabled shows the value, then stops for a reload (`guard byUser`)")
    for token in ("Self.storeInsightsEnabled(", "openPortfolioConfigSheet()",
                  "PortfolioDigestScheduleSync.shared.insightsTurnedOn()",
                  "PortfolioDigestScheduleSync.shared.insightsTurnedOff()"):
        at = setter.find(token)
        if at < 0 or at < gate:
            problems.append(f"`{token}` must run only for the user's own change (after `guard byUser`)")
    if not re.search(r"if let account = Self\.insightsAccountId\(\) \{\s*Self\.storeInsightsEnabled\(isOn, accountId: account\)"
                     r"\s*\} else \{\s*Self\.log\.warning\(", setter):
        problems.append("a user change is saved for the current account, or logged when there is none")
    if not re.search(r"if isOn \{\s*PortfolioDigestScheduleSync\.shared\.insightsTurnedOn\(\)\s*\} else \{\s*"
                     r"PortfolioDigestScheduleSync\.shared\.insightsTurnedOff\(\)\s*\}", setter):
        problems.append("the user's toggle reports ON / OFF for the Saturday summary")
    reload = _block(tvm, "func reloadInsightsSetting()")
    if not re.search(r"setInsightsEnabled\(Self\.isInsightsEnabledStored\(accountId: Self\.insightsAccountId\(\)\), "
                     r"byUser: false\)", reload) or re.search(r"PortfolioDigestScheduleSync|openPortfolioConfigSheet|"
                                                             r"byUser: true", reload):
        problems.append("a reload shows the stored value only: no report, no sheet")
    if "$viewModel.isInsightsEnabled" in screen or re.search(r"\.onChange\(of: viewModel\.isInsightsEnabled", screen):
        problems.append("the screen reacts to the VALUE again: a reload would report and open the sheet")
    assets = _block(screen, _ASSETS)
    toggle = _block(assets, "private var insightsToggle: Binding<Bool>")
    if not re.search(r"set: \{ viewModel\.setInsightsEnabled\(\$0, byUser: true\) \}", toggle):
        problems.append("the switch's setter is the user path (byUser: true)")
    if "isEnabled: insightsToggle," not in _block(assets, "private var insightsSection: some View"):
        problems.append("the Insights section must take the user-intent binding")
    change = _block(assets, ".onChange(of: insightsAccountTrigger, initial: true)")
    if not re.fullmatch(r"\{ _, _ in\s*viewModel\.reloadInsightsSetting\(\)\s*\}", change):
        problems.append("an account change (and the tab's first mount) reloads the switch — and does nothing else")
    trigger = _block(assets, "private var insightsAccountTrigger: InsightsAccountTrigger")
    for token in ("appState.user.profile?.id", "appState.launchCredentialSubject", "appState.auth.status"):
        if token not in trigger:
            problems.append(f"the account trigger no longer reads `{token}`")
    return problems


def check_the_hooks(settings: str, digest_vm: str, chat_vm: str, app_state: str) -> list[str]:
    problems = []
    withdraw = _block(settings, 'Button("Withdraw", role: .destructive)')
    if not re.search(r"aiConsent\.withdraw\(\)\s*PortfolioDigestScheduleSync\.shared\.permissionWithdrawn\(\)",
                     withdraw):
        problems.append("Withdraw must stop the account's Saturday summaries")
    allowed = _block(digest_vm, "func consentAllowed()")
    if not re.search(r"consentStore\.grant\(\)\s*PortfolioDigestScheduleSync\.shared\.permissionGranted\(\)", allowed):
        problems.append("Allow Cay AI on the summary card must report the permission")
    if not re.search(r"AIConsentStore\.shared\.grant\(\)\s*PortfolioDigestScheduleSync\.shared\.permissionGranted\(\)",
                     chat_vm):
        problems.append("Allow Cay AI in chat must report the permission")
    auth = _block(app_state, "private func onAuthenticated(userId: String? = nil, identity: Int) async")
    if auth.count("PortfolioDigestScheduleSync.shared.sessionReady()") != 2:
        problems.append("both the heal and the sign-in fan-out must call sessionReady()")
    ended = _block(app_state, "private func discardDataForEndedSession()")
    if "PortfolioDigestScheduleSync" in ended:
        problems.append("sign-out must send nothing: the record is the account's")
    return problems


def check_the_route(endpoint: str, models: str) -> list[str]:
    problems = []
    if "case setPortfolioDigestSchedule(enabled: Bool)" not in endpoint:
        problems.append("missing the setPortfolioDigestSchedule case")
    if not re.search(r'case \.setPortfolioDigestSchedule:\s*return "/api/v1/portfolios/digest/schedule"', endpoint):
        problems.append("the path must be /api/v1/portfolios/digest/schedule")
    arms = re.findall(r"\.setPortfolioDigestSchedule:\s*return \.(\w+)", endpoint)
    if "PUT" not in arms:
        problems.append("the record is a PUT (replace or delete, safe to resend)")
    if "signInRequired" not in arms:
        problems.append("the record is the account's own setting: .signInRequired")
    if len(arms) != 2:
        problems.append(f"expected the method and auth-policy arms only, found {arms}")
    if not re.search(r"case \.setPortfolioDigestSchedule\(let enabled\):\s*"
                     r"return PortfolioDigestScheduleRequestBody\(enabled: enabled\)", endpoint):
        problems.append("the body is {enabled}")
    body = _block(models, "struct PortfolioDigestScheduleRequestBody: Encodable, Sendable")
    if not re.fullmatch(r"\{\s*let enabled: Bool\s*\}", body):
        problems.append("the body carries exactly `enabled: Bool` (the server takes a strict bool)")
    return problems


def _texts() -> dict[str, str]:
    return {"sync": _code(_SYNC), "endpoint": _code(_ENDPOINT), "models": _code(_MODELS),
            "screen": _code(_SCREEN), "tvm": _code(_TRACKING_VM), "settings": _code(_SETTINGS),
            "digest_vm": _code(_DIGEST_VM), "chat_vm": _code(_CHAT_VM), "app_state": _code(_APP_STATE),
            "actions": _code(_ACTIONS)}


def _run(check: str, t: dict[str, str]) -> list[str]:
    if check == "on":
        return check_on_needs_both(t["sync"])
    if check == "whose":
        return check_whose_event(t["sync"], t["actions"], t["app_state"])
    if check == "kept":
        return check_kept_offs_per_account(t["sync"])
    if check == "off":
        return check_off_only_from_the_user(t["sync"])
    if check == "recheck":
        return check_deliver_rechecks(t["sync"])
    if check == "loud":
        return check_failures_are_loud(t["sync"])
    if check == "warm":
        return check_warm_resend(t["app_state"])
    if check == "switch":
        return check_switch_per_account(t["tvm"], t["sync"], t["app_state"])
    if check == "reload":
        return check_reload_never_reports(t["tvm"], t["screen"])
    if check == "hooks":
        return check_the_hooks(t["settings"], t["digest_vm"], t["chat_vm"], t["app_state"])
    if check == "route":
        return check_the_route(t["endpoint"], t["models"])
    raise AssertionError(check)


_CHECKS = ["on", "whose", "kept", "off", "recheck", "loud", "warm", "switch", "reload", "hooks", "route"]


@pytest.mark.parametrize("check", _CHECKS)
def test_the_guard_holds_on_the_real_source(check):
    assert _run(check, _texts()) == []


_MUTATIONS = [
    # ── ON needs both ──
    ("on", "sync", _sub("        guard consentStore.hasConsented else {\n", "        guard true else {\n")),
    ("on", "sync", _resub(r"(func permissionGranted\(\) \{.*?)guard TrackingViewModel\.isInsightsEnabledStored"
                          r"\(accountId: account, defaults: defaults\) else \{ return \}\n", r"\1")),
    ("on", "sync", _sub("            && consentStore.hasConsented\n", "\n")),
    ("on", "sync", _sub("        guard wantsOn else { return }\n        if let last", "        if let last")),
    ("on", "sync", _sub("Date().timeIntervalSince(last.at) < Self.healInterval", "false")),
    # ── whose event (A) ──
    ("whose", "sync", _sub("AppActions.shared.currentAccountId ?? AppActions.shared.restoringAccountId",
                           "AppActions.shared.currentAccountId")),
    ("whose", "sync", _resub(r"(func insightsTurnedOff\(\) \{\s*)guard let account = eventAccount\(\"OFF \(Insights off\)\"\) "
                             r"else \{ return \}",
                             r'\1guard AppActions.shared.isSignedIn, let account = AppActions.shared.currentAccountId '
                             r'else { return }')),
    ("whose", "sync", _sub('            Self.log.warning("digest schedule: \\(event, privacy: .public) dropped',
                           '            _ = keepOff(for: "")\n            Self.log.warning("digest schedule: '
                           '\\(event, privacy: .public) dropped')),
    ("whose", "actions", _sub("        guard isRestoringSession else { return nil }\n", "")),
    ("whose", "actions", _sub("var launchAccountId: String? { appState?.launchCredentialSubject }",
                              "var launchAccountId: String? { currentAccountId }")),
    ("whose", "actions", _sub("var launchAccountId: String? { appState?.launchCredentialSubject }",
                              "var launchAccountId: String? { currentAccountId ?? appState?.launchCredentialSubject }")),
    ("whose", "app_state", _sub("                launchCredentialRead = accountSnapshotOwner.map { (subject: $0, generation: launchGeneration) }\n", "")),
    ("whose", "app_state", _sub("        launchCredentialRead = nil\n", "")),
    ("whose", "app_state", _sub("private var launchCredentialRead:", "var launchCredentialRead:")),
    ("whose", "app_state", _sub("guard let read = launchCredentialRead, read.generation == credentialGeneration else { return nil }",
                                "guard let read = launchCredentialRead else { return nil }")),
    ("whose", "app_state", _sub("            if launchGeneration == credentialGeneration {\n"
                                "                launchCredentialRead = accountSnapshotOwner.map { (subject: $0, generation: launchGeneration) }\n            }\n",
                                "            launchCredentialRead = accountSnapshotOwner.map { (subject: $0, generation: launchGeneration) }\n")),
    ("whose", "app_state", _resub(r"(func signOut\(\) \{)", r"\1\n        launchCredentialRead = (user.profile?.id ?? \"\", 0)")),
    ("whose", "actions", _sub("return appState?.launchCredentialSubject",
                              "return appState?.launchCredentialSubject ?? WidgetJWT.subject(of: \"\")")),
    # ── kept OFFs per account (C) ──
    ("kept", "sync", _sub('static let keptOffs = "PortfolioDigestScheduleSync.keptOffs"',
                          'static let keptOffs = "PortfolioDigestScheduleSync.pendingOffAccount"')),
    ("kept", "sync", _sub("            removeKeptOff(for: account)\n            sequence = nil\n",
                          "            sequence = nil\n")),
    ("kept", "sync", _resub(r"(            sequence = keepOff\(for: account\)\n            lastHealOn = nil\n        \}\n)(.*?)"
                            r"(        enqueue\(enabled: enabled, account: account, sequence: sequence, userInitiated: userInitiated\)\n)",
                            r"            sequence = nil\n            lastHealOn = nil\n        }\n\2"
                            r"        let sequence = keepOff(for: account)\n\3")),
    ("kept", "sync", _sub("        kept[account] = sequence\n", "        kept = [account: sequence]\n")),
    ("kept", "sync", _sub("        if let sequence, current != sequence { return }\n", "")),
    ("kept", "sync", _sub("                removeKeptOff(for: account, ifSequence: sequence)\n",
                          "                removeKeptOff(for: account)\n")),
    ("kept", "sync", _sub("            if enabled { lastHealOn = nil }\n            Self.log.error(",
                          "            if enabled { lastHealOn = nil }\n            removeKeptOff(for: account)\n"
                          "            Self.log.error(")),
    ("kept", "sync", _sub("        kept.removeValue(forKey: account)\n        defaults.set(kept, forKey: Keys.keptOffs)\n",
                          "        defaults.removeObject(forKey: Keys.keptOffs)\n")),
    # ── OFF only from the user, newest state wins (E) ──
    ("off", "sync", _sub("        guard wantsOn else { return }\n        if let last",
                         "        guard wantsOn else {\n            send(enabled: false, account: account, userInitiated: false)\n"
                         "            return\n        }\n        if let last")),
    ("off", "sync", _sub("                enqueue(enabled: false, account: account, sequence: kept, userInitiated: false)\n", "")),
    ("off", "sync", _resub(r"(func insightsTurnedOff\(\) \{.*?)send\(enabled: false, account: account, userInitiated: true\)",
                           r"\1send(enabled: false, account: account, userInitiated: false)")),
    ("off", "sync", _sub("            removeKeptOff(for: account, ifSequence: kept)\n            lastHealOn = nil\n",
                         "            lastHealOn = nil\n")),
    ("off", "sync", _sub("        guard AppActions.shared.isSignedIn, let account = AppActions.shared.currentAccountId else { return }\n"
                         "        let wantsOn",
                         "        guard let account = AppActions.shared.currentAccountId ?? AppActions.shared.restoringAccountId "
                         "else { return }\n        let wantsOn")),
    ("off", "sync", _sub("        if let kept = keptOffSequence(for: account) {\n            guard wantsOn else {\n",
                         "        if let kept = keptOffSequence(for: account) {\n            guard !wantsOn || true else {\n")),
    # ── deliver re-checks (D) ──
    ("recheck", "sync", _resub(r"(private func deliver\(.*?\) async \{\n).*?(        if !enabled, !userInitiated)",
                               r"\1\2")),
    ("recheck", "sync", _sub("            Self.log.info(\"digest schedule: \\(enabled ? \"ON\" : \"OFF\", privacy: .public) "
                             "not sent — the session is no longer its account's",
                             "            AppActions.shared.reportMutationFailure(APIError.unknown, action: \"x\")\n"
                             "            Self.log.info(\"digest schedule: \\(enabled ? \"ON\" : \"OFF\", privacy: .public) "
                             "not sent — the session is no longer its account's")),
    ("recheck", "sync", _sub("        if !enabled, !userInitiated, keptOffSequence(for: account) != sequence {",
                             "        if !enabled, !userInitiated, keptOffSequence(for: account) == nil {")),
    # ── loud ──
    ("loud", "sync", _sub("            guard userInitiated, !appError.isCancellation else { return }\n",
                          "            guard userInitiated, !appError.isCancellation else { return }\n            return\n")),
    ("loud", "sync", _sub("            Self.log.error(", "            Self.log.debug(")),
    ("loud", "sync", _sub("            try await apiClient.request(endpoint: .setPortfolioDigestSchedule(enabled: enabled))",
                          "            try? await apiClient.request(endpoint: .setPortfolioDigestSchedule(enabled: enabled))")),
    # ── warm resend (B) ──
    ("warm", "app_state", _sub("            Task { @MainActor in PortfolioDigestScheduleSync.shared.sessionReady() }\n", "")),
    ("warm", "app_state", _resub(r"(                await self\?\.restoreSessionIfNeeded\(trigger: \"network-restored\"\)\n)(.*?)"
                                 r"(                PortfolioDigestScheduleSync\.shared\.sessionReady\(\)\n)", r"\3\1\2")),
    ("warm", "app_state", _resub(r"(await self\?\.restoreSessionIfNeeded\(trigger: \"network-restored\"\)\n.*?)"
                                 r"                PortfolioDigestScheduleSync\.shared\.sessionReady\(\)\n", r"\1")),
    # ── the switch is per account (F) ──
    ("switch", "tvm", _sub('"\\(legacyInsightsEnabledKey).\\(accountId)"', "legacyInsightsEnabledKey")),
    ("switch", "tvm", _sub("        guard let accountId else { return false }\n", "        let accountId = accountId ?? \"\"\n")),
    ("switch", "tvm", _sub("            defaults.removeObject(forKey: legacyInsightsEnabledKey)\n            log.info(",
                           "            log.info(")),
    ("switch", "tvm", _sub("if defaults.object(forKey: key) == nil, defaults.object(forKey: legacyInsightsEnabledKey) != nil {",
                           "if defaults.object(forKey: legacyInsightsEnabledKey) != nil {")),
    ("switch", "tvm", _sub("AppActions.shared.currentAccountId ?? AppActions.shared.restoringAccountId",
                           "AppActions.shared.currentAccountId")),
    ("switch", "tvm", _sub("        defaults.set(isOn, forKey: insightsEnabledKey(for: accountId))\n",
                           "        defaults.set(isOn, forKey: legacyInsightsEnabledKey)\n")),
    ("switch", "tvm", _sub("self.isInsightsEnabled = Self.isInsightsEnabledStored(accountId: Self.insightsAccountId())",
                           "self.isInsightsEnabled = UserDefaults.standard.bool(forKey: Self.legacyInsightsEnabledKey)")),
    ("switch", "sync", _resub(r"(func permissionGranted\(\) \{.*?)isInsightsEnabledStored\(accountId: account, defaults: defaults\)",
                              r"\1isInsightsEnabledStored(accountId: AppActions.shared.currentAccountId, defaults: defaults)")),
    ("switch", "tvm", _sub("            guard accountId == AppActions.shared.launchAccountId else {\n", "            guard true else {\n")),
    ("switch", "tvm", _resub(r"(guard accountId == AppActions\.shared\.launchAccountId else \{.*?)return false",
                             r"\1return defaults.bool(forKey: legacyInsightsEnabledKey)")),
    ("switch", "tvm", _sub("guard accountId == AppActions.shared.launchAccountId else {",
                           "guard accountId == AppActions.shared.currentAccountId else {")),
    ("switch", "app_state", _sub("        launchCredentialRead = nil\n",
                                 "        launchCredentialRead = nil\n"
                                 "        UserDefaults.standard.removeObject(forKey: \"TrackingView.isInsightsEnabled\")\n")),
    # ── a reload never reports (F) ──
    ("reload", "tvm", _sub("@Published private(set) var isInsightsEnabled: Bool\n", "@Published var isInsightsEnabled: Bool\n")),
    ("reload", "tvm", _sub("        guard byUser else { return }\n", "")),
    ("reload", "tvm", _sub("        isInsightsEnabled = isOn\n        guard byUser else { return }\n",
                           "        guard byUser else { isInsightsEnabled = isOn; return }\n"
                           "        PortfolioDigestScheduleSync.shared.insightsTurnedOn()\n        isInsightsEnabled = isOn\n")),
    ("reload", "tvm", _sub("byUser: false)", "byUser: true)")),
    ("reload", "tvm", _resub(r"(func reloadInsightsSetting\(\) \{)", r"\1\n        isInsightsEnabled = false")),
    ("reload", "tvm", _sub("            PortfolioDigestScheduleSync.shared.insightsTurnedOff()\n", "")),
    ("reload", "tvm", _sub("            Self.storeInsightsEnabled(isOn, accountId: account)\n", "")),
    ("reload", "screen", _sub("            isEnabled: insightsToggle,\n",
                              "            isEnabled: Binding(get: { viewModel.isInsightsEnabled }, "
                              "set: { viewModel.setInsightsEnabled($0, byUser: false) }),\n")),
    ("reload", "screen", _sub("            set: { viewModel.setInsightsEnabled($0, byUser: true) }",
                              "            set: { viewModel.setInsightsEnabled($0, byUser: false) }")),
    ("reload", "screen", _sub("            viewModel.reloadInsightsSetting()\n",
                              "            viewModel.reloadInsightsSetting()\n"
                              "            PortfolioDigestScheduleSync.shared.insightsTurnedOn()\n")),
    ("reload", "screen", _sub("            launchCredentialSubject: appState.launchCredentialSubject,\n",
                              "            launchCredentialSubject: nil,\n")),
    ("reload", "screen", _sub("        .onChange(of: insightsAccountTrigger, initial: true) { _, _ in\n"
                              "            viewModel.reloadInsightsSetting()\n        }\n",
                              "        .onChange(of: viewModel.isInsightsEnabled) { _, isOn in\n"
                              "            viewModel.reloadInsightsSetting()\n        }\n"
                              "        .onChange(of: insightsAccountTrigger, initial: true) { _, _ in\n"
                              "            viewModel.reloadInsightsSetting()\n        }\n")),
    # ── the hooks ──
    ("hooks", "settings", _sub("                    PortfolioDigestScheduleSync.shared.permissionWithdrawn()\n", "")),
    ("hooks", "digest_vm", _sub("        PortfolioDigestScheduleSync.shared.permissionGranted()\n", "")),
    ("hooks", "chat_vm", _sub("        PortfolioDigestScheduleSync.shared.permissionGranted()\n", "")),
    ("hooks", "app_state", _sub("        PortfolioDigestScheduleSync.shared.sessionReady()\n        hydrateLearnStores()",
                                "        hydrateLearnStores()")),
    ("hooks", "app_state", _resub(r"(private func discardDataForEndedSession\(\) \{)",
                                  r"\1\n        PortfolioDigestScheduleSync.shared.permissionWithdrawn()")),
    # ── the route ──
    ("route", "endpoint", _sub('return "/api/v1/portfolios/digest/schedule"', 'return "/api/v1/portfolios/schedule"')),
    ("route", "endpoint", _sub(".setPortfolioDigestSchedule:\n            return .PUT", ".setPortfolioDigestSchedule:\n            return .POST")),
    ("route", "endpoint", _sub(".setPortfolioDigestSchedule:\n            return .signInRequired",
                               ".setPortfolioDigestSchedule:\n            return .public")),
    ("route", "models", _sub("    let enabled: Bool\n", "    let enabled: Bool\n    let consentVersion: Int\n")),
    ("route", "endpoint", _sub("return PortfolioDigestScheduleRequestBody(enabled: enabled)",
                               "return PortfolioDigestScheduleRequestBody(enabled: true)")),
]


@pytest.mark.parametrize("check, file, mutate", _MUTATIONS,
                         ids=[f"{c}-{i}" for i, (c, _, _) in enumerate(_MUTATIONS)])
def test_each_guard_fails_on_its_mutation(check, file, mutate):
    texts = _texts()
    assert _run(check, texts) == [], f"{check} is red before the mutation"
    texts[file] = mutate(texts[file])
    assert _run(check, texts), f"the {check} guard stayed green on its mutation"


def test_every_check_has_a_mutation():
    assert {c for c, _, _ in _MUTATIONS} == set(_CHECKS)
