"""A failed StoreKit purchase must be visible to the user and legible in the log.

Two independent defects made a local `ASDErrorDomain 5115` / `AMSErrorDomain 10
"Payment Sheet Failed"` undiagnosable for a whole session:

  1. `PaywallView` rendered `viewModel.errorMessage` inside an `else if` chain gated on
     `catalog == nil`. A plan button cannot exist until the catalog has loaded, so by the
     time the user can tap "Choose Pro", anything written to `errorMessage` is unreachable.
     A thrown purchase error produced NO UI at all — the button just returned to its idle
     label. Fixed by splitting `purchaseError` out and surfacing it as an alert.

  2. `StoreKitService.purchase` called `product.purchase()` bare. Apple reports payment-sheet
     PRESENTATION failures as opaque `NSError`s from its own daemons (`ASDErrorDomain` =
     appstored, `AMSErrorDomain` = AppleMediaServices) whose `localizedDescription` is only
     "The operation couldn't be completed" — so the domain and code are the entire diagnostic,
     and neither was ever logged. The product-*load* path at `:129` already logged; the
     purchase path did not.

These are Python source-scan guards because the project has no XCTest target (see
`test_ios_paid_path_guards.py`). Each assertion below is written so that reintroducing the
exact defect it names makes it fail — the failure mode of a guard like this is passing
vacuously, which is what happened to `test_ios_monitoring_gate.py`'s DEBUG-return assertion.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_VIEW = _ROOT / "Views/Screens/PaywallView.swift"
_VM = _ROOT / "ViewModels/PaywallViewModel.swift"
_SERVICE = _ROOT / "Core/Services/StoreKitService.swift"


def _read(path: Path) -> str:
    if not path.exists():
        pytest.skip(f"{path} not present")
    return path.read_text()


def _strip_comments(src: str) -> str:
    """Drop `//` comment lines and trailing comments.

    Mandatory for any assertion of the form "token X must NOT appear": the codebase explains
    its subtler invariants in prose that quotes the very identifiers being forbidden, so an
    unstripped scan fails on documentation rather than on code.
    """
    out = []
    for raw in src.splitlines():
        if raw.strip().startswith("//"):
            continue
        out.append(re.sub(r"//.*$", "", raw))
    return "\n".join(out)


def _func_body(src: str, signature: str) -> str:
    """Slice from `signature` to the start of the next declaration at the same level.

    Slicing to a *later landmark* is what made the monitoring-gate guard vacuous: its window
    swallowed an unrelated `return` from the following block and passed either way. Here the
    window is bounded by the next `func `/`}` at column 4, so it cannot reach past the method.
    """
    start = src.index(signature)
    nxt = re.search(r"\n    (?:@discardableResult\n    )?(?:private )?func ", src[start + len(signature):])
    return src[start:start + len(signature) + (nxt.start() if nxt else len(src))]


# A one-line "..." literal (escapes honoured) | `//` to the end of the line | `/*` (Swift nests).
_SWIFT_SCAN = re.compile(r'"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*')
_SWIFT_BLOCK = re.compile(r"/\*|\*/")


def _code(src: str, *, blank_strings: bool = True) -> str:
    """`src` with every `//` and `/* */` comment removed — and, by default, every one-line string
    literal blanked to `""` — in ONE left-to-right pass, as the Swift lexer reads it.

    The single pass is the point (IAP audit F18). `_strip_comments` alone reads the `//` of
    `print("see https://x"); await transaction.finish()` as a comment and drops the finish after
    it; removing `/* */` first lets a `/*` inside a `//` line swallow the code up to a later `*/`;
    and a `/* await transaction.finish() */` that `_strip_comments` keeps counts as a real finish.
    Here whichever construct opens first wins. Lines are kept (a block comment becomes its
    newlines, trailing blanks are trimmed), so line-anchored patterns still work. Multi-line
    `\"\"\"` strings are not handled: neither file this reads has one.
    """
    out, pos = [], 0
    while (m := _SWIFT_SCAN.search(src, pos)):
        out.append(src[pos:m.start()])
        tok = m.group()
        if tok.startswith('"'):
            out.append('""' if blank_strings else tok)
            pos = m.end()
        elif tok.startswith("//"):
            pos = m.end()                                   # the newline stays
        else:
            depth, j = 1, m.end()
            while depth:
                b = _SWIFT_BLOCK.search(src, j)
                assert b, f"unterminated /* comment at offset {m.start()}"
                depth += 1 if b.group() == "/*" else -1
                j = b.end()
            out.append("\n" * src.count("\n", m.start(), j) or " ")
            pos = j
    out.append(src[pos:])
    return "\n".join(line.rstrip() for line in "".join(out).split("\n"))


def _brace_block(src: str, at: int) -> tuple[int, int]:
    """(start, end) of the body of the first `{ … }` at or after `at`, so `src[start:end]` is what
    the braces enclose. Run it on `_code(...)` text, where no brace hides in a string or comment."""
    i = src.index("{", at)
    depth = 0
    for j in range(i, len(src)):
        depth += (src[j] == "{") - (src[j] == "}")
        if depth == 0:
            return i + 1, j
    raise AssertionError(f"unbalanced braces after offset {at}")


# The verify failures `handle()` may FINISH: terminal, and never grantable to anyone. A new one
# changes this set, `StoreKitService.handle`, the AppError half below and the SDG §9b.3 table in
# ONE change; the mutant table pins that nothing else finishes. 2026-12-21: PURCHASE_OWNER_DELETED
# joined by owner decision ("Finish it": the buying account is gone, so nobody can ever claim it)
# and SANDBOX_PURCHASE_LIMIT (a never-charged Sandbox pack over its monthly cap) with it.
#
# case -> (backend code, the extra condition its finish line must carry, or None for the code
# alone). SANDBOX_PURCHASE_LIMIT finishes only while Apple's signed payload says the transaction is
# not `.production` (`.sandbox`, or `.xcode` under StoreKit testing). The server sends that code
# only for a verified Sandbox transaction; the client checks again because a PAID purchase
# finished on a server slip is lost for good. A production one is kept unfinished and logged as an
# error (`_kept_production_violations`).
_FINISHABLE = {
    "purchaseAlreadyLinked": ("PURCHASE_ALREADY_LINKED", None),
    "purchaseRevoked": ("PURCHASE_REVOKED", None),
    "purchaseOwnerDeleted": ("PURCHASE_OWNER_DELETED", None),
    "sandboxPurchaseLimit": ("SANDBOX_PURCHASE_LIMIT", "transaction.environment != .production"),
}
_FINISH = re.compile(r"\bfinish\s*\(")
_FLAG = "isTerminalAndFinishable"
# One finishable line: `if case .<case> = mapped[, <condition>] { isTerminalAndFinishable = true }`.
_FINISH_LINE = re.compile(
    rf"^[ \t]*if case \.(\w+) = mapped(?:,[ \t]*([^{{}}\n]+?))?[ \t]*\{{ {_FLAG} = true \}}$", re.M)
# The branch that keeps a PRODUCTION SANDBOX_PURCHASE_LIMIT unfinished and logs it.
_KEPT_BRANCH = re.compile(r"^[ \t]*if case \.sandboxPurchaseLimit = mapped \{[ \t]*$", re.M)


def _finish_policy_violations(swift_src: str) -> list[str]:
    """Why `StoreKitService.handle` breaks the finish policy; empty when it holds. Read on the
    comment-stripped, string-blanked, brace-bound function:

      * an `.unverified` transaction is never finished;
      * nothing is finished before /billing/verify answers, and nothing beside the one catch;
      * a FAILED verify finishes ONLY for a code in `_FINISHABLE`, under that code's condition.
        Every other failure — 400 INVALID_INPUT (bad signature, unknown product), 409
        PURCHASE_ACCOUNT_MISMATCH, 503 SYSTEM_BUSY, a network or decode error — is rethrown with
        the transaction UNFINISHED, so Apple redelivers it. Finishing one of those loses the
        purchase for good: for a credit pack the webhook handles only REFUND and REVOKE, so
        nothing would ever grant it;
      * SANDBOX_PURCHASE_LIMIT on a `.production` transaction is one of those: kept unfinished,
        and reported at error level (`_kept_production_violations`);
      * a successful verify finishes exactly once.

    The shape is pinned on purpose: `var isTerminalAndFinishable = false`, one
    `if case .<code> = mapped[, <condition>] { isTerminalAndFinishable = true }` line per
    finishable code (the condition exactly as `_FINISHABLE` gives it, whitespace aside), one
    `if isTerminalAndFinishable { … }` gate. A legitimate refactor (a `switch`, a computed
    property) fails here loudly — update this checker and its mutant table with it.
    """
    body = _code(_func_body(swift_src, "private func handle("))
    v_at = body.find("case .verified")
    if v_at < 0:
        return ["no-verified-arm"]
    out = []
    if _FINISH.search(body[:v_at]):
        out.append("finish-in-the-unverified-arm")
    verified = body[v_at:]
    call = verified.find("verifyPurchase(signedTransaction: signed)")
    catch_kw = verified.find("} catch {", call) if call >= 0 else -1
    if call < 0 or catch_kw < 0:
        return out + ["no-verify-call-or-catch"]
    c0, c1 = _brace_block(verified, catch_kw + 1)
    pre, around, catch, post = verified[:call], verified[call:catch_kw], verified[c0:c1], verified[c1 + 1:]
    if _FINISH.search(pre):
        out.append("finish-before-verify")
    if _FINISH.search(around) or re.search(r"\bcatch\b", around):
        out.append("another-catch-or-finish-around-the-verify-call")
    if len(_FINISH.findall(post)) != 1:
        out.append(f"success-path-finish-count={len(_FINISH.findall(post))}")
    if "let mapped = AppError.from(error)" not in catch:
        out.append("mapped-is-not-AppError.from(error)")

    decls = re.findall(rf"\b(?:var|let)\s+{_FLAG}\b[^\n]*", catch)
    if decls != [f"var {_FLAG} = false"]:
        out.append(f"flag-declaration={decls!r}")
    allowed = [(case, re.sub(r"\s+", " ", cond).strip()) for case, cond in _FINISH_LINE.findall(catch)]
    expected = [(case, cond or "") for case, (_, cond) in _FINISHABLE.items()]
    if sorted(allowed) != sorted(expected):
        out.append(f"finishable-lines={sorted(allowed)!r}")
    gates = list(re.finditer(rf"^[ \t]*if\s+{_FLAG}\s*\{{", catch, re.M))
    # Every mention of the flag is the declaration, an allowed line or the gate. Anything else —
    # a bare `= true`, `.toggle()`, `|| true`, `!flag`, a tuple or inout write — can make any
    # failure finishable without touching the lines above.
    mentions = len(re.findall(rf"\b{_FLAG}\b", body))
    if mentions != 1 + len(allowed) + len(gates):
        out.append(f"flag-used-elsewhere(mentions={mentions})")
    if len(gates) != 1:
        return out + [f"gate-count={len(gates)}"]
    g0, g1 = _brace_block(catch, gates[0].start())
    gate, head, tail = catch[g0:g1], catch[:gates[0].start()], catch[g1 + 1:]
    if len(_FINISH.findall(gate)) != 1:
        out.append(f"gate-finish-count={len(_FINISH.findall(gate))}")
    if not re.search(r"^\s*throw error$", gate, re.M):
        out.append("gate-does-not-rethrow")
    if _FINISH.search(head) or _FINISH.search(tail):
        out.append("finish-outside-the-gate")
    if not re.search(r"(?:^|\n)\s*throw error$", tail.rstrip()):
        out.append("the-unfinished-path-does-not-end-in-throw")
    if "purchaseAccountMismatch" in body:
        out.append("mismatch-named")
    return out + _kept_production_violations(swift_src)


def _kept_production_violations(swift_src: str) -> list[str]:
    """The other side of SANDBOX_PURCHASE_LIMIT's condition: a `.production` transaction answered
    with it stays UNFINISHED (the finish checks above pin that nothing there finishes), so the
    next drain sends it again, and the branch says so in release at ERROR level with the
    transaction id private. The server sends the code only for a verified Sandbox transaction, so
    a production one is a disagreement about a purchase that may have been PAID; a notice or a
    DEBUG print would hide it. The branch must follow the finish gate, which every non-production
    transaction leaves by its `throw`. Structure is read on the string-blanked code (a brace in a
    string cannot move a block); the log's own line is then read with strings KEPT, so its
    privacy is visible — `_code` keeps lines, so the two texts agree line for line.
    """
    handle = _func_body(swift_src, "private func handle(")
    code = _code(handle)
    branches = list(_KEPT_BRANCH.finditer(code))
    if len(branches) != 1:
        return [f"production-limit-branch-count={len(branches)}"]
    out = []
    gate = re.search(rf"^[ \t]*if\s+{_FLAG}\s*\{{", code, re.M)
    if gate is None or branches[0].start() < _brace_block(code, gate.start())[1]:
        out.append("production-limit-branch-is-not-after-the-finish-gate")
    b0, b1 = _brace_block(code, branches[0].start())
    logs = [(b0 + m.start(), m.group(1)) for m in re.finditer(r"^[ \t]*Self\.log\.(\w+)\(", code[b0:b1], re.M)]
    if [level for _, level in logs] != ["error"]:
        return out + [f"production-limit-log-levels={[level for _, level in logs]!r}"]
    at = logs[0][0]
    if any(m.start() < at < m.end() for m in re.finditer(r"^[ \t]*#if\b.*?^[ \t]*#endif\b", code, re.S | re.M)):
        out.append("production-limit-log-is-conditionally-compiled")
    message = _code(handle, blank_strings=False).split("\n")[code.count("\n", 0, at)]
    # Every interpolation that reads the transaction id (directly, or through the branch's
    # `let x = String(transaction.id)`) is `privacy: .private`, and there is exactly one.
    ids = re.findall(r"^[ \t]*let (\w+) = String\(transaction\.id\)$", code[b0:b1], re.M)
    reads_id = re.compile(r"\b(?:" + "|".join([re.escape(n) for n in ids] + [r"transaction\.id"]) + r")\b")
    privacy = []
    for part in _interpolations(message):
        if reads_id.search(part):
            level = re.search(r",\s*privacy:\s*\.(\w+)\s*$", part)
            privacy.append(level.group(1) if level else "auto")
    if privacy != ["private"]:
        out.append(f"production-limit-log-transaction-id-privacy={privacy!r}")
    return out


def _interpolations(literal: str) -> list[str]:
    """What each `\\( … )` interpolation on one line of Swift holds, its parentheses balanced."""
    out, i = [], literal.find("\\(")
    while i >= 0:
        depth, j = 0, len(literal)
        for k in range(i + 1, len(literal)):
            depth += (literal[k] == "(") - (literal[k] == ")")
            if depth == 0:
                j = k
                break
        out.append(literal[i + 2:j])
        i = literal.find("\\(", j)
    return out


def _finishable_mapping_violations(err_src: str, others: dict[str, str] | None = None) -> list[str]:
    """The AppError half: `mapped` can be a finishable case ONLY for its own backend code. Each
    finishable case is built exactly once in the whole iOS tree (`others`: path -> source of every
    other Swift file), inside `if code == "<CODE>" { … }` in `mapAPIError`. Without this, mapping
    SYSTEM_BUSY to `.purchaseRevoked` would finish every 503 while handle() looked perfect.
    """
    src = _code(err_src, blank_strings=False)
    sig = src.find("private static func mapAPIError(")
    if sig < 0:
        return ["no-mapAPIError"]
    f0, f1 = _brace_block(src, sig)
    out = []
    for case, (code, _condition) in _FINISHABLE.items():
        build = re.compile(rf"\.{case}\(\s*message\s*:")
        elsewhere = sorted(p for p, s in (others or {}).items() if build.search(s) and build.search(_code(s)))
        builds = [m.start() for m in build.finditer(src)]
        gates = [m.start() for m in re.finditer(rf'^[ \t]*if code == "{code}" \{{', src, re.M)]
        if elsewhere or len(builds) != 1 or len(gates) != 1:
            out.append(f"{case}: built {len(builds)}x in AppError, also in {elsewhere}; gated {len(gates)}x")
            continue
        g0, g1 = _brace_block(src, gates[0])
        if not (f0 <= gates[0] < f1 and g0 <= builds[0] < g1):
            out.append(f'{case} is not built only under `if code == "{code}"` in mapAPIError')
    return out


# ── Defect 1: the purchase error must not ride the catalog-gated channel ──────────────


def test_purchase_failures_use_a_channel_that_is_not_gated_on_the_catalog():
    vm = _read(_VM)
    assert "@Published var purchaseError: String?" in vm, (
        "purchase failures must have their own property — `errorMessage` is only rendered "
        "while `catalog == nil`, which a post-tap failure never is"
    )

    body = _func_body(vm, "func purchase(tier: String, accountID: String?) async {")
    assert "purchaseError" in body, "purchase(tier:) must report through purchaseError"
    assert "errorMessage" not in body, (
        "purchase(tier:) wrote to errorMessage — that is the catalog channel, and the view "
        "cannot render it once a plan button exists to tap. This is the original defect."
    )


def test_both_purchase_failure_paths_report_not_just_the_thrown_one():
    """The missing-product guard fails the same way the thrown error does — silently."""
    body = _func_body(_read(_VM), "func purchase(tier: String, accountID: String?) async {")
    assert body.count("purchaseError =") >= 3, (
        "expected purchaseError to be cleared on entry, set on the missing-product guard, "
        "and set in the catch — one of those paths is still silent"
    )
    guard = body[body.index("guard let product"):]
    assert "purchaseError" in guard[:guard.index("}")], (
        "the missing-product guard must report through purchaseError too"
    )


def test_the_view_surfaces_purchase_errors_outside_the_catalog_branch():
    view = _read(_VIEW)
    assert re.search(r"\.alert\(\s*\"Purchase Failed\"", view), (
        "purchase failures must be surfaced by an alert — the inline errorView is unreachable "
        "after the catalog loads, and a 'Try Again' that reloads the catalog is the wrong "
        "affordance for a failed purchase anyway"
    )

    # The alert must be a modifier on the navigation container, NOT nested inside the
    # `if let catalog = ...` branch — nesting it there would re-create the original bug in a
    # new place. Everything from `if let catalog` to the end of the ScrollView is off limits.
    catalog_branch_start = view.index("if let catalog = viewModel.catalog {")
    catalog_branch_end = view.index("legalLinks", catalog_branch_start)
    assert "purchaseError" not in view[catalog_branch_start:catalog_branch_end], (
        "purchaseError is rendered inside the catalog-gated branch — same defect, new location"
    )


def test_the_catalog_error_path_still_exists():
    """Anti-vacuity. Deleting the inline errorView would also satisfy the assertions above,
    and would silently remove the retry for a genuinely failed catalog load."""
    view = _read(_VIEW)
    assert "} else if let error = viewModel.errorMessage {" in view
    assert "errorView(error)" in view
    vm = _read(_VM)
    assert "errorMessage = AppError.from(error).message" in _func_body(
        vm, "private func loadCatalog() async {"
    ), "the catalog loader must still report through errorMessage"


# ── Defect 2: the NSError domain and code must be logged ──────────────────────────────


def test_the_purchase_call_logs_the_nserror_domain_and_code():
    # The signature gained `accountID:` when consumable credit packs landed (it becomes
    # StoreKit's `appAccountToken`), so this anchors on the stable prefix rather than the full
    # line. Still exact enough to fail if the method is renamed or removed — which is what the
    # guard is for — and `_func_body` bounds the window to this method alone.
    body = _func_body(_read(_SERVICE), "func purchase(_ product: Product")

    assert "do {" in body and "result = try await product.purchase(" in body, (
        "product.purchase() must be wrapped so a presentation failure can be logged; a bare "
        "`try await` sends it straight to AppError.unknown with no diagnostic"
    )

    catch = body[body.index("} catch {"):]
    assert "ns.domain" in catch and "ns.code" in catch, (
        "the catch must log NSError domain AND code — localizedDescription alone reads as "
        "'The operation couldn't be completed', which is why 5115 was invisible"
    )
    assert re.search(r"^\s*throw error\s*$", catch, re.M), (
        "the catch must rethrow — swallowing it would turn a failed purchase into a silent "
        "no-op, which is strictly worse than the bug being fixed"
    )


def test_the_purchase_error_is_not_shown_to_the_user_raw():
    """`.claude/rules/ios-swiftui.md`: never surface a raw system/backend string. The domain
    and code go to the log; the user gets the AppError message. (A cancel shows nothing at all:
    `test_ios_paywall_purchase_hardening.py::test_a_cancelled_purchase_never_opens_the_alert`.)"""
    vm = _code(_func_body(_read(_VM), "func purchase(tier: String, accountID: String?) async {"))
    assert "let appError = AppError.from(error)" in vm
    assert re.search(r"^\s*purchaseError = appError\.message$", vm, re.M)
    assert "ns.domain" not in vm and "localizedDescription" not in vm


# ── Defect 3: only the never-grantable terminal codes may finish the transaction ───────
#
# The backend answers a failed verify with several 409s and several 400/429/503s. Four of the
# 409s can never become grantable to anyone, so `handle()` finishes them and Apple stops
# redelivering: PURCHASE_ALREADY_LINKED (recorded against ANOTHER account — somebody was
# credited), PURCHASE_REVOKED (Apple refunded it), PURCHASE_OWNER_DELETED (the buying account was
# deleted) and SANDBOX_PURCHASE_LIMIT (a never-charged Sandbox pack over its monthly cap) — that
# last one only when Apple's payload says the transaction is not `.production`: a production one
# answered with it stays unfinished and is logged as an error (2026-12-21, defense in depth).
# Everything else must stay UNFINISHED, so Apple redelivers it and it is granted once the cause
# clears; finishing one loses the purchase for good.


def test_only_purchase_already_linked_finishes_the_transaction():
    """`handle()` must not finish PURCHASE_ACCOUNT_MISMATCH, the 409 that recorded nothing.

    The backend raises structurally different 409s. `PURCHASE_ALREADY_LINKED` means the
    transaction IS recorded against another account — somebody was credited, the condition can
    never clear, so finishing it is right and stops Apple redelivering forever (as is finishing
    `PURCHASE_REVOKED`, a refunded transaction that can never be granted; see
    `test_handle_finishes_only_the_never_grantable_codes` for the whole policy).
    `PURCHASE_ACCOUNT_MISMATCH` is refused BEFORE any grant: no `credit_purchases` row, nobody
    credited. Finishing THAT one deletes a purchase the user paid for, with no redelivery left
    to repair it — it must fall through to the "leave unfinished" branch so the same transaction
    is granted once the buying account signs in.

    Naming `purchaseAccountMismatch` anywhere in this function is therefore the regression: the
    only correct handling is to NOT special-case it.
    """
    # Comments STRIPPED before scanning. This function is heavily commented precisely because
    # the distinction is subtle, and those comments name `.purchaseAccountMismatch` to explain
    # why it must NOT be special-cased — a raw scan reads that prose as the very branch it is
    # forbidding. (See `project_source_scan_guard_vacuity`: strip comments, bound the window.)
    body = _strip_comments(_func_body(_read(_SERVICE), "private func handle("))

    assert "purchaseAlreadyLinked" in body and "await transaction.finish()" in body, (
        "the terminal-409 branch is gone — an already-linked transaction will redeliver on "
        "every launch forever"
    )
    assert "purchaseAccountMismatch" not in body, (
        "handle() special-cases .purchaseAccountMismatch. That 409 means the server recorded "
        "NOTHING, so any branch naming it here is either finishing a purchase nobody was "
        "credited for, or is dead code that invites someone to. Let it fall through."
    )


def test_the_two_purchase_409_codes_map_to_distinct_apperror_cases():
    """A shared case would make the finish-decision above unrepresentable."""
    err = _read(_ROOT / "Core/Utilities/AppError.swift")
    assert 'if code == "PURCHASE_ALREADY_LINKED"' in err
    assert 'if code == "PURCHASE_ACCOUNT_MISMATCH"' in err
    assert "case purchaseAccountMismatch(message: String)" in err, (
        "PURCHASE_ACCOUNT_MISMATCH must have its OWN AppError case — falling through to "
        ".apiError would lose the distinction handle() depends on"
    )


_POLICY_HINT = (
    "StoreKitService.handle finishes a failed verify only for PURCHASE_ALREADY_LINKED, "
    "PURCHASE_REVOKED, PURCHASE_OWNER_DELETED and SANDBOX_PURCHASE_LIMIT (SDG §9b.3), the last "
    "only while `transaction.environment != .production` (a production one stays unfinished and "
    "is logged at error level, id private); every other failure must stay unfinished so Apple "
    "redelivers it. A NEW finishable code or condition changes `_FINISHABLE`, this file's mutant "
    "table, the AppError half and the SDG table in the same change."
)


def test_handle_finishes_only_the_never_grantable_codes():
    """IAP audit F18: the two guards before this one passed `var isTerminalAndFinishable = true`
    (every failed verify finished) and an `await transaction.finish()` before the final `throw` —
    they checked only that the linked case existed and came before the FIRST finish."""
    violations = _finish_policy_violations(_read(_SERVICE))
    assert violations == [], f"{violations}. {_POLICY_HINT}"


def test_each_finishable_apperror_case_is_built_only_under_its_own_code():
    err_path = _ROOT / "Core/Utilities/AppError.swift"
    others = {str(p.relative_to(_ROOT)): p.read_text() for p in sorted(_ROOT.rglob("*.swift"))
              if p != err_path}
    assert len(others) > 100, f"the iOS tree scan found only {len(others)} Swift files"
    violations = _finishable_mapping_violations(_read(err_path), others)
    assert violations == [], f"{violations}. {_POLICY_HINT}"


# The checkers' own non-vacuity (testing.md rule 3), as a STANDING test rather than a one-off
# hand edit: each mutant below is built in memory from the real Swift source and must make the
# checker report a violation, and each benign edit must not. Nothing on disk changes. An anchor
# that stops matching fails as "anchor drifted", so an edit to these lines forces this table to
# be re-derived instead of letting it go quietly vacuous.

_IND = " " * 16
_LINKED = "if case .purchaseAlreadyLinked = mapped { isTerminalAndFinishable = true }"
_REVOKED = "if case .purchaseRevoked = mapped { isTerminalAndFinishable = true }"
_SANDBOX = ("if case .sandboxPurchaseLimit = mapped, transaction.environment != .production "
            "{ isTerminalAndFinishable = true }")
_SUCCESS = ("// Recorded server-side — now safe to tell Apple we've handled it.\n"
            "            await transaction.finish()\n")
_KEPT_LOG = 'Self.log.error("kept transaction '
# The whole production branch (`if case .sandboxPurchaseLimit = mapped { … }`), as the raw source
# holds it, and the gate it must follow.
_KEPT_BLOCK = re.compile(r"^ {16}if case \.sandboxPurchaseLimit = mapped \{\n.*?^ {16}\}\n", re.S | re.M)
_GATE = _IND + "if isTerminalAndFinishable {\n"


def _once(src: str, old: str, new: str) -> str:
    assert src.count(old) == 1, f"anchor drifted: {old!r} found {src.count(old)}x — re-derive this mutant"
    return src.replace(old, new)


def _on_sandbox_line(src: str, old: str, new: str) -> str:
    """`old` → `new` inside the one SANDBOX_PURCHASE_LIMIT finish line."""
    assert _SANDBOX.count(old) == 1, f"anchor drifted: {old!r} is not once in the sandbox line"
    return _once(src, _SANDBOX, _SANDBOX.replace(old, new))


def _kept_block(src: str) -> str:
    blocks = _KEPT_BLOCK.findall(src)
    assert len(blocks) == 1, f"anchor drifted: the production branch found {len(blocks)}x — re-derive"
    return blocks[0]


def _around_kept_log(src: str, before: str, after: str) -> str:
    """`before` / `after` as their own lines around the production branch's log line."""
    assert src.count(_KEPT_LOG) == 1, f"anchor drifted: {_KEPT_LOG!r} found {src.count(_KEPT_LOG)}x"
    at = src.index(_KEPT_LOG)
    ls, le = src.rindex("\n", 0, at) + 1, src.index("\n", at)
    return src[:ls] + before + src[ls:le] + after + src[le:]


