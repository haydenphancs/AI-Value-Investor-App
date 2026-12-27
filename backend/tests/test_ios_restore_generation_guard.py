"""A superseded session restore, or a superseded sign-in, must never act on the session that
replaced it.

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
token, which nothing heals for the rest of the app run. So no restore starts while a sign-in runs,
and one asked for meanwhile runs once no sign-in is left, if the session still needs it.

THE REVIEW OF THAT FIX (2026-12-24, wf_096a1f48-496) found the hold was one slot: a second
sign-in took it over, and the FIRST one's end released it while the second still ran. So:
  • the hold is a SET of running sign-ins (`signInsInFlight`), each inserting its own generation
    and removing it in a `defer`, and it ends only when the set is empty (`endSignInHold`);
  • a sign-in overtaken by a newer sign-in or a sign-out adopts nothing (`AuthService`'s
    `ensureNotSuperseded`), undoes an adoption overtaken during its profile read
    (`undoIfSuperseded`) and publishes nothing (`AppState.ensureSignInIsCurrent`);
  • `.authenticated` is never published over a client with no token (the backstop in
    `establishAuthenticatedSession`);
  • a restore arms its token in the turn of its generation check, re-checks before spending the
    refresh token, and a joined, held or refused trigger is replayed when the hold ends;
  • a fired backoff clears its handle, and a restore clears its own slot.

Source scan (there is no XCTest target), comments stripped and every check scoped to the
brace-bounded declaration (.claude/rules/testing.md §3). `MUTATIONS` below breaks each property
once and asserts its guard fails with ITS message; the same breaks were also made by hand in the
real files. The dead-refresh branch's `lastAuthenticatedUserId = nil` reset is also pinned by
`test_ios_widget_refresh_lifecycle.py`; here it only has to sit behind the guard. The refresh's
superseded catch is pinned by `test_ios_transient_refresh_keeps_session.py` (T7, m73b-m73d) and
the synchronous arm's one caller by `test_signout_and_session_hygiene.py`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_FILES = {
    "app": _IOS / "Core" / "State" / "AppState.swift",
    "auth": _IOS / "Core" / "Services" / "AuthService.swift",
}

_RESTORE = "private func performRestore(trigger: String) async"
# Synchronous (review 2026-12-24 #3, R4-HOLD-1): one main-actor turn the compiler enforces, and the
# synchronous `endSignInHold` settles through it.
_WINDOW = "private func enterRestoringWindow(generation: UInt64)"
_RESTORE_SESSION = "func restoreSession(trigger: String) async"
_BACKOFF = "private func scheduleRestoreBackoff()"
_HANDLE_AUTH_FAILURE = "func handleAuthFailure(_ failure: AuthFailure) async"
_ESTABLISH = "private func establishAuthenticatedSession(userId: String) async"
_HOLD_END = "private func endSignInHold(_ generation: UInt64)"
_FRESH = "private func restoreFresh(trigger: String, unlessRetryScheduled: Bool = false) async"
_DISARM_FOR_SIGN_IN = "private func disarmForSignIn()"
_ENSURE_CURRENT = "private func ensureSignInIsCurrent(_ generation: UInt64) throws"
_CONFIGURE = "func configure(apiClient: APIClient, authService: AuthService)"
_SIGN_OUT = "func signOut()"
_DEAD_END = "private func endSessionForDeadCredential()"
_SIGN_INS = (
    "func signIn(email: String, password: String) async throws",
    "func signUp(",
    "func confirmEmail(",
    "func completeSocialSignIn(_ result: SocialSignInResult) async throws",
)

_AUTH_SIGN_INS = (
    "func signIn(email: String, password: String) async throws -> UserProfile",
    "func confirmEmail(email: String, code: String, password: String) async throws -> UserProfile",
    "func signUp(",
    "func signInWithProvider(",
    "func exchangeSupabaseSession(accessToken supabaseToken: String) async throws -> UserProfile",
)
_ADOPT_PROFILE = "private func adoptedSessionProfile("
_ENSURE_NOT_SUPERSEDED = "private func ensureNotSuperseded(_ attempt: UInt64?) throws"
_UNDO_IF_SUPERSEDED = "private func undoIfSuperseded(_ attempt: UInt64?, epoch: Int) throws"
_IS_SUPERSEDED = "private func isSuperseded(_ attempt: UInt64?) -> Bool"

# Either operand order; the else body must `return` (a log-only `if` is not a guard).
_GEN_GUARD = re.compile(
    r"guard\s+(?:generation\s*==\s*credentialGeneration|credentialGeneration\s*==\s*generation)"
    r"\s+else\s*\{[^{}]*?\breturn\b[^{}]*\}",
    re.S,
)
# The hold, wherever a restore or a session end could start while a sign-in runs.
_SET_HOLD = re.compile(r"guard\s+signInsInFlight\.isEmpty\s+else\s*\{([^{}]*)\}", re.S)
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
    "apiClient.disarmAuthToken()",
)
# The dead-refresh teardown, in full. Every one must come after the branch's guard. Its disarm is
# the synchronous one since review 2026-12-24 (item H); the actor-hop form stays listed so a revert
# is still ordered.
_TEARDOWN = (
    "authService.clearToken()",
    "apiClient.disarmAuthToken()",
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


def _source(key: str = "app") -> str:
    path = _FILES[key]
    if not path.exists():
        pytest.fail(f"expected file is missing: {path}")
    return _strip(path.read_text(encoding="utf-8"))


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
    """The brace-balanced block opened by the first `{` at or after `idx`."""
    return src[src.find("{", idx) : _block_end(src, idx)]


def _block(src: str, header: str) -> str:
    start = src.find(header)
    assert start != -1, f"{header!r} not found — this scan has drifted"
    return _block_at(src, start + len(header))


def _span(src: str, header: str) -> tuple[int, int]:
    """`[start, end)` of the body after the ONLY occurrence of `header`."""
    assert src.count(header) == 1, f"expected exactly one {header!r}, found {src.count(header)}"
    at = src.index(header) + len(header)
    return src.find("{", at), _block_end(src, at)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _dead_refresh_branch(restore: str) -> str:
    refresh = restore.find("try await authService.refreshToken()")
    assert refresh != -1, "the refresh await moved — this scan has drifted"
    m = _DEAD_BRANCH.search(restore, refresh)
    assert m, "the dead-refresh branch moved — this scan has drifted"
    return _block_at(restore, m.start())


def _line_at(src: str, at: int) -> str:
    return src[src.rfind("\n", 0, at) + 1 : src.find("\n", at)].strip()


# ── The restore's own fences ─────────────────────────────────────────────────────────
#
# Each guard takes the stripped source of ONE file (`GUARDS` says which) and raises
# AssertionError when its property is gone.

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
    # Round 5 item H, pinned (review 2026-12-24 #3, R45T-1): the teardown disarms synchronously,
    # and nothing between its guard and `.unauthenticated` suspends or defers, so a fan-out
    # suspended in `onAuthenticated` cannot resume for the session being ended.
    assert re.search(r"^[ \t]*_ = apiClient\.disarmAuthToken\(\)$", dead, re.M), (
        "the dead-refresh teardown no longer disarms the client synchronously"
    )
    end = dead.find("auth.status = .unauthenticated", m.end())
    assert end != -1 and not re.search(r"\bawait\b|\bTask\s*\{", dead[m.end():end]), (
        "the dead-refresh teardown suspends or defers between its generation guard and `.unauthenticated`"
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
    assert re.search(re.escape(_WINDOW) + r"\s*\{", src), (
        "enterRestoringWindow is no longer synchronous — a suspension can split its generation "
        "check from the identity bump, and the synchronous endSignInHold cannot settle through it"
    )
    window = _block(src, _WINDOW)
    m = _GEN_GUARD.search(window)
    # A statement of its own: in a `Task { … }` the disarm runs in a later turn, as the hop did.
    sync = re.search(r"^[ \t]*_ = apiClient\.disarmAuthToken\(\)$", window, re.M)
    assert sync, "enterRestoringWindow's disarm is not the synchronous one (`_ = apiClient.disarmAuthToken()`)"
    disarm = sync.start()
    assert m and m.end() < disarm, (
        "enterRestoringWindow disarms the client before checking the generation — a restore "
        "superseded by a sign-in strips the new session's token"
    )
    # From the check to the identity bump in ONE main-actor turn (review 2026-12-24). Through an
    # actor hop (`await apiClient.setAuthToken(nil)`, as it was), a fan-out suspended in
    # `onAuthenticated` could resume between them, pass its identity fence and have its calls
    # refused before they were sent (no token), owing nothing.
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


def _check_the_restore_arms_in_its_turn_and_rechecks_before_refreshing(src: str) -> None:
    """Review 2026-12-24, item 5. Armed through an actor hop, a sign-in that began during the hop
    had its disarm overwritten by this restore's older token. And a refresh started after a
    sign-in began spent THIS credential's refresh token and saved and armed the rotated pair."""
    restore = _block(src, _RESTORE)
    assert restore.count("apiClient.armAuthToken(token)") == 1 and "setAuthToken(token)" not in restore, (
        "performRestore arms its token through the actor hop — a sign-in that begins during the "
        "hop has its disarm overwritten by this restore's older token"
    )
    fetch = restore.index("try await fetchCurrentUserNoRetry()")
    do_at = restore.rfind("do {", 0, fetch)
    catch = re.compile(r"\s*catch\s*\{").match(restore, _block_end(restore, do_at))
    assert catch, "the profile read's catch moved — this scan has drifted"
    refresh = restore.index("try await authService.refreshToken()")
    assert _GEN_GUARD.search(restore, _block_end(restore, catch.start()), refresh), (
        "performRestore refreshes without re-checking the generation after its profile read — a "
        "sign-in that began meanwhile has the old credential's rotated pair saved and armed under it"
    )


