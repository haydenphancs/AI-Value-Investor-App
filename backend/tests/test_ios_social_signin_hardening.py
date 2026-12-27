"""The iOS half of the Apple / Google sign-in hardening (sign-in audit, 2026-11-26).

There is no XCTest target, so these are SOURCE SCANS over the Swift tree (testing.md §3):
comments stripped, every check brace-bound to its declaration, and every guard mutation-tested
by `test_each_mutation_is_killed` (the Swift files are patched IN MEMORY — other sessions read
them concurrently).

What is pinned, each against the regression that would reopen it:

  SOC-07 Google nonce — native Google sign-in gives GIDSignIn the SHA-256 HEX of a fresh raw
         nonce and sends the RAW value to `/auth/oauth`. GoTrue hashes what it is sent and
         compares it with the ID token's claim, which GIDSignIn copies from what IT was given:
         raw-to-Google or hash-to-backend fails the moment "Skip nonce check" goes OFF.
  SOC-04 Apple revocation — the authorization code travels from the Apple credential through
         AppState and AuthService into the `/auth/oauth` body (`authorization_code`), for Apple
         only. The session's Apple ID is recorded as an ACCOUNT LINK on an Apple sign-in, cleared
         on every other sign-in and with the session tokens, and honoured only for the account
         signed in now. `getCredentialState` is asked on foreground, on iOS's revocation
         notification and when a session is established; only `.revoked` signs out, through
         `signOut()` (auth.md §8), and only if nothing moved the session while Apple answered.
         GoogleSignIn is signed out on every sign-out and DISCONNECTED (grant revoked) after an
         account deletion — disconnect before the sign-out, from both deletion screens. An
         OVERTAKEN sign-in ends GoogleSignIn's session only while it holds that sign-in's
         handshake (review 2026-12-25 #4, A6); a sign-in that adopts a session ends one it did
         not make, and so does a Google "confirm it's you" the server refused as ANOTHER
         account's (review 2026-12-25 #6).
  SOC-05 Apple's first-time name — kept in the Keychain from the moment Apple hands it over,
         resent until an `/auth/oauth` succeeds (only for the same Apple ID), cleared after that
         success and when a session ends; capped at the backend's 64-scalar limit, because a
         longer name 422'd the whole sign-in.
"""

from __future__ import annotations

import ast
import pathlib
import re
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend" / "ios" / "ios"
_SOCIAL = _IOS / "Core/Services/SocialSignInService.swift"
_STORE = _IOS / "Core/Services/AppleSignInStore.swift"
_AUTH = _IOS / "Core/Services/AuthService.swift"
_APP = _IOS / "Core/State/AppState.swift"
_ENDPOINT = _IOS / "Core/Services/APIEndpoint.swift"
_CLIENT = _IOS / "Core/Services/APIClient.swift"
_SETTINGS = _IOS / "Views/Screens/AppSettingsView.swift"
_PROFILE_VM = _IOS / "ViewModels/ProfileViewModel.swift"
_USER_SCHEMA = _REPO / "backend" / "app" / "schemas" / "user.py"
_CONFIRM_VM = _IOS / "ViewModels/ConfirmIdentityViewModel.swift"
_AUTH_ROUTES = _REPO / "backend" / "app" / "api" / "v1" / "endpoints" / "auth.py"

_GOOGLE_NATIVE = "fileprivate func signInWithGoogleNative(clientID: String) async throws -> SocialSignInResult"
_APPLE_HANDLE = "func handleAppleCompletion("
_END_GOOGLE = "static func endGoogleSessionNative()"
_DISCONNECT_GOOGLE = "static func disconnectGoogleGrantNative()"
_AUTH_PROVIDER = "func signInWithProvider("
_AUTH_SIGN_IN = "func signIn(email: String, password: String) async throws -> UserProfile"
_AUTH_CONFIRM = "func confirmEmail(email: String, code: String, password: String) async throws -> UserProfile"
_AUTH_SIGN_UP = "func signUp("
_AUTH_EXCHANGE = "func exchangeSupabaseSession(accessToken supabaseToken: String) async throws -> UserProfile"
_AUTH_CLEAR = "func clearToken(endProviderSessions: Bool = true)"
_AUTH_UNDO = "private func undoIfSuperseded(_ attempt: UInt64?, epoch: Int) throws"
_AUTH_ENSURE = "private func ensureNotSuperseded(_ attempt: UInt64?) throws"
_SOCIAL_NOTE = "static func noteGoogleSession(attempt: UInt64?)"
_SOCIAL_OWNS = "static func ownsGoogleSession(_ attempt: UInt64?) -> Bool"
_AUTH_DISCARD = "func discardAdoptedSession(epoch: Int, endProviderSessions: Bool = true) -> Bool"
_AUTH_FINISH = "func finishSignOut(_ handoff: SignOutHandoff) async"
_AUTH_RECORD = "private func recordAppleIdentity(_ appleUserID: String?, accountId: String?)"
_APP_SOCIAL = "func completeSocialSignIn(_ result: SocialSignInResult) async throws"
_APP_CHECK = "func checkAppleCredentialState(trigger: String) async"
_APP_CONFIGURE = "func configure(apiClient: APIClient, authService: AuthService)"
_APP_ESTABLISH = "private func establishAuthenticatedSession(userId: String) async"
_APP_AFTER_DELETE = "func signOutAfterAccountDeletion()"
_APP_DISCARD = "private func discardDataForEndedSession()"
_STORE_NAME = "static func nameForSignIn("
_STORE_LINKED = "static func appleUserID(linkedTo accountId: String, keychain: KeychainService = .shared) -> String?"
_STORE_NORMALISE = "static func normalisedName(_ raw: String?) -> String?"
_ENDPOINT_BODY_CASE = "case .oauthSignIn(let provider, let idToken, let nonce, let displayName, let authorizationCode):"
_ENDPOINT_STRUCT = "nonisolated struct OAuthSignInRequest: Encodable, Sendable"
# Since migration 214 (server-side sessions) deletion takes the re-authentication proof.
_SETTINGS_DELETE = "private func deleteAccount(reauthToken: String) {"
_VM_DELETE = "func deleteAccount() {"
_VM_CONFIRM_GOOGLE = "func confirmWithGoogle() async -> String?"
_VM_CONFIRM = "private func confirm(_ body: ReauthenticateRequestBody, provider: String) async -> String?"


# ── Scanning helpers (no shared conftest — testing.md) ────────────────────────────────

def _strip_swift_comments(src: str) -> str:
    """Drop block comments, whole-line `//` comments and trailing `//` tails (a tail needs
    leading whitespace, so a `https://` literal survives). Load-bearing: the comments beside
    these fixes name `signOut()`, `nonce`, `clearToken` and `.notFound` while explaining them."""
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


