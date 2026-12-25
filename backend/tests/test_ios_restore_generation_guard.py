"""A superseded session restore must never act on the session that replaced it.

`AppState.performRestore` validates the credential it found at launch (or on a heal trigger)
across up to three network awaits: `/users/me`, a token refresh, and `/users/me` again. An
interactive sign-in or a sign-out can land during any of them; both bump `credentialGeneration`
(auth.md §5), which the restore captured before its first await.

THE HOLE: the dead-refresh branch, where the stored refresh token is rejected and the restore
ends the session (Keychain clear, client disarm, `discardDataForEndedSession()`,
`.unauthenticated`), was the one exit that never compared that counter. Cold launch starts a
restore with account A's stale credential; while it waits the user signs in as B; A's refresh
then 401s and the stale restore signed B out, wiping B's fresh session and every device-global
store. The refresh-succeeded retry read had the same gap for a sign-out: it adopted the
ex-user's profile and drove the app back to `.authenticated`.

THE OTHER ORDER (2026-12-24): the bump fences off a restore that was already running when the
sign-in began. One that STARTED after the bump (a foreground, the network coming back or a
refused request while the sign-in waited on the network) captured the sign-in's own generation,
so every guard above passed. It read the token the sign-in had just stored, and its transient
failure disarmed the client. The sign-in then published `.authenticated` over a client with no
token, which nothing heals for the rest of the app run. So no restore starts while a sign-in runs
(`signInInFlight`), and one asked for meanwhile runs when that sign-in returns, if the session
still needs it (`endSignInHold`).

Source scan (there is no XCTest target), comments stripped and every check scoped to the
brace-bounded declaration (.claude/rules/testing.md §3). `MUTATIONS` below breaks each property
once and asserts its guard fails; the same break was also made by hand in the real file.
The dead-refresh branch's `lastAuthenticatedUserId = nil` reset is also pinned by
`test_ios_widget_refresh_lifecycle.py`; here it only has to sit behind the guard.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import pytest

_APP_STATE = (
    Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios" / "Core" / "State" / "AppState.swift"
)

_RESTORE = "private func performRestore(trigger: String) async"
_WINDOW = "private func enterRestoringWindow(generation: UInt64) async"

# Either operand order; the else body must `return` (a log-only `if` is not a guard).
_GEN_GUARD = re.compile(
    r"guard\s+(?:generation\s*==\s*credentialGeneration|credentialGeneration\s*==\s*generation)"
    r"\s+else\s*\{[^{}]*?\breturn\b[^{}]*\}",
    re.S,
)
_DEAD_BRANCH = re.compile(r"if\s+AppError\.from\(error\)\.isAuthError\s*\{")

# Suspension points that wait on the NETWORK, i.e. long enough for a sign-in to land.
_NETWORK_AWAITS = ("try await fetchCurrentUserNoRetry()", "try await authService.refreshToken()")
# What a restore does to the session. After a network await, each one needs a guard first.
_SINKS = (
    "applyProfile(",
    "establishAuthenticatedSession(",
    "discardDataForEndedSession()",
    "authService.clearToken()",
    "auth.status = .unauthenticated",
)
# The dead-refresh teardown, in full. Every one must come after the branch's guard.
_TEARDOWN = (
    "authService.clearToken()",
    "apiClient.setAuthToken(nil)",
    "user = UserState()",
    "lastAuthenticatedUserId = nil",
    "discardDataForEndedSession()",
    "invalidateIdentity(nil)",
    "auth.status = .unauthenticated",
    "cancelRestoreBackoff()",
)
# Must be present, or the branch no longer ends the session and the scan has drifted.
_TEARDOWN_REQUIRED = (
    "authService.clearToken()",
    "lastAuthenticatedUserId = nil",
    "discardDataForEndedSession()",
    "auth.status = .unauthenticated",
)


# ── Scanning helpers ─────────────────────────────────────────────────────────────────

def _strip(src: str) -> str:
    """Drop `/* */` blocks, then `//` and `///` tails, keeping line structure.

    `(?<![:/])` keeps the `//` of a `https://` literal. The fix's own comment names
    `credentialGeneration`, `discardDataForEndedSession` and `clearToken`, so an un-stripped
    scan would pass on prose.
    """
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    return "\n".join(re.sub(r"(?<![:/])//.*$", "", line) for line in src.splitlines())


def _source() -> str:
    if not _APP_STATE.exists():
        pytest.fail(f"expected file is missing: {_APP_STATE}")
    return _strip(_APP_STATE.read_text(encoding="utf-8"))


def _block_at(src: str, idx: int) -> str:
    """The brace-balanced block opened by the first `{` at or after `idx`."""
    open_brace = src.find("{", idx)
    assert open_brace != -1, f"no block opens after offset {idx}"
    depth = 0
    for i in range(open_brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[open_brace : i + 1]
    raise AssertionError(f"unbalanced braces after offset {idx}")


def _block(src: str, header: str) -> str:
    start = src.find(header)
    assert start != -1, f"{header!r} not found — this scan has drifted"
    return _block_at(src, start + len(header))


def _dead_refresh_branch(restore: str) -> str:
    refresh = restore.find("try await authService.refreshToken()")
    assert refresh != -1, "the refresh await moved — this scan has drifted"
    m = _DEAD_BRANCH.search(restore, refresh)
    assert m, "the dead-refresh branch moved — this scan has drifted"
    return _block_at(restore, m.start())


# ── The guards ───────────────────────────────────────────────────────────────────────
#
# Each takes the stripped source and raises AssertionError when its property is gone.

def _check_generation_captured_before_first_await(src: str) -> None:
    restore = _block(src, _RESTORE)
    captured = restore.find("let generation = credentialGeneration")
    first_await = re.search(r"\bawait\b", restore)
    assert captured != -1, "performRestore no longer captures `credentialGeneration`"
    assert first_await and captured < first_await.start(), (
        "`generation` is captured after an await — a sign-in that lands before the capture "
        "is invisible to every guard below"
    )


def _check_dead_refresh_branch_is_guarded_first(src: str) -> None:
    dead = _dead_refresh_branch(_block(src, _RESTORE))
    m = _GEN_GUARD.search(dead)
    assert m, (
        "the dead-refresh branch ends the session without `guard generation == "
        "credentialGeneration else { return }` — a restore superseded by a sign-in signs the "
        "NEW account out and wipes its device-global state"
    )
    for token in _TEARDOWN_REQUIRED:
        assert token in dead, f"`{token}` is gone from the dead-refresh branch — this scan has drifted"
    for token in _TEARDOWN:
        idx = dead.find(token)
        if idx != -1:
            assert idx > m.end(), (
                f"`{token}` runs before the dead-refresh branch's generation guard — the "
                "teardown reaches a session the restore no longer owns"
            )


def _check_every_effect_after_a_network_await_is_guarded(src: str) -> None:
    """The general form: no exit of performRestore acts on a session it may not own."""
    restore = _block(src, _RESTORE)
    awaits = sorted(m.start() for tok in _NETWORK_AWAITS for m in re.finditer(re.escape(tok), restore))
    assert len(awaits) >= 3, f"expected fetch, refresh, retry fetch — found {len(awaits)} network awaits"
    checked = 0
    for token in _SINKS:
        for sink in re.finditer(re.escape(token), restore):
            preceding = [a for a in awaits if a < sink.start()]
            if not preceding:
                # The no-token branch: no NETWORK await precedes it. Its Keychain and App Group
                # reads do suspend, and their generation guards are pinned by
                # test_ios_launch_no_main_thread_keychain.py.
                continue
            segment = restore[preceding[-1] : sink.start()]
            assert _GEN_GUARD.search(segment), (
                f"`{token}` at offset {sink.start()} follows a network await with no generation "
                "guard between them — a sign-in or sign-out that landed during the await is undone"
            )
            checked += 1
    # Success applyProfile + establish, dead-refresh clearToken + discard + .unauthenticated,
    # retry applyProfile + establish. Fewer means the scan matched less than it should.
    assert checked >= 7, f"only {checked} post-await session effects found — this scan has drifted"


def _check_restoring_window_is_guarded(src: str) -> None:
    """The transient exits rely on `enterRestoringWindow` checking the CAPTURED generation."""
    window = _block(src, _WINDOW)
    m = _GEN_GUARD.search(window)
    disarm = window.find("apiClient.disarmAuthToken()")
    assert m and disarm != -1 and m.end() < disarm, (
        "enterRestoringWindow disarms the client before checking the generation — a restore "
        "superseded by a sign-in strips the new session's token"
    )
    # From the check to the identity bump in ONE main-actor turn (review 2026-12-24). Through an
    # actor hop (`await apiClient.setAuthToken(nil)`, as it was), a fan-out suspended in
    # `onAuthenticated` could resume between them, pass its identity fence and send its calls
    # with no token, owing nothing.
    after = window[m.end():]
    bump = after.find("noteCredentialDisarmed()")
    assert bump != -1 and after.find("apiClient.disarmAuthToken()") < bump < after.find(
        "auth.status = .restoring"), "enterRestoringWindow no longer disarms, then moves the identity"
    assert not re.search(r"\bawait\b", after), (
        "enterRestoringWindow suspends between its generation check and the identity bump"
    )
    restore = _block(src, _RESTORE)
    calls = restore.count("enterRestoringWindow(")
    captured = restore.count("enterRestoringWindow(generation: generation)")
    assert calls >= 3 and calls == captured, (
        f"{calls} enterRestoringWindow call(s), {captured} pass the captured `generation` — a "
        "live `credentialGeneration` always compares equal"
    )


# ── A restore that starts while a sign-in runs (2026-12-24) ───────────────────────────

_HOLD_END = "private func endSignInHold(_ generation: UInt64)"
_SIGN_INS = (
    "func signIn(email: String, password: String) async throws",
    "func signUp(",
    "func confirmEmail(",
    "func completeSocialSignIn(_ result: SocialSignInResult) async throws",
)
_HOLD_GUARD = re.compile(r"guard\s+signInInFlight\s*!=\s*credentialGeneration\s+else\s*\{([^{}]*)\}", re.S)


def _check_no_restore_starts_while_a_sign_in_runs(src: str) -> None:
    """Checked before the capture, with no await before it: a restore that started after a
    sign-in's bump took the sign-in's own generation and passed every guard above."""
    restore = _block(src, _RESTORE)
    m = _HOLD_GUARD.search(restore)
    assert m, (
        "performRestore starts while a sign-in is running — it takes the sign-in's own generation, "
        "and its transient failure disarms the token the sign-in then publishes as signed in"
    )
    held = m.group(1)
    assert "restoreHeldForSignIn = true" in held and re.search(r"\breturn\b", held), (
        "performRestore's hold drops the restore without recording it — a heal asked for during "
        "the sign-in is lost"
    )
    captured = restore.find("let generation = credentialGeneration")
    first_await = re.search(r"\bawait\b", restore)
    assert captured != -1 and m.end() < captured and first_await and m.end() < first_await.start(), (
        "performRestore checks for a running sign-in after its capture or after an await — a "
        "sign-in that began meanwhile is invisible to it"
    )


def _check_every_sign_in_holds_restores_until_it_returns(src: str) -> None:
    steps = ("credentialGeneration &+= 1", "let generation = credentialGeneration",
             "signInInFlight = generation", "defer { endSignInHold(generation) }")
    for header in _SIGN_INS:
        body = _block(src, header)
        idx = [body.find(step) for step in steps]
        assert -1 not in idx and idx == sorted(idx), (
            f"`{header}` does not hold restores back from its bump until it returns "
            "(`signInInFlight = generation`, then `defer { endSignInHold(generation) }`)"
        )
        first_await = re.search(r"\bawait\b", body)
        assert first_await and idx[-1] < first_await.start(), (
            f"`{header}` registers the end of its hold after an await — a throw from that await "
            "leaves every later restore held, and a stored credential never heals"
        )
        assert body.count("signInInFlight = ") == 1 and body.count("endSignInHold(") == 1, (
            f"`{header}` sets or ends the hold more than once — this scan has drifted"
        )


def _check_the_hold_ends_once_for_its_own_sign_in(src: str) -> None:
    end = _block(src, _HOLD_END)
    steps = (
        "guard signInInFlight == generation else { return }",
        "signInInFlight = nil",
        "guard restoreHeldForSignIn else { return }",
        "restoreHeldForSignIn = false",
        "guard hasUnusedStoredCredential, restoreBackoffTask == nil else { return }",
        'restoreSessionIfNeeded(trigger: "held-for-sign-in")',
    )
    idx = [end.find(step) for step in steps]
    assert -1 not in idx and idx == sorted(idx), (
        "endSignInHold no longer ends only its own sign-in's hold, or no longer runs the restore it "
        "held back — a heal asked for during the sign-in is lost, or a newer sign-in's hold ends early"
    )
    assert "restoreSession(trigger:" not in end, (
        "endSignInHold runs the held restore past its gate — a session the sign-in already settled "
        "is restored again"
    )


GUARDS: dict[str, Callable[[str], None]] = {
    "captured_before_await": _check_generation_captured_before_first_await,
    "dead_refresh_guarded_first": _check_dead_refresh_branch_is_guarded_first,
    "every_effect_guarded": _check_every_effect_after_a_network_await_is_guarded,
    "restoring_window_guarded": _check_restoring_window_is_guarded,
    "no_restore_while_sign_in": _check_no_restore_starts_while_a_sign_in_runs,
    "sign_ins_hold_restores": _check_every_sign_in_holds_restores_until_it_returns,
    "hold_ends_for_its_sign_in": _check_the_hold_ends_once_for_its_own_sign_in,
}


@pytest.mark.parametrize("name", sorted(GUARDS))
def test_guard_holds_on_the_real_source(name):
    GUARDS[name](_source())


# ── Mutations: each one breaks a property and must fail its guard ─────────────────────

_G = r"guard\s+generation\s*==\s*credentialGeneration\s+else\s*\{[^{}]*\}"


def _in(header: str, edit: Callable[[str], str]) -> Callable[[str], str]:
    """Apply `edit` to one declaration's body only, so a mutation cannot leak elsewhere."""
    def mutate(src: str) -> str:
        body = _block(src, header)
        start = src.find(body, src.find(header))
        return src[:start] + edit(body) + src[start + len(body):]
    return mutate