# ── No restore starts while a sign-in runs (2026-12-24) ───────────────────────────────

def _check_no_restore_starts_while_a_sign_in_runs(src: str) -> None:
    """The method's FIRST statement: a restore started after a sign-in's bump took the sign-in's
    own generation and passed every guard above."""
    restore = _block(src, _RESTORE)
    m = _SET_HOLD.search(restore)
    assert m, (
        "performRestore starts while a sign-in is running — it takes the sign-in's own generation, "
        "and its transient failure disarms the token the sign-in then publishes as signed in"
    )
    assert restore[1 : m.start()].strip() == "", (
        "performRestore's sign-in hold is not its first statement — what runs before it (the "
        "capture, a read, an await) takes a running sign-in's generation as its own"
    )
    held = m.group(1)
    assert "restoreHeldForSignIn = true" in held and re.search(r"\breturn\b", held), (
        "performRestore's hold drops the restore without recording it — a heal asked for during "
        "the sign-in is lost"
    )


def _check_every_sign_in_holds_restores_until_it_returns(src: str) -> None:
    steps = ("credentialGeneration &+= 1", "let generation = credentialGeneration",
             "signInsInFlight.insert(generation)", "defer { endSignInHold(generation) }",
             "cancelRestoreBackoff()", "disarmForSignIn()")
    for header in _SIGN_INS:
        body = _block(src, header)
        idx = [body.find(step) for step in steps]
        assert -1 not in idx and idx == sorted(idx), (
            f"`{header}` does not begin by holding restores back: bump, capture, "
            "`signInsInFlight.insert(generation)`, `defer { endSignInHold(generation) }`, then "
            "`cancelRestoreBackoff()` and `disarmForSignIn()`"
        )
        do_at = re.search(r"\bdo\s*\{", body)
        first_await = re.search(r"\bawait\b", body)
        assert do_at and first_await and idx[-1] < do_at.start() <= first_await.start(), (
            f"`{header}` registers the end of its hold after an await — a throw from that await "
            "leaves every later restore held, and a stored credential never heals"
        )
        defer_at = idx[3]
        assert body[:defer_at].count("{") - body[:defer_at].count("}") == 1, (
            f"`{header}` ends its hold inside a nested block — it ends before the sign-in has "
            "settled the session, and a restore starts while it still is"
        )
        assert body.count("signInsInFlight.insert(") == 1 and body.count("endSignInHold(") == 1, (
            f"`{header}` sets or ends the hold more than once — this scan has drifted"
        )


def _check_the_hold_set_is_written_only_by_the_sign_ins(src: str) -> None:
    """Each sign-in inserts its own generation, `endSignInHold` removes it: nothing else may
    write the set. A sign-out that emptied it released a hold the running sign-in still needs."""
    insert_at = {header: _span(src, header) for header in _SIGN_INS}
    end_at = _span(src, _HOLD_END)
    stray, inserts, removes = [], {h: 0 for h in _SIGN_INS}, 0
    for m in re.finditer(r"\bsignInsInFlight\b", src):
        rest = src[m.end():]
        if re.match(r":\s*Set<UInt64>\s*=\s*\[\]", rest):
            continue
        if re.match(r"\.(isEmpty|count)\b", rest):
            continue
        if rest.startswith(".insert(generation)"):
            owner = [h for h, (a, b) in insert_at.items() if a <= m.start() < b]
            if owner:
                inserts[owner[0]] += 1
                continue
        if rest.startswith(".remove(generation)") and end_at[0] <= m.start() < end_at[1]:
            removes += 1
            continue
        stray.append(_line_at(src, m.start()))
    assert not stray, (
        f"signInsInFlight is written outside the four sign-ins' inserts and endSignInHold's "
        f"remove: {stray} — a running sign-in's hold ends early, or never"
    )
    assert all(n == 1 for n in inserts.values()) and removes == 1, (
        f"signInsInFlight inserts {inserts} / removes {removes} — this scan has drifted"
    )


def _check_every_bump_is_a_sign_in_or_the_sign_out(src: str) -> None:
    """A bump begins a new generation, and restores read it. Each of the four sign-ins holds
    restores back under its bump; `signOut` does not (it leaves nothing to restore). A bump
    anywhere else is a path nobody has checked against the hold."""
    owners = {header: _span(src, header) for header in (*_SIGN_INS, _SIGN_OUT)}
    counts = {header: 0 for header in owners}
    stray = []
    for m in re.finditer(r"\bcredentialGeneration\s*(&?\+=|=(?!=))", src):
        owner = [h for h, (a, b) in owners.items() if a <= m.start() < b]
        if owner and m.group(1) == "&+=":
            counts[owner[0]] += 1
        else:
            stray.append(_line_at(src, m.start()))
    assert not stray, (
        f"credentialGeneration is moved outside the four sign-ins and signOut: {stray} — a new "
        "sign-in path must hold restores back (`signInsInFlight`) and gate its adoption like the "
        "four do; a new sign-out path must not hold. Add it here once it does"
    )
    assert all(n == 1 for n in counts.values()), f"bumps per path {counts} — this scan has drifted"