def _before_tail_throw(src: str, line: str) -> str:
    """`line` inserted just before the final `throw error` of the leave-unfinished path."""
    i = src.index("leaving unfinished")
    j = src.index("throw error", i)
    ls = src.rindex("\n", 0, j) + 1
    return src[:ls] + src[ls:j] + line + "\n" + src[ls:]


def _after_revoked(src: str, line: str) -> str:
    return _once(src, _REVOKED, _REVOKED + "\n" + _IND + line)


_HANDLE_MUTANTS = {
    "M1 default true": lambda s: _once(s, "var isTerminalAndFinishable = false",
                                       "var isTerminalAndFinishable = true"),
    "M2 finish before the final throw": lambda s: _before_tail_throw(s, "await transaction.finish()"),
    "M3 .apiError finishable (SYSTEM_BUSY, 400s)": lambda s: _after_revoked(
        s, "if case .apiError = mapped { isTerminalAndFinishable = true }"),
    "M4 finish before verify": lambda s: _once(
        s, "            let applied: PurchaseApplied\n",
        "            await transaction.finish()\n            let applied: PurchaseApplied\n"),
    "M5 gate || true": lambda s: _once(s, "if isTerminalAndFinishable {", "if isTerminalAndFinishable || true {"),
    "M6 unconditional assignment": lambda s: _after_revoked(s, "isTerminalAndFinishable = true"),
    "M7 Task { finish } on the unfinished path": lambda s: _before_tail_throw(
        s, "Task { await transaction.finish() }"),
    "M8 mismatch finishable": lambda s: _after_revoked(
        s, "if case .purchaseAccountMismatch = mapped { isTerminalAndFinishable = true }"),
    "M9 linked line deleted": lambda s: _once(s, _IND + _LINKED + "\n", ""),
    "M10 revoked line deleted (refunds redeliver forever)": lambda s: _once(s, _IND + _REVOKED + "\n", ""),
    "M11 gate negated": lambda s: _once(s, "if isTerminalAndFinishable {", "if !isTerminalAndFinishable {"),
    "M12 M1 + M2": lambda s: _before_tail_throw(
        _once(s, "var isTerminalAndFinishable = false", "var isTerminalAndFinishable = true"),
        "await transaction.finish()"),
    "M13 finish in the DEBUG block": lambda s: _once(
        s, "leaving unfinished: \\(error)\")\n",
        "leaving unfinished: \\(error)\")\n" + _IND + "await transaction.finish()\n"),
    "M14 success finish removed": lambda s: _once(
        s, _SUCCESS, "// Recorded server-side — now safe to tell Apple we've handled it.\n"),
    "M15 .validationFailed finishable (400 INVALID_INPUT)": lambda s: _after_revoked(
        s, "if case .validationFailed = mapped { isTerminalAndFinishable = true }"),
    "M16 finish after a // inside a string": lambda s: _before_tail_throw(
        s, "print(\"see https://x\"); await transaction.finish()"),
    "M17 finish in the unverified arm": lambda s: _once(
        s, "throw StoreKitError.unverified(underlying: error)",
        "await verificationResult.unsafePayloadValue.finish()\n"
        "            throw StoreKitError.unverified(underlying: error)"),
    "M18 a typed catch that finishes": lambda s: _once(
        s, "            } catch {\n                // TERMINAL",
        "            } catch let e as URLError {\n                await transaction.finish()\n"
        "                throw e\n            } catch {\n                // TERMINAL"),
    "M19 success finish only in a block comment": lambda s: _once(
        s, _SUCCESS, "// Recorded server-side — now safe to tell Apple we've handled it.\n"
                     "            /* await transaction.finish() */\n"),
    "M20 a /* inside a // line must not hide a finish": lambda s: _before_tail_throw(
        s, "// see /api/v1/admin/*\n" + _IND + "await transaction.finish() /* x */"),
    "M21 flag toggled": lambda s: _after_revoked(s, "isTerminalAndFinishable.toggle()"),
    # 2026-12-21: /billing/verify now has a per-account limit, so a 429 (`.rateLimited`) is a
    # real verify answer. It is TRANSIENT — the same transaction verifies once the window
    # passes — so finishing it would lose a paid purchase for good.
    "M22 .rateLimited finishable (429 from the verify limiter)": lambda s: _after_revoked(
        s, "if case .rateLimited = mapped { isTerminalAndFinishable = true }"),
    # (M23 — owner-deleted made finishable — left this table on 2026-12-21, when the owner chose
    # "Finish it"; M24 now pins the opposite.) A purchase whose buying account was DELETED can
    # never be claimed, so leaving it unfinished replays the refusal on every launch.
    "M24 owner-deleted line deleted (redelivers forever)": lambda s: _once(
        s, _IND + "if case .purchaseOwnerDeleted = mapped { isTerminalAndFinishable = true }\n", ""),
    # A Sandbox credit pack over its monthly cap is refused the same way until the month turns.
    "M25 sandbox-limit line deleted (redelivers forever)": lambda s: _once(s, _IND + _SANDBOX + "\n", ""),
}  # + `_ENV_MUTANTS` below