def _sub_once(pattern: str, new: str) -> Callable[[str], str]:
    def edit(body: str) -> str:
        out, n = re.subn(pattern, new, body, count=1, flags=re.S)
        assert n == 1, f"mutation pattern {pattern!r} not found"
        return out
    return edit


def _capture_late(body: str) -> str:
    assert "let generation = credentialGeneration" in body
    body = body.replace("let generation = credentialGeneration", "", 1)
    return body.replace(
        "await apiClient.setAuthToken(token)",
        "await apiClient.setAuthToken(token)\n        let generation = credentialGeneration",
        1,
    )


def _move_hold_after_the_read(body: str) -> str:
    m = _HOLD_GUARD.search(body)
    assert m, "the hold guard moved — this mutation no longer matches"
    body = body[: m.start()] + body[m.end():]
    anchor = "let storedToken = await authService.loadStoredToken()"
    assert anchor in body, "the Keychain read moved — this mutation no longer matches"
    return body.replace(anchor, anchor + "\n        " + m.group(0), 1)


def _move_defer_after_first_await(body: str) -> str:
    hold_end = "defer { endSignInHold(generation) }"
    anchor = "let profile = try await authService.confirmEmail(email: email, code: code, password: password)"
    assert hold_end in body and anchor in body, "confirmEmail moved — this mutation no longer matches"
    body = body.replace(hold_end, "", 1)
    return body.replace(anchor, anchor + "\n            " + hold_end, 1)


