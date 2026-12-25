"""Sign-out actually ends the session, on every surface it touched.

Four confirmed defects, all of which let one account's state or notifications reach the NEXT
person to use the device:

1. **Device token stayed bound.** `device_tokens.token` is UNIQUE and the binding only moves
   when a NEW registration re-binds it — but a signed-out client has no session, so it never
   registers again. The row kept pointing at the previous account, and the insight sweeper kept
   delivering ITS watchlist alerts to this phone: a device showing the signed-out guest UI,
   buzzing with someone else's tickers, which also discloses what they follow.

2. **Synced preferences survived.** The keys in `SettingsSyncManager` carry no user id and
   `hydrate()` only overwrites keys the server returns, so user B inherited A's default persona,
   playback speed, appearance, and notification opt-ins — then `push()` wrote them up as B's own.

3. **The Keychain was cleared only AFTER the logout round-trip.** On a dead connection that
   awaits ~30s; a force-quit in that window left both tokens on disk, and the next launch
   silently signed the "signed-out" user back in.

4. **A transient launch failure left the client token armed** while the UI rendered a guest —
   so the app showed "Sign In" while every request still authenticated as the real account.

5. **Sign-out disarmed the client LAST** (2026-10-13). `AppState.signOut()` shows the signed-out
   UI and bumps the identity generation synchronously, so every screen reloads at once — but the
   client token was cleared only inside a Task, after awaiting the device detach and
   `POST /auth/logout`. Those reloads went out with the ENDED account's token, so its reports
   list landed in the signed-out UI, and `/auth/logout` only logs, so the token stayed valid
   server-side. Now `AppState.signOut()` first calls `AuthService.beginSignOut()` — synchronous:
   epoch, Keychain, and `APIClient.disarmAuthToken()`, a nonisolated swap under the token's
   `Mutex` — and only then moves the identity; `finishSignOut(_:)` sends the two calls with the
   captured token passed explicitly (`APIClient.requestAuthenticated(as:)`), never re-arming.

6. **The widget's Holdings key outlived the session's first instant** (2026-11-27, migration 216).
   The CaydexWidgets extension refreshes the Holdings tile with a per-device grant key, and uses
   a key only while the App Group's MARKER names it. `WidgetRefreshService.clearForEndedSession()`
   removes that marker SYNCHRONOUSLY, right after its epoch bump and BEFORE it clears the market
   widget token and the snapshots (whose clear reloads the timelines): a reload landing between
   them would otherwise fetch the ended account's holdings with a key that is still live. The key
   itself is then revoked by key and deleted off main (`test_ios_widget_holdings_grant_app.py`).

Backend tests cover (1)'s server half directly; the iOS halves are pinned by source parity,
which is the only mechanism available (there is no iOS test target). The (5) guards strip
comments, brace-bound every scan, and are mutation-tested in memory on every pass
(``pathlib.Path.read_text`` patched for one file — the Swift files are never rewritten).
"""
from __future__ import annotations

import pathlib
import re
from pathlib import Path

import pytest

from app.services.user_settings_service import UserSettingsService

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_USER_A = "aaaa1111-2222-4333-8444-555555555555"
_USER_B = "bbbb2222-3333-4444-8555-666666666666"


def _read(rel: str) -> str:
    p = _IOS / rel
    assert p.exists(), f"expected to exist: {p}"
    return p.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. Server-side de-registration
# ---------------------------------------------------------------------------


class _Table:
    def __init__(self, store, log):
        self.store, self.log = store, log
        self._op = None
        self._filters = {}

    def delete(self):
        self._op = "delete"
        return self

    def eq(self, col, val):
        self._filters[col] = val
        return self

    def execute(self):
        if self._op == "delete":
            before = len(self.store)
            self.store[:] = [
                r for r in self.store
                if not all(r.get(k) == v for k, v in self._filters.items())
            ]
            self.log.append(("delete", before - len(self.store), dict(self._filters)))
        return type("R", (), {"data": []})()


class _SB:
    def __init__(self, store):
        self.store, self.log = store, []

    def table(self, _name):
        return _Table(self.store, self.log)


def _svc(store):
    svc = UserSettingsService.__new__(UserSettingsService)
    svc.supabase = _SB(store)
    return svc


def test_unregister_removes_this_users_binding():
    store = [{"token": "TOKEN-A", "user_id": _USER_A}]
    svc = _svc(store)
    assert svc.unregister_device(user_id=_USER_A, token="TOKEN-A") is True
    assert store == [], "the token→user binding survived sign-out"


def test_unregister_cannot_detach_a_token_that_rebound_to_someone_else():
    """A stale client must not be able to unbind a token now owned by another account —
    that would silently disable push for whoever is currently signed in."""
    store = [{"token": "TOKEN-A", "user_id": _USER_B}]
    svc = _svc(store)
    svc.unregister_device(user_id=_USER_A, token="TOKEN-A")
    assert store == [{"token": "TOKEN-A", "user_id": _USER_B}], "detached another user's token"


def test_unregister_is_scoped_by_both_token_and_user():
    store = [
        {"token": "TOKEN-A", "user_id": _USER_A},
        {"token": "TOKEN-B", "user_id": _USER_A},
    ]
    svc = _svc(store)
    svc.unregister_device(user_id=_USER_A, token="TOKEN-A")
    assert store == [{"token": "TOKEN-B", "user_id": _USER_A}], "detached the wrong device"


@pytest.mark.parametrize("token", ["", "   ", None])
def test_empty_token_is_refused_rather_than_deleting_everything(token):
    """A blank token with only `user_id` in the filter would delete every device the user owns."""
    store = [{"token": "TOKEN-A", "user_id": _USER_A}]
    svc = _svc(store)
    assert svc.unregister_device(user_id=_USER_A, token=token) is False
    assert store, "a blank token wiped the user's device rows"


def test_a_delete_failure_is_reported_not_raised():
    """Sign-out must not fail because de-registration did."""
    class _Boom:
        def table(self, _n):
            raise RuntimeError("supabase down")

    svc = UserSettingsService.__new__(UserSettingsService)
    svc.supabase = _Boom()
    assert svc.unregister_device(user_id=_USER_A, token="TOKEN-A") is False


# ---------------------------------------------------------------------------
# 2-4. The iOS halves (source parity — no iOS test target exists)
# ---------------------------------------------------------------------------


_APP_STATE = _IOS / "Core" / "State" / "AppState.swift"
_AUTH_SERVICE = _IOS / "Core" / "Services" / "AuthService.swift"
_CLIENT = _IOS / "Core" / "Services" / "APIClient.swift"
_PUSH = _IOS / "Core" / "Services" / "PushNotificationManager.swift"
_REPO_SWIFT = _IOS / "Core" / "Repositories" / "AccountRepository.swift"
_WIDGET = _IOS / "Core" / "Services" / "WidgetRefreshService.swift"
_WIDGET_CLEAR = "func clearForEndedSession()"