def _block(src: str, header: str) -> str:
    """The brace-balanced body after the ONLY occurrence of `header`."""
    assert src.count(header) == 1, f"expected exactly one `{header}`, found {src.count(header)}"
    start = src.index("{", src.index(header) + len(header) - 1)
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start: i + 1]
    raise AssertionError(f"unbalanced braces after `{header}`")


def _in_order(body: str, steps: tuple[str, ...]) -> bool:
    at = [body.find(s) for s in steps]
    return all(i != -1 for i in at) and at == sorted(at)


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s)


# ── SOC-07: the Google nonce ─────────────────────────────────────────────────────────

def _t_google_nonce() -> None:
    body = _squash(_block(_code(_SOCIAL), _GOOGLE_NATIVE))
    assert "GIDSignIn.sharedInstance.signIn(" in body, (
        "not the native Google sign-in — this scan is bound to the wrong declaration")
    assert "let rawNonce = Self.randomNonceString()" in body, (
        "native Google sign-in no longer generates a fresh raw nonce per attempt")
    call = body[body.index("GIDSignIn.sharedInstance.signIn("):]
    call = call[: call.index(")", call.index("nonce:")) + 1] if "nonce:" in call else call[:200]
    assert "nonce: Self.sha256(rawNonce)" in call, (
        "Google is no longer given the SHA-256 of the raw nonce — GIDSignIn puts what it is given "
        "into the ID token's claim, and GoTrue compares that claim with sha256(raw)")
    ret = body[body.index('.identityToken( provider: "google"'):]
    ret = ret[: ret.index(")") + 1]
    assert "nonce: rawNonce," in ret, (
        "native Google sign-in no longer sends the RAW nonce to the backend (hash to Google, raw "
        "to /auth/oauth)")
    assert "sha256" not in ret and "nonce: nil" not in ret, (
        "native Google sign-in sends the backend a hashed or no nonce")


def test_google_gets_the_hash_and_the_backend_gets_the_raw_nonce():
    _t_google_nonce()


# ── SOC-04: the Apple authorization code reaches /auth/oauth ─────────────────────────

def _t_apple_code() -> None:
    handle = _squash(_block(_code(_SOCIAL), _APPLE_HANDLE))
    assert "credential.authorizationCode" in handle, (
        "handleAppleCompletion no longer reads Apple's authorization code")
    assert "authorizationCode: authorizationCode," in handle and "appleUserID: credential.user" in handle, (
        "handleAppleCompletion no longer returns the authorization code and Apple user id")
    social = _squash(_block(_code(_APP), _APP_SOCIAL))
    assert "authorizationCode: authorizationCode, appleUserID: appleUserID" in social, (
        "completeSocialSignIn no longer passes the authorization code and Apple user id to AuthService")
    provider = _squash(_block(_code(_AUTH), _AUTH_PROVIDER))
    assert "authorizationCode: isApple ? authorizationCode : nil" in provider, (
        "signInWithProvider no longer sends the authorization code for Apple only")
    endpoint = _code(_ENDPOINT)
    at = endpoint.index(_ENDPOINT_BODY_CASE)
    case_body = _squash(endpoint[at: endpoint.index(")", endpoint.index("OAuthSignInRequest(", at)) + 1])
    assert "authorizationCode: authorizationCode" in case_body, (
        "the oauthSignIn body no longer carries the authorization code")
    assert "let authorizationCode: String?" in _block(endpoint, _ENDPOINT_STRUCT), (
        "OAuthSignInRequest lost its optional authorizationCode (→ authorization_code)")


def test_the_apple_authorization_code_reaches_the_oauth_body():
    _t_apple_code()


def test_the_wire_name_matches_the_backend_schema():
    """`APIClient` encodes with `.convertToSnakeCase`: `authorizationCode` → `authorization_code`,
    which must be the Pydantic field, or the backend silently ignores it (extra keys are allowed)."""
    from app.schemas.auth import OAuthSignInRequest

    assert "authorization_code" in OAuthSignInRequest.model_fields
    snake = re.sub(r"(?<!^)(?=[A-Z])", "_", "authorizationCode").lower()
    assert snake == "authorization_code"
    assert not OAuthSignInRequest.model_fields["authorization_code"].is_required(), (
        "builds 1.0–1.03 send no code: the field must stay optional")


# ── SOC-04: the account link and the credential-state check ──────────────────────────

def _t_account_link() -> None:
    auth = _code(_AUTH)
    assert "AppleSignInStore.clearAccountLink(keychain: keychain)" in _block(auth, _AUTH_CLEAR), (
        "clearToken no longer drops the Apple account link with the session tokens")
    for header, expect in ((_AUTH_SIGN_IN, "recordAppleIdentity(nil,"),
                           (_AUTH_CONFIRM, "recordAppleIdentity(nil,"),
                           (_AUTH_SIGN_UP, "recordAppleIdentity(nil,"),
                           (_AUTH_EXCHANGE, "recordAppleIdentity(nil,"),
                           (_AUTH_PROVIDER, "recordAppleIdentity(isApple ? appleUserID : nil,")):
        body = _block(auth, header)
        assert _in_order(body, (expect, "saveTokens(")), (
            f"AuthService `{header}` no longer records the session's Apple identity before saving "
            f"its tokens (`{expect}` …) — a link from an earlier session could sign this one out")
    record = _block(auth, _AUTH_RECORD)
    assert "AppleSignInStore.clearAccountLink(keychain: keychain)" in record \
        and "AppleSignInStore.setAccountLink(" in record, "recordAppleIdentity no longer sets / clears the link"
    linked = _block(_code(_STORE), _STORE_LINKED)
    assert "link.accountId == accountId" in linked, (
        "the account link is honoured for an account it does not belong to")


def test_the_account_link_lives_exactly_as_long_as_its_apple_session():
    _t_account_link()


def _t_credential_check() -> None:
    app = _code(_APP)
    check = _block(app, _APP_CHECK)
    assert "guard auth.status == .authenticated" in check, (
        "the Apple credential check runs without a signed-in session")
    assert re.search(r"await\s+Task\.detached\([^)]*\)\s*\{\s*AppleSignInStore\.appleUserID\(linkedTo: accountId\)",
                     check), "the account link is no longer read OFF the main actor through Task.detached"
    ask = check.find("credentialState(forUserID: appleUserID)")
    guard = re.search(r"guard\s+generation\s*==\s*credentialGeneration,\s*auth\.status\s*==\s*\.authenticated,"
                      r"\s*user\.profile\?\.id\s*==\s*accountId\s+else\s*\{\s*return\s*\}", check)
    assert ask != -1 and guard and guard.start() > ask, (
        "the Apple credential check acts on Apple's answer without re-checking that the session did "
        "not move while Apple answered — it could sign out a NEWER session")
    revoked = check[check.index("case .revoked:"):]
    revoked = revoked[: revoked.index("case .", len("case .revoked:"))]
    assert "signOut()" in revoked, "a revoked Apple credential no longer signs the session out"
    assert "clearToken" not in revoked and "disarm" not in revoked, (
        "a revoked Apple credential ends the session around signOut() — auth.md §8 ordering")
    rest = check[check.index("case .revoked:") + len(revoked):]
    assert "signOut()" not in rest, (
        "the Apple credential check signs out on an answer other than .revoked (notFound / "
        "transferred / unknown) — the worse failure for an answer we cannot explain")
    configure = _squash(_block(app, _APP_CONFIGURE))
    for note, trigger in (("UIApplication.didBecomeActiveNotification", '"foreground"'),
                          ("ASAuthorizationAppleIDProvider.credentialRevokedNotification", '"revoked-notification"')):
        at = configure.find(note)
        assert at != -1 and f"checkAppleCredentialState(trigger: {trigger})" in configure[at: at + 300], (
            f"configure no longer re-checks the Apple credential on `{note}`")
    assert "checkAppleCredentialState(trigger:" in _block(app, _APP_ESTABLISH), (
        "a cold launch no longer checks the Apple credential once the session is established")