# `isAuthError\s*\{` skips the first catch's `guard AppError.from(error).isAuthError else {`,
# so the first match is the dead-refresh branch.
MUTATIONS: list[tuple[str, str, Callable[[str], str]]] = [
    # 2026-12-24: a restore that starts while a sign-in runs.
    ("hold-removed", "no_restore_while_sign_in", _in(_RESTORE, _sub_once(_HOLD_GUARD.pattern, ""))),
    ("hold-forgets-the-restore", "no_restore_while_sign_in",
     _in(_RESTORE, _sub_once(r"restoreHeldForSignIn = true", ""))),
    ("hold-after-the-read", "no_restore_while_sign_in", _in(_RESTORE, _move_hold_after_the_read)),
    ("sign-in-no-hold", "sign_ins_hold_restores",
     _in(_SIGN_INS[0], _sub_once(r"signInInFlight = generation", ""))),
    ("sign-up-ends-at-once", "sign_ins_hold_restores",
     _in(_SIGN_INS[1], _sub_once(r"defer \{ endSignInHold\(generation\) \}", "endSignInHold(generation)"))),
    ("confirm-defer-late", "sign_ins_hold_restores", _in(_SIGN_INS[2], _move_defer_after_first_await)),
    ("social-no-defer", "sign_ins_hold_restores",
     _in(_SIGN_INS[3], _sub_once(r"defer \{ endSignInHold\(generation\) \}", ""))),
    ("hold-end-any-sign-in", "hold_ends_for_its_sign_in",
     _in(_HOLD_END, _sub_once(r"guard signInInFlight == generation else \{ return \}", ""))),
    ("hold-end-drops-held", "hold_ends_for_its_sign_in",
     _in(_HOLD_END, _sub_once(r'Task \{ await restoreSessionIfNeeded\(trigger: "held-for-sign-in"\) \}', ""))),
    ("hold-end-ungated", "hold_ends_for_its_sign_in",
     _in(_HOLD_END, _sub_once(r"restoreSessionIfNeeded\(trigger:", "restoreSession(trigger:"))),
    ("hold-end-replays-twice", "hold_ends_for_its_sign_in",
     _in(_HOLD_END, _sub_once(r"restoreHeldForSignIn = false", ""))),
    ("dead-unguarded", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"(isAuthError\s*\{\s*)" + _G, r"\1"))),
    ("dead-unguarded-general", "every_effect_guarded",
     _in(_RESTORE, _sub_once(r"(isAuthError\s*\{\s*)" + _G, r"\1"))),
    ("dead-guard-after-clear", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"(isAuthError\s*\{\s*)(" + _G + r")(\s*)authService\.clearToken\(\)",
                             r"\1authService.clearToken()\3\2"))),
    ("dead-live-read", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"(isAuthError\s*\{\s*guard\s+)generation(\s*==)", r"\1credentialGeneration\2"))),
    ("dead-log-only", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"(isAuthError\s*\{\s*)guard\s+generation\s*==\s*credentialGeneration\s+else"
                             r"\s*\{([^{}]*?)return\s*\}",
                             r"\1if generation != credentialGeneration {\2}"))),
    ("dead-no-reset", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"(refreshToken\(\).*?)lastAuthenticatedUserId = nil", r"\1"))),
    ("success-unguarded", "every_effect_guarded",
     _in(_RESTORE, _sub_once(r"(try await fetchCurrentUserNoRetry\(\)\s*)" + _G, r"\1"))),
    ("retry-unguarded", "every_effect_guarded",
     _in(_RESTORE, _sub_once(r"(try await authService\.refreshToken\(\).*try await fetchCurrentUserNoRetry\(\)\s*)"
                             + _G, r"\1"))),
    ("capture-late", "captured_before_await", _in(_RESTORE, _capture_late)),
    ("window-unguarded", "restoring_window_guarded", _in(_WINDOW, _sub_once(_G, ""))),
    # Review 2026-12-24: the actor-hop disarm it had, and a suspension before the identity bump.
    ("window-hop-disarm", "restoring_window_guarded",
     _in(_WINDOW, _sub_once(r"_ = apiClient\.disarmAuthToken\(\)", "await apiClient.setAuthToken(nil)"))),
    ("window-yield-before-bump", "restoring_window_guarded",
     _in(_WINDOW, _sub_once(r"noteCredentialDisarmed\(\)", "await Task.yield()\n        noteCredentialDisarmed()"))),
    ("window-no-bump", "restoring_window_guarded", _in(_WINDOW, _sub_once(r"noteCredentialDisarmed\(\)", ""))),
    ("window-live-arg", "restoring_window_guarded",
     _in(_RESTORE, _sub_once(r"enterRestoringWindow\(generation: generation\)",
                             "enterRestoringWindow(generation: credentialGeneration)"))),
]