# 2026-12-21, defense in depth: SANDBOX_PURCHASE_LIMIT is finished only while Apple's signed payload
# says the transaction is not `.production`. Each of these would finish (or silently keep) a
# PRODUCTION transaction answered with that code — one the user may have PAID for. Imported by
# `test_iap_entitlement.py`'s finish test, which must see each one caught too.
_ENV_MUTANTS = {
    "M26 the environment condition dropped (finishes .production)": lambda s: _on_sandbox_line(
        s, ", transaction.environment != .production {", " {"),
    "M27 the environment condition inverted (finishes ONLY .production)": lambda s: _on_sandbox_line(
        s, "!= .production", "== .production"),
    "M28 the condition reads the wrong environment (finishes .production)": lambda s: _on_sandbox_line(
        s, "!= .production", "!= .sandbox"),
    "M29 the condition made always true": lambda s: _on_sandbox_line(
        s, "!= .production {", "!= .production || true {"),
    "M30 a second line finishes it on .production": lambda s: _once(
        s, _IND + _SANDBOX + "\n", _IND + _SANDBOX + "\n" + _IND + _SANDBOX.replace("!=", "==") + "\n"),
    "M31 the production branch finishes": lambda s: _once(
        s, "let keptID = String(transaction.id)\n",
        "let keptID = String(transaction.id)\n" + _IND + "    await transaction.finish()\n"),
    "M32 the production log demoted to a notice": lambda s: _once(
        s, _KEPT_LOG, _KEPT_LOG.replace(".error(", ".notice(")),
    "M33 the production log only in DEBUG": lambda s: _around_kept_log(
        s, _IND + "    #if DEBUG\n", "\n" + _IND + "    #endif"),
    "M34 the transaction id public in the production log": lambda s: _once(
        s, "\\(keptID, privacy: .private)", "\\(keptID, privacy: .public)"),
    "M35 the transaction id also logged publicly": lambda s: _once(
        s, "\\(keptID, privacy: .private)",
        "\\(keptID, privacy: .private) \\(transaction.id.description, privacy: .public)"),
    "M36 the production branch deleted (a silent keep)": lambda s: _once(s, _kept_block(s), ""),
    "M37 the production branch moved before the gate (logs every Sandbox finish)": lambda s: _once(
        _once(s, _kept_block(s), ""), _GATE, _kept_block(s) + _GATE),
}
_HANDLE_MUTANTS.update(_ENV_MUTANTS)