def test_a_revoked_apple_credential_signs_out_through_sign_out():
    _t_credential_check()


# ── SOC-04: GoogleSignIn ends with the session; deletion revokes its grant ───────────

def _provider_session_arguments() -> list[str]:
    """What every call passes as `endProviderSessions`, in comment-stripped code, over every Swift
    file of the app. The two declarations (`Bool = true`) and the discard's pass-through to
    `clearToken` choose nothing and are left out. Read through `Path.read_text`, so the mutation
    runner's patched read applies."""
    found: list[str] = []
    for path in sorted(_IOS.rglob("*.swift")):
        raw = path.read_text(encoding="utf-8")
        if "endProviderSessions" in raw:
            for value in re.findall(r"\bendProviderSessions: ([^,)\n]+)", _strip_swift_comments(raw)):
                if value.strip() not in ("Bool = true", "endProviderSessions"):
                    found.append(value.strip())
    return found


def _t_google_session_end() -> None:
    social = _code(_SOCIAL)
    assert "GIDSignIn.sharedInstance.signOut()" in _block(social, _END_GOOGLE)
    assert "GIDSignIn.sharedInstance.disconnect" in _block(social, _DISCONNECT_GOOGLE)
    finish = _block(_code(_AUTH), _AUTH_FINISH)
    assert _in_order(finish, ("SocialSignInService.endGoogleSession()", "if let endedToken")), (
        "finishSignOut no longer signs GoogleSignIn out (first, before the round trips a kill can cut)")
    # Review 2026-11-27: a session the SERVER ended (dead credential, undone adoption, the
    # fresh-install purge) reaches only clearToken, so the Google SDK must end there too —
    # by default (review 2026-12-24 #3, F5: only the undo of an overtaken sign-in opts out).
    assert f"{_AUTH_CLEAR} {{" in _code(_AUTH), "clearToken no longer signs GoogleSignIn out by default"
    assert "SocialSignInService.endGoogleSession()" in _block(_code(_AUTH), _AUTH_CLEAR), (
        "clearToken no longer signs GoogleSignIn out, so a server-ended session leaves it signed in")
    # Review 2026-12-24 #3, F5: ONLY the undo of an overtaken sign-in may keep GoogleSignIn's state
    # (a later Google sign-in may already hold it: `_t_google_handshake_owner`, review #4 A6); every
    # real session end still ends it.
    auth = _code(_AUTH)
    clear = _block(auth, _AUTH_CLEAR)
    assert re.search(r"\bif endProviderSessions \{ SocialSignInService\.endGoogleSession\(\) \}", clear), (
        "clearToken no longer signs GoogleSignIn out whenever a session really ends")
    # Review 2026-12-25 #4, C3: counted over EVERY Swift file of the app, not AuthService alone —
    # an opt-out added in AppState (its dead-credential end, say) passed the old count.
    args = _provider_session_arguments()
    assert all(a == "endsGoogle" for a in args), (
        f"calls pass {args} as `endProviderSessions` — only the undo of an overtaken sign-in may "
        "keep GoogleSignIn's state, by whether a later sign-in holds its handshake; every real "
        "session end must end it (SOC-04)")
    assert args == ["endsGoogle"] \
        and "discardAdoptedSession(epoch: epoch, endProviderSessions: endsGoogle)" in _block(auth, _AUTH_UNDO), (
        "the undo of an overtaken sign-in ends GoogleSignIn's state, which a newer Google sign-in may "
        "already hold — its grant then cannot be revoked at account deletion (SOC-04)")
    assert "self.clearToken(endProviderSessions: endProviderSessions)" in _block(auth, _AUTH_DISCARD), (
        "the undo of an overtaken sign-in ends GoogleSignIn's state, which a newer Google sign-in may "
        "already hold — its grant then cannot be revoked at account deletion (SOC-04)")
    after = _block(_code(_APP), _APP_AFTER_DELETE)
    assert _in_order(after, ("SocialSignInService.disconnectGoogleGrant()", "signOut()")), (
        "account deletion no longer disconnects Google BEFORE signing out — the sign-out clears "
        "the token the disconnect needs")
    for path, header, request in ((_SETTINGS, _SETTINGS_DELETE, "request(endpoint: .deleteAccount("),
                                  (_PROFILE_VM, _VM_DELETE, "request(endpoint: .deleteAccount(")):
        body = _block(_code(path), header)
        tail = body[body.index(request):]
        assert "signOutAfterAccountDeletion()" in tail and not re.search(r"\.signOut\(\)", tail), (
            f"{path.name} signs out after a deletion without revoking the Google grant")


def test_google_sign_in_ends_with_the_session_and_deletion_revokes_it():
    _t_google_session_end()