def _check_the_hold_ends_once_the_last_sign_in_returns(src: str) -> None:
    end = _block(src, _HOLD_END)
    assert re.match(r"\{\s*guard\s+signInsInFlight\.remove\(generation\)\s*!=\s*nil\s+else\s*\{\s*return\s*\}",
                    end), "endSignInHold does not end only its own sign-in's hold"
    others = _SET_HOLD.search(end)
    assert others and re.search(r"\breturn\b", others.group(1)), (
        "endSignInHold acts while another sign-in still runs — that sign-in's restore hold ends "
        "with this one's"
    )
    rest = end[others.end():]
    held, reset = rest.find("let held = restoreHeldForSignIn"), rest.find("restoreHeldForSignIn = false")
    assert -1 < held < reset, "endSignInHold does not take the held restore exactly once"
    signed_in = re.search(r"guard\s+auth\.status\s*!=\s*\.authenticated\s+else\s*\{", rest)
    disarm = rest.find("if apiClient.disarmAuthToken() != nil {")
    signed = _block_at(rest, signed_in.start()) if signed_in else ""
    assert signed_in and reset < signed_in.start() and (disarm == -1 or _block_end(rest, signed_in.start()) < disarm) \
            and re.search(r"\breturn\s*\}$", signed) and "disarmAuthToken" not in signed, (
        "endSignInHold can reach a signed-in session — it would disarm the token it was just "
        "signed in with"
    )
    # Review 2026-12-24 #3, R4-HOLD-1: signed in, but the client carries no token (a credential
    # refused during the sign-in is cleared from the client before the handler holds it). Every
    # heal trigger skips a signed-in session, so it is settled here, as the publish backstop does.
    unarmed = re.search(r"guard\s+apiClient\.isArmed\s+else\s*\{", signed)
    assert unarmed, "endSignInHold keeps a signed-in session that carries no token — nothing heals it"
    settle = _block_at(signed, unarmed.start())
    stored_branch = re.search(r"if\s+authService\.hasStoredToken\s*\{", settle)
    nothing = stored_branch and re.compile(r"\s*else\s*\{").match(settle, _block_end(settle, stored_branch.start()))
    assert stored_branch and "enterRestoringWindow(generation: credentialGeneration)" in _block_at(
        settle, stored_branch.start()), (
        "endSignInHold leaves a signed-in session with no token and a stored credential unchecked"
    )
    assert nothing and "endSessionForDeadCredential()" in _block_at(settle, nothing.start()) \
            and re.search(r"\breturn\s*\}$", settle), (
        "endSignInHold leaves a signed-in session with no token and nothing stored signed in"
    )
    assert disarm != -1 and all(step in _block_at(rest, disarm) for step in (
        "noteCredentialDisarmed()", "didWriteAsGuestWhileRestoring = true")), (
        "endSignInHold leaves a token on the client under a UI that is not signed in"
    )
    # After the disarm: the signed-in branch above has its own stored-credential check.
    stored = rest.find("if authService.hasStoredToken {", disarm)
    assert stored != -1 and disarm < stored, "endSignInHold no longer looks at the stored credential"
    chain = rest[stored:]
    held_branch = re.search(r"else\s+if\s+held\s*\{", chain)
    assert held_branch and 'restoreFresh(trigger: "held-for-sign-in")' in _block_at(chain, held_branch.start()), (
        "endSignInHold drops the restore it held back"
    )
    fallback = re.compile(r"\s*else\s*\{").match(chain, _block_end(chain, held_branch.start()))
    inner = _block_at(chain, 0)
    assert re.match(r"\{\s*if\s+restoreBackoffTask\s*!=\s*nil\s*\{", inner) and fallback \
            and "scheduleRestoreBackoff()" in _block_at(chain, fallback.start()), (
        "endSignInHold leaves a stored credential with no retry pending"
    )
    after_stored = re.compile(r"\s*else\s+if\s+auth\.status\s*==\s*\.restoring\s*\{").match(
        chain, _block_end(chain, 0))
    assert after_stored and 'restoreFresh(trigger: "sign-in-left-nothing")' in _block_at(chain, after_stored.start()), (
        "endSignInHold leaves `.restoring` with nothing stored unresolved — an overtaken sign-in "
        "may have undone the credential it stored over the earlier one"
    )
    assert not re.search(r"\brestoreSession(IfNeeded)?\(", end), (
        "endSignInHold joins the restore in flight — that one began before a sign-in that has "
        "since returned, settles nothing, and the trigger is lost"
    )


def _check_restore_fresh_never_joins_a_superseded_restore(src: str) -> None:
    fresh = _block(src, _FRESH)
    wait = re.search(r"if\s+let\s+inFlight\s*=\s*restoreTask\s*\{\s*await\s+inFlight\.value\s*\}", fresh)
    start = fresh.find("await restoreSession(trigger: trigger)")
    assert wait and start != -1 and wait.end() < start, (
        "restoreFresh joins the restore in flight — a superseded restore settles nothing and the "
        "trigger is lost"
    )
    status = re.search(r"guard\s+auth\.status\s*!=\s*\.authenticated\s+else\s*\{\s*return\s*\}", fresh)
    assert status and wait.end() < status.start() < start, (
        "restoreFresh restores a session that is already signed in"
    )
    # Review 2026-12-25 #6, nit 1: the fired backoff cleared its handle before calling, so a handle
    # set again after the wait is the retry the restore it waited on scheduled. Only that caller
    # skips: `endSignInHold` may call over a pending retry that will find nothing stored.
    skip = re.search(r"if unlessRetryScheduled, restoreBackoffTask != nil \{\s*"
                     r"(?:Self\.signInHoldLog\.info\(\"[^\"\n]*\"\)\s*)?return\s*\}", fresh)
    assert (skip and status.end() < skip.start() and skip.end() < start
            and fresh.count("restoreBackoffTask") == 1 and fresh.count("unlessRetryScheduled") == 1), (
        "restoreFresh no longer starts nothing exactly when the fired backoff finds, after the wait, "
        "the retry the restore it waited on scheduled — the backoff steps twice, or another caller skips"
    )


def _check_a_join_during_a_sign_in_is_recorded(src: str) -> None:
    session = _block(src, _RESTORE_SESSION)
    join = _block_at(session, session.index("if let inFlight = restoreTask"))
    m = re.search(r"if\s+!signInsInFlight\.isEmpty\s*\{\s*restoreHeldForSignIn\s*=\s*true\s*"
                  r"(Self\.signInHoldLog\.notice\(\"[^\"\n]*\"\)\s*)?\}", join)
    assert m and m.end() < join.find("await inFlight.value"), (
        "restoreSession drops a trigger that joins a restore a running sign-in has superseded "
        "(review 2026-12-24, item 3)"
    )
    # Review 2026-12-25 #4, C5: the log line is the only trace of a trigger a sign-in held.
    assert m.group(1), "restoreSession holds a trigger during a sign-in without logging it"


def _check_the_restore_clears_its_own_slot(src: str) -> None:
    """Item 3: cleared after `await task.value`, a trigger arriving in between joined a restore
    that had already finished, and nothing ran for it."""
    session = _block(src, _RESTORE_SESSION)
    task_at = session.index("let task = Task")
    task = _block_at(session, task_at)
    after = session[_block_end(session, task_at):]
    assert _flat(task) == "{ @MainActor in await self.performRestore(trigger: trigger) self.restoreTask = nil }" \
            and _flat(after) == "restoreTask = task await task.value }", (
        "restoreSession no longer clears its slot inside the restore — a trigger arriving between "
        "the restore's end and the clear joins a finished restore"
    )


def _check_a_fired_backoff_clears_its_handle(src: str) -> None:
    """Item 7: `endSignInHold` reads the handle to decide whether a retry is pending. Cleared
    before the cancel check, a cancelled backoff clears the NEWER one's handle."""
    backoff = _block(src, _BACKOFF)
    task = _block_at(backoff, backoff.index("restoreBackoffTask = Task"))
    steps = ("guard !Task.isCancelled else { return }", "self?.restoreBackoffTask = nil")
    idx = [task.find(step) for step in steps]
    assert -1 not in idx and idx == sorted(idx), (
        "a fired backoff leaves its handle set, or clears it before its cancel check"
    )
    # Review 2026-12-25 #4, B4: a retry that JOINED the restore in flight was lost when that restore
    # began before a sign-in (it exits at its generation guard and schedules nothing).
    restores = re.findall(r"\brestore(?:Session|SessionIfNeeded|Fresh)\(", task)
    assert restores == ["restoreFresh("] and _flat(task).endswith(
            'guard let self, self.hasUnusedStoredCredential else { return } '
            'await self.restoreFresh(trigger: "backoff", unlessRetryScheduled: true) }'), (
        "a fired backoff joins the restore in flight, or restores with no stored credential to use, "
        "or starts one over the retry the restore it waited on scheduled"
    )


def _check_a_refused_credential_during_a_sign_in_is_held(src: str) -> None:
    """Item 6: the refused credential may be the PREVIOUS one while the Keychain already holds
    the new account's tokens; ending "the session" deleted them."""
    failure = _block(src, _HANDLE_AUTH_FAILURE)
    case = failure[failure.index("case .credentialRejected:") + len("case .credentialRejected:"):]
    m = _SET_HOLD.search(case)
    end = case.find("endSessionForDeadCredential()")
    assert m and case[: m.start()].strip() == "" and -1 < m.end() < end \
            and "restoreHeldForSignIn = true" in m.group(1), (
        "a refused credential during a sign-in ends the session — the new account's tokens are "
        "deleted, and the sign-in then publishes .authenticated with none"
    )