_HANDLE_BENIGN = {
    "B1 prose naming finish and = true": lambda s: _before_tail_throw(
        s, "// do NOT await transaction.finish() here; isTerminalAndFinishable = true is wrong"),
    "B2 a print string naming finish()": lambda s: _once(
        s, "leaving unfinished: \\(error)", "leaving unfinished (no finish() call): \\(error)"),
    "B3 a block comment naming finish": lambda s: _before_tail_throw(
        s, "/* never `await transaction.finish()` here:\n   Apple must redeliver it */"),
    "B4 a URL in a print string": lambda s: _before_tail_throw(s, "print(\"see https://x\")"),
    "B5 the environment condition's spacing": lambda s: _on_sandbox_line(
        s, "transaction.environment != .production {", "transaction.environment  !=  .production  {"),
    "B6 the production log reworded": lambda s: _once(
        s, _KEPT_LOG, 'Self.log.error("refused as a Sandbox pack, so NOT finished: transaction '),
    "B7 a brace inside the production log's text": lambda s: _once(
        s, _KEPT_LOG, 'Self.log.error("{kept} transaction '),
}


@pytest.mark.parametrize("case", sorted(_HANDLE_MUTANTS))
def test_the_finish_policy_check_catches_each_mutant(case):
    src = _read(_SERVICE)
    assert _finish_policy_violations(src) == [], "the real source must pass before a mutant can mean anything"
    mutated = _HANDLE_MUTANTS[case](src)
    assert mutated != src
    assert _finish_policy_violations(mutated), f"{case} slipped past the finish-policy check — it is vacuous"


@pytest.mark.parametrize("case", sorted(_HANDLE_BENIGN))
def test_the_finish_policy_check_ignores_prose_and_strings(case):
    src = _read(_SERVICE)
    mutated = _HANDLE_BENIGN[case](src)
    assert mutated != src
    assert _finish_policy_violations(mutated) == [], f"{case} is not code, but the check flagged it"


_BUSY = 'if code == "SYSTEM_BUSY" || code == "TOO_MANY_CONCURRENT_REPORTS" {\n'
_MAPPING_MUTANTS = {
    "SYSTEM_BUSY mapped to .purchaseRevoked": lambda e: _once(
        e, _BUSY, 'if code == "SYSTEM_BUSY" {\n                return .purchaseRevoked(message: message)\n'
                  "            }\n            " + _BUSY),
    "the linked gate widened to SYSTEM_BUSY": lambda e: _once(
        e, 'if code == "PURCHASE_ALREADY_LINKED" {',
        'if code == "PURCHASE_ALREADY_LINKED" || code == "SYSTEM_BUSY" {'),
    "PURCHASE_ACCOUNT_MISMATCH mapped to .purchaseAlreadyLinked": lambda e: _once(
        e, "return .purchaseAccountMismatch(message: message)", "return .purchaseAlreadyLinked(message: message)"),
    # The two finishable cases added 2026-12-21: a mismatch (whose buyer can still sign in) or a
    # 503 reaching either of them would finish a purchase that is still grantable.
    "the owner-deleted gate widened to PURCHASE_ACCOUNT_MISMATCH": lambda e: _once(
        e, 'if code == "PURCHASE_OWNER_DELETED" {',
        'if code == "PURCHASE_OWNER_DELETED" || code == "PURCHASE_ACCOUNT_MISMATCH" {'),
    "SYSTEM_BUSY mapped to .sandboxPurchaseLimit": lambda e: _once(
        e, _BUSY, 'if code == "SYSTEM_BUSY" {\n                return .sandboxPurchaseLimit(message: message)\n'
                  "            }\n            " + _BUSY),
}


@pytest.mark.parametrize("case", sorted(_MAPPING_MUTANTS))
def test_the_mapping_check_catches_each_mutant(case):
    err = _read(_ROOT / "Core/Utilities/AppError.swift")
    assert _finishable_mapping_violations(err) == []
    assert _finishable_mapping_violations(_MAPPING_MUTANTS[case](err)), f"{case} slipped past the mapping check"
    # ...and a build of a finishable case in ANOTHER file (a service throwing it directly, which
    # `AppError.from` passes through unchanged) is caught by the tree scan.
    other = {"Core/Services/X.swift": "throw AppError.purchaseRevoked(message: m)\n"}
    assert _finishable_mapping_violations(err, other)


# ── Defect 4: exactly ONE card may say "Processing…" ──────────────────────────────────


def test_tier_to_product_id_is_injective_so_one_purchase_marks_one_card():
    """At most one plan card can ever read "Processing…".

    The paywall decides each card's label by comparing the store's single
    `purchasingProductID` against THAT plan's product id. Two cards can therefore both match
    only if two tiers map to the SAME product id — so this pins the mapping as injective over
    the tiers the backend actually ships (`plan_credits`: free / pro / premium).

    Reported as "tapping Choose Pro makes both Pro and Max say Processing", which is the
    behaviour the pre-`purchasingProductID` code had (driving the label from the global
    `isPurchasing`). This is the assertion that keeps it from coming back.
    """
    body = _strip_comments(_func_body(_read(_SERVICE), "func productID(for tier: String)"))

    mapped = dict(re.findall(r'case\s+"(\w+)"[^:]*:\s*return\s+ProductID\.(\w+)', body))
    # `case "premium", "max":` — the multi-label form the regex above sees only partly.
    for m in re.finditer(r'case\s+((?:"\w+"\s*,\s*)+"\w+")\s*:\s*return\s+ProductID\.(\w+)', body):
        for tier in re.findall(r'"(\w+)"', m.group(1)):
            mapped[tier] = m.group(2)

    assert {"pro", "premium"} <= set(mapped), (
        f"the shipped tiers are no longer mapped — got {mapped}. `plan_credits` seeds "
        "free/pro/premium, and an unmapped paid tier means its Choose button does nothing."
    )
    paid = {t: p for t, p in mapped.items() if t in {"pro", "premium"}}
    assert len(set(paid.values())) == len(paid), (
        f"two tiers map to the SAME product id ({paid}) — one purchase would light up BOTH "
        "plan cards as 'Processing…', which is exactly the reported bug"
    )


def test_the_paywall_cta_label_is_per_product_not_global():
    """`isPurchasing` is global to the service. Driving the LABEL from it is what made every
    card read "Processing…" on any tap; only the disabled/dimmed state may use it."""
    body = _strip_comments(_func_body(_read(_VIEW), "private func planCTA("))

    assert "isThisPlan" in body, "the per-product comparison is gone"
    assert "purchasingProductID" in body, (
        "the CTA must compare the store's purchasingProductID against THIS plan's product id"
    )
    # The label ternary must key off the per-product flag, never the global one.
    label = re.search(r"Text\(\s*(is\w+)\s*\n?\s*\?", body) or re.search(r"Text\((is\w+)\s*\?", body)
    assert label and label.group(1) == "isThisPlan", (
        "the \"Processing…\" label must be driven by isThisPlan, not by the global "
        f"isPurchasing (found: {label.group(1) if label else 'no ternary'})"
    )


def test_the_credit_pack_cta_label_is_per_product_too():
    """Same rule on the Buy Credits screen — four packs, one purchase."""
    view = _strip_comments(_read(_ROOT / "Views/Screens/BuyCreditsView.swift"))
    assert "isThisPack" in view
    assert re.search(r"Text\(isThisPack \?", view), (
        "the pack CTA label must be driven by isThisPack, not by the global isPurchasing"
    )


# ── The blob sent to /billing/verify must be Apple's SIGNED envelope ──────────────────


def test_the_client_sends_the_jws_not_the_decoded_transaction():
    """`handle` must forward `VerificationResult.jwsRepresentation`, never
    `Transaction.jsonRepresentation`.

    This shipped, and it broke IAP completely in EVERY environment:

      let signed = String(decoding: transaction.jsonRepresentation, as: UTF8.self)

    under a comment asserting that property "is the JWS Apple signed". It is not — it is the
    DECODED payload as JSON. The backend hands the blob to PyJWT, which split the JSON on "."
    and base64-decoded the first fragment into binary:

      DecodeError: Invalid header string: 'utf-8' codec can't decode byte 0x9a in position 1

    …so every purchase 400'd. No test saw it because nothing read this line, and the two
    surfaces that could have disagreed (product ids, privacy manifest) both agreed.

    The second consequence is the one that makes this a security assertion rather than a
    correctness one: the decoded JSON is precisely the client-editable form the signature
    exists to defend against. Had the server ever accepted it, a caller could have minted any
    transaction they liked. So this test pins BOTH directions — the right property present and
    the wrong one absent.
    """
    body = _strip_comments(_func_body(_read(_ROOT / "Core/Services/StoreKitService.swift"),
                                      "private func handle("))
    assert body, "StoreKitService.handle not found — this guard has drifted"

    assert "jwsRepresentation" in body, (
        "the verify hand-off must send VerificationResult.jwsRepresentation — the signed "
        "envelope the backend re-verifies Apple's signature over"
    )
    assert "jsonRepresentation" not in body, (
        "handle() references Transaction.jsonRepresentation — that is the DECODED, "
        "client-editable payload, not the JWS. Sending it 400s every purchase and would "
        "defeat signature verification if the server ever accepted it."
    )
    # Anti-vacuity: comment-stripping must not have emptied the window, and the property must
    # be read off the VERIFICATION RESULT rather than off some other value that happens to
    # expose a similarly-named member.
    assert "verifyPurchase" in body and "case .verified" in body
    assert re.search(r"verificationResult\.jwsRepresentation", body), (
        "jwsRepresentation must be read from the VerificationResult parameter"
    )


# ── Phase 3: three iOS money defects from the adversarial review ──────────────────────


def test_pull_to_refresh_cannot_enter_the_billable_path():
    """`refresh()` used to call `_fetchReport()` directly — skipping `loadReport`'s sign-in
    gate and falling through to the path its OWN comment marks "Path B below is BILLABLE".

    Not a rare state: the backend cache is close-ALIGNED, not a rolling TTL (`is_cache_fresh`
    compares against the most recent weekday 6pm ET), so a report generated at 5:55pm is stale
    at 6:00pm. Open the screen, wait ten minutes, pull down — 20 credits, no disclosure, same
    session. A pull gesture is a reflex and must never be able to spend money.
    """
    src = _strip_comments(_read(_ROOT / "ViewModels/TickerReportViewModel.swift"))
    body = _func_body(src, "func refresh() async")
    assert body, "TickerReportViewModel.refresh not found — this guard has drifted"

    assert "allowPaidGeneration: false" in body, (
        "refresh() must call the fetch with paid generation DISABLED"
    )
    assert "isSignedIn" in body, "refresh() bypasses the sign-in gate loadReport() applies"

    # Both doors into Path B must honour the flag: the Path-A catch AND the direct entry that
    # runs when `reportId` is nil (navigation from search/watchlist, where Path A is skipped).
    fetch = _func_body(src, "private func _fetchReport(")
    assert fetch.count("!allowPaidGeneration") >= 2, (
        "only one of the two routes into the billable Path B is guarded — a ticker opened "
        "directly from search has no Path A at all, so a refresh lands straight in Path B"
    )
    # And the paid route must still exist, behind a deliberate tap.
    assert "func regenerateForCredits()" in src