def _t_google_handshake_owner() -> None:
    """Review 2026-12-25 #4, A6. An overtaken sign-in ends GoogleSignIn's session only while
    GoogleSignIn holds THAT sign-in's handshake. Ended every time, the undo signed a later Google
    sign-in's user out (F5 case A: that account's deletion then could not revoke its grant). Kept
    every time (round 6), a later email or Apple session kept the overtaken Google user, whose
    grant THAT account's deletion revoked (case B)."""
    social = _code(_SOCIAL)
    assert re.fullmatch(r"\{\s*googleSessionAttempt = attempt\s*\}", _block(social, _SOCIAL_NOTE)), (
        "the Google handshake's owner is not recorded as given")
    assert re.fullmatch(
        r"\{\s*guard let attempt else \{ return false \}\s*return googleSessionAttempt == attempt\s*\}",
        _block(social, _SOCIAL_OWNS),
    ), "a sign-in is said to own GoogleSignIn's handshake that did not make it"
    auth = _code(_AUTH)
    provider = _block(auth, _AUTH_PROVIDER)
    start = provider.find("let attempt = signInAttempt()")
    at = provider.find('if provider == "google" { SocialSignInService.noteGoogleSession(attempt: attempt) }')
    assert start != -1 and at > start and "await" not in provider[start:at], (
        "a native Google sign-in no longer records, before its first await, that GoogleSignIn holds "
        "its handshake")
    # Read through `Path.read_text`, so the mutation runner's patched read applies.
    uses = sum(_strip_swift_comments(raw).count("noteGoogleSession(")
               for raw in (p.read_text(encoding="utf-8") for p in sorted(_IOS.rglob("*.swift")))
               if "noteGoogleSession" in raw)
    assert uses == 2, (
        f"noteGoogleSession is called {uses - 1} times — only a native Google sign-in may record that "
        "GoogleSignIn holds its handshake")
    # Anchored at the start only: what follows the guard is `_t_adoption_ends_foreign_google`'s.
    assert re.match(
        r'\{ guard !isSuperseded\(attempt\) else \{ '
        r'if SocialSignInService\.ownsGoogleSession\(attempt\) \{ SocialSignInService\.endGoogleSession\(\) \} '
        r'Self\.log\.notice\("[^"]*"\) throw CancellationError\(\) \} ',
        _squash(_block(auth, _AUTH_ENSURE)),
    ), ("a sign-in overtaken before it stored anything no longer ends the GoogleSignIn session it "
        "holds, or ends one a later sign-in holds")
    assert re.fullmatch(
        r'\{ guard isSuperseded\(attempt\) else \{ return \} '
        r'let endsGoogle = SocialSignInService\.ownsGoogleSession\(attempt\) '
        r'if discardAdoptedSession\(epoch: epoch, endProviderSessions: endsGoogle\) \{ Self\.log\.notice\("[^"]*"\) \} '
        r'else \{ if endsGoogle \{ SocialSignInService\.endGoogleSession\(\) \} Self\.log\.notice\("[^"]*"\) \} '
        r'throw CancellationError\(\) \}',
        _squash(_block(auth, _AUTH_UNDO)),
    ), ("the undo of an overtaken sign-in ends GoogleSignIn's state that a later Google sign-in "
        "holds, or keeps the state it holds itself")


def test_an_overtaken_sign_in_ends_only_the_google_session_it_holds():
    _t_google_handshake_owner()


def _t_adoption_ends_foreign_google() -> None:
    """Review 2026-12-25 #6 (point a, pre-existing). GoogleSignIn kept the Google user of the session
    an email or Apple sign-in replaced (or of a Google sign-in it overtook, or one that failed), and
    account deletion revokes whatever GoogleSignIn holds: deleting the NEW account revoked the OLD
    account's Google grant. A sign-in that adopts now ends GoogleSignIn's session unless it made
    that handshake itself. Every adopting path runs `ensureNotSuperseded` right before its first
    write (`test_ios_restore_generation_guard.py`, overtaken_sign_in_adopts_nothing); a password
    change continues its session and never runs it."""
    ensure = _squash(_block(_code(_AUTH), _AUTH_ENSURE))
    end = "throw CancellationError() }"
    assert ensure.count(end) == 1 and re.fullmatch(
        r" if let attempt, !SocialSignInService\.ownsGoogleSession\(attempt\) "
        r"\{ SocialSignInService\.endGoogleSession\(\) \} \}",
        ensure[ensure.index(end) + len(end):],
    ), ("a sign-in that adopts a session no longer ends the GoogleSignIn session another sign-in "
        "made, or ends the one it made itself")


def test_a_sign_in_that_adopts_ends_the_google_session_another_sign_in_made():
    _t_adoption_ends_foreign_google()


def _auth_errors(node: ast.AST) -> list[tuple[ast.Call, str, str | None]]:
    """Every `auth_error(ErrorCode.X, ...)` under `node`: (the call, X, the name passed as
    `user_message`). Parsed, so a comment cannot count."""
    found = []
    for n in ast.walk(node):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "auth_error"
                and n.args and isinstance(n.args[0], ast.Attribute)
                and isinstance(n.args[0].value, ast.Name) and n.args[0].value.id == "ErrorCode"):
            message = next((k.value for k in n.keywords if k.arg == "user_message"), None)
            found.append((n, n.args[0].attr, message.id if isinstance(message, ast.Name) else None))
    return found


def _t_refused_confirm_ends_google() -> None:
    """Review 2026-12-25 #6 (a sibling of point a, pre-existing). The Google "confirm it's you"
    before a deletion makes a new GoogleSignIn handshake, which REPLACES the Google user GoogleSignIn
    held, and the deletion revokes whatever it holds. One the server refused as ANOTHER account's
    stayed, so a deletion confirmed next with the password revoked that account's grant. That
    refusal now signs GoogleSignIn out, before the cancellation check. Any other refusal (an outage,
    a rate limit, a token that failed verification) says nothing about whose account it is, and a
    cancelled or failed handshake leaves GoogleSignIn's user as it was: both keep it. The server
    half pins the answer the app keys on."""
    vm = _code(_CONFIRM_VM)
    assert 'return await confirm(Self.body(for: handshake), provider: "google")' in _block(vm, _VM_CONFIRM_GOOGLE), (
        'confirmWithGoogle no longer names its provider "google", so a Google confirm the server '
        "refused as another account's no longer signs GoogleSignIn out")
    # Review of 8g: a wrong password is ALSO 401 AUTH_CREDENTIALS_INVALID, so a password (or Apple)
    # confirm labelled "google" would sign GoogleSignIn out and leave the account's own grant unrevoked.
    labels = re.findall(r'\bconfirm\((?:[^()]|\([^()]*\))*provider: "([^"]*)"\)', vm)
    assert sorted(labels) == ["apple", "google", "password"], (
        f'the confirm step labels its credentials {labels} — only the Google confirm may be labelled "google"')
    confirm = _squash(_block(vm, _VM_CONFIRM))
    catch = "} catch {"
    assert confirm.count(catch) == 1 and re.match(
        r' if provider == "google", let apiError = error as\? APIError, '
        r'case \.authError\(code: "AUTH_CREDENTIALS_INVALID", message: _\) = apiError '
        r'\{ SocialSignInService\.endGoogleSession\(\) \} guard !Task\.isCancelled else \{ return nil \} ',
        confirm[confirm.index(catch) + len(catch):],
    ), ("a Google confirm the server refused as another account's no longer signs GoogleSignIn out "
        "(first, before the cancellation check), or signs it out on a refusal that says nothing about "
        "whose account it is")
    assert vm.count("endGoogleSession(") == 1, (
        "the confirm step signs GoogleSignIn out where nothing showed its Google user is another "
        "account's — a cancelled or failed handshake leaves GoogleSignIn's user as it was")
    # The server half. Outside the password branch AUTH_CREDENTIALS_INVALID must mean exactly
    # "another account", and the refusal of a Google subject not linked to this account must use it.
    tree = ast.parse(_AUTH_ROUTES.read_text(encoding="utf-8"))
    fns = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "reauthenticate"]
    assert len(fns) == 1, f"expected one `async def reauthenticate` in auth.py, found {len(fns)}"
    password = [n for n in ast.walk(fns[0])
                if isinstance(n, ast.If) and ast.unparse(n.test) == "kind == 'password'"]
    assert len(password) == 1, "the re-authentication's password branch moved — re-derive this scan"
    in_password = {id(call) for stmt in password[0].body for call, _, _ in _auth_errors(stmt)}
    wrong = [message for call, code, message in _auth_errors(fns[0])
             if code == "AUTH_CREDENTIALS_INVALID" and id(call) not in in_password]
    assert wrong and set(wrong) == {"_REAUTH_WRONG_ACCOUNT"}, (
        '/auth/reauthenticate answers AUTH_CREDENTIALS_INVALID to a provider sign-in for something other '
        'than "another account" — the app signs GoogleSignIn out on that answer')
    not_linked = [n for n in ast.walk(fns[0]) if isinstance(n, ast.If) and ast.unparse(n.test) == "not linked"]
    assert len(not_linked) == 1 and [code for _, code, _ in _auth_errors(not_linked[0])] == [
        "AUTH_CREDENTIALS_INVALID"], (
        "/auth/reauthenticate no longer refuses a Google account that is not linked to this account with "
        "AUTH_CREDENTIALS_INVALID — the app then keeps it in GoogleSignIn, and the deletion revokes its grant")


