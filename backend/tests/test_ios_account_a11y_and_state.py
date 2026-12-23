"""Account screen — accessibility and the `.restoring` state.

Three defects, all of which look fine to a sighted user on a healthy connection:

  * The Appearance chips carried selection ONLY in fill colour and ink shade, so VoiceOver read
    three identical plain buttons and never announced which mode was active.
  * Their tappable area was ~22pt — an 11pt caption plus a 4pt pad — against the 44pt HIG
    minimum and WCAG 2.2 SC 2.5.8's 24pt floor.
  * `ProfileView` branched on `isAuthenticated`, which is `.authenticated` ONLY. During
    `.restoring` — entered on every transient network failure and every launch on a poor
    connection — it told a signed-in user they were a "Guest" and invited them to sign in to
    unlock credits for the account they already have. `.claude/rules/auth.md` §5 requires
    "Reconnecting" and forbids collapsing `.restoring` into `.unauthenticated`.

And the quiet-hours pickers, which stayed live and undimmed when iOS notifications are denied —
the only interactive controls on a screen where every Toggle is dimmed for exactly that reason.

2026-12-21: the `.restoring` branch above was correct and still never drawn. `ProfileView` builds
its view model in `@StateObject` and hands it the AppState in `.onAppear`, AFTER the first body
ran with `appState == nil` — and `BaseViewModel.appState` was a plain `weak var`, so the
injection published nothing. During `.restoring` nothing else re-rendered the screen (the
credit load skips, the consent prefetch returns, and the status re-set to an equal value
notifies no one), so Account showed "Guest" with a working Sign In button and no Sign Out for
the whole restoring window. Pinned at both ends: the injection publishes, and the Guest arm is
never reachable while the AppState is missing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_PROFILE = _IOS / "Views" / "Screens" / "ProfileView.swift"
_BASE_VM = _IOS / "Core" / "ViewModels" / "BaseViewModel.swift"
_NOTIFS = _IOS / "Views" / "Screens" / "NotificationsSettingsView.swift"
# `NotificationInboxView.swift` (Profile -> Notification History) was DELETED: it was a
# second copy of the list Tracking -> Alerts already shows. The badge invariant it carried
# moved with it, so the guard below now reads the surviving surface.
_ALERTS_TAB = _IOS / "Views" / "Organisms" / "AlertsTabContent.swift"
_VM = _IOS / "ViewModels" / "ProfileViewModel.swift"


def _code_only(src: str) -> str:
    return "\n".join(
        "" if line.strip().startswith("//") else line for line in src.splitlines()
    )


def _balanced(src: str, opener: str, o: str = "{", c: str = "}") -> str:
    start = src.index(opener) + len(opener) - 1
    assert src[start] == o, f"{opener!r} must end at its opening {o!r}"
    depth = 0
    for i in range(start, len(src)):
        if src[i] == o:
            depth += 1
        elif src[i] == c:
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
    raise AssertionError(f"unbalanced {o!r} after {opener!r}")


def _read(path: Path) -> str:
    if not path.exists():
        pytest.skip(f"{path} not present")
    return _code_only(path.read_text(encoding="utf-8"))


@pytest.fixture
def appearance_chips() -> str:
    src = _read(_PROFILE)
    return _balanced(src, "ForEach(AppearanceMode.allCases) {")


def test_the_window_is_really_the_chip_loop(appearance_chips):
    """Anti-vacuity for everything scoped to it."""
    assert "viewModel.appearanceMode = mode" in appearance_chips, (
        "the brace-bounded window is not the chip loop"
    )


def test_the_selected_appearance_chip_announces_itself(appearance_chips):
    assert ".isSelected" in appearance_chips, (
        "the appearance chips carry selection only in colour, so VoiceOver reads three "
        "identical buttons and never says which mode is active"
    )


def test_the_appearance_chips_meet_the_minimum_hit_target(appearance_chips):
    assert "minHeight: 44" in appearance_chips, (
        "the chip's tappable area is the caption's intrinsic height plus a 4pt pad (~22pt), "
        "half the 44pt HIG minimum and below WCAG 2.2 SC 2.5.8"
    )


def test_the_appearance_control_uses_the_audited_toggle_tokens(appearance_chips):
    """A hand-composited `textMuted.opacity(0.3)` cannot be proven by `ThemeContrastAudit`,
    which resolves DECLARED tokens against DECLARED surfaces. These two are in the manifest."""
    assert "toggleSelectedBackground" in appearance_chips, (
        "the selected chip no longer uses the audited segmented-control token"
    )


def test_the_restoring_state_is_not_rendered_as_a_guest():
    src = _read(_PROFILE)
    # Scoped to the IDENTITY section, not the whole file: `isRestoring` is also read by the
    # sign-out gate, so a file-wide `in src` is satisfied by that unrelated use — verified by
    # mutation, where breaking the identity branch left the file-wide assertion passing.
    identity = _balanced(src, "private var userIdentitySection: some View {")
    assert "viewModel.isRestoring" in identity, (
        "the identity section does not distinguish `.restoring`, so a signed-in user on a "
        "flaky connection is shown 'Guest' and asked to sign in to the account they have"
    )
    assert "Reconnecting" in identity, "the restoring branch does not say what is happening"
    # And it must be a branch of its own, not folded into the guest arm.
    assert identity.index("viewModel.isRestoring") < identity.index('Text("Guest")'), (
        "the restoring check must come BEFORE the guest arm or it can never be reached"
    )
    vm = _read(_VM)
    assert "var isRestoring: Bool" in vm and ".restoring" in vm


def test_sign_out_stays_reachable_while_restoring():
    """This is the app's ONLY sign-out control, and a stuck session is exactly when a user
    wants it. `signOut()` resets local state first, so it works offline."""
    src = _read(_PROFILE)
    assert "viewModel.isAuthenticated || viewModel.isRestoring" in src, (
        "the sign-out section is hidden during `.restoring`, stranding the user"
    )


def test_a_transient_credit_load_failure_does_not_wipe_the_balance():
    vm = _read(_VM)
    body = _balanced(vm, "func loadCredits() {")
    assert "if isRestoring { return }" in body, (
        "loadCredits() nils the balance during `.restoring`, blanking a figure the user can "
        "currently see for a session that is merely healing"
    )


def test_the_quiet_hours_pickers_are_dimmed_when_notifications_are_denied():
    src = _read(_NOTIFS)
    # The signature spans lines, so anchor on the brace that opens the BODY.
    body = _balanced(src, "selection: Binding<Date>\n    ) -> some View {")
    assert "blocked" in body, "timeRow does not take the permission state"
    assert ".disabled(blocked)" in body, (
        "the quiet-hours DatePickers stay interactive when iOS notifications are denied — the "
        "only live controls on a screen where every Toggle is dimmed for that reason"
    )


def test_the_notification_list_surface_still_exists():
    """Anti-vacuity for the guard below.

    `_read` SKIPS on a missing file, so retargeting a path at something that does not exist
    turns its guard green while proving nothing — which is exactly what happened to this pair
    when `NotificationInboxView.swift` was deleted. Fail loudly instead.
    """
    assert _ALERTS_TAB.exists(), (
        f"{_ALERTS_TAB} is gone. The notification list has to live SOMEWHERE — retarget the "
        "badge guard below at whatever replaced it rather than letting it skip."
    )


def test_the_inbox_badge_is_not_published_before_the_first_load():
    src = _read(_ALERTS_TAB)
    # Comment-stripped on purpose: the header of that file EXPLAINS this bug in prose and
    # contains the literal token below, so an un-stripped scan would pass on the explanation
    # after the code regressed.
    assert "initial: true" not in src, (
        "the notification list publishes its placeholder unread count (0) on appear, before "
        "any page has loaded — so opening the Alerts tab clears the badge, and a failed load "
        "leaves it cleared while the notifications are still unread"
    )
    assert "unreadCount" not in src, (
        "the Alerts tab reads `unreadCount` directly. `AppState.notificationUnreadDidChange` "
        "is the SINGLE writer of the badge and the view model already calls it on every real "
        "count; a second reader here is one refactor away from being a second writer"
    )


# ── The AppState injection is observable, and the Guest arm waits for it (2026-12-21) ──────
#
# The checks take raw source and strip it themselves, so the mutation table below can feed them
# an in-memory broken copy; the Swift files on disk are never rewritten.


def _strip_swift(src: str) -> str:
    """Drop `/* */` blocks and `//` comments, whole-line AND trailing — a `//` inside a string
    literal is kept. The trailing half matters here: a reverted line with the fix quoted in a
    trailing comment must not pass."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        in_str, cut, i = False, len(line), 0
        while i < len(line):
            ch = line[i]
            if ch == "\\" and in_str:
                i += 2
                continue
            if ch == '"':
                in_str = not in_str
            elif not in_str and line.startswith("//", i):
                cut = i
                break
            i += 1
        out.append(line[:cut])
    return "\n".join(out)