def test_the_regenerate_affordance_states_its_cost():
    """The app's disclosure pattern is pre-tap cost on the control itself
    (`GenerateAnalysisButton` renders "Uses N Credits"), never a silent spend."""
    view = _strip_comments(_read(_ROOT / "Views/Screens/TickerReportView.swift"))
    assert "needsPaidRegeneration" in view, "the refresh miss surfaces nothing to the user"
    import re as _re
    # EVERY place the cost is rendered must read the shared constant. Asserting mere presence
    # is not enough: a partial hardcode leaves one correct reference and one that silently
    # drifts from REPORT_CREDIT_COST the next time the ladder is repriced.
    # TWO affordances (2026-09-25): the refresh-time alert inside `reportContent`, and the
    # open-time "Report No Longer Available" state a notification lands on. Each is checked on
    # its own anchor — anchoring on the first `needsPaidRegeneration` mention silently checked
    # whichever one happened to come first in the file.
    alert = view[view.index("isPresented: $viewModel.needsPaidRegeneration"):][:900]
    unavailable = view[view.index("private var unavailableView"):][:1600]
    for name, block in (("refresh alert", alert), ("unavailable state", unavailable)):
        refs = block.count("AnalysisCost.standard.credits")
        assert refs >= 2, (
            f"the {name} renders the cost in {refs} place(s) via the shared constant — the "
            "button label and the explanatory copy must BOTH use it"
        )
        assert not _re.search(r"\b\d+\s+credits\b", block), (
            f"a literal credit count is hardcoded in the {name}; it will drift from "
            "settings.REPORT_CREDIT_COST"
        )
    # The paid route differs per place (2026-12-20). Over a loaded report it is Run Again, which
    # saves the report and uses the analyst on screen; the direct door did neither. The direct
    # door stays only for a notification that named no analyst.
    action = alert[alert.index('Button("Regenerate'):alert.index("} message:")]
    assert "handleRunAgain()" in action, "the refresh alert has no deliberate paid route"
    assert "regenerateForCredits" not in action, (
        "the refresh alert buys through the direct door: the report is saved nowhere, and an old "
        "notification buys the default analyst's"
    )
    assert "regenerateForCredits" in unavailable, "the unavailable state has no deliberate paid route"


def test_the_app_account_token_is_resolved_at_tap_not_snapshotted():
    """Both purchase sheets assigned `viewModel.accountID` once inside `.task`. Across a
    `.restoring → .authenticated` transition — cold launch holding a Keychain token, a
    transient failure leaving `profile` nil, the backoff healing seconds later — the sheet
    stamped a stale or nil `appAccountToken` onto a real purchase, leaving the server-side
    cross-account guard with nothing to check."""
    for view, vm in (("Views/Screens/BuyCreditsView.swift", "ViewModels/BuyCreditsViewModel.swift"),
                     ("Views/Screens/PaywallView.swift", "ViewModels/PaywallViewModel.swift")):
        v = _strip_comments(_read(_ROOT / view))
        m = _strip_comments(_read(_ROOT / vm))
        assert "viewModel.accountID =" not in v, (
            f"{view} still snapshots accountID; it must be passed at tap time"
        )
        assert "accountID: appState.user.profile?.id" in v, (
            f"{view} does not resolve the account id from AppState at the purchase call"
        )
        # Originally "the property must be `private`", which stopped the VIEW assigning it but
        # still left a write-only property inside the ViewModel. The property is now gone
        # entirely — a strictly stronger form of the same invariant, since a member that does
        # not exist cannot be assigned from anywhere or misread as the live value.
        # `test_the_account_token_is_not_also_kept_in_a_stored_property` pins the absence.
        assert "var accountID" not in m, (
            f"{vm} declares an accountID property again — the tap-time parameter is the only "
            "value that is guaranteed current"
        )


def test_an_unverified_transaction_is_not_reported_as_pending():
    """`.unverified` means Apple's OWN signature check failed, so the blob was never sent to
    the server. Folding it into `.pending` told the user "Waiting for approval… it will be
    applied automatically" for a purchase that will never complete."""
    svc = _strip_comments(_read(_ROOT / "Core/Services/StoreKitService.swift"))
    assert "case unverified" in svc, "PurchaseOutcome has no distinct unverified case"
    purchase = _func_body(svc, "func purchase(")
    assert "return .unverified" in purchase, (
        "an unverified transaction is still being laundered into another outcome"
    )
    assert "guard let applied else { return .pending }" not in purchase

    for vm in ("ViewModels/PaywallViewModel.swift", "ViewModels/BuyCreditsViewModel.swift"):
        m = _strip_comments(_read(_ROOT / vm))
        assert "case .unverified:" in m, f"{vm} does not handle the unverified outcome"
        i = m.index("case .unverified:")
        arm = m[i:i + 400]
        assert "isPendingApproval" not in arm.split("case ")[1], (
            f"{vm} still routes an unverified transaction to the approval alert"
        )


# ── Defect 8: `.unverified` must be VISIBLE at all four call sites, not just the sheet ─


def test_handle_throws_on_unverified_rather_than_returning_nil():
    """`handle()` has FOUR callers, and only the interactive one could see a `nil` return.

    `purchase(_:accountID:)` checks `.unverified` itself and renders its own copy. The other
    three — the `Transaction.updates` listener, `restorePurchases()` and
    `drainUnfinishedTransactions()` — call `handle` in a loop and classify failures from
    `catch`. A non-throwing failure was therefore invisible to them: `seen` incremented,
    `applied` did not, `record(_:id:op:)` was never reached, so `SweepResult.lastError` stayed
    nil and `allFailed` was true with no error and NO analytics event — on a payment path,
    which `.claude/rules/auth.md` §6 bans outright.

    The user-visible shape was a permanent, unclearable banner: an unverified transaction is
    correctly never finished, so it stays in `Transaction.unfinished` and re-reports on every
    Buy Credits load, each time as "The purchase couldn't be applied. Please try again." —
    advice that cannot work, for a cause reported nowhere.
    """
    svc = _read(_SERVICE)
    body = _strip_comments(_func_body(svc, "private func handle("))

    assert "throw StoreKitError.unverified" in body, (
        "handle() no longer throws on an unverified transaction. If it returns nil instead, "
        "the three sweep callers cannot see the failure at all"
    )
    assert "-> PurchaseApplied {" in body, (
        "handle()'s return type is optional again — an optional return is exactly the "
        "'failed quietly' channel that made this invisible"
    )
    # The transaction must STILL not be finished on this path: throwing changed reporting, not
    # the retention rule. `finish()` legitimately appears later in the function for the
    # recorded-and-terminal cases, so bound the window to the unverified arm itself.
    unverified_arm = body[body.index("case .unverified"):body.index("case .verified")]
    assert "finish()" not in unverified_arm, (
        "the unverified branch finishes the transaction — Apple's guidance and this file's own "
        "rule 2 forbid it, and it discards something we cannot prove is not a real purchase"
    )


def test_every_sweep_reports_the_failures_it_counts():
    """No sweep may produce `seen > 0, applied: 0` with nothing recorded anywhere.

    `restorePurchases()` and `drainUnfinishedTransactions()` report via `record(_:id:op:)`, which
    is what emits `.backgroundSyncFailed`. The `Transaction.updates` listener holds no
    `SweepResult`, so it must track analytics directly — it previously only `print`ed under
    `#if DEBUG`, meaning renewals and redeliveries failed silently in every release build.
    """
    svc = _strip_comments(_read(_SERVICE))

    for func, op in (
        ("func restorePurchases()", "iap_restore"),
        ("func drainUnfinishedTransactions()", "iap_drain_unfinished"),
    ):
        body = _func_body(svc, func)
        assert f'result.record(error, id: id, op: "{op}")' in body, (
            f"{func} no longer records its failures — an all-failed sweep would render with a "
            f"nil lastError and emit no analytics"
        )

    listener = _func_body(svc, "func startObservingTransactions()")
    assert "Analytics.shared.track(.backgroundSyncFailed" in listener, (
        "the Transaction.updates listener reports failures only under #if DEBUG. That stream "
        "carries renewals, Ask-to-Buy approvals and redeliveries; a release build that says "
        "nothing there is a silent money-path failure (.claude/rules/auth.md §6)"
    )
    assert '"iap_updates"' in listener


def test_the_unverified_message_does_not_promise_a_retry():
    """`.unknown` was the fallback, and its copy is "Please try again." The signature check is
    deterministic, so a retry fails identically — the advice was simply false."""
    err = _strip_comments(_read(_ROOT / "Core/Utilities/AppError.swift"))
    # The FULL declaration, not the bare prefix: `case purchaseUnverified` is a substring of
    # any renamed variant, so the prefix form stayed green when the case was renamed away.
    # (Caught by mutation testing — see `project_source_scan_guard_vacuity`.)
    assert "case purchaseUnverified(message: String)" in err, (
        "AppError has no distinct case for an unverified purchase, so it falls back to "
        ".unknown — 'An unexpected error occurred. Please try again.'"
    )
    assert "StoreKitError" in err, (
        "AppError.from(_:) does not map StoreKitError, so a thrown .unverified arrives as "
        ".unknown with Swift's localizedDescription"
    )
    action = _func_body(err, "var suggestedAction:")
    i = action.index("case .purchaseUnverified")
    assert ".retry" not in action[i:i + 120], (
        "an unverified purchase suggests .retry — deterministic failure, so retrying cannot help"
    )


def test_the_paywall_unverified_copy_is_grammatical():
    """User-visible string on the money path. The plural was copy-pasted from the credits
    version ('no credits were added'), which is correct for ITS subject."""
    vm = _read(_VM)
    assert "subscription were added" not in vm, (
        "PaywallViewModel shows 'so no subscription were added' after a failed purchase"
    )


def test_the_account_token_is_not_also_kept_in_a_stored_property():
    """The tap-time parameter is the whole fix; a `private var accountID` alongside it was a
    write-only property that shadowed nothing and was read nowhere. It mattered only as a trap:
    the next person to read `self.accountID` gets whatever the LAST tap wrote, which is exactly
    the staleness the parameter exists to prevent."""
    for vm in ("ViewModels/PaywallViewModel.swift", "ViewModels/BuyCreditsViewModel.swift"):
        m = _strip_comments(_read(_ROOT / vm))
        assert "private var accountID" not in m, (
            f"{vm} stores accountID again — pass it at tap time and read only the parameter"
        )
        assert "self.accountID = accountID" not in m


# ── A 429 from /billing/verify leaves the transaction UNFINISHED (2026-12-21) ─────────


def test_a_rate_limited_verify_is_never_finished():
    """`/billing/verify` now answers a 31st call in 60 s with 429 (finding iap-verify:2), which
    `AppError` maps to `.rateLimited`. That is TRANSIENT: the same transaction verifies once the
    window passes, and Apple redelivers it only while it stays unfinished. So `handle()` must not
    name it at all; `test_handle_finishes_only_the_never_grantable_codes` (mutant M22)
    catches the gate form, this catches any other."""
    body = _code(_func_body(_read(_SERVICE), "private func handle("))
    assert "verifyPurchase(signedTransaction: signed)" in body, "handle() window drifted"
    assert "rateLimited" not in body, (
        "StoreKitService.handle names .rateLimited — a 429 is transient; finishing that "
        f"transaction loses the purchase. {_POLICY_HINT}"
    )
    assert "rateLimited" not in _FINISHABLE
    # Nor the one 409 that recorded nothing and whose buyer can still sign in.
    assert "purchaseAccountMismatch" not in _FINISHABLE
    # Anti-vacuity: the case really is called this, and a 429 really arrives as it.
    err = _code(_read(_ROOT / "Core/Utilities/AppError.swift"))
    assert "case rateLimited(retryAfter: Int)" in err
    assert re.search(r"case \.rateLimited\(let retryAfter\):\s*return \.rateLimited\(retryAfter: retryAfter\)",
                     err), "APIError.rateLimited no longer maps to AppError.rateLimited"