def _check_nothing_is_published_over_a_client_with_no_token(src: str) -> None:
    """Items 1, 2 and 6, the backstop: nothing heals `.authenticated` with no token (every heal
    trigger skips a signed-in session)."""
    establish = _block(src, _ESTABLISH)
    fence = establish.find("guard identity == identityGeneration else {")
    m = re.search(r"guard\s+apiClient\.isArmed\s+else\s*\{", establish)
    publish = establish.find("auth.status = .authenticated")
    assert fence != -1 and m and _block_end(establish, fence) <= m.start() < publish, (
        "establishAuthenticatedSession publishes .authenticated without checking the client "
        "carries a token"
    )
    settle = _block_at(establish, m.start())
    between = establish[_block_end(establish, fence) : publish].replace(settle, "")
    assert not re.search(r"\bawait\b", between), (
        "establishAuthenticatedSession suspends between its fence, the token check and the publish"
    )
    assert re.search(r"if\s+authService\.hasStoredToken\s*\{[^{}]*\benterRestoringWindow\("
                     r"generation:\s*credentialGeneration\)[^{}]*\}\s*else\s*\{[^{}]*"
                     r"endSessionForDeadCredential\(\)[^{}]*\}", settle) \
            and re.search(r"\breturn\s*\}$", settle), (
        "the no-token backstop does not settle the session: a stored credential → .restoring, "
        "none → ended"
    )
    # Its own log line says what happened. The widget's line says the identity moved, which here it
    # did not (review 2026-12-24 #3).
    assert "noteSettleRefused()" not in settle, (
        "the no-token backstop logs that the identity moved — it did not; the token is missing"
    )


def _check_a_sign_in_publishes_only_while_current(src: str) -> None:
    """Item 1: a late answer published its account over a newer sign-in's tokens."""
    for header in _SIGN_INS:
        body = _block(src, header)
        applies = [m.start() for m in re.finditer(r"\bapplyProfile\(profile\)", body)]
        assert len(applies) == 1, f"`{header}` applies {len(applies)} profiles — this scan has drifted"
        assert body[: applies[0]].rstrip().endswith("try ensureSignInIsCurrent(generation)"), (
            f"`{header}` publishes its profile without checking it is still the current sign-in"
        )
    ensure = _block(src, _ENSURE_CURRENT)
    assert re.fullmatch(r"\{\s*guard\s+generation\s*==\s*credentialGeneration\s+else\s*\{[^{}]*"
                        r"\bthrow\s+CancellationError\(\)\s*\}\s*\}", ensure), (
        "ensureSignInIsCurrent no longer stops an overtaken sign-in"
    )


def _check_an_overtaken_social_failure_leaves_the_status(src: str) -> None:
    """Moving to `.unauthenticated` there swapped the root view and took the newer sign-in's
    sheet with it."""
    social = _block(src, _SIGN_INS[3])
    last = list(re.finditer(r"\}\s*catch\s*\{", social))[-1]
    catch = _block_at(social, last.end() - 1)
    m = re.search(r"if\s+generation\s*==\s*credentialGeneration\s*\{", catch)
    status = catch.find("auth.status = .unauthenticated")
    assert m and -1 < status and m.end() <= status < _block_end(catch, m.start()), (
        "completeSocialSignIn's failure moves the status although a newer sign-in or a sign-out "
        "owns the session"
    )


def _check_a_sign_in_starts_with_no_token_on_the_client(src: str) -> None:
    """Item 5: a restore that armed the earlier credential before the bump would keep it on
    every request the sign-in's wait lets through; that restore is superseded and never disarms."""
    body = _block(src, _DISARM_FOR_SIGN_IN)
    m = re.search(r"guard\s+auth\.status\s*!=\s*\.authenticated\s*,\s*apiClient\.disarmAuthToken\(\)\s*"
                  r"!=\s*nil\s+else\s*\{\s*return\s*\}", body)
    assert m, (
        "disarmForSignIn no longer checks the session is not signed in BEFORE it disarms — a "
        "signed-in session loses its token to a sign-in that may fail"
    )
    rest = body[m.end():]
    assert "noteCredentialDisarmed()" in rest and "didWriteAsGuestWhileRestoring = true" in rest, (
        "disarmForSignIn takes the token without moving the identity or recording the guest writes"
    )
    assert not re.search(r"\bawait\b", body), "disarmForSignIn suspends"


def _check_auth_service_reads_the_sign_in_generation(src: str) -> None:
    configure = _block(src, _CONFIGURE)
    assert "authService.signInGeneration = { [weak self] in self?.credentialGeneration ?? 0 }" in _flat(configure), (
        "AppState.configure no longer hands AuthService the sign-in generation — an overtaken "
        "sign-in stores and arms its tokens over the newer one's"
    )
    assert src.count("signInGeneration =") == 1, "signInGeneration is set somewhere else too"


def _check_the_hold_logs_through_os_log(src: str) -> None:
    """Item 10: `print` reaches no device log and carries no privacy level."""
    for header in (_HOLD_END, _FRESH, _DISARM_FOR_SIGN_IN, _ENSURE_CURRENT):
        assert "print(" not in _block(src, header), f"`{header}` logs with print()"
    for header in (_RESTORE, _HANDLE_AUTH_FAILURE):
        m = _SET_HOLD.search(_block(src, header))
        assert m and "print(" not in m.group(1) and "Self.signInHoldLog." in m.group(1), (
            f"`{header}`'s sign-in hold logs with print()"
        )
    establish = _block(src, _ESTABLISH)
    backstop = _block_at(establish, establish.index("guard apiClient.isArmed else"))
    assert "print(" not in backstop, "the no-token backstop logs with print()"


# ── AuthService: an overtaken sign-in adopts nothing ─────────────────────────────────

def _check_an_overtaken_sign_in_adopts_nothing(src: str) -> None:
    for header in _AUTH_SIGN_INS:
        body = _block(src, header)
        assert body[1:].lstrip().startswith("let attempt = signInAttempt()"), (
            f"`AuthService.{header}` does not read its attempt first — read after an await, it "
            "takes a newer sign-in's generation as its own"
        )
        request = body.find("try await apiClient.request(")
        ensure = body.find("try ensureNotSuperseded(attempt)")
        record, save = body.find("recordAppleIdentity("), body.find("saveTokens(")
        assert -1 not in (request, ensure, record, save) and request < ensure < record < save, (
            f"`AuthService.{header}` stores the server's answer before checking it was not overtaken"
        )
        assert body.count("ensureNotSuperseded(") == 1, f"{header}: this scan has drifted"
        assert "adoptedSessionProfile(epoch: epoch, accountId: response.userId, attempt: attempt)" in body, (
            f"`AuthService.{header}` reads its profile without the overtaken-sign-in undo"
        )
    # The check also ends a Google handshake another sign-in made (review 2026-12-25 #6), so it runs
    # only where a NEW session is adopted: a sign-up that only sends a code adopts nothing, and a
    # password change continues its session, whose own Google user it would end (review of 8c).
    up = _block(src, "func signUp(")
    code_only = up.find("return .needsEmailConfirmation(")
    assert code_only != -1 and code_only < up.find("try ensureNotSuperseded(attempt)"), (
        "`AuthService.signUp` runs the pre-store check before it knows a session is coming — a "
        "sign-up that only sends a code would end the live session's Google user"
    )
    assert src.count("ensureNotSuperseded(") == len(_AUTH_SIGN_INS) + 1, (
        "ensureNotSuperseded runs outside the five sign-ins that adopt a new session — a password "
        "change would end its own session's Google user"
    )
    ensure = _block(src, _ENSURE_NOT_SUPERSEDED)
    # The one braced statement allowed before the throw ends GoogleSignIn's session for the sign-in
    # whose handshake it holds (review 2026-12-25 #4, A6), and the one after the guard ends it for a
    # sign-in that adopts without having made it (review #6); both pinned in the social sign-in tests.
    assert re.fullmatch(r"\{\s*guard\s+!isSuperseded\(attempt\)\s+else\s*\{\s*"
                        r"(?:if SocialSignInService\.ownsGoogleSession\(attempt\) \{ SocialSignInService\.endGoogleSession\(\) \})?"
                        r"[^{}]*\bthrow\s+CancellationError\(\)\s*\}\s*"
                        r"(?:if let attempt, !SocialSignInService\.ownsGoogleSession\(attempt\) "
                        r"\{ SocialSignInService\.endGoogleSession\(\) \}\s*)?\}", ensure), (
        "ensureNotSuperseded no longer refuses an overtaken sign-in"
    )
    assert _flat(_block(src, _IS_SUPERSEDED)) == (
        "{ guard let attempt, let current = signInGeneration?() else { return false } "
        "return current != attempt }"), "isSuperseded no longer compares the attempt with the generation"