_APP_SIGN_OUT = "func signOut() {"
_BEGIN = "func beginSignOut() -> SignOutHandoff"
_FINISH = "func finishSignOut(_ handoff: SignOutHandoff) async"
_DISARM_DECL = "nonisolated func disarmAuthToken() -> String?"
# The two other synchronous main-actor helpers on the lock (review 2026-12-24, items 5 and 1/2/6):
# `performRestore` arms in the turn of its generation check; the publish backstop reads.
_ARM_DECL = "nonisolated func armAuthToken(_ token: String)"
_IS_ARMED_DECL = "nonisolated var isArmed: Bool"
_SLOT_DECL = "nonisolated private let armedToken = Mutex<String?>(nil)"
# The fourth: the 401 dead path clears ONLY the token the refused request carried, or one rotated
# from it in the same session (`isSameSession`, review 2026-12-25 #4, A1), in one swap, before the
# session handler runs (review 2026-12-24 #3, F2).
_HUAF_DECL = "private func handleUnrecoverableAuthFailure("
_HUAF_SWAP = ("let carriedStillArmed = armedToken.withLock { slot -> Bool in "
              "guard let current = slot else { return true } "
              "guard current == carried || Self.isSameSession(current, carried) else { return false } "
              "slot = nil return true }")
_TOKEN_PROP = "private var authToken: String? {"
_SEND_DECL = "private func sendAuthenticated(as token: String, endpoint: APIEndpoint) async throws -> Data"
_BUILD_DECL = "private func buildRequest(for endpoint: APIEndpoint"
_UNREGISTER_DECL = "func unregisterCurrentDevice(authenticatedAs sessionToken: String) async"
_REPO_UNREGISTER_DECL = "func unregisterDevice(token: String, authenticatedAs sessionToken: String) async throws -> Bool {"

_BEGIN_CALL = re.compile(r"let\s+(\w+)\s*=\s*authService\??\.beginSignOut\(\)")
_AWAIT = re.compile(r"\bawait\b")
# Every ARMED transport: anything sent through one of these carries whatever the client holds.
_ARMED_TRANSPORT = re.compile(
    r"\bapiClient\.(?:request|requestReturningBody|downloadData|stream)\s*[(<]")
# What `AppState.signOut()` changes. Every one must come AFTER the synchronous disarm: each
# moves the identity (or the state screens reload from) while the client still holds the token.
_IDENTITY_MOVES = ("invalidateIdentity(", "resolveIdentity(", "auth.status", "credentialGeneration",
                   "user = ", "watchlist = ", "research = ", "discardDataForEndedSession(")


def _strip_swift_comments(src: str) -> str:
    """Drop block comments, whole-line `//` comments and trailing `//` tails.

    Load-bearing: the sign-out comments name `setAuthToken(nil)`, `apiClient.request(.signOut)` and
    the old ordering while explaining the bug, so an un-stripped scan passes on prose after the
    code is reverted. A tail needs leading whitespace, so a `https://` in a string survives.
    """
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        if line.lstrip().startswith("//"):
            continue
        out.append(re.sub(r"\s//.*$", "", line))
    return "\n".join(out)


def _code(path: Path) -> str:
    assert path.exists(), f"expected to exist: {path}"
    return _strip_swift_comments(path.read_text(encoding="utf-8"))


def _span(src: str, header: str) -> tuple[int, int]:
    """`[start, end)` of the brace-balanced body after the ONLY occurrence of `header`."""
    assert src.count(header) == 1, f"expected exactly one `{header}`, found {src.count(header)}"
    start = src.index("{", src.index(header) + len(header) - 1)
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return start, i + 1
    raise AssertionError(f"unbalanced braces after `{header}`")


def _block(src: str, header: str) -> str:
    start, end = _span(src, header)
    return src[start:end]


def _line_of(src: str, at: int) -> str:
    return src[src.rfind("\n", 0, at) + 1: src.find("\n", at)].strip()


def _app_sign_out() -> str:
    body = _block(_code(_APP_STATE), _APP_SIGN_OUT)
    assert "invalidateIdentity(nil)" in body and "auth.status = .unauthenticated" in body, (
        "not AppState.signOut — this scan is bound to the wrong declaration")
    return body


def _begin() -> str:
    code = _code(_AUTH_SERVICE)
    assert re.search(re.escape(_BEGIN) + r"\s*\{", code), (
        "AuthService.beginSignOut is gone or became async — sign-out's local half can no longer "
        "run before AppState.signOut changes the identity")
    return _block(code, _BEGIN)


def _finish() -> str:
    body = _block(_code(_AUTH_SERVICE), _FINISH)
    assert "PushNotificationManager" in body, "not AuthService.finishSignOut — re-derive this scan"
    return body


def test_app_signout_disarms_synchronously_before_the_identity_moves():
    body = _app_sign_out()
    m = _BEGIN_CALL.search(body)
    assert m, (
        "AppState.signOut no longer disarms synchronously (`let <h> = authService.beginSignOut()`) "
        "— the reloads its identity change sets off are built with the ended account's token")
    before = body[: m.start()]
    for token in ("Task", "await", "async let") + _IDENTITY_MOVES:
        assert token not in before, (
            f"AppState.signOut reaches `{token}` before `beginSignOut()` — the identity moves, or "
            "work starts, while the client still holds the ended account's token")
    assert re.search(rf"Task\s*\{{\s*await\s+authService\??\.finishSignOut\(\s*{m.group(1)}\s*\)\s*\}}",
                     body[m.end():]), (
        "AppState.signOut no longer hands the sign-out handoff to finishSignOut — the device "
        "detach and the backend logout never run, or run without the ended token")


def test_begin_signout_is_synchronous_and_disarms_the_client():
    body = _begin()
    for token in ("await", "Task"):
        assert token not in body, (
            f"AuthService.beginSignOut uses `{token}` — sign-out's local half suspends, so the "
            "identity can move while the client still holds the ended token")
    assert "sessionEpoch += 1" in body, (
        "AuthService.beginSignOut no longer ends the session epoch — a refresh in flight keeps "
        "its result and re-arms the ended session")
    m = re.search(r"let\s+(\w+)\s*=\s*apiClient\.disarmAuthToken\(\)", body)
    assert m, "AuthService.beginSignOut no longer disarms the client"
    ret = re.search(rf"return\s+SignOutHandoff\(endedToken:\s*{m.group(1)},\s*epoch:\s*sessionEpoch\b[^)]*\)",
                    body)
    assert ret, (
        "AuthService.beginSignOut no longer hands the ended token and the epoch to finishSignOut")
    # Migration 214: `/auth/logout` names the session by its REFRESH token, so it is taken from
    # the in-memory mirror (never a main-thread Keychain read) before the clear drops it — with
    # no await above — and handed off.
    read = re.search(r"let\s+(\w+)\s*=\s*refreshTokenMirror\b", body)
    clear = body.find("clearToken()")
    assert read and 0 <= read.start() < clear, (
        "AuthService.beginSignOut reads the refresh token after the Keychain clear (or not at all) "
        "— the logout can no longer name the session it ends")
    assert re.search(rf"endedRefreshToken:\s*{read.group(1)}\b", ret.group(0)), (
        "AuthService.beginSignOut no longer hands the session's refresh token to finishSignOut")


def test_disarm_swaps_the_token_out_synchronously():
    client = _code(_CLIENT)
    assert re.search(re.escape(_DISARM_DECL) + r"\s*\{", client), (
        "APIClient.disarmAuthToken is no longer nonisolated and synchronous — sign-out cannot "
        "disarm before AppState.signOut changes the identity")
    body = _block(client, _DISARM_DECL)
    assert not _AWAIT.search(body), (
        "APIClient.disarmAuthToken is no longer nonisolated and synchronous — sign-out cannot "
        "disarm before AppState.signOut changes the identity")
    assert re.search(r"armedToken\.withLock\s*\{\s*(\w+)\s+in\s*let\s+(\w+)\s*=\s*\1\s*\n"
                     r"\s*\1\s*=\s*nil\s*\n\s*return\s+\2\s*\}", body), (
        "APIClient.disarmAuthToken no longer swaps the token out under the lock (read it, clear "
        "it to nil, return what it read — in one withLock)")