# ── Defect 9: a later, narrower product load dropped what an earlier one loaded ────────
#
# `loadProducts` REPLACES `products` with Apple's answer, and each call asked only for
# `ProductID.all` + ITS OWN extras. Buy Credits passes the catalog's pack ids; the paywall passes
# none. Opening the paywall after Buy Credits therefore erased every server-added pack's
# `Product`: its price went blank and its Buy button answered "That pack isn't available right
# now" until Buy Credits reloaded (finding ios-storekit:3, 2026-12-21). The fix remembers every
# extra id ever asked for and asks for all of them each time; a generation token keeps an older
# answer that lands late from overwriting a newer one or ending the newer request's spinner.
#
# Round 2 (2026-12-21): "only the newest call publishes" threw an overtaken SUCCESS away whenever
# the newest call then failed or was abandoned (the paywall's `.task` cancelled on dismiss), and
# the shared list stayed empty under Buy Credits. Now an answer is published whenever it is
# NEWER than the one `products` holds (`publishedProductGeneration`); the error and the spinner
# stay the newest call's; a cancelled newest call reports nothing but still ends the spinner.

_LOAD_SIG = "func loadProducts(extraProductIDs: [String] = []) async {"
_LOAD_GUARD = "guard generation == productLoadGeneration else { return }"
_PUBLISH_IF = "if generation > publishedProductGeneration {"
_CANCEL_IF = "if Task.isCancelled || AppError.from(error).isCancellation {"


def _product_load_violations(swift_src: str) -> list[str]:
    """Why `StoreKitService.loadProducts` can drop or clobber products; empty when it holds. Read
    on the comment-stripped, string-blanked, brace-bound function."""
    code = _code(swift_src)
    out = []
    if not re.search(r"^\s*private var knownExtraProductIDs: Set<String> = \[\]$", code, re.M):
        out.append("no-stored-extra-id-set")
    if not re.search(r"^\s*private var productLoadGeneration = 0$", code, re.M):
        out.append("no-generation-counter")
    if not re.search(r"^\s*private var publishedProductGeneration = 0$", code, re.M):
        out.append("no-published-generation")
    # The published mark moves ONLY to the generation of the answer just published. Set to
    # `productLoadGeneration` (the newest call's), it would refuse the newest call its own answer.
    marks = re.findall(r"\bpublishedProductGeneration\s*(?:=(?!=)|[-+&*]+=)[^\n]*", code)
    if marks != ["publishedProductGeneration = 0", "publishedProductGeneration = generation"]:
        out.append(f"published-mark-writes={marks!r}")
    sig = code.find(_LOAD_SIG)
    if sig < 0:
        return out + ["no-loadProducts"]
    b0, b1 = _brace_block(code, sig + len(_LOAD_SIG) - 1)
    body = code[b0:b1]
    ask = body.find("try await Product.products(for: requested)")
    if ask < 0:
        return out + ["no-request-for-`requested`"]
    before, after = body[:ask], body[ask:]

    # 1. The caller's ids are REMEMBERED before asking, and the ask is everything ever remembered.
    if not re.search(r"\bknownExtraProductIDs\.formUnion\(\s*extraProductIDs\b", before):
        out.append("caller-ids-not-remembered-before-the-request")
    req = re.search(r"^\s*let requested = ([^\n]+)$", before, re.M)
    rhs = req.group(1) if req else ""
    if "ProductID.all" not in rhs or "knownExtraProductIDs" not in rhs:
        out.append(f"requested-is-not-ProductID.all+remembered-ids: {rhs.strip()!r}")
    if re.search(r"\bextraProductIDs\b", rhs):
        out.append("requested-is-built-from-this-call's-ids")

    # 2. A generation is taken BEFORE the await.
    if not re.search(r"\bproductLoadGeneration\s*(?:&\+=|\+=)\s*1\b", before):
        out.append("generation-not-bumped-before-the-request")
    if "let generation = productLoadGeneration" not in before:
        out.append("generation-not-captured-before-the-request")
    if "isLoadingProducts = true" not in before:
        out.append("spinner-not-started-before-the-request")

    # 3. `products` is REPLACED with Apple's answer, once, in the success path — never merged.
    writes = re.findall(r"\bproducts\s*(?:=|\+=)[^\n]*", body)
    if writes != ["products = loaded.sorted { $0.price < $1.price }"]:
        out.append(f"products-writes={writes!r}")
    if re.search(r"\bproducts\s*\+|\bproducts\s*\.\s*(?:append|insert|remove\w*|formUnion)\b|\(\s*products\b",
                 body):
        out.append("products-merged-instead-of-replaced")

    # 4. An answer is published only over an OLDER one, and an overtaken success is not thrown
    #    away: no fence before the publish, which sits inside the newer-than-published test
    #    together with the mark's one move.
    catch_at = after.find("} catch {")
    if catch_at < 0:
        return out + ["no-catch"]
    c0, c1 = _brace_block(after, catch_at + 1)
    success, failure, tail = after[:catch_at], after[c0:c1], after[c1 + 1:]
    p_at = success.find(_PUBLISH_IF)
    if p_at < 0:
        return out + ["no-newer-than-published-test"]
    p0, p1 = _brace_block(success, p_at)
    publish, after_publish = success[p0:p1], success[p1 + 1:]
    if "products = loaded.sorted" not in publish:
        out.append("products-published-outside-the-newer-than-published-test")
    if not re.search(r"^\s*publishedProductGeneration = generation$", publish, re.M):
        out.append("the-published-mark-does-not-move-with-the-publish")
    if _LOAD_GUARD in success[:p_at]:
        out.append("an-overtaken-success-is-thrown-away")

    # 5. Only the NEWEST call reports or ends the spinner: the fence comes before any report on
    #    both paths, and the spinner ends once, after both.
    fence, report = after_publish.find(_LOAD_GUARD), after_publish.find("productLoadError =")
    if fence < 0 or report < 0 or fence > report:
        out.append("an-overtaken-success-can-report")
    if not failure.strip().startswith(_LOAD_GUARD):
        out.append("an-overtaken-failure-can-report")
    if body.count("isLoadingProducts = false") != 1 or tail.strip() != "isLoadingProducts = false":
        out.append("the-spinner-is-not-ended-once-after-the-fences")
    # The fences' two `return`s are the only ones: any other skips the spinner's end on the
    # newest call (in the cancel arm below, it would never end at all).
    returns = re.findall(r"[^\n]*\breturn\b[^\n]*", body)
    if len(returns) != 2:
        out.append(f"return-lines={[r.strip() for r in returns]!r}")

    # 6. A CANCELLED newest call (the screen that asked has gone) reports no error; a real
    #    failure does. `productLoadError` is written once on the failure path, in the else arm.
    k_at = failure.find(_CANCEL_IF)
    if k_at < 0:
        return out + ["no-cancel-test"]
    k0, k1 = _brace_block(failure, k_at)
    else_m = re.match(r"\s*else\s*\{", failure[k1 + 1:])
    if not else_m:
        return out + ["no-else-arm-for-a-real-failure"]
    e0, e1 = _brace_block(failure, k1 + 1 + else_m.start())
    if "productLoadError" in failure[k0:k1]:
        out.append("a-cancel-reports-an-error")
    if failure.count("productLoadError =") != 1 or "productLoadError =" not in failure[e0:e1]:
        out.append("a-real-failure-does-not-report")
    return out


_LOAD_MUTANTS = {
    "L1 per-call union (the shipped bug)": lambda s: _once(
        s, "let requested = Array(Set(ProductID.all).union(knownExtraProductIDs))",
        "let requested = Array(Set(ProductID.all + extraProductIDs))"),
    "L2 ids never remembered": lambda s: _once(s, "knownExtraProductIDs.formUnion(", "_ = ("),
    "L3 merge instead of replace": lambda s: _once(
        s, "products = loaded.sorted { $0.price < $1.price }",
        "products = (products + loaded).sorted { $0.price < $1.price }"),
    "L4 an older answer overwrites a newer one": lambda s: _once(s, _PUBLISH_IF, "if true {"),
    "L5 an overtaken failure reports": lambda s: _once(
        s, "            " + _LOAD_GUARD + "\n            if Task.isCancelled", "            if Task.isCancelled"),
    "L6 a failed load blanks products": lambda s: _once(
        s, "                productLoadError = \"Couldn't load purchase options. Please try again.\"\n",
        "                products = []\n"
        "                productLoadError = \"Couldn't load purchase options. Please try again.\"\n"),
    "L7 generation never bumped": lambda s: _once(s, "        productLoadGeneration &+= 1\n", ""),
    "L8 an overtaken call ends the spinner": lambda s: _once(
        s, "            " + _LOAD_GUARD + "\n            if products.isEmpty {",
        "            isLoadingProducts = false\n            " + _LOAD_GUARD + "\n            if products.isEmpty {"),
    # Round 2: the rules that keep an overtaken success instead of throwing it away.
    "L9 an overtaken success is thrown away (the round-1 rule)": lambda s: _once(
        s, "            " + _PUBLISH_IF, "            " + _LOAD_GUARD + "\n            " + _PUBLISH_IF),
    "L10 the published mark never moves": lambda s: _once(
        s, "                publishedProductGeneration = generation\n", ""),
    "L11 the mark takes the newest call's generation": lambda s: _once(
        s, "publishedProductGeneration = generation\n", "publishedProductGeneration = productLoadGeneration\n"),
    "L12 an overtaken success reports": lambda s: _once(
        s, "            " + _LOAD_GUARD + "\n            if products.isEmpty {", "            if products.isEmpty {"),
    "L13 no cancel test (a dismissed screen reports a failure)": lambda s: _once(s, _CANCEL_IF, "if false {"),
    "L14 a cancel reports an error": lambda s: _once(
        s, "                Self.log.info(\"product load cancelled\")\n",
        "                Self.log.info(\"product load cancelled\")\n"
        "                productLoadError = \"Couldn't load purchase options. Please try again.\"\n"),
    "L15 the cancel arm leaves the spinner on": lambda s: _once(
        s, "                Self.log.info(\"product load cancelled\")\n",
        "                Self.log.info(\"product load cancelled\")\n                return\n"),
    "L16 the publish moved out of the newer-than test": lambda s: _once(
        s, "                products = loaded.sorted { $0.price < $1.price }\n            }\n",
        "            }\n            products = loaded.sorted { $0.price < $1.price }\n"),
    "L17 the newest call returns after publishing (spinner never ends)": lambda s: _once(
        s, "                products = loaded.sorted { $0.price < $1.price }\n",
        "                products = loaded.sorted { $0.price < $1.price }\n                return\n"),
}

_LOAD_BENIGN = {
    "B1 a comment quoting the old union": lambda s: _once(
        s, "            let requested = Array(Set(ProductID.all).union(knownExtraProductIDs))\n",
        "            // was: let requested = Array(Set(ProductID.all + extraProductIDs)); products = []\n"
        "            let requested = Array(Set(ProductID.all).union(knownExtraProductIDs))\n"),
    "B2 a comment quoting the round-1 fence before the publish": lambda s: _once(
        s, "            " + _PUBLISH_IF,
        "            // was: " + _LOAD_GUARD + "\n            " + _PUBLISH_IF),
    "B3 a log string naming the error": lambda s: _once(
        s, "Self.log.info(\"product load cancelled\")",
        "Self.log.info(\"product load cancelled; productLoadError = nil, return\")"),
}


def test_a_product_load_never_drops_an_id_an_earlier_caller_asked_for():
    violations = _product_load_violations(_read(_SERVICE))
    assert violations == [], (
        f"{violations}. StoreKitService.loadProducts must ask for ProductID.all + EVERY extra id "
        "ever requested (stored), replace `products` with Apple's answer whenever it is newer than "
        "the published one (never an older one), and let only the newest call report or end the "
        "spinner (a cancel reports nothing) — else the paywall's load erases Buy Credits' "
        "server-added packs, or a failed or abandoned newer load throws a good answer away."
    )