def _check_an_adoption_overtaken_during_its_profile_read_is_undone(src: str) -> None:
    body = _block(src, _ADOPT_PROFILE)
    catch = re.search(r"\}\s*catch\s*\{", body)
    assert catch, "adoptedSessionProfile's catch moved — this scan has drifted"
    failed = _block_at(body, catch.end() - 1)
    undo = failed.find("try undoIfSuperseded(attempt, epoch: epoch)")
    wrap = failed.find("throw SignedInProfileUnavailable(")
    assert -1 < undo < wrap, (
        "adoptedSessionProfile hands AppState the failed read of an overtaken sign-in — its tokens "
        "stay stored and armed while the newer sign-in runs"
    )
    tail = body[_block_end(body, catch.end() - 1):]
    undo, done = tail.find("try undoIfSuperseded(attempt, epoch: epoch)"), tail.find("return profile")
    assert -1 < undo < done, "adoptedSessionProfile returns the profile of a sign-in overtaken during the read"
    # GoogleSignIn's session ends only for the sign-in whose handshake it holds (review 2026-12-25
    # #4, A6; pinned in `test_ios_social_signin_hardening.py`).
    steps = ("guard isSuperseded(attempt) else { return }",
             "discardAdoptedSession(epoch: epoch, endProviderSessions: endsGoogle)", "throw CancellationError()")
    undo_body = _block(src, _UNDO_IF_SUPERSEDED)
    idx = [undo_body.find(step) for step in steps]
    assert -1 not in idx and idx == sorted(idx), "undoIfSuperseded no longer undoes and ends an overtaken sign-in"


GUARDS: dict[str, tuple[str, Callable[[str], None]]] = {
    "captured_before_await": ("app", _check_generation_captured_before_first_await),
    "dead_refresh_guarded_first": ("app", _check_dead_refresh_branch_is_guarded_first),
    "every_effect_guarded": ("app", _check_every_effect_after_a_network_await_is_guarded),
    "restoring_window_guarded": ("app", _check_restoring_window_is_guarded),
    "arm_in_turn_recheck_before_refresh": ("app", _check_the_restore_arms_in_its_turn_and_rechecks_before_refreshing),
    "no_restore_while_sign_in": ("app", _check_no_restore_starts_while_a_sign_in_runs),
    "sign_ins_hold_restores": ("app", _check_every_sign_in_holds_restores_until_it_returns),
    "hold_set_written_by_sign_ins": ("app", _check_the_hold_set_is_written_only_by_the_sign_ins),
    "every_bump_known": ("app", _check_every_bump_is_a_sign_in_or_the_sign_out),
    "hold_ends_with_the_last_sign_in": ("app", _check_the_hold_ends_once_the_last_sign_in_returns),
    "restore_fresh_never_joins": ("app", _check_restore_fresh_never_joins_a_superseded_restore),
    "join_during_sign_in_recorded": ("app", _check_a_join_during_a_sign_in_is_recorded),
    "restore_clears_its_slot": ("app", _check_the_restore_clears_its_own_slot),
    "fired_backoff_clears_handle": ("app", _check_a_fired_backoff_clears_its_handle),
    "refusal_during_sign_in_held": ("app", _check_a_refused_credential_during_a_sign_in_is_held),
    "no_publish_without_token": ("app", _check_nothing_is_published_over_a_client_with_no_token),
    "sign_in_publishes_only_while_current": ("app", _check_a_sign_in_publishes_only_while_current),
    "social_failure_leaves_status": ("app", _check_an_overtaken_social_failure_leaves_the_status),
    "sign_in_starts_unarmed": ("app", _check_a_sign_in_starts_with_no_token_on_the_client),
    "provider_installed": ("app", _check_auth_service_reads_the_sign_in_generation),
    "hold_logs_os_log": ("app", _check_the_hold_logs_through_os_log),
    "overtaken_sign_in_adopts_nothing": ("auth", _check_an_overtaken_sign_in_adopts_nothing),
    "overtaken_adoption_undone": ("auth", _check_an_adoption_overtaken_during_its_profile_read_is_undone),
}


@pytest.mark.parametrize("name", sorted(GUARDS))
def test_guard_holds_on_the_real_source(name):
    key, guard = GUARDS[name]
    guard(_source(key))


# ── Mutations: each one breaks a property and must fail its guard, with its message ───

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


def _move(pattern: str, anchor: str) -> Callable[[str], str]:
    """Cut the first match of `pattern` and put it right after `anchor`."""
    def edit(body: str) -> str:
        m = re.search(pattern, body, re.S)
        assert m and anchor in body, f"mutation pattern {pattern!r} or anchor {anchor!r} not found"
        body = body[: m.start()] + body[m.end():]
        return body.replace(anchor, anchor + "\n        " + m.group(0), 1)
    return edit


def _drop_block(opener: str) -> Callable[[str], str]:
    """Delete the brace-balanced statement that starts with `opener`."""
    def edit(body: str) -> str:
        at = body.find(opener)
        assert at != -1, f"mutation anchor {opener!r} not found"
        return body[:at] + body[_block_end(body, at):]
    return edit


def _capture_late(body: str) -> str:
    assert "let generation = credentialGeneration" in body
    body = body.replace("let generation = credentialGeneration", "", 1)
    anchor = "let storedToken = await authService.loadStoredToken()"
    assert anchor in body, "the Keychain read moved — this mutation no longer matches"
    return body.replace(anchor, anchor + "\n        let generation = credentialGeneration", 1)


def _backstop_after_publish(body: str) -> str:
    at = body.index("guard apiClient.isArmed else {")
    block = body[at:_block_end(body, at)]
    body = body[:at] + body[_block_end(body, at):]
    publish = "auth.status = .authenticated\n"
    assert publish in body, "the publish moved — this mutation no longer matches"
    return body.replace(publish, publish + "        " + block + "\n", 1)


def _social_catch_unguarded(body: str) -> str:
    return _sub_once(r"if generation == credentialGeneration \{\s*(if !authService\.hasStoredToken \{\s*"
                     r"auth\.status = \.unauthenticated\s*\})\s*\}", r"\1")(body)


_SIGN_IN, _SIGN_UP, _CONFIRM, _SOCIAL = _SIGN_INS
_A_SIGN_IN, _A_CONFIRM, _A_SIGN_UP, _A_PROVIDER, _A_EXCHANGE = _AUTH_SIGN_INS