def test_the_token_lives_behind_one_lock_only_the_accessors_and_disarm_touch():
    client = _code(_CLIENT)
    lock_msg = ("authToken is no longer kept behind the armedToken lock — sign-out's synchronous "
                "disarm would not reach the token the transports read")
    assert client.count(_SLOT_DECL) == 1, lock_msg
    prop = _block(client, _TOKEN_PROP) if _TOKEN_PROP in client else ""
    assert re.search(r"get\s*\{\s*armedToken\.withLock\s*\{\s*\$0\s*\}\s*\}", prop), lock_msg
    assert re.search(r"set\s*\{\s*armedToken\.withLock\s*\{\s*\$0\s*=\s*newValue\s*\}\s*\}", prop), lock_msg
    allowed = [_span(client, _TOKEN_PROP), _span(client, _DISARM_DECL),
               _span(client, _ARM_DECL), _span(client, _IS_ARMED_DECL), _span(client, _HUAF_DECL)]
    decl_at = client.index(_SLOT_DECL) + len("nonisolated private let ")
    stray = [_line_of(client, m.start()) for m in re.finditer(r"\barmedToken\b", client)
             if m.start() != decl_at and not any(a <= m.start() < b for a, b in allowed)]
    assert not stray, (
        f"armedToken is touched outside the authToken accessors, disarmAuthToken, armAuthToken, "
        f"isArmed and handleUnrecoverableAuthFailure: {stray} — a second path writes the token "
        f"without the actor's or sign-out's rules")
    # The dead path's one use is the compare-and-clear: never an unconditional clear, which removed
    # a token a sign-in had armed during the handler's hop.
    huaf = " ".join(_block(client, _HUAF_DECL).split())
    assert huaf.count("armedToken") == 1 and _HUAF_SWAP in huaf, (
        "APIClient.handleUnrecoverableAuthFailure no longer clears only the token the refused "
        "request carried (or a rotation of it in the same session), in one swap under the lock")
    # Each of the two newer helpers is the one line it is for: the arm only stores the token it is
    # handed, and `isArmed` only reads.
    arm = " ".join(_block(client, _ARM_DECL).split())
    assert arm == "{ armedToken.withLock { $0 = token } }", (
        f"APIClient.armAuthToken does more than store the token it is handed: `{arm}`")
    armed = " ".join(_block(client, _IS_ARMED_DECL).split())
    assert armed == "{ armedToken.withLock { $0 != nil } }", (
        f"APIClient.isArmed does more than read whether a token is armed: `{armed}`")


def test_the_synchronous_arm_has_one_caller_the_restore_in_its_generation_turn():
    """`armAuthToken` skips the actor, so any caller arms the shared client without the hop's
    ordering. It exists for ONE caller: `performRestore`, which must arm in the main-actor turn of
    its generation check, or a sign-in that began in between has its disarm overwritten by the
    restore's older token (review 2026-12-24, item 5). Every other arm stays `setAuthToken`'s."""
    callers = []
    for path in sorted(_IOS.rglob("*.swift")):
        for m in re.finditer(r"\barmAuthToken\(", _code(path)):
            callers.append((path.name, m.start()))
    sites = [name for name, _ in callers if name != "APIClient.swift"]
    assert sites == ["AppState.swift"], (
        f"APIClient.armAuthToken is called from {sites} — it is for AppState.performRestore alone")
    app = _code(_APP_STATE)
    restore = _span(app, "private func performRestore(trigger: String) async {")
    calls = [m.start() for m in re.finditer(r"\barmAuthToken\(", app)]
    assert len(calls) == 1 and restore[0] <= calls[0] < restore[1], (
        "APIClient.armAuthToken is called outside AppState.performRestore")
    body = app[restore[0]:restore[1]]
    # The path from the generation check after the Keychain read to the arm. The no-token branch
    # between them returns (and awaits inside), so it is not on that path.
    check = body.index("guard generation == credentialGeneration else {",
                       body.index("await authService.loadStoredToken()"))
    check_end = _brace_end(body, body.index("{", check))
    no_token = body.index("guard let token = storedToken else {", check_end)
    no_token_end = _brace_end(body, body.index("{", no_token))
    arm_at = body.index("apiClient.armAuthToken(token)", no_token_end)
    path = body[check_end:no_token] + body[no_token_end:arm_at]
    assert "await" not in path and "return" not in body[no_token_end:arm_at], (
        "an await sits between performRestore's generation check and its synchronous arm — a "
        "sign-in that begins there has its disarm overwritten by the restore's token")


