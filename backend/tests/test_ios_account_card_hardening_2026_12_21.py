"""Account screen: a name or picture edit never forgets how the account signs in (2026-12-21).

`PATCH /users/me`, `POST /users/me/avatar` and `DELETE /users/me/avatar` answer a whole
`UserResponse`, but they built it WITHOUT `has_password` / `auth_providers` (only `GET /users/me`
probes them), so both arrived null. `ProfileViewModel` adopted the answer wholesale, and
`UserProfile.hasPassword == nil` is read as "has a password" on purpose (an unknown must never
invent "Set a Password"). So an Apple/Google-only account that renamed itself or changed its
photo was moved from "Set a Password" to a dead-end "Change Password" asking for a password that
never existed, until the next `/users/me` read. The backend half (the edit routes answering the
two fields) belongs to the backend change; this file pins the iOS half, which must hold against
ANY backend that leaves them out (an older one, or a failed probe):

1. Every edit answer goes through ONE merge (`adoptEditedProfile`), never a bare assignment.
2. The merge keeps the on-screen value ONLY where the server said nothing (nil), ONLY for the
   same account, and the server's value always wins when it sends one — even `false` or `[]`.
3. An answer for another account (a sign-out or a switch landed while the request was out) is
   not adopted at all: writing it would put an ended account's name and photo back on the device.
4. `UserProfile`'s fields are `let`, so the merge rebuilds it field by field; a stored property
   added to `UserProfile` later must be passed through there, or the merge silently drops it.
   The field parser fails closed: a member it cannot read fails the guard, never goes unseen.

House style: comments stripped (whole-line AND trailing, string-aware), every scan brace-bound
to its declaration, and an in-memory mutation table where each regression must fail its guard.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_VM = _IOS / "ViewModels" / "ProfileViewModel.swift"
_APP_STATE = _IOS / "Core" / "State" / "AppState.swift"

_EDIT_SITES = {
    "saveDisplayName": "updateProfile",
    "saveAvatar": "uploadAvatar",
    "removeAvatar": "deleteAvatar",
}
_AUTH_METHODS = ("hasPassword", "authProviders")


# ── helpers ──────────────────────────────────────────────────────────────────


def _strip(src: str) -> str:
    """Drop `/* */` blocks and every `//` comment outside a string literal."""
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


def _block_at(src: str, open_brace: int, o: str = "{", c: str = "}") -> str:
    assert src[open_brace] == o, src[open_brace: open_brace + 40]
    depth = 0
    for i in range(open_brace, len(src)):
        if src[i] == o:
            depth += 1
        elif src[i] == c:
            depth -= 1
            if depth == 0:
                return src[open_brace: i + 1]
    raise AssertionError("unbalanced delimiters")


def _decl(src: str, pattern: str, what: str) -> str:
    """The brace-bound body of the ONE declaration matching `pattern` (which ends at its `{`)."""
    hits = list(re.finditer(pattern, src))
    assert len(hits) == 1, f"expected exactly one {what}, found {len(hits)} — re-derive this guard"
    return _block_at(src, hits[0].end() - 1)


def _class_body(vm_src: str) -> str:
    return _decl(_strip(vm_src), r"\bclass\s+ProfileViewModel\s*:\s*BaseViewModel\s*\{", "class ProfileViewModel")


def _extension_body(vm_src: str) -> str:
    return _decl(_strip(vm_src), r"\b(?:private\s+|fileprivate\s+)?extension\s+UserProfile\s*\{",
                 "extension UserProfile in ProfileViewModel.swift")


# What may stand before `let` / `var` on a stored property: attributes, an access level (with
# `(set)`), `nonisolated`, `lazy`. Never `static` / `class`: a type property is not a field.
# An ALLOW-LIST: a declaration in any other form is not read, and `_stored_fields` then fails.
_DECL_MODIFIERS = (
    r"(?:@\w+(?:\([^()\n]*\))?\s+"
    r"|(?:public|package|internal|fileprivate|private)(?:\(set\))?\s+"
    r"|(?:nonisolated|lazy)\s+)*"
)

# A one-line string literal. Emptied before parsing: a brace, `;`, `,` or `let` in one is not code.
_STRING_LITERAL = re.compile(r'"(?:[^"\\\n]|\\.)*"')

# Every binding keyword, whatever follows it: a name, a backticked name or a tuple pattern.
_BINDING = re.compile(r"\b(?:let|var)\s+[`\w(]")


def _own_level(text: str) -> str:
    """`text` without its `( … )`, `[ … ]` and `< … >` groups, innermost first. A comma or a
    keyword inside one (a call's or an attribute's arguments, a literal's elements, a generic's
    arguments) belongs to that group, not to the declaration."""
    while True:
        shorter = re.sub(r"\([^()]*\)|\[[^\[\]]*\]|<[^<>=]*>", "", text)
        if shorter == text:
            return text
        text = shorter


def _unrecognised(inner: str, at: int) -> str:
    end = inner.find("\n", at)
    line = inner[inner.rfind("\n", 0, at) + 1: end if end != -1 else len(inner)].strip()
    return (f"unrecognised UserProfile member {line!r} — re-derive the field parser: a stored "
            "property it cannot read is invisible to the parity check, and keepingAuthMethods "
            "would drop it on every edit")


def _stored_fields(app_state_src: str) -> list[str]:
    """`UserProfile`'s stored properties, in declaration order (what its memberwise init takes).

    Counted: a `let` with no initial value, and EVERY stored `var` — `var bio: String? = nil` and
    `var x = 1` are defaulted parameters, so a rebuild that leaves them out still compiles and
    resets them on every edit, and a `var` with `willSet` / `didSet` is stored too. Not counted: a
    computed `var` (a block before any `=`, holding no observer), a `let` with an initial value
    (it takes no parameter), and `static` members.

    FAILS CLOSED (2026-12-21 review). `_DECL_MODIFIERS` is an allow-list, and a stored property
    in a form it does not read (`weak var`, `nonisolated(unsafe) var`, an attribute whose
    arguments nest parentheses, a backticked name, a tuple pattern, a second binding after a
    comma or a second declaration after a `;`) used to be skipped without a word: the parity
    check stayed green while the merge dropped the field. Now every `let` / `var` at the
    struct's own level must be a declaration read here, or a `static` / `class` member.
    """
    src = _STRING_LITERAL.sub('""', _strip(app_state_src))
    body = _decl(src, r"\bstruct\s+UserProfile\s*:[^{]*\{", "struct UserProfile")
    inner = body[1:-1]
    # Only the struct's own level: collapse every nested brace block, innermost first (CodingKeys,
    # a computed body, a closure initializer) to a marker, so a computed `var x: T { … }` keeps a
    # sign on its line. An observer block gets its own marker: the `var` before it is STORED.
    while True:
        nested = re.search(r"\{[^{}]*\}", inner)
        if not nested:
            break
        marker = "@OBSERVERS@" if re.match(r"\{\s*(?:willSet|didSet)\b", nested.group(0)) else "@BLOCK@"
        inner = inner[: nested.start()] + marker + inner[nested.end():]
    assert "init(" not in inner, (
        "UserProfile declares its own init — re-derive: the merge relies on the memberwise one")
    fields, parsed = [], set()
    for decl in re.finditer(rf"^[ \t]*{_DECL_MODIFIERS}(let|var)\s+(\w+)\b([^\n]*)$", inner, re.M):
        keyword, name, rest = decl.groups()
        # One name per declaration: `let a: T, b: U` declares `b` too, and nothing here reads it.
        assert "," not in _own_level(rest), _unrecognised(inner, decl.start(1))
        parsed.add(decl.start(1))
        annotation, initialized, _ = rest.partition("=")
        if keyword == "let":
            if not initialized:
                fields.append(name)
        elif "@BLOCK@" not in annotation:
            fields.append(name)
    # A binding continued on the next line after a LEADING comma (`let a: T` / `, b: U`) declares
    # `b` on a line with no `let` / `var` of its own, so nothing above sees it (review round 5).
    lead = re.search(r"^[ \t]*,", inner, re.M)
    assert not lead, _unrecognised(inner, lead.start())
    # One declaration per line: in `let a: T; static let b = 1` the `=` read above is b's, so `a`
    # passed as initialized. A trailing `;` is harmless.
    joined = re.search(r";[ \t]*\S", inner)
    assert not joined, _unrecognised(inner, joined.start())
    # Every other binding must be a type member: `static` / `class` before it on its line, outside
    # any attribute's arguments. A group left open or closed on that line belongs to an attribute
    # spanning lines (`@Storage(mode:` / `.static) var bio`), whose `.static` case or `static:`
    # label is an argument, never the member's own modifier: refused, never exempted (round 5).
    for binding in _BINDING.finditer(inner):
        if binding.start() in parsed:
            continue
        before = inner[inner.rfind("\n", 0, binding.start()) + 1: binding.start()]
        own = _own_level(before)
        assert ("(" not in own and ")" not in own
                and re.search(r"(?<![.\w])(?:static|class)\b", own)), _unrecognised(inner, binding.start())
    return fields


# ── checks (each takes source text, so the mutation table can feed it a broken copy) ──


def _check_edit_sites(vm_src: str) -> None:
    cls = _class_body(vm_src)
    for func, call in _EDIT_SITES.items():
        body = _decl(cls, rf"\bfunc\s+{func}\s*\([^)]*\)\s*\{{", f"func {func}")
        answer = re.search(rf"let\s+(\w+)\s*=\s*try\s+await\s+AccountRepository\.shared\.{call}\(", body)
        assert answer, f"{func} no longer awaits AccountRepository.{call} — re-derive this guard"
        assert re.search(rf"\bself\?\.adoptEditedProfile\(\s*{answer.group(1)}\s*\)", body[answer.end():]), (
            f"{func} no longer adopts the server's answer through `adoptEditedProfile` — an edit "
            "answer missing has_password/auth_providers turns 'Set a Password' into a dead end again")
        assert not re.search(r"\buser\.profile\s*=", body), (
            f"{func} assigns `user.profile` itself — every edit answer must go through adoptEditedProfile")
    writes = re.findall(r"\buser\.profile\s*=[^=]", cls)
    assert len(writes) == 1, (
        f"ProfileViewModel writes `user.profile` {len(writes)} times — exactly one write, inside "
        "adoptEditedProfile, keeps every edit answer on the merge")


def _check_merge(vm_src: str) -> None:
    cls = _class_body(vm_src)
    adopt = _decl(cls, r"\bprivate\s+func\s+adoptEditedProfile\s*\(\s*_\s+(\w+)\s*:\s*UserProfile\s*\)\s*\{",
                  "private func adoptEditedProfile(_:)")
    guard = re.search(
        r"guard\s+let\s+(\w+)\s*=\s*appState\.user\.profile\s*,\s*\1\.isSameAccount\(as:\s*updated\)\s*else\s*\{",
        adopt)
    assert guard, (
        "adoptEditedProfile no longer refuses an answer for another account — a sign-out or account "
        "switch during the request would write the ended account's profile back onto the device")
    else_body = _block_at(adopt, guard.end() - 1)
    assert re.search(r"\breturn\b", else_body), "adoptEditedProfile's account guard no longer returns"
    write = re.search(r"appState\.user\.profile\s*=\s*([^\n]+)", adopt[guard.end() - 1 + len(else_body):])
    assert write and re.fullmatch(rf"updated\.keepingAuthMethods\(of:\s*{guard.group(1)}\s*\)", write.group(1).strip()), (
        "adoptEditedProfile adopts the answer without keepingAuthMethods — the server's nil "
        f"has_password/auth_providers wipe the known values again (got {write.group(1) if write else None!r})")

    ext = _extension_body(vm_src)
    keep = _decl(ext, r"\bfunc\s+keepingAuthMethods\s*\(\s*of\s+current\s*:\s*UserProfile\s*\)\s*->\s*UserProfile\s*\{",
                 "func keepingAuthMethods(of:)")
    early = re.search(
        r"guard\s+isSameAccount\(as:\s*current\)\s*,\s*hasPassword\s*==\s*nil\s*\|\|\s*authProviders\s*==\s*nil\s*"
        r"else\s*\{\s*return\s+self\s*\}", keep)
    assert early, (
        "keepingAuthMethods no longer returns the server's answer untouched for another account, or "
        "when the server sent both values — the merge could carry values across accounts")
    for field in _AUTH_METHODS:
        assert re.search(rf"\b{field}\s*:\s*{field}\s*\?\?\s*current\.{field}\b", keep), (
            f"keepingAuthMethods no longer lets the server's {field} win, filling only a nil from the "
            "profile on screen")
        assert not re.search(rf"current\.{field}\s*\?\?", keep), (
            f"keepingAuthMethods prefers the on-screen {field} over the server's — a real change "
            "(a password just set, a provider just linked) would be hidden")

    same = _decl(ext, r"\bfunc\s+isSameAccount\s*\(\s*as\s+other\s*:\s*UserProfile\s*\)\s*->\s*Bool\s*\{",
                 "func isSameAccount(as:)")
    assert re.search(r"!\s*mine\.isEmpty", same) and "caseInsensitiveCompare" in same, (
        "isSameAccount no longer refuses an empty id or compares ids without case — an empty id "
        "would match an empty id, and a differently-cased UUID would read as another account")
    assert "trimmingCharacters(in: .whitespacesAndNewlines)" in same, (
        "isSameAccount no longer trims the ids the way the snapshot stores' owner checks do")


def _check_fields(vm_src: str, app_state_src: str) -> None:
    fields = _stored_fields(app_state_src)
    assert len(fields) >= 6 and "id" in fields and set(_AUTH_METHODS) <= set(fields), (
        f"parsed UserProfile fields {fields!r} — re-derive the field parser")
    keep = _decl(_extension_body(vm_src),
                 r"\bfunc\s+keepingAuthMethods\s*\(\s*of\s+current\s*:\s*UserProfile\s*\)\s*->\s*UserProfile\s*\{",
                 "func keepingAuthMethods(of:)")
    call = re.search(r"\bUserProfile\s*\(", keep)
    assert call, "keepingAuthMethods no longer rebuilds the UserProfile — re-derive"
    args_src = _block_at(keep, call.end() - 1, "(", ")")[1:-1]
    args = [a.strip() for a in args_src.split(",") if a.strip()]
    labels = [a.split(":", 1)[0].strip() for a in args]
    assert labels == fields, (
        "keepingAuthMethods does not pass every stored property of UserProfile through, in order — "
        f"a new field is silently dropped by every edit (fields {fields!r}, passed {labels!r})")
    for arg in args:
        label, value = (part.strip() for part in arg.split(":", 1))
        expected = f"{label} ?? current.{label}" if label in _AUTH_METHODS else label
        assert re.sub(r"\s+", " ", value) == expected, (
            f"keepingAuthMethods passes `{label}: {value}` — only the two auth methods may come from the "
            f"on-screen profile; every other field is the server's answer (expected `{label}: {expected}`)")


# ── the guards ───────────────────────────────────────────────────────────────


def _vm() -> str:
    return _VM.read_text(encoding="utf-8")


def _app_state() -> str:
    return _APP_STATE.read_text(encoding="utf-8")


def test_every_edit_answer_goes_through_the_merge():
    _check_edit_sites(_vm())


def test_the_merge_keeps_only_what_the_server_left_out_and_only_for_the_same_account():
    _check_merge(_vm())


def test_the_merge_passes_every_stored_field_through():
    _check_fields(_vm(), _app_state())


def test_the_auth_methods_are_still_optional_on_the_wire():
    """Anti-vacuity: the merge is only needed while these two decode as optionals. If either
    becomes non-optional, a response without it fails to DECODE instead — re-derive then."""
    body = _decl(_strip(_app_state()), r"\bstruct\s+UserProfile\s*:[^{]*\{", "struct UserProfile")
    assert re.search(r"\blet\s+hasPassword\s*:\s*Bool\?", body)
    assert re.search(r"\blet\s+authProviders\s*:\s*\[String\]\?", body)


# ── mutation table ───────────────────────────────────────────────────────────

_SITE = "            self?.adoptEditedProfile(updated)\n"
_MERGE_WRITE = "        appState.user.profile = updated.keepingAuthMethods(of: current)\n"
_ACCOUNT_GUARD = "        guard let current = appState.user.profile, current.isSameAccount(as: updated) else {\n"
_EARLY = "        guard isSameAccount(as: current), hasPassword == nil || authProviders == nil else {\n"
_FIELD_TAIL = "    let tier: String\n    let createdAt: String\n"
_UNREAD = "unrecognised UserProfile member"

_MUTATIONS = [
    # The shipped defect, at the avatar upload (each site is checked; one is enough to kill it).
    ("vm", "M1-site-assigns-wholesale",
     ("            let updated = try await AccountRepository.shared.uploadAvatar(jpeg: jpeg)\n" + _SITE,
      "            let updated = try await AccountRepository.shared.uploadAvatar(jpeg: jpeg)\n"
      "            self?.appState?.user.profile = updated\n"),
     _check_edit_sites, "no longer adopts the server's answer through `adoptEditedProfile`"),
    # Reverted, with the fix quoted in a trailing comment.
    ("vm", "M2-reverted-behind-a-comment",
     ("            let updated = try await AccountRepository.shared.deleteAvatar()\n" + _SITE,
      "            let updated = try await AccountRepository.shared.deleteAvatar()\n"
      "            self?.appState?.user.profile = updated // self?.adoptEditedProfile(updated)\n"),
     _check_edit_sites, "no longer adopts the server's answer through `adoptEditedProfile`"),
    ("vm", "M3-merge-skipped", (_MERGE_WRITE, "        appState.user.profile = updated\n"),
     _check_merge, "adopts the answer without keepingAuthMethods"),
    ("vm", "M4-any-account-adopted",
     (_ACCOUNT_GUARD, "        guard let current = appState.user.profile else {\n"),
     _check_merge, "no longer refuses an answer for another account"),
    ("vm", "M5-screen-wins-over-server",
     ("            hasPassword: hasPassword ?? current.hasPassword,\n",
      "            hasPassword: current.hasPassword ?? hasPassword,\n"),
     _check_merge, "no longer lets the server's hasPassword win"),
    ("vm", "M6-merge-crosses-accounts",
     (_EARLY, "        guard hasPassword == nil || authProviders == nil else {\n"),
     _check_merge, "no longer returns the server's answer untouched for another account"),
    ("vm", "M7-empty-id-matches",
     ("        return !mine.isEmpty && mine.caseInsensitiveCompare(theirs) == .orderedSame\n",
      "        return mine.caseInsensitiveCompare(theirs) == .orderedSame\n"),
     _check_merge, "isSameAccount no longer refuses an empty id"),
    # Passing the OLD picture through would resurrect it after "Remove photo".
    ("vm", "M8-old-avatar-kept",
     ("            avatarUrl: avatarUrl,\n", "            avatarUrl: current.avatarUrl,\n"),
     _check_fields, "only the two auth methods may come from the on-screen profile"),
    ("vm", "M9-field-dropped",
     ("            createdAt: createdAt,\n", ""),
     _check_fields, "does not pass every stored property of UserProfile through"),
    # A field added to UserProfile later and not passed through.
    ("app_state", "M10-new-field-not-passed",
     ("    let tier: String\n    let createdAt: String\n",
      "    let tier: String\n    let createdAt: String\n    let bio: String?\n"),
     _check_fields, "does not pass every stored property of UserProfile through"),
    # The SILENT kinds (2026-12-21 review): a defaulted parameter, so the rebuild still compiles
    # without it and resets it to its default on every edit. The first parser counted none of them.
    ("app_state", "M11-new-defaulted-var-not-passed",
     ("    let tier: String\n    let createdAt: String\n",
      "    let tier: String\n    let createdAt: String\n    var bio: String? = nil\n"),
     _check_fields, "does not pass every stored property of UserProfile through"),
    ("app_state", "M12-new-observed-var-not-passed",
     ("    let tier: String\n    let createdAt: String\n",
      "    let tier: String\n    let createdAt: String\n"
      "    var nickname: String? {\n        didSet { }\n    }\n"),
     _check_fields, "does not pass every stored property of UserProfile through"),
    ("app_state", "M13-new-inferred-var-not-passed",
     ("    let tier: String\n    let createdAt: String\n",
      "    let tier: String\n    let createdAt: String\n    var locale = \"en_US\"\n"),
     _check_fields, "does not pass every stored property of UserProfile through"),
    ("app_state", "M14-new-attributed-var-not-passed",
     ("    let tier: String\n    let createdAt: String\n",
      "    let tier: String\n    let createdAt: String\n"
      "    @available(*, deprecated) var legacyTier: String? = nil\n"),
     _check_fields, "does not pass every stored property of UserProfile through"),
    # Forms the parser READS: each must keep reaching the parity check.
    ("app_state", "M15-private-set-var-not-passed",
     (_FIELD_TAIL, _FIELD_TAIL + "    private(set) var bio: String? = nil\n"),
     _check_fields, "does not pass every stored property of UserProfile through"),
    ("app_state", "M16-nonisolated-var-not-passed",
     (_FIELD_TAIL, _FIELD_TAIL + "    nonisolated var bio: String? = nil\n"),
     _check_fields, "does not pass every stored property of UserProfile through"),
    ("app_state", "M17-lazy-var-not-passed",
     (_FIELD_TAIL, _FIELD_TAIL + "    lazy var bio: String? = nil\n"),
     _check_fields, "does not pass every stored property of UserProfile through"),
    # Was invisible: the parentheses inside the string hid the attribute. Strings are emptied
    # before parsing now, so it is read.
    ("app_state", "M18-attribute-with-parens-in-a-string-not-passed",
     (_FIELD_TAIL, _FIELD_TAIL + '    @available(*, deprecated, message: "x()") var bio: String? = nil\n'),
     _check_fields, "does not pass every stored property of UserProfile through"),
    # Forms the parser does NOT read. The first parser skipped each without a word (the merge
    # dropped the field, the guard stayed green); each must now fail closed.
    ("app_state", "M19-nonisolated-unsafe-var-unread",
     (_FIELD_TAIL, _FIELD_TAIL + "    nonisolated(unsafe) var bio: String? = nil\n"),
     _check_fields, _UNREAD),
    ("app_state", "M20-wrapper-with-nested-parens-unread",
     (_FIELD_TAIL, _FIELD_TAIL + "    @Default(Foo()) var bio: String? = nil\n"),
     _check_fields, _UNREAD),
    ("app_state", "M21-weak-var-unread",
     (_FIELD_TAIL, _FIELD_TAIL + "    weak var bio: AnyObject? = nil\n"),
     _check_fields, _UNREAD),
    ("app_state", "M22-backticked-name-unread",
     (_FIELD_TAIL, _FIELD_TAIL + "    var `default`: String? = nil\n"),
     _check_fields, _UNREAD),
    ("app_state", "M23-tuple-pattern-unread",
     (_FIELD_TAIL, _FIELD_TAIL + "    let (bio, nickname): (String?, String?)\n"),
     _check_fields, _UNREAD),
    ("app_state", "M24-second-binding-after-a-comma-unread",
     (_FIELD_TAIL, "    let tier: String, bio: String?\n    let createdAt: String\n"),
     _check_fields, _UNREAD),
    # `bio` read as initialized: the `=` after the `;` is the static's.
    ("app_state", "M25-second-declaration-after-a-semicolon-unread",
     (_FIELD_TAIL, _FIELD_TAIL + "    let bio: String?; static let maxBio = 160\n"),
     _check_fields, _UNREAD),
    # `static` inside an attribute's arguments does not make the member static.
    ("app_state", "M26-static-only-inside-an-attribute-unread",
     (_FIELD_TAIL, _FIELD_TAIL + "    @Storage(Mode(.static)) var bio: String? = nil\n"),
     _check_fields, _UNREAD),
    # The multi-line twins of M26 (review round 5): the attribute's closing line carries the
    # `.static` / `.class` case or a `static:` label, and the open group sits on the line above.
    ("app_state", "M27-static-case-on-an-attributes-closing-line-unread",
     (_FIELD_TAIL, _FIELD_TAIL + "    @Storage(mode:\n        .static) var bio: String? = nil\n"),
     _check_fields, _UNREAD),
    ("app_state", "M28-class-case-on-an-attributes-closing-line-unread",
     (_FIELD_TAIL, _FIELD_TAIL + "    @Storage(mode:\n        .class) var bio: String? = nil\n"),
     _check_fields, _UNREAD),
    ("app_state", "M29-static-label-on-an-attributes-closing-line-unread",
     (_FIELD_TAIL, _FIELD_TAIL + "    @Storage(\n        static: true) var bio: String? = nil\n"),
     _check_fields, _UNREAD),
    # A leading-comma continuation: `bio` is declared on a line with no `let` of its own.
    ("app_state", "M30-leading-comma-continuation-unread",
     (_FIELD_TAIL, _FIELD_TAIL.rstrip("\n") + "\n        , bio: String?\n"),
     _check_fields, _UNREAD),
]


@pytest.mark.parametrize(
    "which, old_new, check, message", [m[0:1] + m[2:] for m in _MUTATIONS], ids=[m[1] for m in _MUTATIONS])
def test_each_mutation_is_killed(which, old_new, check, message):
    old, new = old_new
    vm, app_state = _vm(), _app_state()
    target = vm if which == "vm" else app_state
    assert target.count(old) == 1, (
        f"mutation anchor {old[:70]!r} occurs {target.count(old)}x — re-derive it against the new source")
    mutated = target.replace(old, new, 1)
    if which == "vm":
        vm = mutated
    else:
        app_state = mutated
    if check is _check_fields:
        _check_fields(_vm(), _app_state())  # the real source passes
        call = lambda: _check_fields(vm, app_state)  # noqa: E731
    else:
        check(_vm())  # the real source passes
        call = lambda: check(vm)  # noqa: E731
    with pytest.raises(AssertionError, match=re.escape(message)):
        call()


def test_the_mutation_table_covers_every_guard():
    covered = {m[3] for m in _MUTATIONS}
    for guard in (_check_edit_sites, _check_merge, _check_fields):
        assert guard in covered, f"{guard.__name__} has no mutation in _MUTATIONS"
    names = [m[1] for m in _MUTATIONS]
    assert len(names) == len(set(names)), "duplicate mutation ids"


# What is NOT a memberwise parameter must stay out of the field list, and must not be refused as
# unreadable, or the guard fails on a change the merge cannot (and need not) pass through.
_NOT_FIELDS = [
    ("computed-one-line", "    var initials: String { String(email.prefix(1)) }\n"),
    ("computed-getter", "    var isPaid: Bool {\n        get { tier != \"free\" }\n    }\n"),
    ("let-with-a-value", "    let schemaVersion: Int = 1\n"),
    ("let-inferred-value", "    let source = \"api\"\n"),
    ("static-let", "    static let placeholder: String = \"—\"\n"),
    ("static-stored-var", "    static var lastSeenEmail: String? = nil\n"),  # stored, but not a field
    # Not code: a string's contents, a generic's comma, a trailing `;`, nested attribute arguments.
    ("string-holding-code", "    let note = \"var a = 1; let b, c: d }\"\n"),
    ("generic-with-a-comma", "    let lookup: Dictionary<String, Int> = [:]\n"),
    ("trailing-semicolon", "    let schemaVersion: Int = 1;\n"),
    ("static-behind-nested-attribute-args", "    @Default(Foo()) static var fallback: Int = 0\n"),
]


@pytest.mark.parametrize("insert", [n[1] for n in _NOT_FIELDS], ids=[n[0] for n in _NOT_FIELDS])
def test_a_member_the_memberwise_init_does_not_take_is_not_a_field(insert):
    anchor = "    let tier: String\n    let createdAt: String\n"
    real = _app_state()
    assert real.count(anchor) == 1, "anchor moved — re-derive it against the new source"
    added = real.replace(anchor, anchor + insert, 1)
    assert _stored_fields(added) == _stored_fields(real)
    _check_fields(_vm(), added)