# `isAuthError\s*\{` skips the first catch's `guard AppError.from(error).isAuthError else {`,
# so the first match is the dead-refresh branch.
MUTATIONS: list[tuple[str, str, Callable[[str], str], str]] = [
    # The restore's own fences.
    ("dead-unguarded", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"(isAuthError\s*\{\s*)" + _G, r"\1")),
     "the dead-refresh branch ends the session without"),
    ("dead-unguarded-general", "every_effect_guarded",
     _in(_RESTORE, _sub_once(r"(isAuthError\s*\{\s*)" + _G, r"\1")),
     "follows a network await with no generation guard"),
    ("dead-guard-after-clear", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"(isAuthError\s*\{\s*)(" + _G + r")(\s*)authService\.clearToken\(\)",
                             r"\1authService.clearToken()\3\2")),
     "runs before the dead-refresh branch's generation guard"),
    ("dead-live-read", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"(isAuthError\s*\{\s*guard\s+)generation(\s*==)", r"\1credentialGeneration\2")),
     "the dead-refresh branch ends the session without"),
    ("dead-log-only", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"(isAuthError\s*\{\s*)guard\s+generation\s*==\s*credentialGeneration\s+else"
                             r"\s*\{([^{}]*?)return\s*\}",
                             r"\1if generation != credentialGeneration {\2}")),
     "the dead-refresh branch ends the session without"),
    ("dead-disarm-before-guard", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"(isAuthError\s*\{\s*)(" + _G + r")", r"\1_ = apiClient.disarmAuthToken()\n                \2")),
     "`apiClient.disarmAuthToken()` runs before the dead-refresh branch's generation guard"),
    # Review 2026-12-24 #3, R45T-1: the a4c59e23 actor-hop disarm, and a deferred one.
    ("dead-hop-disarm", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"(authService\.clearToken\(\)\s*)_ = apiClient\.disarmAuthToken\(\)",
                             r"\1await apiClient.setAuthToken(nil)")),
     "the dead-refresh teardown no longer disarms the client synchronously"),
    ("dead-deferred-disarm", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"(authService\.clearToken\(\)\s*)_ = apiClient\.disarmAuthToken\(\)",
                             r"\1Task { _ = apiClient.disarmAuthToken() }")),
     "the dead-refresh teardown no longer disarms the client synchronously"),
    ("dead-discard-deferred", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"discardDataForEndedSession\(\)\s*invalidateIdentity\(nil\)",
                             "Task { self.discardDataForEndedSession() }\n                invalidateIdentity(nil)")),
     "the dead-refresh teardown suspends or defers between its generation guard and `.unauthenticated`"),
    ("dead-no-reset", "dead_refresh_guarded_first",
     _in(_RESTORE, _sub_once(r"(refreshToken\(\).*?)lastAuthenticatedUserId = nil", r"\1")),
     "`lastAuthenticatedUserId = nil` is gone from the dead-refresh branch"),
    ("success-unguarded", "every_effect_guarded",
     _in(_RESTORE, _sub_once(r"(try await fetchCurrentUserNoRetry\(\)\s*)" + _G, r"\1")),
     "follows a network await with no generation guard"),
    ("retry-unguarded", "every_effect_guarded",
     _in(_RESTORE, _sub_once(r"(try await authService\.refreshToken\(\).*try await fetchCurrentUserNoRetry\(\)\s*)"
                             + _G, r"\1")),
     "follows a network await with no generation guard"),
    ("capture-late", "captured_before_await", _in(_RESTORE, _capture_late),
     "`generation` is captured after an await"),
    ("window-unguarded", "restoring_window_guarded", _in(_WINDOW, _sub_once(_G, "")),
     "enterRestoringWindow disarms the client before checking the generation"),
    # Review 2026-12-24: the actor-hop disarm it had, and a suspension before the identity bump.
    ("window-hop-disarm", "restoring_window_guarded",
     _in(_WINDOW, _sub_once(r"_ = apiClient\.disarmAuthToken\(\)", "await apiClient.setAuthToken(nil)")),
     "enterRestoringWindow's disarm is not the synchronous one"),
    ("window-deferred-disarm", "restoring_window_guarded",
     _in(_WINDOW, _sub_once(r"_ = apiClient\.disarmAuthToken\(\)", "Task { _ = apiClient.disarmAuthToken() }")),
     "enterRestoringWindow's disarm is not the synchronous one"),
    ("window-yield-before-bump", "restoring_window_guarded",
     _in(_WINDOW, _sub_once(r"noteCredentialDisarmed\(\)", "await Task.yield()\n        noteCredentialDisarmed()")),
     "enterRestoringWindow suspends between its generation check and the identity bump"),
    ("window-no-bump", "restoring_window_guarded", _in(_WINDOW, _sub_once(r"noteCredentialDisarmed\(\)", "")),
     "enterRestoringWindow no longer disarms, then moves the identity"),
    ("window-async-again", "restoring_window_guarded",
     _sub_once(r"private func enterRestoringWindow\(generation: UInt64\) \{",
               "private func enterRestoringWindow(generation: UInt64) async {"),
     "enterRestoringWindow is no longer synchronous"),
    ("window-live-arg", "restoring_window_guarded",
     _in(_RESTORE, _sub_once(r"enterRestoringWindow\(generation: generation\)",
                             "enterRestoringWindow(generation: credentialGeneration)")),
     "pass the captured `generation`"),
    ("arm-through-the-hop", "arm_in_turn_recheck_before_refresh",
     _in(_RESTORE, _sub_once(r"apiClient\.armAuthToken\(token\)", "await apiClient.setAuthToken(token)")),
     "performRestore arms its token through the actor hop"),
    ("refresh-unrechecked", "arm_in_turn_recheck_before_refresh",
     _in(_RESTORE, _sub_once(r"(\}\s*)" + _G + r"(\s*do \{\s*try await authService\.refreshToken\(\))", r"\1\2")),
     "performRestore refreshes without re-checking the generation"),
    # No restore starts while a sign-in runs.
    ("hold-removed", "no_restore_while_sign_in", _in(_RESTORE, _sub_once(_SET_HOLD.pattern, "")),
     "performRestore starts while a sign-in is running"),
    ("hold-forgets-the-restore", "no_restore_while_sign_in",
     _in(_RESTORE, _sub_once(r"restoreHeldForSignIn = true", "")),
     "performRestore's hold drops the restore without recording it"),
    ("hold-after-the-capture", "no_restore_while_sign_in",
     _in(_RESTORE, _move(_SET_HOLD.pattern, "let generation = credentialGeneration")),
     "performRestore's sign-in hold is not its first statement"),
    ("hold-after-the-read", "no_restore_while_sign_in",
     _in(_RESTORE, _move(_SET_HOLD.pattern, "let storedToken = await authService.loadStoredToken()")),
     "performRestore's sign-in hold is not its first statement"),
    ("sign-in-no-hold", "sign_ins_hold_restores",
     _in(_SIGN_IN, _sub_once(r"signInsInFlight\.insert\(generation\)", "")),
     "does not begin by holding restores back"),
    ("sign-up-ends-at-once", "sign_ins_hold_restores",
     _in(_SIGN_UP, _sub_once(r"defer \{ endSignInHold\(generation\) \}", "endSignInHold(generation)")),
     "does not begin by holding restores back"),
    ("confirm-defer-late", "sign_ins_hold_restores",
     _in(_CONFIRM, _move(r"defer \{ endSignInHold\(generation\) \}",
                         "let profile = try await authService.confirmEmail(email: email, code: code, password: password)")),
     "does not begin by holding restores back"),
    ("social-no-defer", "sign_ins_hold_restores",
     _in(_SOCIAL, _sub_once(r"defer \{ endSignInHold\(generation\) \}", "")),
     "does not begin by holding restores back"),
    ("sign-in-defer-nested", "sign_ins_hold_restores",
     _in(_SIGN_IN, _sub_once(r"defer \{ endSignInHold\(generation\) \}",
                             "if generation > 0 { defer { endSignInHold(generation) } }")),
     "ends its hold inside a nested block"),
    ("confirm-keeps-the-old-token", "sign_ins_hold_restores",
     _in(_CONFIRM, _sub_once(r"disarmForSignIn\(\)", "")),
     "does not begin by holding restores back"),
    ("sign-out-empties-the-hold", "hold_set_written_by_sign_ins",
     _in(_SIGN_OUT, _sub_once(r"cancelRestoreBackoff\(\)", "cancelRestoreBackoff()\n        signInsInFlight.removeAll()")),
     "signInsInFlight is written outside the four sign-ins' inserts"),
    ("dead-credential-resets-the-hold", "hold_set_written_by_sign_ins",
     _in(_DEAD_END, _sub_once(r"\{", "{\n        signInsInFlight = []")),
     "signInsInFlight is written outside the four sign-ins' inserts"),
    ("unchecked-bump", "every_bump_known",
     _in(_DEAD_END, _sub_once(r"\{", "{\n        credentialGeneration &+= 1")),
     "credentialGeneration is moved outside the four sign-ins and signOut"),
    ("hold-end-any-sign-in", "hold_ends_with_the_last_sign_in",
     _in(_HOLD_END, _sub_once(r"guard signInsInFlight\.remove\(generation\) != nil else \{ return \}",
                              "signInsInFlight.removeAll()")),
     "endSignInHold does not end only its own sign-in's hold"),
    ("hold-end-while-others-run", "hold_ends_with_the_last_sign_in",
     _in(_HOLD_END, _sub_once(_SET_HOLD.pattern, "")),
     "endSignInHold acts while another sign-in still runs"),
    ("hold-end-replays-twice", "hold_ends_with_the_last_sign_in",
     _in(_HOLD_END, _sub_once(r"restoreHeldForSignIn = false", "")),
     "endSignInHold does not take the held restore exactly once"),
    ("hold-end-disarms-a-signed-in-session", "hold_ends_with_the_last_sign_in",
     _in(_HOLD_END, _drop_block("guard auth.status != .authenticated else {")),
     "endSignInHold can reach a signed-in session"),
    # Review 2026-12-24 #3, R4-HOLD-1: a signed-in session with no token is settled, never kept.
    ("hold-end-keeps-an-unarmed-session", "hold_ends_with_the_last_sign_in",
     _in(_HOLD_END, _drop_block("guard apiClient.isArmed else {")),
     "endSignInHold keeps a signed-in session that carries no token"),
    ("hold-end-unarmed-never-restores", "hold_ends_with_the_last_sign_in",
     _in(_HOLD_END, _sub_once(r"enterRestoringWindow\(generation: credentialGeneration\)", "")),
     "with no token and a stored credential unchecked"),
    ("hold-end-unarmed-never-ends", "hold_ends_with_the_last_sign_in",
     _in(_HOLD_END, _sub_once(r"endSessionForDeadCredential\(\)", "")),
     "with no token and nothing stored signed in"),
    ("hold-end-unarmed-disarms", "hold_ends_with_the_last_sign_in",
     _in(_HOLD_END, _sub_once(r"(guard apiClient\.isArmed else \{)", r"_ = apiClient.disarmAuthToken()\n            \1")),
     "endSignInHold can reach a signed-in session"),
    ("hold-end-keeps-the-token", "hold_ends_with_the_last_sign_in",
     _in(_HOLD_END, _drop_block("if apiClient.disarmAuthToken() != nil {")),
     "endSignInHold leaves a token on the client under a UI that is not signed in"),
    ("hold-end-drops-held", "hold_ends_with_the_last_sign_in",
     _in(_HOLD_END, _sub_once(r'Task \{ await self\.restoreFresh\(trigger: "held-for-sign-in"\) \}', "")),
     "endSignInHold drops the restore it held back"),
    ("hold-end-no-retry", "hold_ends_with_the_last_sign_in",
     _in(_HOLD_END, _sub_once(r"scheduleRestoreBackoff\(\)", "")),
     "endSignInHold leaves a stored credential with no retry pending"),
    ("hold-end-leaves-restoring", "hold_ends_with_the_last_sign_in",
     _in(_HOLD_END, _sub_once(r'Task \{ await self\.restoreFresh\(trigger: "sign-in-left-nothing"\) \}', "")),
     "endSignInHold leaves `.restoring` with nothing stored unresolved"),
    ("hold-end-joins", "hold_ends_with_the_last_sign_in",
     _in(_HOLD_END, _sub_once(r'self\.restoreFresh\(trigger: "held-for-sign-in"\)',
                              'self.restoreSession(trigger: "held-for-sign-in")')),
     "endSignInHold drops the restore it held back"),
    ("fresh-joins", "restore_fresh_never_joins",
     _in(_FRESH, _sub_once(r"if let inFlight = restoreTask \{\s*await inFlight\.value\s*\}", "")),
     "restoreFresh joins the restore in flight"),
    ("fresh-restores-a-signed-in-session", "restore_fresh_never_joins",
     _in(_FRESH, _sub_once(r"guard auth\.status != \.authenticated else \{ return \}", "")),
     "restoreFresh restores a session that is already signed in"),
    ("join-drops-the-trigger", "join_during_sign_in_recorded",
     _in(_RESTORE_SESSION, _sub_once(r"if !signInsInFlight\.isEmpty \{\s*restoreHeldForSignIn = true\s*"
                                     r"Self\.signInHoldLog\.notice\([^\n]*\)\s*\}", "")),
     "restoreSession drops a trigger that joins"),
    ("join-hold-unlogged", "join_during_sign_in_recorded",
     _in(_RESTORE_SESSION, _sub_once(r"(restoreHeldForSignIn = true)\s*Self\.signInHoldLog\.notice\([^\n]*\)", r"\1")),
     "restoreSession holds a trigger during a sign-in without logging it"),
    ("slot-cleared-after-the-await", "restore_clears_its_slot",
     _in(_RESTORE_SESSION, _sub_once(r"(await self\.performRestore\(trigger: trigger\))\s*self\.restoreTask = nil",
                                     r"\1")),
     "restoreSession no longer clears its slot inside the restore"),
    ("backoff-handle-left-set", "fired_backoff_clears_handle",
     _in(_BACKOFF, _sub_once(r"self\?\.restoreBackoffTask = nil", "")),
     "a fired backoff leaves its handle set"),
    ("backoff-joins-the-restore-in-flight", "fired_backoff_clears_handle",
     _in(_BACKOFF, _sub_once(r'await self\.restoreFresh\(trigger: "backoff", unlessRetryScheduled: true\)',
                             'await self.restoreSession(trigger: "backoff")')),
     "a fired backoff joins the restore in flight"),
    ("backoff-back-to-the-joining-entry", "fired_backoff_clears_handle",
     _in(_BACKOFF, _sub_once(r'guard let self, self\.hasUnusedStoredCredential else \{ return \}\s*'
                             r'await self\.restoreFresh\(trigger: "backoff", unlessRetryScheduled: true\)',
                             'guard let self, self.hasUnusedStoredCredential else { return }\n'
                             '            await self.restoreSessionIfNeeded(trigger: "backoff")')),
     "a fired backoff joins the restore in flight"),
    # Review 2026-12-25 #6, nit 1.
    ("backoff-over-a-scheduled-retry", "fired_backoff_clears_handle",
     _in(_BACKOFF, _sub_once(r'restoreFresh\(trigger: "backoff", unlessRetryScheduled: true\)',
                             'restoreFresh(trigger: "backoff")')),
     "or starts one over the retry the restore it waited on scheduled"),
    ("fresh-ignores-a-scheduled-retry", "restore_fresh_never_joins",
     _in(_FRESH, _sub_once(r"if unlessRetryScheduled, restoreBackoffTask != nil \{[^{}]*\}\s*", "")),
     "restoreFresh no longer starts nothing exactly when the fired backoff finds"),
    ("fresh-checks-the-retry-before-the-wait", "restore_fresh_never_joins",
     _in(_FRESH, _move(r"if unlessRetryScheduled, restoreBackoffTask != nil \{[^{}]*\}\s*", "{")),
     "restoreFresh no longer starts nothing exactly when the fired backoff finds"),
    ("fresh-skips-for-every-caller", "restore_fresh_never_joins",
     _in(_FRESH, _sub_once(r"if unlessRetryScheduled, restoreBackoffTask != nil", "if restoreBackoffTask != nil")),
     "restoreFresh no longer starts nothing exactly when the fired backoff finds"),
    ("backoff-without-a-credential", "fired_backoff_clears_handle",
     _in(_BACKOFF, _sub_once(r"guard let self, self\.hasUnusedStoredCredential else", "guard let self else")),
     "or restores with no stored credential to use"),
    ("backoff-handle-cleared-before-cancel-check", "fired_backoff_clears_handle",
     _in(_BACKOFF, _move(r"self\?\.restoreBackoffTask = nil",
                         "try? await Task.sleep(nanoseconds: seconds * 1_000_000_000)")),
     "a fired backoff leaves its handle set, or clears it before its cancel check"),
    ("refusal-ends-the-new-session", "refusal_during_sign_in_held",
     _in(_HANDLE_AUTH_FAILURE, _sub_once(_SET_HOLD.pattern, "")),
     "a refused credential during a sign-in ends the session"),
    ("refusal-forgets-the-restore", "refusal_during_sign_in_held",
     _in(_HANDLE_AUTH_FAILURE, _sub_once(r"restoreHeldForSignIn = true", "")),
     "a refused credential during a sign-in ends the session"),
    ("publish-unarmed", "no_publish_without_token",
     _in(_ESTABLISH, _drop_block("guard apiClient.isArmed else {")),
     "publishes .authenticated without checking the client carries a token"),
    ("backstop-after-publish", "no_publish_without_token", _in(_ESTABLISH, _backstop_after_publish),
     "publishes .authenticated without checking the client carries a token"),
    ("backstop-says-identity-moved", "no_publish_without_token",
     _in(_ESTABLISH, _sub_once(r"(guard apiClient\.isArmed else \{)", r"\1\n            WidgetRefreshService.shared.noteSettleRefused()")),
     "the no-token backstop logs that the identity moved"),
    ("backstop-never-ends", "no_publish_without_token",
     _in(_ESTABLISH, _sub_once(r"(guard apiClient\.isArmed else \{.*?)endSessionForDeadCredential\(\)", r"\1")),
     "the no-token backstop does not settle the session"),
    ("sign-in-publishes-late", "sign_in_publishes_only_while_current",
     _in(_SIGN_IN, _sub_once(r"try ensureSignInIsCurrent\(generation\)", "")),
     "publishes its profile without checking it is still the current sign-in"),
    ("sign-up-publishes-late", "sign_in_publishes_only_while_current",
     _in(_SIGN_UP, _sub_once(r"try ensureSignInIsCurrent\(generation\)", "")),
     "publishes its profile without checking it is still the current sign-in"),
    ("current-check-inverted", "sign_in_publishes_only_while_current",
     _in(_ENSURE_CURRENT, _sub_once(r"generation == credentialGeneration", "generation != credentialGeneration")),
     "ensureSignInIsCurrent no longer stops an overtaken sign-in"),
    ("current-check-returns", "sign_in_publishes_only_while_current",
     _in(_ENSURE_CURRENT, _sub_once(r"throw CancellationError\(\)", "return")),
     "ensureSignInIsCurrent no longer stops an overtaken sign-in"),
    ("social-failure-over-newer", "social_failure_leaves_status", _in(_SOCIAL, _social_catch_unguarded),
     "completeSocialSignIn's failure moves the status"),
    ("sign-in-disarms-a-signed-in-session", "sign_in_starts_unarmed",
     _in(_DISARM_FOR_SIGN_IN, _sub_once(r"auth\.status != \.authenticated,\s*", "")),
     "disarmForSignIn no longer checks the session is not signed in BEFORE it disarms"),
    ("sign-in-disarms-before-the-check", "sign_in_starts_unarmed",
     _in(_DISARM_FOR_SIGN_IN, _sub_once(r"auth\.status != \.authenticated,\s*apiClient\.disarmAuthToken\(\) != nil",
                                        "apiClient.disarmAuthToken() != nil, auth.status != .authenticated")),
     "disarmForSignIn no longer checks the session is not signed in BEFORE it disarms"),
    ("sign-in-disarm-no-identity-move", "sign_in_starts_unarmed",
     _in(_DISARM_FOR_SIGN_IN, _sub_once(r"noteCredentialDisarmed\(\)", "")),
     "disarmForSignIn takes the token without moving the identity"),
    ("provider-not-installed", "provider_installed",
     _in(_CONFIGURE, _sub_once(r"authService\.signInGeneration = \{[^{}]*\}", "")),
     "AppState.configure no longer hands AuthService the sign-in generation"),
    ("hold-end-prints", "hold_logs_os_log",
     _in(_HOLD_END, _sub_once(r"Self\.signInHoldLog\.notice\(", "print(")),
     "logs with print()"),
    ("restore-hold-prints", "hold_logs_os_log",
     _in(_RESTORE, _sub_once(r'Self\.signInHoldLog\.notice\("restore \(', 'print("restore (')),
     "sign-in hold logs with print()"),
    # AuthService.
    ("auth-attempt-after-the-name-read", "overtaken_sign_in_adopts_nothing",
     _in(_A_PROVIDER, _move(r"let attempt = signInAttempt\(\)",
                            ": AppleSignInStore.normalisedName(displayName)")),
     "does not read its attempt first"),
    ("auth-stores-before-the-check", "overtaken_sign_in_adopts_nothing",
     _in(_A_SIGN_IN, _move(r"try ensureNotSuperseded\(attempt\)",
                           "saveTokens(accessToken: response.accessToken, refreshToken: response.refreshToken)")),
     "stores the server's answer before checking it was not overtaken"),
    ("auth-sign-up-unchecked", "overtaken_sign_in_adopts_nothing",
     _in(_A_SIGN_UP, _sub_once(r"try ensureNotSuperseded\(attempt\)", "")),
     "stores the server's answer before checking it was not overtaken"),
    ("auth-exchange-profile-unchecked", "overtaken_sign_in_adopts_nothing",
     _in(_A_EXCHANGE, _sub_once(r", attempt: attempt\)", ", attempt: nil)")),
     "reads its profile without the overtaken-sign-in undo"),
    # Review of round 8c: the check that ends another sign-in's Google handshake runs only where a
    # new session is adopted.
    ("auth-sign-up-checks-before-the-code-branch", "overtaken_sign_in_adopts_nothing",
     _in(_A_SIGN_UP, _move(r"try ensureNotSuperseded\(attempt\)", "responseType: SignUpResponseDTO.self\n        )")),
     "runs the pre-store check before it knows a session is coming"),
    ("auth-password-change-runs-the-check", "overtaken_sign_in_adopts_nothing",
     _in("func changePassword(currentPassword: String, newPassword: String) async throws -> String",
         _sub_once(r"\A\{", "{\n        try ensureNotSuperseded(signInAttempt())")),
     "ensureNotSuperseded runs outside the five sign-ins that adopt a new session"),
    ("auth-password-set-runs-the-check", "overtaken_sign_in_adopts_nothing",
     _in("func setPassword(code: String, newPassword: String) async throws -> String",
         _sub_once(r"\A\{", "{\n        try ensureNotSuperseded(signInAttempt())")),
     "ensureNotSuperseded runs outside the five sign-ins that adopt a new session"),
    ("auth-check-passes-everything", "overtaken_sign_in_adopts_nothing",
     _in(_ENSURE_NOT_SUPERSEDED, _sub_once(r"throw CancellationError\(\)", "return")),
     "ensureNotSuperseded no longer refuses an overtaken sign-in"),
    ("auth-never-superseded", "overtaken_sign_in_adopts_nothing",
     _in(_IS_SUPERSEDED, _sub_once(r"return current != attempt", "return false")),
     "isSuperseded no longer compares the attempt with the generation"),
    ("auth-failed-read-not-undone", "overtaken_adoption_undone",
     _in(_ADOPT_PROFILE, _sub_once(r"(\}\s*catch\s*\{\s*)try undoIfSuperseded\(attempt, epoch: epoch\)", r"\1")),
     "hands AppState the failed read of an overtaken sign-in"),
    ("auth-read-not-undone", "overtaken_adoption_undone",
     _in(_ADOPT_PROFILE, _sub_once(r"(\}\s*)try undoIfSuperseded\(attempt, epoch: epoch\)(\s*if let accountId)", r"\1\2")),
     "returns the profile of a sign-in overtaken during the read"),
    ("auth-undo-keeps-the-tokens", "overtaken_adoption_undone",
     _in(_UNDO_IF_SUPERSEDED, _sub_once(r"discardAdoptedSession\(epoch: epoch, endProviderSessions: endsGoogle\)", "true")),
     "undoIfSuperseded no longer undoes and ends an overtaken sign-in"),
]