@pytest.mark.parametrize("label,guard,mutate", MUTATIONS, ids=[m[0] for m in MUTATIONS])
def test_every_guard_kills_its_mutation(label, guard, mutate):
    source = _source()
    mutated = mutate(source)
    assert mutated != source, f"mutation {label!r} changed nothing — it no longer matches the source"
    with pytest.raises(AssertionError):
        GUARDS[guard](mutated)


def test_every_guard_has_a_mutation():
    """A guard with no mutation is one nobody has seen fail."""
    covered = {guard for _, guard, _ in MUTATIONS}
    assert covered == set(GUARDS), f"guards with no mutation: {sorted(set(GUARDS) - covered)}"


def test_the_comment_stripper_actually_strips():
    """The CONTROL: every guarded token, written only in comments, must vanish."""
    prose = (
        "// guard generation == credentialGeneration else { return }\n"
        "/// discardDataForEndedSession()  authService.clearToken()\n"
        "/* let generation = credentialGeneration\n   lastAuthenticatedUserId = nil */\n"
        'let url = "https://example.com"  // applyProfile(profile)\n'
        "    // guard signInInFlight != x else { restoreHeldForSignIn = true }  endSignInHold(g)\n"
    )
    code = _strip(prose)
    for token in ("credentialGeneration", "discardDataForEndedSession", "clearToken",
                  "lastAuthenticatedUserId", "applyProfile", "signInInFlight",
                  "restoreHeldForSignIn", "endSignInHold"):
        assert token not in code, f"{token!r} survived the stripper"
    assert "https://example.com" in code, "the stripper ate a URL literal"
    assert len(code.splitlines()) == len(prose.splitlines()), "the stripper must keep line structure"
