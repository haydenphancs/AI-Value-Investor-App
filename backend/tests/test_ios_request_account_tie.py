"""A refused or refreshed credential acts only on the request that carried it (reviews 2026-12-24 #3
and 2026-12-25 #4).

Three ways one account's request reached another account's session, all through a wait inside
`APIClient` (the pre-flight's refresh, a 401's refresh, a 5xx retry's pause) during which a
sign-out and a different sign-in landed:

  F1  the request went out, or was re-sent after a refresh, with whatever token was armed by
      then: a write started for account A (a report's precharge, a profile save) landed in B's.
      Now every transport reads the account it started for (the token's `sub`) BEFORE the
      pre-flight, and refuses, as a silent cancellation, to build or re-send once the armed
      token READABLY belongs to another account: after the pre-flight, in each `.refreshed`
      arm (judged on the token the request carried), after a 5xx retry's pause and, since
      review #4 (D2), before the dead path's tokenless re-send.
  F2  the 401 dead path cleared the token AFTER the session handler ran, through the actor: a
      token a sign-in armed during that hop was removed, and the sign-in then published
      `.authenticated` with no token, which nothing heals. Now it clears in ONE compare-and-swap
      BEFORE the handler, and only the refused request's own session: the token it carried
      (`bearer(of:)`, read back from the built request; the openStream path records it as each
      request is built) or, since review #4 (A1), one rotated from it (the same `sid`).
  F4  a refusal about a session that is gone ended the newer one: with ANOTHER session's token
      armed, the dead path now throws `CancellationError` and never tells the handler; and
      `AppState.handleError` signs nobody out, and shows nothing, for ANY auth error while a
      sign-in runs (review #4, A3: it held `.sessionEnded` only), nor on `.sessionEnded` with no
      session to end. A session still signed in once the sign-in returns is re-checked once.

Review #4 also pins: a session sent to re-check its stored credential instead of ending on the
spot is told it ended if the re-check finds it dead (A4); a sign-in never publishes the profile
of another account than the one the server signed in (B1: a refresh of the earlier session can
land its token over the sign-in's); and the chat stream drops a turn the client refused (a
cancellation) without reconciling it with the new account's token (A5). A re-send of the three
recursing transports starts from the account its first try went out for, handed on as an opaque
`ResendTie`, instead of reading the slot again: one that found the slot empty there began again untied
(B3).

There is no XCTest target: these are source scans over comment-stripped Swift, each brace-bound
to the declaration it judges and mutation-checked in memory below (every mutation must fail its
guard with its message). The compare-and-swap's exact shape is pinned beside the other touchers
of the token lock in `test_signout_and_session_hygiene.py`; the pre-flight's own rules in
`test_ios_home_instant_paint_guards.py`; the transient arms in
`test_ios_transient_refresh_keeps_session.py`.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_PATHS = {
    "client": _IOS / "Core" / "Services" / "APIClient.swift",
    "app": _IOS / "Core" / "State" / "AppState.swift",
    "auth": _IOS / "Core" / "Services" / "AuthService.swift",
    "chat": _IOS / "ViewModels" / "ChatViewModel.swift",
}

_TRANSPORTS = {
    "request<T>": "func request<T: Decodable>(",
    "request(void)": "func request(endpoint: APIEndpoint, allowAuthRetry: Bool = true, tiedTo tie: ResendTie? = nil)",
    "downloadData": "func downloadData(endpoint: APIEndpoint,",
    "openStream": "private func openStream(endpoint: APIEndpoint,",
}
# The token each transport's request went out with: read back from the built request, or, for the
# stream (whose request is built inside `openStreamOnce`), the value that helper records.
_CARRIED = {
    "request<T>": "Self.bearer(of: request)",
    "request(void)": "Self.bearer(of: request)",
    "downloadData": "Self.bearer(of: request)",
    "openStream": "carried",
}
_HUAF = "private func handleUnrecoverableAuthFailure("
_SAME_SESSION = "nonisolated private static func isSameSession(_ token: String, _ carried: String?) -> Bool"
_FAMILY = "nonisolated private static func sessionFamily(of token: String) -> String?"
_ENSURE = "private func ensureSameAccount(as startedFor: String?) throws"
_ACCOUNT = "private func account(of token: String?) -> String?"
_BEARER = "nonisolated private static func bearer(of request: URLRequest) -> String?"
_STREAM_ONCE = "private func openStreamOnce(endpoint: APIEndpoint, carried: inout String?)"
# Every header stops BEFORE its `{`: `_block` bounds the first `{` after the header.
_HANDLE_ERROR = "func handleError(_ error: Error)"
_END_HOLD = "private func endSignInHold(_ generation: UInt64)"
_RECHECK = "private func recheckSessionAfterHeldAuthError() async"
_REPORT = "func reportMutationFailure(_ error: Error, action: String, signInFeature: String? = nil)"
_ESTABLISH = "private func establishAuthenticatedSession(userId: String) async"
_PERFORM_RESTORE = "private func performRestore(trigger: String) async"
_ADOPT = "private func adoptedSessionProfile("
_STREAM_TURN = "private func streamMessageToSession(sessionId: String, message: String,"

_OPENING = ("{ let startedFor = account(of: authToken) "
            "await refreshArmedTokenIfExpired(for: endpoint) "
            "try ensureSameAccount(as: startedFor) ")
# The three transports that re-send by calling themselves again (review #4, B3): a re-send starts from
# the account its first try was tied to, and each re-send hands that tie on.
_RECURSING = ("request<T>", "request(void)", "downloadData")
_TIED_START = "{ let startedFor = tie?.account ?? account(of: authToken) "
_TIED_OPENING = (_TIED_START + "await refreshArmedTokenIfExpired(for: endpoint) "
                 "try ensureSameAccount(as: startedFor) ")
_RESEND_TIE = "let tie = try resendTie(for: request, startedFor: startedFor)"
_RESEND_TIE_HEADER = "private func resendTie(for request: URLRequest, startedFor: String?) throws -> ResendTie"
_TIE_TYPE = "nonisolated struct ResendTie: Sendable"
_SLEEP = "try await Task.sleep(nanoseconds: 1_000_000_000)"


def _strip_swift_comments(src: str) -> str:
    """Drop block comments, whole-line `//` comments and trailing `//` tails: the comments beside
    these fixes name every token the guards look for."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        if line.lstrip().startswith("//"):
            continue
        out.append(re.sub(r"\s//.*$", "", line))
    return "\n".join(out)