def test_a_google_confirm_refused_as_another_accounts_ends_google_sign_in():
    _t_refused_confirm_ends_google()


# ── SOC-05: the pending name ─────────────────────────────────────────────────────────

def _t_pending_name() -> None:
    provider = _squash(_block(_code(_AUTH), _AUTH_PROVIDER))
    assert _in_order(provider, ("appleNameForSignIn(received: displayName, appleUserID: appleUserID",
                                "apiClient.request(",
                                "AppleSignInStore.clearPendingName(keychain: keychain)")), (
        "signInWithProvider no longer resolves the pending Apple name before the request and "
        "clears it only after the request succeeded")
    assert "displayName: name," in provider, "signInWithProvider sends Apple's raw name, not the pending one"
    name = _block(_code(_STORE), _STORE_NAME)
    assert "pending.appleUserID == appleUserID" in name, (
        "a pending name is resent for an Apple ID it was not kept for")
    assert "keychain.set(raw, forKey: pendingNameKey)" in name, (
        "a name Apple sent is no longer kept until a sign-in succeeds")
    assert "AppleSignInStore.clearForEndedSession()" in _block(_code(_APP), _APP_DISCARD), (
        "a session end no longer clears the pending Apple name and the account link (auth.md §7)")


def test_apples_first_time_name_survives_a_failed_first_sign_in():
    _t_pending_name()


def _t_name_cap() -> None:
    store = _code(_STORE)
    m = re.search(r"static let maxNameScalars = (\d+)", store)
    backend = re.search(r"^DISPLAY_NAME_MAX_LENGTH = (\d+)", _USER_SCHEMA.read_text(), re.M)
    assert m and backend and m.group(1) == backend.group(1), (
        "maxNameScalars no longer equals the backend's DISPLAY_NAME_MAX_LENGTH — a longer name "
        "422s the whole /auth/oauth request")
    norm = _block(store, _STORE_NORMALISE)
    assert "unicodeScalars.count > maxNameScalars" in norm and "unicodeScalars.prefix(maxNameScalars)" in norm, (
        "the name cap no longer counts Unicode scalars (Python's len), so a name of combining "
        "characters can still pass the cap and fail the backend's")
    provider = _squash(_block(_code(_AUTH), _AUTH_PROVIDER))
    assert ": AppleSignInStore.normalisedName(displayName)" in provider, (
        "a Google name is sent uncapped — over 64 characters an older backend 422s the sign-in")


def test_the_name_is_capped_where_the_backend_caps_it():
    _t_name_cap()


def _t_redaction() -> None:
    keys = _code(_CLIENT)
    keys = keys[keys.index("private static let redactedKeys"):]
    keys = keys[: keys.index("]")]
    assert '"authorization_code"' in keys, (
        "the DEBUG request logger no longer redacts Apple's authorization code")


def test_the_debug_logger_redacts_the_authorization_code():
    _t_redaction()


# ── Mutations: each guard must fail on the bug it names ─────────────────────────────

_I8, _I12, _I16 = " " * 8, " " * 12, " " * 16
# The refused Google confirm's sign-out, as written in `ConfirmIdentityViewModel.confirm`.
_REFUSED_GOOGLE_END = (
    f'{_I12}if provider == "google", let apiError = error as? APIError,\n'
    f'{_I12}   case .authError(code: "AUTH_CREDENTIALS_INVALID", message: _) = apiError {{\n'
    f"{_I16}SocialSignInService.endGoogleSession()\n"
    f"{_I12}}}\n"
)