def _brace_end(src: str, open_at: int) -> int:
    """The index just past the `}` matching the `{` at `open_at`."""
    depth = 0
    for i in range(open_at, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return i + 1
    raise AssertionError("unbalanced braces")


def test_finish_signout_never_rearms_the_client_or_uses_an_armed_transport():
    body = _finish()
    rearm = [c for c in re.findall(r"setAuthToken\(([^)]*)\)", body) if c.strip() != "nil"]
    assert not rearm, (
        f"AuthService.finishSignOut re-arms the client (`setAuthToken({rearm[0] if rearm else ''})`) "
        "— the reloads the identity change set off go out as the ended account again")
    hit = _ARMED_TRANSPORT.search(body)
    assert not hit, (
        f"AuthService.finishSignOut sends through an armed transport (`{hit.group(0) if hit else ''}`) "
        "— the client is disarmed by then, so it is refused, or carries a newer session's token")


def test_finish_signout_sends_the_detach_and_logout_with_the_ended_token():
    body = _finish()
    m = re.search(r"if\s+let\s+(\w+)\s*=\s*handoff\.endedToken\s*\{", body)
    assert m, (
        "AuthService.finishSignOut no longer takes the ended token from the handoff — the detach "
        "and the logout cannot present it")
    token, after = m.group(1), body[m.end():]
    assert re.search(
        rf"PushNotificationManager\.shared\.unregisterCurrentDevice\(authenticatedAs:\s*{token}\)", after), (
        "sign-out no longer detaches the APNs token with the ended session's token — the device "
        "keeps getting the old account's alerts (or the DELETE goes out unauthenticated and 401s)")
    assert re.search(rf"apiClient\.requestAuthenticated\(as:\s*{token},\s*endpoint:\s*\.signOut\(", after), (
        "sign-out no longer sends POST /auth/logout with the ended session's token")
    assert re.search(r"\.signOut\(refreshToken:\s*handoff\.endedRefreshToken\)", after), (
        "sign-out no longer sends the session's refresh token to /auth/logout — the server can "
        "only fall back to the bearer's sid (migration 214)")
    # "Sign out of all devices" already ended every session server-side: the detach and the
    # logout are skipped BEFORE the branch that sends them.
    skip = re.search(r"if\s+handoff\.endedByServer\s*\{", body)
    assert skip and skip.start() < m.start(), (
        "sign-out no longer skips the detach and the logout after a server-side sign-out-all — "
        "both would 401 against the token the server just evicted")

    push = _block(_code(_PUSH), _UNREGISTER_DECL)
    assert re.search(r"repository\.unregisterDevice\(token:\s*\w+,\s*authenticatedAs:\s*sessionToken\)", push), (
        "PushNotificationManager.unregisterCurrentDevice no longer hands the ended session's token "
        "to the repository")
    repo = _block(_code(_REPO_SWIFT), _REPO_UNREGISTER_DECL)
    assert re.search(r"apiClient\.requestAuthenticated\(\s*as:\s*sessionToken,\s*endpoint:\s*\.unregisterDevice", repo), (
        "AccountRepository.unregisterDevice no longer sends the DELETE with the explicit token — "
        "through the armed client it is refused after sign-out's disarm")
    assert not _ARMED_TRANSPORT.search(repo), (
        "AccountRepository.unregisterDevice no longer sends the DELETE with the explicit token — "
        "through the armed client it is refused after sign-out's disarm")


def test_the_explicit_token_transport_never_touches_the_shared_session():
    client = _code(_CLIENT)
    send = _block(client, _SEND_DECL)
    assert "buildRequest(for: endpoint, credential: .explicit(token))" in send, (
        "sendAuthenticated no longer builds through buildRequest with its explicit credential")
    for banned, what in (
        ("refreshArmedTokenIfExpired", "runs the pre-flight refresh (re-arms the client)"),
        ("refreshTokenSingleFlight", "refreshes the shared session (re-arms the client)"),
        ("handleUnrecoverableAuthFailure", "ends the armed session for a credential that is no longer the session's"),
        ("authFailureHandler", "reports an auth failure for a session that already ended"),
        ("setAuthToken", "arms the client"),
        ("authToken", "reads or writes the armed token"),
        ("attemptFailover", "re-sends through the failover"),
        ("Task.sleep", "retries"),
    ):
        assert banned not in send, f"the explicit-token transport {what} (`{banned}`)"

    build = _block(client, _BUILD_DECL)
    switch = _block(build, "switch credential")
    explicit = switch[switch.index("case .explicit(let token):"):]
    assert "authToken" not in explicit, (
        "buildRequest's .explicit credential falls back to the armed token — sign-out's last calls "
        "would carry whatever the client holds, a newer session's token included")
    assert re.search(r"if\s+let\s+token\s*=\s*bearer\s*\{", build), (
        "buildRequest no longer sets the Authorization header from the chosen bearer")


def test_finish_signout_keeps_the_rearm_backstop():
    body = _finish()
    after = body[body.index("requestAuthenticated(as:"):] if "requestAuthenticated(as:" in body else ""
    assert re.search(r"guard\s+handoff\.epoch\s*==\s*sessionEpoch\s+else\s*\{\s*return\s*\}\s*"
                     r"await\s+apiClient\.setAuthToken\(nil\)", after), (
        "sign-out lost its trailing epoch-guarded setAuthToken(nil) backstop — a token refresh in "
        "flight when sign-out began can land after the disarm and re-arm the ended session")


def test_the_registered_token_is_remembered_so_it_can_be_detached():
    src = _read("Core/Services/PushNotificationManager.swift")
    assert "registeredToken" in src, (
        "nothing records the CONFIRMED token; pendingToken is cleared on success, so at "
        "sign-out there is no token to unregister"
    )


def test_signout_clears_the_synced_preferences():
    assert "clearLocalForEndedSession" in _read("Core/State/AppState.swift"), (
        "sign-out leaves the previous account's persona / speed / appearance / notification "
        "opt-ins in UserDefaults for the next user to inherit"
    )
    sync = _read("Core/Services/SettingsSyncManager.swift")
    assert "func clearLocalForEndedSession" in sync
    for key_list in ("boolKeys", "stringKeys", "doubleKeys"):
        assert key_list in sync.split("func clearLocalForEndedSession")[1][:600], (
            f"clearLocalForEndedSession does not clear {key_list}"
        )


def test_keychain_is_cleared_before_the_awaited_logout_call():
    """A force-quit during the ~30s logout timeout must not leave the tokens on disk. The clear is
    in the synchronous half, which `AppState.signOut()` runs before it creates the Task that sends
    the logout (the ordering half is pinned by the AppState guard above)."""
    begin, finish = _begin(), _finish()
    assert "endpoint: .signOut" in finish, "sign-out no longer sends the backend logout — re-derive"
    assert "clearToken()" in begin, "the durable token clear still sits after the network round-trip"


def test_the_widget_grant_marker_goes_first_at_session_end():
    """(6) The Holdings grant marker is the extension's licence to use its key: it goes right after
    the epoch bump, synchronously, before anything else the session end touches — above all
    before the widget token and the snapshots, whose clears reload the timelines."""
    body = _block(_code(_WIDGET), _WIDGET_CLEAR)
    assert "WidgetAPIConfig.clearWidgetToken()" in body and "WidgetSnapshotStore.clearAll()" in body, (
        "not WidgetRefreshService.clearForEndedSession — re-derive this scan")
    marker = re.search(r"\bWidgetHoldingsGrant\.removeMarker\(\)", body)
    assert marker, (
        "clearForEndedSession no longer removes the Holdings grant marker — the extension keeps "
        "fetching the ended account's holdings with a live key")
    bump = re.search(r"sessionEpoch\s*&\+=\s*1\s*\n", body)
    assert bump and re.match(r"\s*(?:let\s+\w+\s*=\s*)?WidgetHoldingsGrant\.removeMarker\(\)",
                             body[bump.end():]), (
        "the Holdings grant marker is not removed right after the session epoch bump — every "
        "statement in between runs with the ended account's key still presented to the extension")
    for later in ("WidgetAPIConfig.clearWidgetToken()", "WidgetSnapshotStore.clearAll()",
                  "inFlight?.cancel()", "sessionOpen = false"):
        assert marker.start() < body.index(later), (
            f"the Holdings grant marker is removed after `{later}` — a timeline reload in between "
            "fetches the ended account's holdings with a key that is still live")
    assert not _AWAIT.search(body) and "Task" not in body[: marker.start()], (
        "clearForEndedSession suspends or defers the marker removal — it must be synchronous")


_TICKER_SNAPSHOT_STORE = _IOS / "Core" / "Repositories" / "TickerDetailSnapshotStore.swift"
_DISCARD = "private func discardDataForEndedSession() {"


def test_the_ticker_detail_snapshot_is_cleared_at_session_end():
    """(7) The stock detail screen's on-disk snapshot (per ticker, keyed without a user id in its
    folder) is a device-global cache of one account's data: the session end must unbind it and
    delete every file, synchronously, or the next account to sign in on this device sees the
    previous one's holders and plan-shaped overview (auth.md §7)."""
    discard = _block(_code(_APP_STATE), _DISCARD)
    assert "LearnIdentityEpoch.bump()" in discard, "not discardDataForEndedSession — re-derive"
    call = re.search(r"^\s*TickerDetailSnapshotStore\.shared\.clearForEndedSession\(\)\s*$", discard, re.M)
    assert call, (
        "discardDataForEndedSession no longer clears the ticker detail snapshot — the next account "
        "on this device is shown the ended account's stock detail data")
    assert not re.search(r"\bTask\s*\{[^{}]*TickerDetailSnapshotStore", discard), (
        "the ticker detail snapshot clear is deferred into a Task — it must be synchronous")
    clear = _block(_code(_TICKER_SNAPSHOT_STORE), "func clearForEndedSession() {")
    assert "boundOwner = nil" in clear, (
        "TickerDetailSnapshotStore.clearForEndedSession keeps the ended account bound")
    assert "enqueueDeleteAll()" in clear, (
        "TickerDetailSnapshotStore.clearForEndedSession no longer deletes the files")


_REPORT_PDF_VM = _IOS / "ViewModels" / "ReportPDFViewModel.swift"


def _report_pdf_session_end_problems(app_state: str, view_model: str) -> list[str]:
    problems = []
    discard = _block(app_state, _DISCARD)
    if "LearnIdentityEpoch.bump()" not in discard:
        return ["not discardDataForEndedSession — re-derive"]
    if not re.search(r"^\s*ReportPDFViewModel\.removeCachedReportPDFs\(\)\s*$", discard, re.M):
        problems.append("discardDataForEndedSession no longer deletes the downloaded report PDFs")
    if re.search(r"\bTask\s*\{[^{}]*removeCachedReportPDFs", discard):
        problems.append("the report PDF cleanup is deferred into a Task — it must be synchronous")
    remove = _block(view_model, "nonisolated static func removeCachedReportPDFs() {")
    if "removeItem(at: rootDirectory" not in remove:
        problems.append("removeCachedReportPDFs no longer deletes tmp/report-pdfs")
    if "await" in remove or "Task" in remove:
        problems.append("removeCachedReportPDFs is deferred — it must be synchronous")
    return problems


def test_the_downloaded_report_pdfs_are_deleted_at_session_end():
    """(7) The detailed-analysis viewer downloads the report PDF into tmp/report-pdfs (paid AI
    analysis and, on Pro/Max, Congress names). Those files name no user, so the session end
    deletes them synchronously, or the next account on this device could open the ended
    account's report from the share sheet's recent files (auth.md §7; review #72, 2026-12-21)."""
    app_state, view_model = _code(_APP_STATE), _code(_REPORT_PDF_VM)
    assert _report_pdf_session_end_problems(app_state, view_model) == []
    # The guard bites: dropping the call, or moving it into a Task, is caught.
    call = "ReportPDFViewModel.removeCachedReportPDFs()"
    assert app_state.count(call) == 1
    assert _report_pdf_session_end_problems(app_state.replace(call, ""), view_model)
    assert _report_pdf_session_end_problems(
        app_state.replace(call, "Task { " + call + " }"), view_model)
    assert _report_pdf_session_end_problems(
        app_state, view_model.replace("removeItem(at: rootDirectory", "_ = (rootDirectory"))


_TRACKING_SNAPSHOT = _IOS / "Core" / "Repositories" / "TrackingSnapshot.swift"


def test_the_tracking_scoring_scale_is_cleared_at_session_end():
    """(7) Review b2 #11: the last LIVE score scale (`TrackingScoringScale`, a UserDefaults key
    with no user id in it) is device-global state beside the Tracking snapshot, so the session
    end clears it with the snapshot, synchronously (auth.md §7). It names no account, but the
    rule has no exceptions: every device-global store goes through the one funnel."""
    discard = _block(_code(_APP_STATE), _DISCARD)
    assert "LearnIdentityEpoch.bump()" in discard, "not discardDataForEndedSession — re-derive"
    call = re.search(r"^\s*TrackingScoringScale\.clearForEndedSession\(\)\s*$", discard, re.M)
    assert call, (
        "discardDataForEndedSession no longer clears the stored tracking score scale")
    assert not re.search(r"\bTask\s*\{[^{}]*TrackingScoringScale", discard), (
        "the stored tracking score scale clear is deferred into a Task — it must be synchronous")
    scale = _block(_code(_TRACKING_SNAPSHOT), "nonisolated enum TrackingScoringScale {")
    clear = _block(scale, "static func clearForEndedSession(defaults: UserDefaults = .standard) {")
    assert "defaults.removeObject(forKey: defaultsKey)" in clear, (
        "TrackingScoringScale.clearForEndedSession no longer removes the stored scale")
    assert "await" not in clear and "Task" not in clear, (
        "the stored tracking score scale clear is deferred into a Task — it must be synchronous")


_AUDIO_MANAGER = _IOS / "Services" / "AudioManager.swift"


def test_the_narration_resume_points_are_cleared_at_session_end():
    """(7) Books deep check 2026-12-21: where each book and article narration was left
    (`audio.resumePoints`, a UserDefaults map keyed by book order or article slug, no user id) is
    listening data, so the session end clears it, synchronously. AFTER the entitlement lock: its
    synchronous `stop()` saves the place one last time, and a clear before it would be undone."""
    discard = _block(_code(_APP_STATE), _DISCARD)
    assert "LearnIdentityEpoch.bump()" in discard, "not discardDataForEndedSession — re-derive"
    call = re.search(r"^\s*AudioManager\.shared\.clearResumePointsForEndedSession\(\)\s*$", discard, re.M)
    assert call, "discardDataForEndedSession no longer clears the narration resume points"
    assert not re.search(r"\bTask\s*\{[^{}]*clearResumePointsForEndedSession", discard), (
        "the narration resume points clear is deferred into a Task — it must be synchronous")
    lock = discard.find("LearnAudioEntitlement.shared.lockForEndedSession()")
    assert 0 <= lock < call.start(), (
        "the narration resume points are cleared before the player's stop saves one back")
    clear = _block(_code(_AUDIO_MANAGER), "func clearResumePointsForEndedSession() {")
    assert "resumePoints = [:]" in clear and (
        "UserDefaults.standard.removeObject(forKey: Self.resumePointsKey)" in clear), (
        "AudioManager.clearResumePointsForEndedSession no longer removes the stored resume points")


def test_transient_launch_failure_disarms_the_client_token():
    """The UI renders a guest; the wire identity must agree, or writes land on the real account."""
    src = _read("Core/State/AppState.swift")
    # `restoreAuthState()` became `performRestore(trigger:)` when restore stopped being a
    # once-per-launch call and became re-runnable (foreground / network-restore / backoff).
    # The invariant under test is unchanged.
    restore = src[src.index("private func performRestore("):]
    restore = _strip_swift_comments(restore[: restore.index("\n    /// Fetch")])
    # Code only, both disarm forms: the restoring window disarms synchronously since 2026-12-24
    # (`disarmAuthToken()`), and a comment naming `setAuthToken(nil)` was then enough to pass.
    disarms = restore.count("apiClient.setAuthToken(nil)") + restore.count("apiClient.disarmAuthToken()")
    assert disarms >= 2, (
        "a transient profile-fetch failure still leaves the Bearer token armed while the app "
        "presents the signed-out UI"
    )
    # And it must now RETRY rather than strand the session for the rest of the run — the
    # original complaint: a valid stored credential sitting unused for a whole app run.
    assert "scheduleRestoreBackoff()" in restore, (
        "a transient failure no longer schedules a retry, so a token-holding user is stranded "
        "as a guest until the next cold launch"
    )


# ---------------------------------------------------------------------------
# 5. Mutations — each (5) guard must go red on the regression it names, with its message
# ---------------------------------------------------------------------------

_I8 = " " * 8
_I12 = " " * 12
_I16 = " " * 16
# AppState.signOut
_A_BLOCK = (f"{_I8}if let authService {{\n"
            f"{_I12}let handoff = authService.beginSignOut()\n"
            f"{_I12}Task {{ await authService.finishSignOut(handoff) }}\n"
            f"{_I8}}}\n")
# AuthService
_B_HEAD = "    func beginSignOut() -> SignOutHandoff {\n"
_B_EPOCH = f"{_B_HEAD}{_I8}sessionEpoch += 1\n"
_B_CLEAR = f"{_I8}clearToken()\n"
_B_DISARM = f"{_I8}let endedToken = apiClient.disarmAuthToken()\n"
_B_RETURN = "return SignOutHandoff(endedToken: endedToken, epoch: sessionEpoch, endedRefreshToken: endedRefreshToken, endedByServer: endedByServer)"
_B_READ_REFRESH = f"{_I8}let endedRefreshToken = refreshTokenMirror\n"
_F_TAKE = "} else if let endedToken = handoff.endedToken {\n"
_F_SKIP = f"{_I8}if handoff.endedByServer {{\n"
_F_DETACH = f"{_I12}await PushNotificationManager.shared.unregisterCurrentDevice(authenticatedAs: endedToken)\n"
_F_LOGOUT = f"{_I16}try await apiClient.requestAuthenticated(as: endedToken, endpoint: .signOut(refreshToken: handoff.endedRefreshToken))\n"
_F_GUARD = f"{_I8}guard handoff.epoch == sessionEpoch else {{ return }}\n"
_F_BACKSTOP = f"{_F_GUARD}{_I8}await apiClient.setAuthToken(nil)\n"
# APIClient
_C_DISARM_HEAD = "    nonisolated func disarmAuthToken() -> String? {\n"
_C_DISARM_CLEAR = f"{_I12}token = nil\n"
_C_PROP = ("    private var authToken: String? {\n"
           f"{_I8}get {{ armedToken.withLock {{ $0 }} }}\n"
           f"{_I8}set {{ armedToken.withLock {{ $0 = newValue }} }}\n"
           "    }\n")
_C_SETTER = f"{_I8}self.authToken = token\n"
_C_SEND_BUILD = f"{_I8}let request = try buildRequest(for: endpoint, credential: .explicit(token))\n"
_C_EXPLICIT_ARM = f"{_I12}bearer = token.isEmpty ? nil : token\n"
# PushNotificationManager / AccountRepository
_P_CALL = "repository.unregisterDevice(token: token, authenticatedAs: sessionToken)"
_R_CALL = (f"try await apiClient.requestAuthenticated(\n{_I12}as: sessionToken,\n"
           f"{_I12}endpoint: .unregisterDevice(token: token),\n")

_T_APP = test_app_signout_disarms_synchronously_before_the_identity_moves
_T_BEGIN = test_begin_signout_is_synchronous_and_disarms_the_client
_T_DISARM = test_disarm_swaps_the_token_out_synchronously
_T_SLOT = test_the_token_lives_behind_one_lock_only_the_accessors_and_disarm_touch
_T_ONE_ARM = test_the_synchronous_arm_has_one_caller_the_restore_in_its_generation_turn
_T_REARM = test_finish_signout_never_rearms_the_client_or_uses_an_armed_transport
_T_EXPLICIT = test_finish_signout_sends_the_detach_and_logout_with_the_ended_token
_T_TRANSPORT = test_the_explicit_token_transport_never_touches_the_shared_session
_T_BACKSTOP = test_finish_signout_keeps_the_rearm_backstop
_T_KEYCHAIN = test_keychain_is_cleared_before_the_awaited_logout_call
_T_GRANT_MARKER = test_the_widget_grant_marker_goes_first_at_session_end
_T_TICKER_SNAPSHOT = test_the_ticker_detail_snapshot_is_cleared_at_session_end
_T_SCORING_SCALE = test_the_tracking_scoring_scale_is_cleared_at_session_end
_T_RESUME_POINTS = test_the_narration_resume_points_are_cleared_at_session_end
_W_MARKER = f"{_I8}let endedGrantFingerprint = WidgetHoldingsGrant.removeMarker()\n"
_W_SLOTS = f"{_I8}WidgetSnapshotStore.clearAll()\n"

# (name, file, ((old, new), ...), guard, message the guard must fail with)
_MUTATIONS = [
    # The reported shape: the whole sign-out deferred into a Task, behind the identity change.
    ("begin-inside-task", _APP_STATE,
     ((_A_BLOCK, f"{_I8}Task {{ [authService] in\n{_I12}guard let authService else {{ return }}\n"
                 f"{_I12}let handoff = authService.beginSignOut()\n"
                 f"{_I12}await authService.finishSignOut(handoff)\n{_I8}}}\n"),),
     _T_APP, "AppState.signOut reaches `Task` before `beginSignOut()`"),
    ("identity-before-begin", _APP_STATE, ((_A_BLOCK, f"{_I8}invalidateIdentity(nil)\n{_A_BLOCK}"),),
     _T_APP, "AppState.signOut reaches `invalidateIdentity(` before `beginSignOut()`"),
    ("status-before-begin", _APP_STATE, ((_A_BLOCK, f"{_I8}auth.status = .unauthenticated\n{_A_BLOCK}"),),
     _T_APP, "AppState.signOut reaches `auth.status` before `beginSignOut()`"),
    ("no-begin", _APP_STATE,
     ((f"{_I12}let handoff = authService.beginSignOut()\n",
       f"{_I12}let handoff = AuthService.SignOutHandoff(endedToken: nil, epoch: 0)\n"),),
     _T_APP, "AppState.signOut no longer disarms synchronously"),
    ("handoff-dropped", _APP_STATE,
     ((f"{_I12}Task {{ await authService.finishSignOut(handoff) }}\n", f"{_I12}_ = handoff\n"),),
     _T_APP, "AppState.signOut no longer hands the sign-out handoff to finishSignOut"),
    ("begin-becomes-async", _AUTH_SERVICE,
     ((_B_HEAD, "    func beginSignOut() async -> SignOutHandoff {\n"),
      (_B_DISARM, f"{_I8}let endedToken = await apiClient.currentAuthToken()\n")),
     _T_BEGIN, "AuthService.beginSignOut is gone or became async"),
    ("begin-suspends", _AUTH_SERVICE, ((_B_DISARM, f"{_I8}await Task.yield()\n{_B_DISARM}"),),
     _T_BEGIN, "AuthService.beginSignOut uses `await`"),
    ("begin-epoch-not-bumped", _AUTH_SERVICE, ((_B_EPOCH, _B_HEAD),),
     _T_BEGIN, "AuthService.beginSignOut no longer ends the session epoch"),
    ("begin-skips-disarm", _AUTH_SERVICE, ((_B_DISARM, f"{_I8}let endedToken: String? = nil\n"),),
     _T_BEGIN, "AuthService.beginSignOut no longer disarms the client"),
    ("begin-drops-the-token", _AUTH_SERVICE,
     ((_B_RETURN, "return SignOutHandoff(endedToken: nil, epoch: sessionEpoch)"),),
     _T_BEGIN, "no longer hands the ended token and the epoch to finishSignOut"),
    ("refresh-read-after-clear", _AUTH_SERVICE,
     ((_B_READ_REFRESH, ""), (_B_CLEAR, f"{_B_CLEAR}{_B_READ_REFRESH}")),
     _T_BEGIN, "reads the refresh token after the Keychain clear"),
    ("refresh-not-handed-off", _AUTH_SERVICE,
     ((_B_RETURN, "return SignOutHandoff(endedToken: endedToken, epoch: sessionEpoch, endedRefreshToken: nil, endedByServer: endedByServer)"),),
     _T_BEGIN, "no longer hands the session's refresh token to finishSignOut"),
    ("disarm-not-nonisolated", _CLIENT, ((_C_DISARM_HEAD, "    func disarmAuthToken() -> String? {\n"),),
     _T_DISARM, "APIClient.disarmAuthToken is no longer nonisolated and synchronous"),
    ("disarm-keeps-token", _CLIENT, ((_C_DISARM_CLEAR, f"{_I12}token = endedToken\n"),),
     _T_DISARM, "no longer swaps the token out under the lock"),
    ("token-off-the-lock", _CLIENT, ((_C_PROP, "    private var authToken: String?\n"),),
     _T_SLOT, "authToken is no longer kept behind the armedToken lock"),
    ("second-slot-writer", _CLIENT, ((_C_SETTER, f"{_I8}armedToken.withLock {{ $0 = token }}\n"),),
     _T_SLOT, "armedToken is touched outside the authToken accessors, disarmAuthToken, armAuthToken, isArmed and handleUnrecoverableAuthFailure"),
    # Review 2026-12-24: the two synchronous helpers do only their one thing, and the arm keeps
    # its one caller, in the generation check's turn.
    ("arm-keeps-an-older-token", _CLIENT,
     ((f"{_I8}armedToken.withLock {{ $0 = token }}\n", f"{_I8}armedToken.withLock {{ $0 = $0 ?? token }}\n"),),
     _T_SLOT, "APIClient.armAuthToken does more than store the token it is handed"),
    # Review 2026-12-24 #3 (F2): the dead path clears only the token the refused request carried.
    ("dead-path-clears-any-token", _CLIENT,
     ((f"{_I12}guard current == carried || Self.isSameSession(current, carried) else {{ return false }}\n", ""),),
     _T_SLOT, "no longer clears only the token the refused request carried"),
    # Review 2026-12-25 #4, A1: a rotation of the refused request's own session is that session.
    ("dead-path-ignores-a-rotation", _CLIENT,
     ((f"{_I12}guard current == carried || Self.isSameSession(current, carried) else {{ return false }}\n",
       f"{_I12}guard current == carried else {{ return false }}\n"),),
     _T_SLOT, "no longer clears only the token the refused request carried"),
    ("dead-path-second-lock-use", _CLIENT,
     ((f"{_I8}await authFailureHandler?(.credentialRejected)\n",
       f"{_I8}await authFailureHandler?(.credentialRejected)\n{_I8}armedToken.withLock {{ $0 = nil }}\n"),),
     _T_SLOT, "no longer clears only the token the refused request carried"),
    ("is-armed-clears", _CLIENT,
     ((f"{_I8}armedToken.withLock {{ $0 != nil }}\n",
       f"{_I8}armedToken.withLock {{ token in defer {{ token = nil }}; return token != nil }}\n"),),
     _T_SLOT, "APIClient.isArmed does more than read whether a token is armed"),
    ("second-sync-arm-caller", _APP_STATE,
     ((f"{_I8}_ = apiClient.disarmAuthToken()\n{_I8}noteCredentialDisarmed()\n{_I8}didWriteAsGuestWhileRestoring = true\n"
       f"{_I8}auth.status = .restoring\n",
       f"{_I8}_ = apiClient.disarmAuthToken()\n{_I8}noteCredentialDisarmed()\n{_I8}didWriteAsGuestWhileRestoring = true\n"
       f"{_I8}auth.status = .restoring\n{_I8}if let token = authService.loadStoredTokenSync() {{ apiClient.armAuthToken(token) }}\n"),),
     _T_ONE_ARM, "APIClient.armAuthToken is called from ['AppState.swift', 'AppState.swift']"),
    ("sync-arm-moved-out-of-restore", _APP_STATE,
     ((f"{_I8}apiClient.armAuthToken(token)\n", f"{_I8}await apiClient.setAuthToken(token)\n"),
      (f"{_I8}_ = apiClient.disarmAuthToken()\n{_I8}noteCredentialDisarmed()\n{_I8}didWriteAsGuestWhileRestoring = true\n"
       f"{_I8}auth.status = .restoring\n",
       f"{_I8}_ = apiClient.disarmAuthToken()\n{_I8}noteCredentialDisarmed()\n{_I8}didWriteAsGuestWhileRestoring = true\n"
       f"{_I8}auth.status = .restoring\n{_I8}if let token = authService.loadStoredTokenSync() {{ apiClient.armAuthToken(token) }}\n")),
     _T_ONE_ARM, "APIClient.armAuthToken is called outside AppState.performRestore"),
    ("sync-arm-after-an-await", _APP_STATE,
     ((f"{_I8}apiClient.armAuthToken(token)\n", f"{_I8}await Task.yield()\n{_I8}apiClient.armAuthToken(token)\n"),),
     _T_ONE_ARM, "an await sits between performRestore's generation check and its synchronous arm"),
    ("rearm-to-send-logout", _AUTH_SERVICE,
     ((_F_LOGOUT, f"{_I16}await apiClient.setAuthToken(endedToken)\n{_F_LOGOUT}"),),
     _T_REARM, "AuthService.finishSignOut re-arms the client"),
    ("logout-through-armed-transport", _AUTH_SERVICE,
     ((_F_LOGOUT, f"{_I16}try await apiClient.request(endpoint: .signOut)\n"),),
     _T_REARM, "AuthService.finishSignOut sends through an armed transport"),
    ("finish-ignores-the-handoff", _AUTH_SERVICE,
     ((_F_TAKE, f"{_I8}if let endedToken = await apiClient.currentAuthToken() {{\n"),),
     _T_EXPLICIT, "AuthService.finishSignOut no longer takes the ended token from the handoff"),
    ("detach-without-ended-token", _AUTH_SERVICE,
     ((_F_DETACH, f"{_I12}await PushNotificationManager.shared.unregisterCurrentDevice(authenticatedAs: \"\")\n"),),
     _T_EXPLICIT, "sign-out no longer detaches the APNs token with the ended session's token"),
    ("logout-dropped", _AUTH_SERVICE, ((_F_LOGOUT, f"{_I16}_ = endedToken\n"),),
     _T_EXPLICIT, "sign-out no longer sends POST /auth/logout with the ended session's token"),
    ("logout-without-refresh-token", _AUTH_SERVICE,
     ((_F_LOGOUT, f"{_I16}try await apiClient.requestAuthenticated(as: endedToken, endpoint: .signOut(refreshToken: nil))\n"),),
     _T_EXPLICIT, "sign-out no longer sends the session's refresh token"),
    ("server-ended-not-skipped", _AUTH_SERVICE, ((_F_SKIP, f"{_I8}if false {{\n"),),
     _T_EXPLICIT, "sign-out no longer skips the detach and the logout after a server-side sign-out-all"),
    ("push-drops-the-token", _PUSH,
     ((_P_CALL, "repository.unregisterDevice(token: token, authenticatedAs: \"\")"),),
     _T_EXPLICIT, "no longer hands the ended session's token to the repository"),
    ("repo-through-armed-client", _REPO_SWIFT,
     ((_R_CALL, f"try await apiClient.request(\n{_I12}endpoint: .unregisterDevice(token: token),\n"),),
     _T_EXPLICIT, "AccountRepository.unregisterDevice no longer sends the DELETE with the explicit token"),
    ("explicit-transport-preflights", _CLIENT,
     ((_C_SEND_BUILD, f"{_I8}await refreshArmedTokenIfExpired(for: endpoint)\n{_C_SEND_BUILD}"),),
     _T_TRANSPORT, "runs the pre-flight refresh"),
    ("explicit-transport-ends-session-on-401", _CLIENT,
     ((_C_SEND_BUILD, f"{_C_SEND_BUILD}{_I8}_ = await handleUnrecoverableAuthFailure(.unauthorized, endpoint: endpoint)\n"),),
     _T_TRANSPORT, "ends the armed session for a credential that is no longer the session's"),
    ("explicit-falls-back-to-armed", _CLIENT,
     ((_C_EXPLICIT_ARM, f"{_I12}bearer = token.isEmpty ? authToken : token\n"),),
     _T_TRANSPORT, "falls back to the armed token"),
    ("backstop-removed", _AUTH_SERVICE, ((_F_BACKSTOP, ""),),
     _T_BACKSTOP, "sign-out lost its trailing epoch-guarded setAuthToken(nil) backstop"),
    ("backstop-unguarded", _AUTH_SERVICE, ((_F_GUARD, ""),),
     _T_BACKSTOP, "sign-out lost its trailing epoch-guarded setAuthToken(nil) backstop"),
    ("keychain-after-logout", _AUTH_SERVICE,
     ((_B_CLEAR, ""), (_F_BACKSTOP, f"{_I8}clearToken()\n{_F_BACKSTOP}")),
     _T_KEYCHAIN, "the durable token clear still sits after the network round-trip"),
    ("grant-marker-after-slots", _WIDGET, ((_W_MARKER, ""), (_W_SLOTS, f"{_W_SLOTS}{_W_MARKER}")),
     _T_GRANT_MARKER, "is not removed right after the session epoch bump"),
    ("grant-marker-kept", _WIDGET, ((_W_MARKER, f"{_I8}let endedGrantFingerprint: String? = nil\n"),),
     _T_GRANT_MARKER, "clearForEndedSession no longer removes the Holdings grant marker"),
    ("grant-marker-deferred", _WIDGET,
     ((_W_MARKER, f"{_I8}let endedGrantFingerprint: String? = nil\n{_I8}Task {{ WidgetHoldingsGrant.removeMarker() }}\n"),),
     _T_GRANT_MARKER, "is not removed right after the session epoch bump"),
    ("ticker-snapshot-not-cleared", _APP_STATE,
     ((f"{_I8}TickerDetailSnapshotStore.shared.clearForEndedSession()\n", ""),),
     _T_TICKER_SNAPSHOT, "no longer clears the ticker detail snapshot"),
    ("ticker-snapshot-deferred", _APP_STATE,
     ((f"{_I8}TickerDetailSnapshotStore.shared.clearForEndedSession()\n",
       f"{_I8}Task {{ TickerDetailSnapshotStore.shared.clearForEndedSession() }}\n"),),
     _T_TICKER_SNAPSHOT, "no longer clears the ticker detail snapshot"),
    ("ticker-snapshot-keeps-owner", _TICKER_SNAPSHOT_STORE,
     ((f"{_I8}boundOwner = nil\n{_I8}dropPending()\n", f"{_I8}dropPending()\n"),),
     _T_TICKER_SNAPSHOT, "keeps the ended account bound"),
    ("ticker-snapshot-keeps-files", _TICKER_SNAPSHOT_STORE,
     ((f"{_I8}dropPending()\n{_I8}enqueueDeleteAll()\n{_I8}tickerSnapshotLog.info(\"ticker-detail-snapshot: cleared",
       f"{_I8}dropPending()\n{_I8}tickerSnapshotLog.info(\"ticker-detail-snapshot: cleared"),),
     _T_TICKER_SNAPSHOT, "no longer deletes the files"),
    ("scoring-scale-not-cleared", _APP_STATE,
     ((f"{_I8}TrackingScoringScale.clearForEndedSession()\n", ""),),
     _T_SCORING_SCALE, "no longer clears the stored tracking score scale"),
    ("scoring-scale-deferred", _APP_STATE,
     ((f"{_I8}TrackingScoringScale.clearForEndedSession()\n",
       f"{_I8}Task {{ TrackingScoringScale.clearForEndedSession() }}\n"),),
     _T_SCORING_SCALE, "no longer clears the stored tracking score scale"),
    ("scoring-scale-clear-keeps-value", _TRACKING_SNAPSHOT,
     (("    static func clearForEndedSession(defaults: UserDefaults = .standard) {\n"
       "        defaults.removeObject(forKey: defaultsKey)\n",
       "    static func clearForEndedSession(defaults: UserDefaults = .standard) {\n"
       "        _ = defaults\n"),),
     _T_SCORING_SCALE, "no longer removes the stored scale"),
    ("resume-points-not-cleared", _APP_STATE,
     ((f"{_I8}AudioManager.shared.clearResumePointsForEndedSession()\n", ""),),
     _T_RESUME_POINTS, "no longer clears the narration resume points"),
    ("resume-points-deferred", _APP_STATE,
     ((f"{_I8}AudioManager.shared.clearResumePointsForEndedSession()\n",
       f"{_I8}Task {{ AudioManager.shared.clearResumePointsForEndedSession() }}\n"),),
     _T_RESUME_POINTS, "no longer clears the narration resume points"),
    ("resume-points-before-the-stop", _APP_STATE,
     ((f"{_I8}AudioManager.shared.clearResumePointsForEndedSession()\n", ""),
      (f"{_I8}LearnAudioEntitlement.shared.lockForEndedSession()\n",
       f"{_I8}AudioManager.shared.clearResumePointsForEndedSession()\n"
       f"{_I8}LearnAudioEntitlement.shared.lockForEndedSession()\n")),
     _T_RESUME_POINTS, "cleared before the player's stop saves one back"),
    ("resume-points-clear-keeps-value", _AUDIO_MANAGER,
     (("        UserDefaults.standard.removeObject(forKey: Self.resumePointsKey)\n", ""),),
     _T_RESUME_POINTS, "no longer removes the stored resume points"),
]


@pytest.mark.parametrize("name,path,edits,guard,message", _MUTATIONS, ids=[m[0] for m in _MUTATIONS])
def test_each_mutation_is_killed(monkeypatch, name, path, edits, guard, message):
    """Patched in memory only — other sessions read these Swift files concurrently."""
    real_read_text = pathlib.Path.read_text
    original = real_read_text(path, encoding="utf-8")
    mutated = original
    for old, new in edits:
        assert mutated.count(old) == 1, (
            f"{name}: mutation anchor {old[:70]!r} occurs {mutated.count(old)}x in {path.name} — "
            "re-derive this mutation against the new source rather than deleting it")
        mutated = mutated.replace(old, new, 1)
    assert mutated != original

    def fake_read_text(self, *args, **kwargs):
        if pathlib.Path(self) == path:
            return mutated
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", fake_read_text)
    with pytest.raises(AssertionError, match=re.escape(message)):
        guard()


def test_the_mutation_table_covers_every_signout_guard():
    covered = {m[3] for m in _MUTATIONS}
    for guard in (_T_APP, _T_BEGIN, _T_DISARM, _T_SLOT, _T_ONE_ARM, _T_REARM, _T_EXPLICIT, _T_TRANSPORT,
                  _T_BACKSTOP, _T_KEYCHAIN, _T_GRANT_MARKER, _T_TICKER_SNAPSHOT, _T_SCORING_SCALE,
                  _T_RESUME_POINTS):
        assert guard in covered, f"{guard.__name__} has no mutation in _MUTATIONS"


def test_comment_stripping_is_load_bearing_for_the_signout_scan():
    """The sign-out comments describe the OLD order in prose (`await apiClient.request(.signOut)`
    before the Keychain clear); an unstripped scan would read them as code."""
    raw = _AUTH_SERVICE.read_text(encoding="utf-8")
    raw_body = raw[raw.index(_BEGIN):]
    raw_body = raw_body[: raw_body.index("\n    }\n")]
    assert "apiClient.request(.signOut)" in raw_body, (
        "the sign-out comment no longer quotes the old call — fine, but this anti-vacuity probe "
        "then needs a new raw sample")
    assert "apiClient.request(.signOut)" not in _begin()