def _block_end(src: str, idx: int) -> int:
    """The index just past the `}` matching the first `{` at or after `idx`."""
    open_brace = src.find("{", idx)
    assert open_brace != -1, f"no block opens after offset {idx}"
    depth = 0
    for i in range(open_brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return i + 1
    raise AssertionError(f"unbalanced braces after offset {idx}")


def _block_at(src: str, idx: int) -> str:
    return src[src.find("{", idx): _block_end(src, idx)]


def _block(src: str, header: str) -> str:
    """The body of the ONLY declaration starting with `header`."""
    assert src.count(header) == 1, f"expected exactly one {header!r}, found {src.count(header)}"
    return _block_at(src, src.index(header) + len(header))


def _flat(text: str) -> str:
    return " ".join(text.split())


# ── Guards: each takes {"client": src, "app": src, "auth": src, "chat": src} (comment-stripped) ──

def _check_dead_path_clears_only_the_refused_session_before_the_handler(s: dict[str, str]) -> None:
    api = s["client"]
    assert re.search(re.escape(_HUAF) + r"\s*_ error: APIError, endpoint: APIEndpoint, carried: String\?\s*"
                     r"\)\s*async throws -> Bool\s*\{", api), (
        "handleUnrecoverableAuthFailure no longer takes the token the refused request carried"
    )
    huaf = _flat(_block(api, _HUAF))
    sign_in = huaf.find("if error.isSignInRequired {")
    swap = huaf.find("let carriedStillArmed = armedToken.withLock {")
    guard = huaf.find("guard carriedStillArmed else {")
    told = huaf.find("await authFailureHandler?(.credentialRejected)")
    assert -1 < sign_in < swap < guard < told, (
        "the dead path does not clear the refused credential before the session handler runs"
    )
    # A1: the session the refusal is about is the carried token's, rotated or not.
    assert huaf[swap:guard].count(
            "guard current == carried || Self.isSameSession(current, carried) else { return false }") == 1, (
        "the dead path takes a rotation of the refused request's own session for another session "
        "(a revoked session stays signed in, and the refused action fails with no word)"
    )
    refused = _block_at(huaf, guard)
    note = re.fullmatch(r'\{ Self\.accountLog\.notice\("([^"]*)"\) throw CancellationError\(\) \}', refused)
    assert note, (
        "a refusal the client no longer carries still reaches the session handler, or is not "
        "refused as a cancellation"
    )
    # C7: the one log line of a refusal names no token, account or path.
    assert "\\(" not in note.group(1), "the dead path's refusal logs a value (a token, an account or a path)"
    assert huaf[told:] == ("await authFailureHandler?(.credentialRejected) "
                           "return endpoint.authPolicy.isUsableWithoutCredential }"), (
        "the dead path does more after the session handler runs (a late clear removes a token a "
        "sign-in armed during the hop)"
    )
    assert not re.search(r"\b(?:self\.)?authToken\s*=(?!=)", huaf), (
        "the dead path does more after the session handler runs (a late clear removes a token a "
        "sign-in armed during the hop)"
    )
    same = _flat(_block(api, _SAME_SESSION))
    assert same == ("{ guard let carried, let session = sessionFamily(of: token) else { return false } "
                    "return session == sessionFamily(of: carried) }"), (
        "isSameSession no longer compares the two tokens' session families, or matches two tokens "
        "that carry none"
    )
    family = _flat(_block(api, _FAMILY))
    assert family == ('{ guard let sid = WidgetJWT.claims(of: token)?["sid"] as? String, !sid.isEmpty '
                      'else { return nil } return sid.lowercased() }'), (
        "sessionFamily is no longer the token's lowercased `sid` claim"
    )


def _check_every_transport_ties_its_send_to_its_account(s: dict[str, str]) -> None:
    api = s["client"]
    for name, header in _TRANSPORTS.items():
        body = _flat(_block(api, header))
        recursing = name in _RECURSING
        if recursing:
            assert body.startswith(_TIED_START), (
                f"{name}: a re-send reads the armed token again instead of the account its first try "
                "went out for"
            )
        opening = _TIED_OPENING if recursing else _OPENING
        assert body.startswith(opening), (
            f"{name}: the account the request started for is not read before the pre-flight and "
            "checked after it"
        )
        assert body.replace(_RESEND_TIE, "").count("startedFor") == 2, (
            f"{name}: the account the request started for is not read before the pre-flight and "
            "checked after it"
        )
        rest = body[len(opening):]
        if name == "openStream":
            assert rest.startswith("var carried: String? do { return try await openStreamOnce("
                                   "endpoint: endpoint, carried: &carried) }"), (
                f"{name}: the account the request started for is not read before the pre-flight "
                "and checked after it"
            )
        else:
            assert rest.startswith("let request = try buildRequest(for: endpoint) "), (
                f"{name}: the account the request started for is not read before the pre-flight "
                "and checked after it"
            )
        carried = _CARRIED[name]
        tie = _RESEND_TIE if recursing else f"try ensureSameAccount(as: account(of: {carried}))"
        arms = re.findall(r"if case \.refreshed = outcome \{ (.*?) return try await ", body)
        assert arms == [tie], (
            f"{name}: a request refreshed across an account change is re-sent with the new "
            "account's token"
        )
        sleeps = [m.end() for m in re.finditer(re.escape(_SLEEP), body)]
        assert all(body[at:].startswith(f" {tie}") for at in sleeps), (
            f"{name}: a 5xx retry is re-sent after its pause without checking the account"
        )
        dead = re.findall(r"handleUnrecoverableAuthFailure\((\w+), endpoint: endpoint, "
                          r"carried: (Self\.bearer\(of: \w+\)|\w+)\)", body)
        calls = len(re.findall(r"\bhandleUnrecoverableAuthFailure\(", body))
        assert calls == 2 and [c for _, c in dead] == [carried, "nil"], (
            f"{name}: the dead path judges a token other than the one the refused request carried"
        )
        # C1: both calls as written. A `try?` swallows the cancellation a refusal about another
        # session ends in, and the refused request's own error then reaches the session logic.
        assert len(re.findall(r"\bif try await handleUnrecoverableAuthFailure\(", body)) == 1 \
                and len(re.findall(r"\b_ = try await handleUnrecoverableAuthFailure\(", body)) == 1, (
            f"{name}: a dead-path call no longer passes its errors on (`try?` swallows the "
            "cancellation a refusal about another session ends in)"
        )
        # D2: the tokenless re-send after the dead path, like every other re-send.
        resend = re.findall(r"if try await handleUnrecoverableAuthFailure\(\w+, endpoint: endpoint, carried: "
                            + re.escape(carried) + r"\) \{ (.*?) return try await ", body)
        assert resend == [tie], (
            f"{name}: the dead path's tokenless re-send goes out with a token a sign-in armed meanwhile"
        )
        if recursing:
            # B3: the transport takes the tie as its last, defaulted parameter, and every re-send
            # passes the one it just checked.
            signature = api[api.index(header): api.index("{", api.index(header))]
            sends = re.findall(r"return try await (?:self\.request|downloadData)\(([^()]*)\)", body)
            handed = re.findall(re.escape(_RESEND_TIE) + r" return try await (?:self\.request|downloadData)\(", body)
            assert re.search(r"tiedTo tie: ResendTie\? = nil\s*\)", signature) and sends \
                and all(a.strip().endswith(", tiedTo: tie") for a in sends) \
                and body.count("tiedTo: tie") == len(sends) == len(handed), (
                f"{name}: a re-send does not hand on the account its first try went out for"
            )
    for name in ("request<T>", "downloadData"):
        assert re.search(re.escape(_SLEEP), _flat(_block(api, _TRANSPORTS[name]))), (
            f"{name}: its 5xx retry moved — this scan has drifted"
        )
    helper = _flat(_block(api, _RESEND_TIE_HEADER))
    assert helper == ("{ let tie = ResendTie(account(of: Self.bearer(of: request)) ?? startedFor) "
                      "try ensureSameAccount(as: tie.account) return tie }"), (
        "resendTie no longer checks a re-send against, and ties it to, the token its first try carried "
        "(else the account it started for)"
    )
    kind = _flat(_block(api, _TIE_TYPE))
    assert kind == ("{ fileprivate let account: String? "
                    "fileprivate init(_ account: String?) { self.account = account } }"), (
        "ResendTie can be made, or read, outside APIClient"
    )
    once = _flat(_block(api, _STREAM_ONCE))
    built = once.find("var request = try buildRequest(for: endpoint)")
    noted = once.find("carried = Self.bearer(of: request)")
    sent = once.find("try await session.bytes(for: request)")
    assert -1 < built < noted < sent and once.count("carried") == 1, (
        "openStreamOnce does not record the token each stream request is sent with"
    )


def _check_the_account_check_is_a_silent_readable_only_refusal(s: dict[str, str]) -> None:
    api = s["client"]
    ensure = _flat(_block(api, _ENSURE))
    m = re.fullmatch(r"\{ guard let startedFor, let now = account\(of: authToken\), now != startedFor else "
                     r"\{ return \} Self\.accountLog\.notice\(\"([^\"]*)\"\) throw CancellationError\(\) \}", ensure)
    assert m, "the account check is not a silent cancellation, or refuses more than a readable change"
    assert "\\(" not in m.group(1), "the account check logs a value (an account id or a path)"
    account = _flat(_block(api, _ACCOUNT))
    assert account == ("{ guard let token else { return nil } if let memo = accountMemo, memo.token == token "
                       "{ return memo.account } let account = WidgetJWT.subject(of: token)?.lowercased() "
                       "accountMemo = (token, account) return account }"), (
        "the account of a token is no longer its lowercased `sub`, read once per token"
    )
    bearer = _flat(_block(api, _BEARER))
    assert bearer == ('{ guard let header = request.value(forHTTPHeaderField: "Authorization") else { return nil } '
                      'let prefix = "Bearer " guard header.hasPrefix(prefix) else { return nil } '
                      'return String(header.dropFirst(prefix.count)) }'), (
        "bearer(of:) no longer reads back exactly the token a request was sent with"
    )


def _check_no_auth_error_overtakes_a_sign_in(s: dict[str, str]) -> None:
    app = s["app"]
    handle = _flat(_block(app, _HANDLE_ERROR))
    hold = re.match(r"\{ let appError = AppError\.from\(error\) guard !appError\.isCancellation else \{ return \} "
                    r"if appError\.isAuthError, !signInsInFlight\.isEmpty \{ (.*?) \} switch appError \{", handle)
    assert hold, (
        "an auth error signs out, or is shown, while a sign-in runs — it may be about the session "
        "the sign-in replaces"
    )
    assert re.fullmatch(r'authErrorHeldForSignIn = true restoreHeldForSignIn = true '
                        r'Self\.signInHoldLog\.notice\("[^"\\]*"\) return', hold.group(1)), (
        "an auth error held during a sign-in is not recorded for the re-check, or does more (a "
        "sign-out, a banner or a toast there overtakes the sign-in)"
    )
    start = handle.find("case .sessionEnded:")
    end = handle.find("case .unauthorized, .tokenExpired:")
    assert -1 < start < end, "handleError's .sessionEnded arm moved — this scan has drifted"
    arm = handle[start:end]
    status = arm.find("guard auth.status == .authenticated || authService?.hasStoredToken == true else { return }")
    out = arm.find("signOut()")
    assert -1 < status < out and arm.count("signOut()") == 1, "a session-ended error signs out with no session to end"

    end_hold = _flat(_block(app, _END_HOLD))
    taken = end_hold.find("let held = restoreHeldForSignIn restoreHeldForSignIn = false "
                          "let heldAuthError = authErrorHeldForSignIn authErrorHeldForSignIn = false "
                          "guard auth.status != .authenticated else {")
    assert taken != -1, "the auth error held during a sign-in is not taken exactly when the last sign-in returns"
    signed = _block_at(end_hold, end_hold.index("guard auth.status != .authenticated else {", taken))
    after_unarmed = signed[_block_end(signed, signed.index("guard apiClient.isArmed else {")):]
    assert re.match(r' if heldAuthError \{ Self\.signInHoldLog\.notice\("[^"\\]*"\) '
                    r'Task \{ await self\.recheckSessionAfterHeldAuthError\(\) \} return \}', after_unarmed), (
        "a session still signed in after a sign-in during which an auth error was held is never re-checked"
    )
    assert len(re.findall(r"\bauthErrorHeldForSignIn = true\b", app)) == 1, (
        "an auth error held during a sign-in is not recorded for the re-check, or does more"
    )

    recheck = _flat(_block(app, _RECHECK))
    assert re.fullmatch(
        r"\{ let generation = credentialGeneration let identity = identityGeneration do \{ "
        r"_ = try await authService\.fetchCurrentUser\(\) \} catch \{ "
        r"guard AppError\.from\(error\)\.isAuthError, generation == credentialGeneration, "
        r"identity == identityGeneration, auth\.status == \.authenticated, signInsInFlight\.isEmpty "
        r'else \{ return \} Self\.signInHoldLog\.notice\("[^"\\]*"\) handleError\(error\) \} \}',
        recheck), (
        "the re-check after a held auth error ends a session that moved meanwhile, ends one on an "
        "outage, skips the client's refresh (an access token that merely expired), or ends the "
        "session some other way than handleError's (which signs out, taking the token off the "
        "client first)"
    )

    report = _flat(_block(app, _REPORT))
    arm_at = report.find("case .unauthorized, .tokenExpired, .sessionEnded:")
    assert arm_at != -1, "reportMutationFailure's auth arm moved — this scan has drifted"
    assert report[arm_at:].startswith(
            "case .unauthorized, .tokenExpired, .sessionEnded: if !signInsInFlight.isEmpty { "
            "showToast(\"Couldn't \\(action). Please try again.\", type: .error) } handleError(error) default:"), (
        "a mutation refused while a sign-in runs fails with no word: handleError holds the error "
        "and shows nothing (auth.md §6)"
    )


def _check_a_rechecked_session_that_is_dead_says_so(s: dict[str, str]) -> None:
    app = s["app"]
    owe = "deadCredentialNoticeOwed = credentialGeneration enterRestoringWindow(generation: credentialGeneration)"
    establish = _flat(_block(app, _ESTABLISH))
    for name, body in (("endSignInHold", _flat(_block(app, _END_HOLD))), ("the publish backstop", establish)):
        unarmed = _block_at(body, body.index("guard apiClient.isArmed else {"))
        stored = _block_at(unarmed, unarmed.index("if authService.hasStoredToken {"))
        assert re.fullmatch(r'\{ Self\.signInHoldLog\.warning\("[^"\\]*"\) ' + re.escape(owe) + r" \}", stored), (
            f"{name} sends a signed-in session to re-check its stored credential without owing it "
            "the word that it ended"
        )
    assert len(re.findall(r"\bdeadCredentialNoticeOwed = credentialGeneration\b", app)) == 2, (
        "a notice that the session ended is owed somewhere other than the two re-checks of a "
        "session that looked signed in"
    )
    assert "deadCredentialNoticeOwed = nil auth.status = .authenticated" in establish, (
        "publishing a session no longer voids a notice owed to the one before it"
    )
    restore = _flat(_block(app, _PERFORM_RESTORE))
    teardown = restore.find("discardDataForEndedSession() invalidateIdentity(nil) "
                            "auth.status = .unauthenticated cancelRestoreBackoff()")
    assert teardown != -1, "performRestore's dead-credential teardown moved — this scan has drifted"
    assert restore[teardown:].startswith(
            "discardDataForEndedSession() invalidateIdentity(nil) auth.status = .unauthenticated "
            "cancelRestoreBackoff() if deadCredentialNoticeOwed == generation { "
            'currentError = .sessionEnded(message: "") } deadCredentialNoticeOwed = nil return }'), (
        "a session that looked signed in, re-checked and found dead, ends with no word — or every "
        "launch with an expired credential is told its session ended"
    )


def _check_a_sign_in_never_publishes_another_accounts_profile(s: dict[str, str]) -> None:
    adopt = _flat(_block(s["auth"], _ADOPT))
    tail = adopt[adopt.rindex("try undoIfSuperseded(attempt, epoch: epoch)"):]
    assert re.fullmatch(
        r"try undoIfSuperseded\(attempt, epoch: epoch\) "
        r"if let accountId, !accountId\.isEmpty, profile\.id\.lowercased\(\) != accountId\.lowercased\(\) \{ "
        r'Self\.log\.error\("[^"\\]*"\) '
        r"throw SignedInProfileUnavailable\(underlying: CancellationError\(\), epoch: epoch, accountId: accountId\) \} "
        r"return profile \}", tail), (
        "a sign-in publishes the profile of another account than the one the server signed in (a "
        "refresh of the earlier session landed its token over the sign-in's), or ends the session for it"
    )


def _check_a_refused_chat_turn_is_dropped_unreconciled(s: dict[str, str]) -> None:
    turn = _flat(_block(s["chat"], _STREAM_TURN))
    cleanup = ("cancelReveal() if let id = liveId { messages.removeAll { $0.id == id } } "
               "streamingMessageId = nil isStreaming = false ")
    assert turn.count(cleanup) == 1, "the chat stream's failure path moved — this scan has drifted"
    after = turn[turn.index(cleanup) + len(cleanup):]
    assert after.startswith("if AppError.from(error).isCancellation { isAITyping = false return } "
                            "if Self.isTerminalPreflightRefusal(error) {"), (
        "a chat turn the client refused across an account change is reconciled with the new "
        "account's token, or reported to it"
    )


GUARDS: dict[str, Callable[[dict[str, str]], None]] = {
    "dead_path_cas": _check_dead_path_clears_only_the_refused_session_before_the_handler,
    "account_tie": _check_every_transport_ties_its_send_to_its_account,
    "account_check": _check_the_account_check_is_a_silent_readable_only_refusal,
    "sign_in_hold": _check_no_auth_error_overtakes_a_sign_in,
    "dead_credential_notice": _check_a_rechecked_session_that_is_dead_says_so,
    "adopted_profile_account": _check_a_sign_in_never_publishes_another_accounts_profile,
    "chat_refusal": _check_a_refused_chat_turn_is_dropped_unreconciled,
}


def _sources() -> dict[str, str]:
    return {key: path.read_text(encoding="utf-8") for key, path in _PATHS.items()}


def _stripped(raw: dict[str, str]) -> dict[str, str]:
    return {k: _strip_swift_comments(v) for k, v in raw.items()}


@pytest.mark.parametrize("name", sorted(GUARDS))
def test_guard_holds_on_the_real_source(name):
    GUARDS[name](_stripped(_sources()))


# ── Mutations: applied to the RAW source (comments included), then stripped, as the real run ──

_I8, _I12, _I16, _I20 = " " * 8, " " * 12, " " * 16, " " * 20


def _replace(old: str, new: str, *, count: int = 1) -> Callable[[str], str]:
    def edit(src: str) -> str:
        assert src.count(old) == count, f"mutation anchor occurs {src.count(old)}x (want {count}): {old!r}"
        return src.replace(old, new, 1)
    return edit


def _in(header: str, edit: Callable[[str], str]) -> Callable[[str], str]:
    """Apply `edit` to one declaration's body only."""
    def mutate(src: str) -> str:
        assert src.count(header) == 1, f"expected exactly one {header!r}"
        at = src.index(header) + len(header)
        start, end = src.find("{", at), _block_end(src, at)
        return src[:start] + edit(src[start:end]) + src[end:]
    return mutate


def _drop_block(opening: str) -> Callable[[str], str]:
    """Cut the block that starts at `opening` (once), with the newline after its `}`."""
    def edit(src: str) -> str:
        assert src.count(opening) == 1, f"mutation anchor occurs {src.count(opening)}x (want 1): {opening!r}"
        at = src.index(opening)
        return src[:at] + src[_block_end(src, at) + 1:]
    return edit


_HANDLER_LINE = f"{_I8}await authFailureHandler?(.credentialRejected)\n"
_SWAP_LINE = f"{_I8}let carriedStillArmed = armedToken.withLock {{ slot -> Bool in\n"
_CAS_GUARD = "guard current == carried || Self.isSameSession(current, carried) else { return false }"
_HOLD_OPENING = f"{_I8}if appError.isAuthError, !signInsInFlight.isEmpty {{"

# (id, source key, mutate, guard, the message it must fail WITH)
MUTATIONS = [
    # F2: the clear runs after the handler, as it did.
    ("cas-after-handler", "client",
     _in(_HUAF, lambda b: _replace(_SWAP_LINE, _HANDLER_LINE + _SWAP_LINE)(_replace(_HANDLER_LINE, "")(b))),
     "dead_path_cas", "does not clear the refused credential before the session handler runs"),
    # F4: another token armed, yet the refusal is reported (the transport rethrows the 401 → sign-out).
    ("cas-mismatch-returns", "client",
     _in(_HUAF, _replace(f"{_I12}throw CancellationError()\n", f"{_I12}return false\n")),
     "dead_path_cas", "not refused as a cancellation"),
    ("cas-mismatch-tells-handler", "client",
     _in(_HUAF, _replace(f"{_I12}throw CancellationError()\n",
                         f"{_I12}await authFailureHandler?(.credentialRejected)\n{_I12}throw CancellationError()\n")),
     "dead_path_cas", "still reaches the session handler"),
    ("late-clear-after-handler", "client",
     _in(_HUAF, _replace(_HANDLER_LINE, _HANDLER_LINE + f"{_I8}authToken = nil\n")),
     "dead_path_cas", "does more after the session handler runs"),
    ("huaf-takes-no-carried-token", "client",
     _replace("_ error: APIError, endpoint: APIEndpoint, carried: String?\n",
              "_ error: APIError, endpoint: APIEndpoint, carried: String? = nil\n"),
     "dead_path_cas", "no longer takes the token the refused request carried"),
    # A1: a rotation of the refused request's own session is that session.
    ("cas-ignores-a-rotation", "client",
     _in(_HUAF, _replace(_CAS_GUARD, "guard current == carried else { return false }")),
     "dead_path_cas", "takes a rotation of the refused request's own session for another session"),
    ("same-session-on-the-account", "client",
     _in(_SAME_SESSION, _replace("return session == sessionFamily(of: carried)",
                                 "return WidgetJWT.subject(of: token) == WidgetJWT.subject(of: carried)")),
     "dead_path_cas", "isSameSession no longer compares the two tokens' session families"),
    ("sessionless-tokens-match", "client",
     _in(_SAME_SESSION, _replace("guard let carried, let session = sessionFamily(of: token) else { return false }",
                                 "guard let carried else { return false }\n        let session = sessionFamily(of: token)")),
     "dead_path_cas", "or matches two tokens that carry none"),
    ("session-family-case-sensitive", "client",
     _in(_FAMILY, _replace("return sid.lowercased()", "return sid")),
     "dead_path_cas", "sessionFamily is no longer the token's lowercased `sid` claim"),
    # C7: the refusal's log line carries no value.
    ("refusal-logs-a-value", "client",
     _in(_HUAF, _replace('Self.accountLog.notice("a refused credential',
                         'Self.accountLog.notice("\\(endpoint.path) a refused credential')),
     "dead_path_cas", "the dead path's refusal logs a value"),
    # F1: the capture, the check after the pre-flight, each `.refreshed` arm, each 5xx retry.
    ("capture-after-preflight", "client",
     _in(_TRANSPORTS["downloadData"], _replace(
         f"{_I8}let startedFor = tie?.account ?? account(of: authToken)\n{_I8}await refreshArmedTokenIfExpired(for: endpoint)\n",
         f"{_I8}await refreshArmedTokenIfExpired(for: endpoint)\n{_I8}let startedFor = tie?.account ?? account(of: authToken)\n")),
     "account_tie", "downloadData: a re-send reads the armed token again"),
    ("stream-capture-after-preflight", "client",
     _in(_TRANSPORTS["openStream"], _replace(
         f"{_I8}let startedFor = account(of: authToken)\n{_I8}await refreshArmedTokenIfExpired(for: endpoint)\n",
         f"{_I8}await refreshArmedTokenIfExpired(for: endpoint)\n{_I8}let startedFor = account(of: authToken)\n")),
     "account_tie", "openStream: the account the request started for is not read before the pre-flight"),
    ("no-check-before-build", "client",
     _in(_TRANSPORTS["request(void)"], _replace(f"{_I8}try ensureSameAccount(as: startedFor)\n", "")),
     "account_tie", "request(void): the account the request started for is not read before the pre-flight"),
    ("check-moved-past-the-build", "client",
     _in(_TRANSPORTS["request<T>"], _replace(
         f"{_I8}try ensureSameAccount(as: startedFor)\n{_I8}let request = try buildRequest(for: endpoint)\n",
         f"{_I8}let request = try buildRequest(for: endpoint)\n{_I8}try ensureSameAccount(as: startedFor)\n")),
     "account_tie", "request<T>: the account the request started for is not read before the pre-flight"),
    ("stream-refresh-resend-unchecked", "client",
     _in(_TRANSPORTS["openStream"], _replace(
         f"{_I16}if case .refreshed = outcome {{\n{_I20}try ensureSameAccount(as: account(of: carried))\n",
         f"{_I16}if case .refreshed = outcome {{\n")),
     "account_tie", "openStream: a request refreshed across an account change is re-sent"),
    ("refresh-check-on-the-current-token", "client",
     _in(_TRANSPORTS["request(void)"], _replace(
         f"{_I16}if case .refreshed = outcome {{\n{_I20}let tie = try resendTie(for: request, startedFor: startedFor)\n",
         f"{_I16}if case .refreshed = outcome {{\n{_I20}try ensureSameAccount(as: account(of: authToken))\n"
         f"{_I20}let tie = ResendTie(account(of: authToken))\n")),
     "account_tie", "request(void): a request refreshed across an account change is re-sent"),
    ("retry-unchecked", "client",
     _in(_TRANSPORTS["request<T>"], _replace(
         f"{_I16}let tie = try resendTie(for: request, startedFor: startedFor)\n"
         f"{_I16}return try await self.request(endpoint: endpoint, responseType: responseType, retryCount: retryCount - 1, "
         "allowAuthRetry: allowAuthRetry, tiedTo: tie)",
         f"{_I16}return try await self.request(endpoint: endpoint, responseType: responseType, retryCount: retryCount - 1, "
         "allowAuthRetry: allowAuthRetry)")),
     "account_tie", "request<T>: a 5xx retry is re-sent after its pause without checking the account"),
    ("dead-path-judges-the-current-token", "client",
     _in(_TRANSPORTS["downloadData"], _replace("carried: Self.bearer(of: request)) {", "carried: authToken) {")),
     "account_tie", "downloadData: the dead path judges a token other than the one the refused request carried"),
    ("stream-dead-path-judges-nothing", "client",
     _in(_TRANSPORTS["openStream"], _replace("endpoint: endpoint, carried: carried) {", "endpoint: endpoint, carried: nil) {")),
     "account_tie", "openStream: the dead path judges a token other than the one the refused request carried"),
    ("stream-carried-not-recorded", "client",
     _in(_STREAM_ONCE, _replace(f"{_I8}carried = Self.bearer(of: request)\n", "")),
     "account_tie", "openStreamOnce does not record the token each stream request is sent with"),
    ("stream-carried-recorded-after-send", "client",
     _in(_STREAM_ONCE, lambda b: _replace(
         f"{_I8}let (bytes, response) = try await session.bytes(for: request)\n",
         f"{_I8}let (bytes, response) = try await session.bytes(for: request)\n{_I8}carried = Self.bearer(of: request)\n")(
         _replace(f"{_I8}carried = Self.bearer(of: request)\n", "")(b))),
     "account_tie", "openStreamOnce does not record the token each stream request is sent with"),
    # C1: a `try?` around a dead-path call (review #4's X40).
    ("dead-path-try-swallows", "client",
     _in(_TRANSPORTS["request<T>"], _replace(
         "if try await handleUnrecoverableAuthFailure(error, endpoint: endpoint, carried: Self.bearer(of: request)) {",
         "if (try? await handleUnrecoverableAuthFailure(error, endpoint: endpoint, carried: Self.bearer(of: request))) == true {")),
     "account_tie", "request<T>: a dead-path call no longer passes its errors on"),
    ("sign-in-required-try-swallows", "client",
     _in(_TRANSPORTS["openStream"], _replace(
         "_ = try await handleUnrecoverableAuthFailure(error, endpoint: endpoint, carried: nil)",
         "_ = try? await handleUnrecoverableAuthFailure(error, endpoint: endpoint, carried: nil)")),
     "account_tie", "openStream: a dead-path call no longer passes its errors on"),
    # D2: the dead path's tokenless re-send, unchecked as it was.
    ("dead-path-resend-unchecked", "client",
     _in(_TRANSPORTS["downloadData"], _replace(
         f"carried: Self.bearer(of: request)) {{\n{_I20}let tie = try resendTie(for: request, startedFor: startedFor)\n"
         f"{_I20}return try await downloadData(endpoint: endpoint, retryCount: retryCount, allowAuthRetry: false, tiedTo: tie)",
         f"carried: Self.bearer(of: request)) {{\n"
         f"{_I20}return try await downloadData(endpoint: endpoint, retryCount: retryCount, allowAuthRetry: false)")),
     "account_tie", "downloadData: the dead path's tokenless re-send goes out with a token a sign-in armed"),
    # B3: a re-send keeps the account its first try went out for.
    ("resend-reads-the-slot-again", "client",
     _in(_TRANSPORTS["request<T>"], _replace("let startedFor = tie?.account ?? account(of: authToken)",
                                             "let startedFor = account(of: authToken)")),
     "account_tie", "request<T>: a re-send reads the armed token again instead of the account its first try"),
    ("resend-prefers-the-slot", "client",
     _in(_TRANSPORTS["request(void)"], _replace("let startedFor = tie?.account ?? account(of: authToken)",
                                                "let startedFor = account(of: authToken) ?? tie?.account")),
     "account_tie", "request(void): a re-send reads the armed token again instead of the account its first try"),
    ("resend-drops-its-tie", "client",
     _in(_TRANSPORTS["downloadData"], _replace("allowAuthRetry: allowAuthRetry, tiedTo: tie)",
                                               "allowAuthRetry: allowAuthRetry)")),
     "account_tie", "downloadData: a re-send does not hand on the account its first try went out for"),
    ("resend-tie-parameter-gone", "client",
     _replace(f"{_I8}allowAuthRetry: Bool = true,\n{_I8}tiedTo tie: ResendTie? = nil\n",
              f"{_I8}allowAuthRetry: Bool = true\n"),
     "account_tie", "request<T>: a re-send does not hand on the account its first try went out for"),
    ("tie-on-the-carried-token-only", "client",
     _in(_RESEND_TIE_HEADER, _replace("ResendTie(account(of: Self.bearer(of: request)) ?? startedFor)",
                                      "ResendTie(account(of: Self.bearer(of: request)))")),
     "account_tie", "resendTie no longer checks a re-send against, and ties it to"),
    ("tie-unchecked", "client",
     _in(_RESEND_TIE_HEADER, _replace(f"{_I8}try ensureSameAccount(as: tie.account)\n", "")),
     "account_tie", "resendTie no longer checks a re-send against, and ties it to"),
    ("tie-made-anywhere", "client",
     _in(_TIE_TYPE, _replace("fileprivate init(_ account: String?)", "init(_ account: String?)")),
     "account_tie", "ResendTie can be made, or read, outside APIClient"),
    ("stream-dead-path-resend-unchecked", "client",
     _in(_TRANSPORTS["openStream"], _replace(
         f"endpoint: endpoint, carried: carried) {{\n{_I20}try ensureSameAccount(as: account(of: carried))\n",
         "endpoint: endpoint, carried: carried) {\n")),
     "account_tie", "openStream: the dead path's tokenless re-send goes out with a token a sign-in armed"),
    # The check itself: silent, readable-only, never a value in the log.
    ("check-throws-an-auth-error", "client",
     _in(_ENSURE, _replace(f"{_I8}throw CancellationError()\n", f"{_I8}throw APIError.unauthorized\n")),
     "account_check", "the account check is not a silent cancellation"),
    ("check-refuses-an-unreadable-token", "client",
     _in(_ENSURE, _replace("guard let startedFor, let now = account(of: authToken), now != startedFor else { return }",
                           "guard let startedFor, account(of: authToken) != startedFor else { return }")),
     "account_check", "refuses more than a readable change"),
    ("check-logs-the-account", "client",
     _in(_ENSURE, _replace('Self.accountLog.notice("a request waited across an account change',
                           'Self.accountLog.notice("\\(now) a request waited across an account change')),
     "account_check", "the account check logs a value"),
    ("account-case-sensitive", "client",
     _in(_ACCOUNT, _replace("WidgetJWT.subject(of: token)?.lowercased()", "WidgetJWT.subject(of: token)")),
     "account_check", "no longer its lowercased `sub`"),
    ("bearer-reads-the-armed-token", "client",
     _in(_BEARER, _replace('guard let header = request.value(forHTTPHeaderField: "Authorization") else { return nil }',
                           'guard let header = request.value(forHTTPHeaderField: "X-Authorization") else { return nil }')),
     "account_check", "bearer(of:) no longer reads back exactly the token"),
    # F4 + A3 in AppState: every auth error held during a sign-in, then one re-check.
    ("auth-error-signs-out-during-a-sign-in", "app",
     _in(_HANDLE_ERROR, _drop_block(_HOLD_OPENING)),
     "sign_in_hold", "an auth error signs out, or is shown, while a sign-in runs"),
    ("auth-error-hold-only-session-ended", "app",
     _in(_HANDLE_ERROR, _replace("if appError.isAuthError, !signInsInFlight.isEmpty {",
                                 "if case .sessionEnded = appError, !signInsInFlight.isEmpty {")),
     "sign_in_hold", "an auth error signs out, or is shown, while a sign-in runs"),
    ("auth-error-hold-shows-it", "app",
     _in(_HANDLE_ERROR, _replace(f"{_I12}restoreHeldForSignIn = true\n",
                                 f"{_I12}restoreHeldForSignIn = true\n{_I12}currentError = appError\n")),
     "sign_in_hold", "an auth error held during a sign-in is not recorded for the re-check, or does more"),
    ("auth-error-hold-not-recorded", "app",
     _in(_HANDLE_ERROR, _replace(f"{_I12}authErrorHeldForSignIn = true\n", "")),
     "sign_in_hold", "an auth error held during a sign-in is not recorded for the re-check, or does more"),
    ("session-ended-signs-out-nobody", "app",
     _in(_HANDLE_ERROR, _replace(
         "            guard auth.status == .authenticated || authService?.hasStoredToken == true else { return }\n", "")),
     "sign_in_hold", "a session-ended error signs out with no session to end"),
    ("held-auth-error-never-rechecked", "app",
     _in(_END_HOLD, _replace(f"{_I16}Task {{ await self.recheckSessionAfterHeldAuthError() }}\n", "")),
     "sign_in_hold", "is never re-checked"),
    ("held-auth-error-outlives-the-sign-in", "app",
     _in(_END_HOLD, _replace(f"{_I8}authErrorHeldForSignIn = false\n", "")),
     "sign_in_hold", "is not taken exactly when the last sign-in returns"),
    ("recheck-skips-the-refresh", "app",
     _in(_RECHECK, _replace("authService.fetchCurrentUser()", "authService.fetchCurrentUserNoRetry()")),
     "sign_in_hold", "the re-check after a held auth error"),
    ("recheck-ends-a-moved-session", "app",
     _in(_RECHECK, _replace("generation == credentialGeneration,\n", "\n")),
     "sign_in_hold", "the re-check after a held auth error"),
    ("recheck-ends-on-an-outage", "app",
     _in(_RECHECK, _replace("AppError.from(error).isAuthError, ", "")),
     "sign_in_hold", "the re-check after a held auth error"),
    ("recheck-ends-with-the-token-armed", "app",
     _in(_RECHECK, _replace("            handleError(error)\n", "            endSessionForDeadCredential()\n")),
     "sign_in_hold", "or ends the session some other way than handleError's"),
    ("held-mutation-failure-unsaid", "app",
     _in(_REPORT, _replace(
         f"{_I12}if !signInsInFlight.isEmpty {{\n"
         f"{_I16}showToast(\"Couldn't \\(action). Please try again.\", type: .error)\n{_I12}}}\n", "")),
     "sign_in_hold", "a mutation refused while a sign-in runs fails with no word"),
    # A4: a re-checked session found dead says so; nothing else does.
    ("rechecked-dead-session-unsaid", "app",
     _in(_PERFORM_RESTORE, _replace(
         f"{_I16}if deadCredentialNoticeOwed == generation {{\n"
         f"{_I20}currentError = .sessionEnded(message: \"\")\n{_I16}}}\n", "")),
     "dead_credential_notice", "a session that looked signed in, re-checked and found dead, ends with no word"),
    ("every-expired-launch-told", "app",
     _in(_PERFORM_RESTORE, _replace("if deadCredentialNoticeOwed == generation {", "if true {")),
     "dead_credential_notice", "every launch with an expired credential is told its session ended"),
    ("hold-end-owes-nothing", "app",
     _in(_END_HOLD, _replace(f"{_I20}deadCredentialNoticeOwed = credentialGeneration\n", "")),
     "dead_credential_notice", "endSignInHold sends a signed-in session to re-check its stored credential"),
    ("backstop-owes-nothing", "app",
     _in(_ESTABLISH, _replace(f"{_I16}deadCredentialNoticeOwed = credentialGeneration\n", "")),
     "dead_credential_notice", "the publish backstop sends a signed-in session to re-check its stored credential"),
    ("notice-outlives-publish", "app",
     _in(_ESTABLISH, _replace(f"{_I8}deadCredentialNoticeOwed = nil\n", "")),
     "dead_credential_notice", "publishing a session no longer voids a notice owed to the one before it"),
    # B1: another account's profile is never published, and never ends the session.
    ("foreign-profile-published", "auth",
     _in(_ADOPT, _drop_block(f"{_I8}if let accountId, !accountId.isEmpty, profile.id.lowercased() != accountId.lowercased() {{")),
     "adopted_profile_account", "a sign-in publishes the profile of another account"),
    ("foreign-profile-case-sensitive", "auth",
     _in(_ADOPT, _replace("profile.id.lowercased() != accountId.lowercased()", "profile.id != accountId")),
     "adopted_profile_account", "a sign-in publishes the profile of another account"),
    ("foreign-profile-ends-the-session", "auth",
     _in(_ADOPT, _replace("underlying: CancellationError(), epoch: epoch", "underlying: APIError.unauthorized, epoch: epoch")),
     "adopted_profile_account", "or ends the session for it"),
    # A5: a refused chat turn is dropped, never reconciled.
    ("chat-cancellation-reconciled", "chat",
     _in(_STREAM_TURN, _drop_block(f"{_I12}if AppError.from(error).isCancellation {{")),
     "chat_refusal", "a chat turn the client refused across an account change is reconciled"),
]


def test_every_guard_has_a_mutation():
    assert {guard for *_, guard, _ in MUTATIONS} == set(GUARDS)


@pytest.mark.parametrize("label,key,mutate,guard,message", MUTATIONS, ids=[m[0] for m in MUTATIONS])
def test_every_guard_kills_its_mutation(label, key, mutate, guard, message):
    raw = _sources()
    raw[key] = mutate(raw[key])
    with pytest.raises(AssertionError, match=re.escape(message)):
        GUARDS[guard](_stripped(raw))