@pytest.mark.parametrize("label,guard,mutate,message", MUTATIONS, ids=[m[0] for m in MUTATIONS])
def test_every_guard_kills_its_mutation(label, guard, mutate, message):
    key, check = GUARDS[guard]
    source = _source(key)
    mutated = mutate(source)
    assert mutated != source, f"mutation {label!r} changed nothing — it no longer matches the source"
    with pytest.raises(AssertionError, match=re.escape(message)):
        check(mutated)


def test_every_guard_has_a_mutation():
    """A guard with no mutation is one nobody has seen fail."""
    covered = {guard for _, guard, _, _ in MUTATIONS}
    assert covered == set(GUARDS), f"guards with no mutation: {sorted(set(GUARDS) - covered)}"


def test_the_comment_stripper_actually_strips():
    """The CONTROL: every guarded token, written only in comments, must vanish."""
    prose = (
        "// guard generation == credentialGeneration else { return }\n"
        "/// discardDataForEndedSession()  authService.clearToken()\n"
        "/* let generation = credentialGeneration\n   lastAuthenticatedUserId = nil */\n"
        'let url = "https://example.com"  // applyProfile(profile)\n'
        "    // guard signInsInFlight.isEmpty else { restoreHeldForSignIn = true }  endSignInHold(g)\n"
        "    /// try ensureSignInIsCurrent(generation)  guard apiClient.isArmed  restoreFresh(\n"
        "    // apiClient.armAuthToken(token)  disarmForSignIn()  try ensureNotSuperseded(attempt)\n"
    )
    code = _strip(prose)
    for token in ("credentialGeneration", "discardDataForEndedSession", "clearToken",
                  "lastAuthenticatedUserId", "applyProfile", "signInsInFlight",
                  "restoreHeldForSignIn", "endSignInHold", "ensureSignInIsCurrent", "isArmed",
                  "restoreFresh", "armAuthToken", "disarmForSignIn", "ensureNotSuperseded"):
        assert token not in code, f"{token!r} survived the stripper"
    assert "https://example.com" in code, "the stripper ate a URL literal"
    assert len(code.splitlines()) == len(prose.splitlines()), "the stripper must keep line structure"