_MUTATIONS = [
    ("google-raw-to-google", _SOCIAL,
     ((f"{_I16}nonce: Self.sha256(rawNonce)\n", f"{_I16}nonce: rawNonce\n"),),
     _t_google_nonce, "Google is no longer given the SHA-256 of the raw nonce"),
    ("google-hash-to-backend", _SOCIAL,
     ((f"{_I12}nonce: rawNonce,\n", f"{_I12}nonce: Self.sha256(rawNonce),\n"),),
     _t_google_nonce, "native Google sign-in no longer sends the RAW nonce to the backend"),
    ("google-no-nonce", _SOCIAL,
     ((f"{_I12}nonce: rawNonce,\n", f"{_I12}nonce: nil,\n"),),
     _t_google_nonce, "native Google sign-in no longer sends the RAW nonce to the backend"),
    ("google-old-call", _SOCIAL,
     ((f"result = try await GIDSignIn.sharedInstance.signIn(\n{_I16}withPresenting: presenter,\n"
       f"{_I16}hint: nil,\n{_I16}additionalScopes: nil,\n{_I16}nonce: Self.sha256(rawNonce)\n{_I12})",
       "result = try await GIDSignIn.sharedInstance.signIn(withPresenting: presenter)"),),
     _t_google_nonce, "Google is no longer given the SHA-256 of the raw nonce"),
    ("apple-code-dropped-in-appstate", _APP,
     (("authorizationCode: authorizationCode, appleUserID: appleUserID", "authorizationCode: nil, appleUserID: appleUserID"),),
     _t_apple_code, "completeSocialSignIn no longer passes the authorization code"),
    ("apple-code-dropped-in-body", _ENDPOINT,
     (("                authorizationCode: authorizationCode\n", "                authorizationCode: nil\n"),),
     _t_apple_code, "the oauthSignIn body no longer carries the authorization code"),
    ("code-sent-for-google", _AUTH,
     (("authorizationCode: isApple ? authorizationCode : nil", "authorizationCode: authorizationCode"),),
     _t_apple_code, "signInWithProvider no longer sends the authorization code for Apple only"),
    ("google-outlives-server-ended-session", _AUTH,
     (("        if endProviderSessions { SocialSignInService.endGoogleSession() }\n        // The Apple account link",
       "        // The Apple account link"),),
     _t_google_session_end, "clearToken no longer signs GoogleSignIn out"),
    # Review 2026-12-24 #3, F5: the undo of an overtaken sign-in keeps GoogleSignIn's state.
    ("undo-ends-newer-google-session", _AUTH,
     (("discardAdoptedSession(epoch: epoch, endProviderSessions: endsGoogle)", "discardAdoptedSession(epoch: epoch)"),),
     _t_google_session_end, "the undo of an overtaken sign-in ends GoogleSignIn's state"),
    # Review 2026-12-25 #4, A6: the overtaken sign-in that still holds GoogleSignIn's handshake.
    ("undo-keeps-owned-google", _AUTH,
     (("discardAdoptedSession(epoch: epoch, endProviderSessions: endsGoogle)",
       "discardAdoptedSession(epoch: epoch, endProviderSessions: false)"),),
     _t_google_handshake_owner, "or keeps the state it holds itself"),
    ("undo-moved-epoch-keeps-google", _AUTH,
     ((f"{_I12}if endsGoogle {{ SocialSignInService.endGoogleSession() }}\n", ""),),
     _t_google_handshake_owner, "or keeps the state it holds itself"),
    ("undo-moved-epoch-ends-any-google", _AUTH,
     (("if endsGoogle { SocialSignInService.endGoogleSession() }", "SocialSignInService.endGoogleSession()"),),
     _t_google_handshake_owner, "ends GoogleSignIn's state that a later Google sign-in holds"),
    ("undo-owner-from-nothing", _AUTH,
     (("let endsGoogle = SocialSignInService.ownsGoogleSession(attempt)", "let endsGoogle = false"),),
     _t_google_handshake_owner, "or keeps the state it holds itself"),
    ("ensure-keeps-owned-google", _AUTH,
     ((f"{_I12}if SocialSignInService.ownsGoogleSession(attempt) {{ SocialSignInService.endGoogleSession() }}\n", ""),),
     _t_google_handshake_owner, "no longer ends the GoogleSignIn session it holds"),
    ("ensure-ends-any-google", _AUTH,
     (("if SocialSignInService.ownsGoogleSession(attempt) { SocialSignInService.endGoogleSession() }",
       "SocialSignInService.endGoogleSession()"),),
     _t_google_handshake_owner, "or ends one a later sign-in holds"),
    # Review 2026-12-25 #6 (point a): a sign-in that adopts ends a Google handshake it did not make.
    ("adoption-keeps-foreign-google", _AUTH,
     ((f"{_I8}if let attempt, !SocialSignInService.ownsGoogleSession(attempt) {{ SocialSignInService.endGoogleSession() }}\n", ""),),
     _t_adoption_ends_foreign_google, "no longer ends the GoogleSignIn session another sign-in made"),
    ("adoption-ends-its-own-google", _AUTH,
     (("if let attempt, !SocialSignInService.ownsGoogleSession(attempt) {",
       "if let attempt, SocialSignInService.ownsGoogleSession(attempt) {"),),
     _t_adoption_ends_foreign_google, "or ends the one it made itself"),
    ("adoption-ends-any-google", _AUTH,
     (("if let attempt, !SocialSignInService.ownsGoogleSession(attempt) { SocialSignInService.endGoogleSession() }",
       "SocialSignInService.endGoogleSession()"),),
     _t_adoption_ends_foreign_google, "or ends the one it made itself"),
    ("adoption-revokes-the-grant", _AUTH,
     (("if let attempt, !SocialSignInService.ownsGoogleSession(attempt) { SocialSignInService.endGoogleSession() }",
       "if let attempt, !SocialSignInService.ownsGoogleSession(attempt) { SocialSignInService.disconnectGoogleGrant() }"),),
     _t_adoption_ends_foreign_google, "no longer ends the GoogleSignIn session another sign-in made"),
    ("adoption-end-before-the-check", _AUTH,
     ((f"{_I8}if let attempt, !SocialSignInService.ownsGoogleSession(attempt) {{ SocialSignInService.endGoogleSession() }}\n", ""),
      (f"{_I8}guard !isSuperseded(attempt) else {{\n",
       f"{_I8}if let attempt, !SocialSignInService.ownsGoogleSession(attempt) {{ SocialSignInService.endGoogleSession() }}\n"
       f"{_I8}guard !isSuperseded(attempt) else {{\n")),
     _t_adoption_ends_foreign_google, "no longer ends the GoogleSignIn session another sign-in made"),
    ("adoption-ends-with-no-attempt", _AUTH,
     (("if let attempt, !SocialSignInService.ownsGoogleSession(attempt) {",
       "if !SocialSignInService.ownsGoogleSession(attempt) {"),),
     _t_adoption_ends_foreign_google, "no longer ends the GoogleSignIn session another sign-in made"),
    # Review 2026-12-25 #6 (a sibling of point a): a Google confirm refused as another account's.
    ("refused-confirm-keeps-google", _CONFIRM_VM,
     ((_REFUSED_GOOGLE_END, ""),),
     _t_refused_confirm_ends_google, "refused as another account's no longer signs GoogleSignIn out"),
    ("refused-confirm-revokes-the-grant", _CONFIRM_VM,
     (("SocialSignInService.endGoogleSession()", "SocialSignInService.disconnectGoogleGrant()"),),
     _t_refused_confirm_ends_google, "refused as another account's no longer signs GoogleSignIn out"),
    ("every-refusal-ends-google", _CONFIRM_VM,
     (('if provider == "google", let apiError = error as? APIError,\n'
       f'{_I12}   case .authError(code: "AUTH_CREDENTIALS_INVALID", message: _) = apiError {{',
       'if provider == "google" {'),),
     _t_refused_confirm_ends_google, "says nothing about whose account it is"),
    ("password-refusal-ends-google", _CONFIRM_VM,
     (('if provider == "google", let apiError', "if let apiError"),),
     _t_refused_confirm_ends_google, "says nothing about whose account it is"),
    ("provider-failure-ends-google", _CONFIRM_VM,
     (('"AUTH_CREDENTIALS_INVALID", message: _) = apiError', '"AUTH_PROVIDER_FAILED", message: _) = apiError'),),
     _t_refused_confirm_ends_google, "says nothing about whose account it is"),
    ("refusal-end-after-the-cancel-check", _CONFIRM_VM,
     ((_REFUSED_GOOGLE_END, ""),
      (f"{_I12}guard !Task.isCancelled else {{ return nil }}\n",
       f"{_I12}guard !Task.isCancelled else {{ return nil }}\n" + _REFUSED_GOOGLE_END)),
     _t_refused_confirm_ends_google, "before the cancellation check"),
    ("cancelled-handshake-ends-google", _CONFIRM_VM,
     ((f"{_I8}}} catch SocialSignInError.cancelled {{\n{_I12}isWorking = false\n",
       f"{_I8}}} catch SocialSignInError.cancelled {{\n{_I12}SocialSignInService.endGoogleSession()\n"
       f"{_I12}isWorking = false\n"),),
     _t_refused_confirm_ends_google, "where nothing showed its Google user is another account's"),
    ("google-provider-renamed", _CONFIRM_VM,
     (('confirm(Self.body(for: handshake), provider: "google")',
       'confirm(Self.body(for: handshake), provider: "google-native")'),),
     _t_refused_confirm_ends_google, 'no longer names its provider "google"'),
    # Review of 8g: these two survived (the first) or died only by accident (the second).
    ("password-confirm-labelled-google", _CONFIRM_VM,
     (('confirm(ReauthenticateRequestBody(password: entered), provider: "password")',
       'confirm(ReauthenticateRequestBody(password: entered), provider: "google")'),),
     _t_refused_confirm_ends_google, 'only the Google confirm may be labelled "google"'),
    ("apple-confirm-labelled-google", _CONFIRM_VM,
     (('confirm(Self.body(for: handshake), provider: "apple")',
       'confirm(Self.body(for: handshake), provider: "google")'),),
     _t_refused_confirm_ends_google, 'only the Google confirm may be labelled "google"'),
    ("server-not-linked-other-code", _AUTH_ROUTES,
     (("ErrorCode.AUTH_CREDENTIALS_INVALID,\n"
       f'{_I16}message=f"reauthenticate: {{request.provider}} identity not linked to this account",',
       "ErrorCode.AUTH_PROVIDER_FAILED,\n"
       f'{_I16}message=f"reauthenticate: {{request.provider}} identity not linked to this account",'),),
     _t_refused_confirm_ends_google, "is not linked to this account with AUTH_CREDENTIALS_INVALID"),
    ("server-code-means-more", _AUTH_ROUTES,
     (('ErrorCode.AUTH_PROVIDER_FAILED, message="reauthenticate: id_token has no subject",',
       'ErrorCode.AUTH_CREDENTIALS_INVALID, message="reauthenticate: id_token has no subject",'),),
     _t_refused_confirm_ends_google, 'for something other than "another account"'),
    ("google-handshake-not-recorded", _AUTH,
     ((f'{_I8}if provider == "google" {{ SocialSignInService.noteGoogleSession(attempt: attempt) }}\n', ""),),
     _t_google_handshake_owner, "a native Google sign-in no longer records"),
    ("every-provider-recorded", _AUTH,
     (('if provider == "google" { SocialSignInService.noteGoogleSession(attempt: attempt) }',
       "SocialSignInService.noteGoogleSession(attempt: attempt)"),),
     _t_google_handshake_owner, "a native Google sign-in no longer records"),
    ("recorded-after-the-await", _AUTH,
     ((f'{_I8}if provider == "google" {{ SocialSignInService.noteGoogleSession(attempt: attempt) }}\n', ""),
      (f"{_I12}: AppleSignInStore.normalisedName(displayName)\n",
       f"{_I12}: AppleSignInStore.normalisedName(displayName)\n"
       f'{_I8}if provider == "google" {{ SocialSignInService.noteGoogleSession(attempt: attempt) }}\n')),
     _t_google_handshake_owner, "before its first await"),
    ("web-flow-records-google", _AUTH,
     ((f"{_I8}let attempt = signInAttempt()\n{_I8}let response = try await apiClient.request(\n"
       f"{_I12}endpoint: .sessionExchange(",
       f"{_I8}let attempt = signInAttempt()\n{_I8}SocialSignInService.noteGoogleSession(attempt: attempt)\n"
       f"{_I8}let response = try await apiClient.request(\n{_I12}endpoint: .sessionExchange("),),
     _t_google_handshake_owner, "only a native Google sign-in may record"),
    ("owner-any-attempt", _SOCIAL,
     (("return googleSessionAttempt == attempt", "return googleSessionAttempt != nil"),),
     _t_google_handshake_owner, "a sign-in is said to own GoogleSignIn's handshake that did not make it"),
    ("owner-without-attempt", _SOCIAL,
     (("guard let attempt else { return false }", "guard let attempt else { return true }"),),
     _t_google_handshake_owner, "a sign-in is said to own GoogleSignIn's handshake that did not make it"),
    ("owner-not-recorded", _SOCIAL,
     ((f"{_I8}googleSessionAttempt = attempt\n", f"{_I8}_ = attempt\n"),),
     _t_google_handshake_owner, "the Google handshake's owner is not recorded as given"),
    # Review 2026-12-25 #4, C3: an opt-out outside AuthService.
    ("dead-end-keeps-google", _APP,
     (("    private func endSessionForDeadCredential() {\n        authService?.clearToken()\n",
       "    private func endSessionForDeadCredential() {\n        authService?.clearToken(endProviderSessions: false)\n"),),
     _t_google_session_end, "only the undo of an overtaken sign-in may"),
    ("discard-drops-its-flag", _AUTH,
     (("self.clearToken(endProviderSessions: endProviderSessions)", "self.clearToken()"),),
     _t_google_session_end, "the undo of an overtaken sign-in ends GoogleSignIn's state"),
    ("google-end-condition-inverted", _AUTH,
     (("if endProviderSessions { SocialSignInService.endGoogleSession() }",
       "if !endProviderSessions { SocialSignInService.endGoogleSession() }"),),
     _t_google_session_end, "clearToken no longer signs GoogleSignIn out whenever a session really ends"),
    ("server-end-keeps-google", _AUTH,
     (("func clearToken(endProviderSessions: Bool = true) {", "func clearToken(endProviderSessions: Bool = false) {"),),
     _t_google_session_end, "clearToken no longer signs GoogleSignIn out"),
    ("link-outlives-session", _AUTH,
     (("        AppleSignInStore.clearAccountLink(keychain: keychain)\n    }\n}", "    }\n}"),),
     _t_account_link, "clearToken no longer drops the Apple account link"),
    ("email-sign-in-keeps-old-link", _AUTH,
     (("        recordAppleIdentity(nil, accountId: response.userId)\n        // Store tokens\n",
       "        // Store tokens\n"),),
     _t_account_link, "no longer records the session's Apple identity before saving"),
    ("google-records-an-apple-link", _AUTH,
     (("recordAppleIdentity(isApple ? appleUserID : nil,", "recordAppleIdentity(appleUserID,"),),
     _t_account_link, "no longer records the session's Apple identity before saving"),
    ("link-for-any-account", _STORE,
     (("              link.accountId == accountId, !link.appleUserID.isEmpty else {",
       "              !link.appleUserID.isEmpty else {"),),
     _t_account_link, "the account link is honoured for an account it does not belong to"),
    ("check-no-generation-guard", _APP,
     (("        guard generation == credentialGeneration, auth.status == .authenticated,\n"
       "              user.profile?.id == accountId else { return }\n", ""),),
     _t_credential_check, "without re-checking that the session did not move"),
    ("check-signs-out-on-not-found", _APP,
     (("        case .notFound:\n", "        case .notFound:\n            signOut()\n"),),
     _t_credential_check, "signs out on an answer other than .revoked"),
    ("check-bare-keychain-clear", _APP,
     (("            signOut()\n            currentError = .sessionEnded(",
       "            authService.clearToken()\n            currentError = .sessionEnded("),),
     _t_credential_check, "a revoked Apple credential no longer signs the session out"),
    ("check-no-foreground", _APP,
     (('await self?.checkAppleCredentialState(trigger: "foreground")', "_ = self"),),
     _t_credential_check, "configure no longer re-checks the Apple credential"),
    ("check-not-at-launch", _APP,
     (('Task { [weak self] in await self?.checkAppleCredentialState(trigger: "session-established") }', ""),),
     _t_credential_check, "a cold launch no longer checks the Apple credential"),
    ("signout-keeps-google", _AUTH,
     (("        SocialSignInService.endGoogleSession()\n\n        if handoff.endedByServer {",
       "\n        if handoff.endedByServer {"),),
     _t_google_session_end, "finishSignOut no longer signs GoogleSignIn out"),
    ("delete-signs-out-first", _APP,
     (("        SocialSignInService.disconnectGoogleGrant()\n        signOut()\n",
       "        signOut()\n        SocialSignInService.disconnectGoogleGrant()\n"),),
     _t_google_session_end, "account deletion no longer disconnects Google BEFORE signing out"),
    ("settings-delete-plain-signout", _SETTINGS,
     (("                appState.signOutAfterAccountDeletion()\n            } catch {\n",
       "                appState.signOut()\n            } catch {\n"),),
     _t_google_session_end, "AppSettingsView.swift signs out after a deletion without revoking"),
    ("profile-delete-plain-signout", _PROFILE_VM,
     (("            self?.appState?.signOutAfterAccountDeletion()\n", "            self?.appState?.signOut()\n"),),
     _t_google_session_end, "ProfileViewModel.swift signs out after a deletion without revoking"),
    ("name-cleared-before-success", _AUTH,
     (("        if isApple { AppleSignInStore.clearPendingName(keychain: keychain) }\n", ""),
      ("        let isApple = provider == \"apple\"\n",
       "        let isApple = provider == \"apple\"\n        if isApple { AppleSignInStore.clearPendingName(keychain: keychain) }\n")),
     _t_pending_name, "signInWithProvider no longer resolves the pending Apple name before the request"),
    ("name-raw-sent", _AUTH,
     (("provider: provider, idToken: idToken, nonce: nonce, displayName: name,",
       "provider: provider, idToken: idToken, nonce: nonce, displayName: displayName,"),),
     _t_pending_name, "signInWithProvider sends Apple's raw name"),
    ("name-any-apple-id", _STORE,
     (("              pending.appleUserID == appleUserID else {", "              true else {"),),
     _t_pending_name, "a pending name is resent for an Apple ID it was not kept for"),
    ("name-survives-session-end", _APP,
     (("        AppleSignInStore.clearForEndedSession()\n", ""),),
     _t_pending_name, "a session end no longer clears the pending Apple name"),
    ("cap-too-high", _STORE,
     (("static let maxNameScalars = 64", "static let maxNameScalars = 100"),),
     _t_name_cap, "maxNameScalars no longer equals the backend's DISPLAY_NAME_MAX_LENGTH"),
    ("cap-counts-graphemes", _STORE,
     (("guard trimmed.unicodeScalars.count > maxNameScalars", "guard trimmed.count > maxNameScalars"),),
     _t_name_cap, "the name cap no longer counts Unicode scalars"),
    ("google-name-uncapped", _AUTH,
     (("            : AppleSignInStore.normalisedName(displayName)\n", "            : displayName\n"),),
     _t_name_cap, "a Google name is sent uncapped"),
    ("code-logged-in-debug", _CLIENT,
     (('        "authorization_code",\n', ""),),
     _t_redaction, "the DEBUG request logger no longer redacts Apple's authorization code"),
]