@pytest.mark.parametrize("case", sorted(_LOAD_MUTANTS))
def test_the_product_load_check_catches_each_mutant(case):
    src = _read(_SERVICE)
    assert _product_load_violations(src) == [], "the real source must pass before a mutant can mean anything"
    mutated = _LOAD_MUTANTS[case](src)
    assert mutated != src
    assert _product_load_violations(mutated), f"{case} slipped past the product-load check — it is vacuous"


@pytest.mark.parametrize("case", sorted(_LOAD_BENIGN))
def test_the_product_load_check_ignores_comments(case):
    src = _read(_SERVICE)
    mutated = _LOAD_BENIGN[case](src)
    assert mutated != src
    assert _product_load_violations(mutated) == [], f"{case} is not code, but the check flagged it"


def test_the_paywall_load_still_passes_no_extras_and_buy_credits_still_passes_its_packs():
    """Anti-vacuity for the scenario itself: the two callers really do ask for different id sets,
    which is the only reason a per-call request could drop anything."""
    paywall = _code(_read(_VM), blank_strings=False)
    credits = _code(_read(_ROOT / "ViewModels/BuyCreditsViewModel.swift"), blank_strings=False)
    assert "store.loadProducts()" in paywall
    assert re.search(r"store\.loadProducts\(\s*extraProductIDs:\s*\(catalog\?\.packs \?\? \[\]\)\.map\(\\\.productId\)",
                     credits), "Buy Credits no longer asks for the catalog's pack ids"


# ── One verify per transaction, and the drain a session refusal owes (review 2026-12-24, C + D) ──
#
# D: a Buy Credits load's drain, a sign-in's drain and the purchase itself could each send the same
# unfinished pack. The server grants a transaction once and answers the second send "replay", so
# when a drain landed first the purchase told the user the pack was "already applied" and their
# balance "unchanged", over a balance that had just gone up. Every caller now goes through
# `handleOnce`: a caller that finds a verify in flight for the same transaction waits for it. The
# purchase reports the grant when it takes part; otherwise the caller whose verify went out reports
# it, and a caller that waited counts it as recorded earlier (review #3, PUR-3).
#
# C: a verify refused for want of a session (the `.restoring` window holds no token) leaves the
# transaction unfinished, and Apple redelivers it only at the next launch. A session that heals for
# the same account runs no drain of its own, so the purchase sat unapplied. Such a refusal now owes
# the heal a drain, and the heal pays it (`AppState.onAuthenticated`, pinned by
# test_ios_notification_inbox_lifecycle.py::_a_healed_session_pays_a_refused_purchase). A verify
# answered `.authUnavailable` owes one too, but sent while signed in no heal follows it: the next
# drain, or Apple's redelivery at the next launch, pays it (review #3, PUR-2).

_MODELS = _ROOT / "Models/SubscriptionModels.swift"
_SETTINGS = _ROOT / "Views/Screens/AppSettingsView.swift"
_HANDLE_ONCE_SIG = "private func handleOnce("
# A log line may interpolate the origin, nothing else.
_ORIGIN_LOG = r'"(?:[^"\\\n]|\\\(origin, privacy: \.public\))*"'
_HANDLE_ONCE_BODY = re.compile(
    r"\s*guard case \.verified\(let transaction\) = verificationResult else \{\s*"
    r"return try await handle\(verificationResult: verificationResult, origin: origin\)\s*\}\s*"
    r"let id = transaction\.id\s*"
    r'let interactive = origin == "purchase"\s*'
    # A caller that finds the verify in flight waits for it: the purchase takes the grant, any
    # other caller counts it as recorded earlier.
    r"if let inFlight = verifying\[id\] \{\s*"
    r"Self\.log\.info\(" + _ORIGIN_LOG + r"\)\s*"
    r"if interactive \{ reportedByPurchase\.insert\(id\) \}\s*"
    r"let applied = try await inFlight\.value\s*"
    r"return interactive \? applied : applied\.recordedEarlier\s*\}\s*"
    # Registered before the first suspension, freed before the join mark is read.
    r"let verify = Task \{ try await self\.handle\(verificationResult: verificationResult, origin: origin\) \}\s*"
    r"verifying\[id\] = verify\s*"
    r"let outcome = await verify\.result\s*"
    r"verifying\[id\] = nil\s*"
    r"let joinedByPurchase = reportedByPurchase\.remove\(id\) != nil\s*"
    r"if case \.failure\(let error\) = outcome, Self\.owesDrain\(error\) \{\s*"
    r"drainOwed = true\s*"
    r"Self\.log\.notice\(" + _ORIGIN_LOG + r"\)\s*\}\s*"
    r"let applied = try outcome\.get\(\)\s*"
    r"return joinedByPurchase && !interactive \? applied\.recordedEarlier : applied\s*"
)
_HANDLE_ONCE_CALLERS = [
    ("entitlement", "restore"), ("unfinished", "unfinished"), ("update", "updates"), ("verification", "purchase"),
]


def _body_of(code: str, signature: str) -> str | None:
    at = code.find(signature)
    if at < 0 or code.count(signature) != 1:
        return None
    b0, b1 = _brace_block(code, at + len(signature) - 1)
    return code[b0:b1]


def _single_verify_violations(service_src: str, models_src: str, settings_src: str) -> list[str]:
    """Why one transaction can be verified twice at once, a sweep can announce a purchase's grant,
    or a purchase refused for want of a session can sit unapplied until the next launch; empty when
    it holds. Read on the comment-stripped source (strings kept where their words are the rule)."""
    code = _code(service_src, blank_strings=False)
    out = []
    once_at = code.find(_HANDLE_ONCE_SIG)
    if once_at < 0:
        return ["no-handleOnce"]
    b0, b1 = _brace_block(code, once_at)
    if not _HANDLE_ONCE_BODY.fullmatch(code[b0:b1]):
        out.append("handleOnce-is-not-one-verify-per-transaction-reporting-once")
    callers = sorted(re.findall(r'\bhandleOnce\(verificationResult: (\w+),\s*origin: "(\w+)"\)', code))
    if callers != _HANDLE_ONCE_CALLERS:
        out.append(f"handleOnce-callers={callers!r}")
    sends = [m.start() for m in re.finditer(r"\bhandle\(verificationResult:", code)]
    if len(sends) != 2 or not all(b0 <= at < b1 for at in sends):
        out.append(f"handle-sent-outside-handleOnce={len(sends)}")
    if not re.search(r"^\s*private var verifying: \[UInt64: Task<PurchaseApplied, Error>\] = \[:\]$", code, re.M):
        out.append("no-verify-slot-per-transaction")
    if not re.search(r"^\s*private\(set\) var drainOwed = false$", code, re.M):
        out.append("no-drain-debt")
    blank = _code(service_src)
    owes = _body_of(blank, "private static func owesDrain(_ error: Error) -> Bool {")
    if owes is None or not re.fullmatch(
        r"\s*switch AppError\.from\(error\) \{\s*case \.signInRequired, \.authUnavailable: return true\s*"
        r"default: return false\s*\}\s*", owes):
        out.append("a-drain-is-owed-for-other-than-a-session-refusal")
    note = _body_of(blank, "func noteDrainOwed() {")
    if note is None or not re.fullmatch(r'\s*drainOwed = true\s*Self\.log\.notice\(""\)\s*', note):
        out.append("a-skipped-drain-is-not-owed")
    pay = _body_of(blank, "func payOwedDrain() {")
    if pay is None or not re.fullmatch(
        r'\s*guard drainOwed else \{ return \}\s*drainOwed = false\s*Self\.log\.notice\(""\)\s*'
        r"Task \{ await drainUnfinishedTransactions\(\) \}\s*", pay):
        out.append("the-heal-does-not-pay-the-owed-drain-once")
    drain = _body_of(blank, "func drainUnfinishedTransactions() async -> SweepResult {")
    # Cleared FIRST: the drain reads every unfinished transaction, and one it is refused again owes
    # again. Cleared after the loop, that new debt is wiped.
    if drain is None or not re.match(
        r"\s*drainOwed = false\s*var result = SweepResult\(\)\s*for await unfinished in Transaction\.unfinished \{",
        drain):
        out.append("the-drain-does-not-clear-the-debt-before-it-reads")
    models = _code(models_src)
    earlier = _body_of(models, "var recordedEarlier: PurchaseApplied {")
    if earlier is None or not re.fullmatch(
        r"\s*PurchaseApplied\(kind: kind, tier: tier, creditsGranted: 0,\s*"
        r"creditsSpendable: creditsSpendable, wasReplay: true\)\s*", earlier):
        out.append("a-delivery-recorded-earlier-still-grants")
    settings = _code(settings_src)
    if not re.search(
        r"if appState\.auth\.status == \.authenticated \{\s*await StoreKitService\.shared\.drainUnfinishedTransactions\(\)\s*"
        r"await appState\.refreshEntitlement\(\)\s*\} else \{\s*StoreKitService\.shared\.noteDrainOwed\(\)\s*\}",
        settings):
        out.append("manage-subscriptions-skips-its-drain-without-owing-it")
    return out


def _sv_sources() -> dict[str, str]:
    """Fails, never skips, on a missing file: a moved file must re-point this money-path check,
    not switch it off with a green run (review 2026-12-24 #3, R45T-2)."""
    for path in (_SERVICE, _MODELS, _SETTINGS):
        assert path.exists(), f"{path} moved — re-point the single-verify check"
    return {"service": _SERVICE.read_text(), "models": _MODELS.read_text(), "settings": _SETTINGS.read_text()}


def _move_after(src: str, line: str, anchor: str) -> str:
    """Cut `line` (once) and put it right after `anchor` (once)."""
    src = _once(src, line, "")
    return _once(src, anchor, anchor + line)


_SV_MUTANTS = {
    # D: the double verify, or the grant announced by the wrong caller.
    "D1 a caller that finds a verify in flight sends its own": ("service", lambda s: _once(
        s, "        if let inFlight = verifying[id] {", "        if let inFlight = verifying[id], false {")),
    "D2 the verify registered only after it is awaited": ("service", lambda s: _once(
        s, "        verifying[id] = verify\n        let outcome = await verify.result\n",
        "        let outcome = await verify.result\n        verifying[id] = verify\n")),
    "D3 a joining sweep reports the grant": ("service", lambda s: _once(
        s, "return interactive ? applied : applied.recordedEarlier", "return applied")),
    "D4 a leading sweep reports the grant a purchase joined": ("service", lambda s: _once(
        s, "return joinedByPurchase && !interactive ? applied.recordedEarlier : applied", "return applied")),
    "D5 the join mark left behind by a failed verify": ("service", lambda s: _move_after(
        s, "        let joinedByPurchase = reportedByPurchase.remove(id) != nil\n",
        "        let applied = try outcome.get()\n")),
    "D6 the slot never freed": ("service", lambda s: _once(s, "        verifying[id] = nil\n", "")),
    "D7 the purchase not the interactive caller": ("service", lambda s: _once(
        s, 'let interactive = origin == "purchase"', 'let interactive = origin == "updates"')),
    "D8 a purchase back on handle": ("service", lambda s: _once(
        s, 'try await handleOnce(verificationResult: verification, origin: "purchase")',
        'try await handle(verificationResult: verification, origin: "purchase")')),
    "D9 a joining purchase not marked": ("service", lambda s: _once(
        s, "            if interactive { reportedByPurchase.insert(id) }\n", "")),
    "D10 recorded earlier still grants": ("models", lambda s: _once(
        s, "PurchaseApplied(kind: kind, tier: tier, creditsGranted: 0,",
        "PurchaseApplied(kind: kind, tier: tier, creditsGranted: creditsGranted,")),
    # C: the refusal owes nothing, the heal pays nothing, or the drain wipes a new debt.
    "C1 a refused verify owes nothing": ("service", lambda s: _once(
        s, "Self.owesDrain(error) {\n            drainOwed = true\n", "Self.owesDrain(error) {\n")),
    "C2 every failure owes a drain": ("service", lambda s: _once(
        s, "        case .signInRequired, .authUnavailable: return true\n        default: return false\n",
        "        default: return true\n")),
    "C3 the drain clears the debt after it reads": ("service", lambda s: _once(_once(
        s, "        drainOwed = false\n        var result = SweepResult()\n", "        var result = SweepResult()\n"),
        '                result.record(error, id: id, op: "iap_drain_unfinished")\n            }\n        }\n',
        '                result.record(error, id: id, op: "iap_drain_unfinished")\n            }\n        }\n'
        "        drainOwed = false\n")),
    "C4 the heal drains whether or not one is owed": ("service", lambda s: _once(
        s, "        guard drainOwed else { return }\n        drainOwed = false\n", "        drainOwed = false\n")),
    "C5 the heal pays without draining": ("service", lambda s: _once(
        s, "        Task { await drainUnfinishedTransactions() }\n", "")),
    "C6 the heal's debt never cleared": ("service", lambda s: _once(
        s, "        guard drainOwed else { return }\n        drainOwed = false\n", "        guard drainOwed else { return }\n")),
    "C7 a skipped drain not owed": ("service", lambda s: _once(
        s, "    func noteDrainOwed() {\n        drainOwed = true\n", "    func noteDrainOwed() {\n")),
    "C8 manage-subscriptions skips its drain silently": ("settings", lambda s: _once(
        s, "                        StoreKitService.shared.noteDrainOwed()\n", "")),
}