def _block_at(src: str, open_brace: int) -> str:
    assert src[open_brace] == "{", src[open_brace: open_brace + 40]
    depth = 0
    for i in range(open_brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[open_brace: i + 1]
    raise AssertionError("unbalanced braces")


def _if_chain(src: str, if_at: int) -> list[tuple[str | None, str]]:
    """[(condition, block), ...] for the `if` / `else if` / `else` chain whose `if` is at
    `if_at`; the final `else` arm has condition None."""
    m = re.compile(r"if\s+([^{\n]+?)\s*\{").match(src, if_at)
    assert m, f"no `if` at offset {if_at}"
    arms: list[tuple[str | None, str]] = []
    cond, brace = m.group(1), m.end() - 1
    while True:
        block = _block_at(src, brace)
        arms.append((cond, block))
        after = brace + len(block)
        elif_m = re.compile(r"\s*else\s+if\s+([^{\n]+?)\s*\{").match(src, after)
        if elif_m:
            cond, brace = elif_m.group(1), elif_m.end() - 1
            continue
        else_m = re.compile(r"\s*else\s*\{").match(src, after)
        if else_m:
            arms.append((None, _block_at(src, else_m.end() - 1)))
        return arms


def _check_injection_publishes(base_src: str) -> None:
    code = _strip_swift(base_src)
    cls = re.search(r"\bclass\s+BaseViewModel\s*:\s*ObservableObject\s*\{", code)
    assert cls, "class BaseViewModel not found — re-derive this guard"
    body = _block_at(code, cls.end() - 1)
    decl = re.search(r"\bweak\s+var\s+appState\s*:\s*AppState\?\s*\{", body)
    assert decl, (
        "BaseViewModel.appState has no observer: injecting the AppState in `.onAppear` publishes "
        "nothing, so the first body (appState == nil) stays on screen — Account during "
        "`.restoring` shows 'Guest' and Sign In, with Sign Out hidden"
    )
    observers = _block_at(body, decl.end() - 1)
    did_set = re.search(r"\bdidSet\s*\{", observers)
    assert did_set, "BaseViewModel.appState's observer block has no didSet — the injection publishes nothing"
    on_set = _block_at(observers, did_set.end() - 1)
    publishes = re.search(
        r"if\s+oldValue\s*!==\s*appState\s*\{\s*objectWillChange\.send\(\)\s*\}"
        r"|guard\s+oldValue\s*!==\s*appState\s+else\s*\{\s*return\s*\}\s*objectWillChange\.send\(\)",
        on_set,
    )
    assert publishes, (
        "BaseViewModel.appState's didSet must publish (`objectWillChange.send()`) exactly when the "
        "reference CHANGES (`oldValue !== appState`): without the send the injection is invisible, "
        f"without the guard every `.onAppear` re-render publishes again. Got: {on_set!r}"
    )


def _check_guest_waits_for_injection(view_src: str) -> None:
    code = _strip_swift(view_src)
    head = code.index("private var userIdentitySection: some View {")
    identity = _block_at(code, code.index("{", head))
    chains = [
        _if_chain(identity, m.start())
        for m in re.finditer(r"\bif\s+viewModel\.isAuthenticated\s*\{", identity)
    ]
    guest = [c for c in chains if c[-1][0] is None and 'Text("Guest")' in c[-1][1]]
    assert len(guest) == 1, (
        f"expected ONE identity chain ending in the Guest arm, found {len(guest)} — re-derive"
    )
    chain = guest[0]
    conditions = [cond.strip() if cond else None for cond, _ in chain]
    assert conditions == [
        "viewModel.isAuthenticated",
        "viewModel.isRestoring",
        "viewModel.appState == nil",
        None,
    ], (
        "the Guest arm is reachable while the AppState is not yet injected: the identity chain "
        "must run isAuthenticated -> isRestoring -> `viewModel.appState == nil` -> Guest, or the "
        f"first body offers Sign In to a signed-in user. Got: {conditions}"
    )
    waiting = chain[2][1]
    for offer in ('Text("Guest")', "showSignIn", "Sign In"):
        assert offer not in waiting, (
            f"the arm drawn before the AppState arrives offers `{offer}` — it must be neutral"
        )
    assert "showSignIn = true" in chain[3][1], "the Guest arm lost its Sign In button — re-derive"


def test_injecting_the_app_state_publishes_a_change():
    _check_injection_publishes(_BASE_VM.read_text(encoding="utf-8"))


def test_the_guest_arm_is_never_drawn_before_the_app_state_arrives():
    _check_guest_waits_for_injection(_PROFILE.read_text(encoding="utf-8"))


def test_the_injection_window_is_really_the_on_appear_assignment():
    """Anti-vacuity: the window the two guards above defend exists. If Profile stops injecting
    in `.onAppear` (say it reads the environment directly), re-derive them rather than letting
    them guard a code path nobody runs."""
    code = _strip_swift(_PROFILE.read_text(encoding="utf-8"))
    assert "@StateObject private var viewModel = ProfileViewModel()" in code
    on_appear = _block_at(code, code.index("{", code.index(".onAppear {")))
    assert "viewModel.appState = appState" in on_appear, (
        "ProfileView no longer injects the AppState in .onAppear — re-derive these guards"
    )


def _drop_waiting_arm(src: str) -> str:
    out, n = re.subn(
        r"\} else if viewModel\.appState == nil \{.*?(?=\} else \{)", "", src, count=1, flags=re.S
    )
    assert n == 1, "the waiting arm moved — re-derive this mutation"
    return out


_PUBLISH_FIX = (
    "    weak var appState: AppState? {\n"
    "        didSet {\n"
    "            if oldValue !== appState { objectWillChange.send() }\n"
    "        }\n"
    "    }\n"
)

_INJECTION_MUTATIONS = [
    # The shipped defect: a plain stored property.
    ("plain-weak-var", _BASE_VM, _check_injection_publishes,
     lambda s: s.replace(_PUBLISH_FIX, "    weak var appState: AppState?\n", 1)),
    # Reverted, with the fix quoted in a trailing comment.
    ("reverted-behind-a-comment", _BASE_VM, _check_injection_publishes,
     lambda s: s.replace(_PUBLISH_FIX, "    weak var appState: AppState? // { didSet { if oldValue !== "
                                       "appState { objectWillChange.send() } } }\n", 1)),
    ("observer-sends-nothing", _BASE_VM, _check_injection_publishes,
     lambda s: s.replace("if oldValue !== appState { objectWillChange.send() }",
                         "if oldValue !== appState { }", 1)),
    ("publishes-on-every-assignment", _BASE_VM, _check_injection_publishes,
     lambda s: s.replace("if oldValue !== appState { objectWillChange.send() }",
                         "objectWillChange.send()", 1)),
    ("guest-before-injection", _PROFILE, _check_guest_waits_for_injection, _drop_waiting_arm),
    ("waiting-arm-after-guest", _PROFILE, _check_guest_waits_for_injection,
     lambda s: s.replace("} else if viewModel.appState == nil {", "} else if viewModel.appState != nil {", 1)),
    ("waiting-arm-offers-sign-in", _PROFILE, _check_guest_waits_for_injection,
     lambda s: s.replace('.accessibilityLabel("Loading your account")',
                         '.accessibilityLabel("Loading your account")\n'
                         "                    Button(\"Sign In\") { showSignIn = true }", 1)),
]


@pytest.mark.parametrize(
    "path, check, mutate", [m[1:] for m in _INJECTION_MUTATIONS],
    ids=[m[0] for m in _INJECTION_MUTATIONS],
)
def test_each_injection_mutation_is_killed(path, check, mutate):
    src = path.read_text(encoding="utf-8")
    check(src)  # the real source passes
    mutated = mutate(src)
    assert mutated != src, "the mutation anchor moved — re-derive it against the new source"
    with pytest.raises(AssertionError):
        check(mutated)