@pytest.mark.parametrize("name,path,edits,guard,message", _MUTATIONS, ids=[m[0] for m in _MUTATIONS])
def test_each_mutation_is_killed(monkeypatch, name, path, edits, guard, message):
    """Patched in memory only — other sessions read these Swift files concurrently."""
    real_read_text = pathlib.Path.read_text
    original = real_read_text(path, encoding="utf-8")
    mutated = original
    for old, new in edits:
        assert old and mutated.count(old) == 1, (
            f"{name}: mutation anchor {old[:70]!r} occurs {mutated.count(old)}x in {path.name} — "
            "re-derive this mutation against the new source rather than deleting it")
        mutated = mutated.replace(old, new, 1)
    assert mutated != original, f"{name}: the mutation changed nothing"

    def fake_read_text(self, *args, **kwargs):
        if pathlib.Path(self) == path:
            return mutated
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", fake_read_text)
    with pytest.raises(AssertionError, match=re.escape(message)):
        guard()


def test_the_mutation_table_covers_every_guard():
    covered = {m[3] for m in _MUTATIONS}
    for guard in (_t_google_nonce, _t_apple_code, _t_account_link, _t_credential_check,
                  _t_google_session_end, _t_google_handshake_owner, _t_adoption_ends_foreign_google,
                  _t_refused_confirm_ends_google, _t_pending_name, _t_name_cap,
                  _t_redaction):
        assert guard in covered, f"{guard.__name__} has no mutation in _MUTATIONS"


def test_comment_stripping_is_load_bearing():
    """The comment above `checkAppleCredentialState` names `signOut()` and `.notFound`, and the one
    in `signInWithGoogleNative` describes the raw/hash split: un-stripped, prose would satisfy
    (or trip) these scans."""
    raw = _APP.read_text(encoding="utf-8")
    region = raw[raw.index("    /// End a session whose Apple ID no longer authorises Caydex."):raw.index(_APP_CHECK)]
    assert "signOut()" in region and ".notFound" in region, (
        "the explanatory comment no longer quotes these tokens — then this probe needs a new sample")
    assert _strip_swift_comments("let x = 1 // signOut()\n/// .notFound") == "let x = 1"
    assert "https://appleid.apple.com" in _strip_swift_comments('let u = "https://appleid.apple.com"')