_SV_BENIGN = {
    "B1 a comment quoting the old double send": ("service", lambda s: _once(
        s, '            let applied = try await handleOnce(verificationResult: verification, origin: "purchase")',
        '            // was: let applied = try await handle(verificationResult: verification, origin: "purchase")\n'
        '            let applied = try await handleOnce(verificationResult: verification, origin: "purchase")')),
    "B2 a reworded log line": ("service", lambda s: _once(
        s, "joins the one in flight for the same transaction", "waits for the verify already running")),
}


def test_one_verify_per_transaction_and_a_refused_purchase_is_owed_a_drain():
    srcs = _sv_sources()
    violations = _single_verify_violations(srcs["service"], srcs["models"], srcs["settings"])
    assert violations == [], (
        f"{violations}. Every caller sends a transaction through StoreKitService.handleOnce: one verify "
        "per transaction at a time, a caller that finds one in flight waits for it, and the purchase "
        "reports the grant when it takes part (otherwise the caller whose verify went out does) — else "
        "a drain that lands first makes the purchase say 'already applied, balance unchanged' over a "
        "balance that just went up. A verify that no usable session could send owes a drain "
        "(drainOwed): a same-account heal pays it once, and any drain clears it."
    )


@pytest.mark.parametrize("case", sorted(_SV_MUTANTS))
def test_the_single_verify_check_catches_each_mutant(case):
    srcs = _sv_sources()
    assert _single_verify_violations(srcs["service"], srcs["models"], srcs["settings"]) == [], (
        "the real source must pass before a mutant can mean anything")
    which, mutate = _SV_MUTANTS[case]
    mutated = mutate(srcs[which])
    assert mutated != srcs[which]
    srcs[which] = mutated
    assert _single_verify_violations(srcs["service"], srcs["models"], srcs["settings"]), (
        f"{case} slipped past the single-verify check — it is vacuous")


@pytest.mark.parametrize("case", sorted(_SV_BENIGN))
def test_the_single_verify_check_ignores_comments_and_wording(case):
    srcs = _sv_sources()
    which, mutate = _SV_BENIGN[case]
    mutated = mutate(srcs[which])
    assert mutated != srcs[which]
    srcs[which] = mutated
    assert _single_verify_violations(srcs["service"], srcs["models"], srcs["settings"]) == [], (
        f"{case} is not a change of behaviour, but the check flagged it")


def test_the_single_verify_check_fails_rather_than_skips_when_a_file_moves(monkeypatch):
    """R45T-2 (review 2026-12-24 #3): `_read` skips a missing file, which turned the whole
    single-verify section into a green run of skips the day a file moved."""
    import sys
    module = sys.modules[__name__]
    monkeypatch.setattr(module, "_MODELS", _MODELS.with_name("Moved" + _MODELS.name))
    # Not `pytest.raises`: a reader that SKIPS raises pytest's `Skipped`, which is no `Exception`,
    # passes through `pytest.raises(AssertionError)` and reports this very test as a skip, the
    # green-by-skip it pins (review 2026-12-25 #4, C4).
    try:
        _sv_sources()
    except AssertionError as exc:
        assert "re-point the single-verify check" in str(exc), (
            f"a moved file fails the single-verify check with another message: {exc}")
    except (pytest.skip.Exception, Exception) as exc:
        pytest.fail(f"a moved file ends the single-verify check with {type(exc).__name__}, not a failure: {exc}")
    else:
        pytest.fail("a moved file no longer fails the single-verify check")


# ── The owed drain's `.authUnavailable` arm, as §9b.3 states it (review 2026-12-25 #4, D4) ──
#
# §9b.3 and the StoreKit docs gave one cause of `.authUnavailable` (a refresh that could not
# complete) and said no heal pays that debt. The server's own 503 when `get_current_user`'s `users`
# read fails is a second cause, and a verify sent in a restore's armed window IS paid by the
# restore's heal. Every guard above strips comments, so the claim is pinned where it is written for
# readers, the design doc, against the three code facts it rests on.

_REPO_ROOT = _ROOT.parents[2]
_DESIGN_DOC = _REPO_ROOT / "documents" / "System Design" / "SYSTEM_DESIGN_GUIDELINES.md"
_CLIENT = _ROOT / "Core/Services/APIClient.swift"
_DEPENDENCIES = _REPO_ROOT / "backend" / "app" / "dependencies.py"
_OWED_ARMED_WINDOW = ("Sent in a restore's armed window, before `.authenticated` is published, the "
                      "restore's heal pays it.")


def _owed_drain_sources() -> dict[str, str]:
    """Fails, never skips, on a moved file (the R45T-2 lesson above)."""
    paths = {"doc": _DESIGN_DOC, "service": _SERVICE, "client": _CLIENT, "deps": _DEPENDENCIES}
    missing = [str(p) for p in paths.values() if not p.exists()]
    assert not missing, f"{missing} moved — re-point the owed-drain doc check"
    return {key: path.read_text(encoding="utf-8") for key, path in paths.items()}


def _owed_drain_doc_problems(src: dict[str, str]) -> list[str]:
    """Why §9b.3's account of an `.authUnavailable` verify's debt is wrong; empty when it holds."""
    m = re.search(r"A verify answered `\.authUnavailable` is owed too\.(.*?)(?=\n- |\n\n|\Z)", src["doc"], re.S)
    if m is None:
        return ["§9b.3 no longer says a verify answered `.authUnavailable` is owed a drain"]
    text = " ".join(m.group(1).split())
    out = []
    if "its refresh could not complete" not in text:
        out.append("§9b.3 drops the client cause, a refresh that could not complete")
    if "`get_current_user` answers 503 `AUTH_UNAVAILABLE` when its `users` read fails" not in text:
        out.append("§9b.3 drops the server cause, get_current_user's 503 on a failed users read")
    if "Sent while signed in, no heal follows it" not in text:
        out.append("§9b.3 no longer says a debt set while signed in waits for the next drain")
    if _OWED_ARMED_WINDOW not in text:
        out.append("§9b.3 says no heal pays an `.authUnavailable` debt, but a restore's heal does")
    # The three facts the paragraph rests on.
    owes = _body_of(_code(src["service"], blank_strings=False),
                    "private static func owesDrain(_ error: Error) -> Bool {")
    if owes is None or not re.search(r"case \.signInRequired, \.authUnavailable: return true", owes):
        out.append("owesDrain no longer counts `.authUnavailable`, which §9b.3 says is owed a drain")
    refresh_error = _body_of(_code(src["client"], blank_strings=False),
                             "nonisolated private static func transientRefreshError() -> APIError {")
    if refresh_error is None or not re.fullmatch(
            r'\s*\.authError\(\s*code: "AUTH_UNAVAILABLE",\s*message: "[^"]*"\s*\)\s*', refresh_error):
        out.append("a refresh that could not complete no longer surfaces AUTH_UNAVAILABLE")
    deps = re.sub(r"(?m)^\s*#.*$", "", src["deps"])
    user = re.search(r"^async def get_current_user\(.*?(?=^(?:async )?def |\Z)", deps, re.S | re.M)
    if user is None or not re.search(
            r"except Exception as e:\s*logger\.error\((?:(?!\braise\b|\bexcept\b).)*?exc_info=True,\s*\)\s*"
            r"raise auth_error\(\s*ErrorCode\.AUTH_UNAVAILABLE,\s*message=f\"users read failed", user.group(), re.S):
        out.append("get_current_user no longer answers 503 AUTH_UNAVAILABLE on a failed users read")
    return out


# case → (source, planted bug, the problem it must raise)
_OWED_DRAIN_MUTANTS = {
    "doc back to one cause and no payer": ("doc", lambda s: _once(
        s, "A verify answered `.authUnavailable` is owed too. That has two causes",
        "A verify whose refresh could not complete (`.authUnavailable`) is owed too, but it fails "
        "while signed in, so no heal pays it. That has two causes"),
        "no longer says a verify answered `.authUnavailable` is owed a drain"),
    "doc drops the server cause": ("doc", lambda s: _once(
        s, "(`get_current_user` answers 503\n  `AUTH_UNAVAILABLE` when its `users` read fails)", "(a 5xx)"),
        "drops the server cause"),
    "doc drops the restore's heal": ("doc", lambda s: _once(
        s, " Sent\n  in a restore's armed window, before `.authenticated` is published, the restore's heal pays it.",
        " No heal pays it."),
        "but a restore's heal does"),
    "owesDrain drops authUnavailable": ("service", lambda s: _once(
        s, "case .signInRequired, .authUnavailable: return true", "case .signInRequired: return true"),
        "owesDrain no longer counts"),
    "refresh failure surfaces another code": ("client", lambda s: _once(
        s, '.authError(\n            code: "AUTH_UNAVAILABLE",\n            message: "We couldn\'t verify',
        '.authError(\n            code: "NETWORK_ERROR",\n            message: "We couldn\'t verify'),
        "no longer surfaces AUTH_UNAVAILABLE"),
    "users read answers another code": ("deps", lambda s: _once(
        s, '\n        raise auth_error(\n            ErrorCode.AUTH_UNAVAILABLE,\n            message=f"users read failed',
        '\n        raise auth_error(\n            ErrorCode.INTERNAL_ERROR,\n            message=f"users read failed'),
        "get_current_user no longer answers 503"),
}


def test_the_owed_drain_doc_names_both_causes_and_both_payers():
    problems = _owed_drain_doc_problems(_owed_drain_sources())
    assert problems == [], (
        f"{problems}. A verify answered `.authUnavailable` owes a drain (owesDrain). Its two causes are "
        "a refresh that could not complete (APIClient.transientRefreshError) and the server's 503 on a "
        "failed users read (get_current_user). Sent while signed in, the next drain pays it; sent in a "
        "restore's armed window, the restore's heal does. §9b.3 says so (review 2026-12-25 #4, D4).")


@pytest.mark.parametrize("case", sorted(_OWED_DRAIN_MUTANTS))
def test_the_owed_drain_doc_check_catches_each_mutant(case):
    srcs = _owed_drain_sources()
    assert _owed_drain_doc_problems(srcs) == [], "the real sources must pass before a mutant can mean anything"
    which, mutate, expected = _OWED_DRAIN_MUTANTS[case]
    mutated = mutate(srcs[which])
    assert mutated != srcs[which]
    srcs[which] = mutated
    problems = _owed_drain_doc_problems(srcs)
    assert any(expected in p for p in problems), f"{case} slipped past the owed-drain doc check: {problems}"
