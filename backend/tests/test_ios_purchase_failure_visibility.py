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
# ONE change; the mutant table pins that nothing else finishes.
_FINISHABLE = {"purchaseAlreadyLinked": "PURCHASE_ALREADY_LINKED", "purchaseRevoked": "PURCHASE_REVOKED"}
_FINISH = re.compile(r"\bfinish\s*\(")
_FLAG = "isTerminalAndFinishable"


def _finish_policy_violations(swift_src: str) -> list[str]:
    """Why `StoreKitService.handle` breaks the finish policy; empty when it holds. Read on the
    comment-stripped, string-blanked, brace-bound function:

      * an `.unverified` transaction is never finished;
      * nothing is finished before /billing/verify answers, and nothing beside the one catch;
      * a FAILED verify finishes ONLY for a code in `_FINISHABLE`. Every other failure — 400
        INVALID_INPUT (bad signature, unknown product), 409 PURCHASE_ACCOUNT_MISMATCH, 503
        SYSTEM_BUSY, a network or decode error — is rethrown with the transaction UNFINISHED, so
        Apple redelivers it. Finishing one of those loses the purchase for good: for a credit
        pack the webhook handles only REFUND and REVOKE, so nothing would ever grant it;
      * a successful verify finishes exactly once.

    The shape is pinned on purpose: `var isTerminalAndFinishable = false`, one
    `if case .<code> = mapped { isTerminalAndFinishable = true }` line per finishable code, one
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
    allowed = re.findall(rf"^[ \t]*if case \.(\w+) = mapped \{{ {_FLAG} = true \}}$", catch, re.M)
    if sorted(allowed) != sorted(_FINISHABLE):
        out.append(f"finishable-codes={sorted(allowed)!r}")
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
    for case, code in _FINISHABLE.items():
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
    and code go to the log; the user gets the AppError message."""
    vm = _func_body(_read(_VM), "func purchase(tier: String, accountID: String?) async {")
    assert "AppError.from(error).message" in vm
    assert "ns.domain" not in vm and "localizedDescription" not in vm


# ── Defect 3: only the two never-grantable terminal codes may finish the transaction ──
#
# The backend answers a failed verify with three 409s and several 400/503s. Two of the 409s can
# never become grantable to anyone, so `handle()` finishes them and Apple stops redelivering:
# PURCHASE_ALREADY_LINKED (recorded against ANOTHER account — somebody was credited) and
# PURCHASE_REVOKED (Apple refunded it). Everything else must stay UNFINISHED, so Apple redelivers
# it and it is granted once the cause clears; finishing one loses the purchase for good.


def test_only_purchase_already_linked_finishes_the_transaction():
    """`handle()` must not finish PURCHASE_ACCOUNT_MISMATCH, the 409 that recorded nothing.

    The backend raises structurally different 409s. `PURCHASE_ALREADY_LINKED` means the
    transaction IS recorded against another account — somebody was credited, the condition can
    never clear, so finishing it is right and stops Apple redelivering forever (as is finishing
    `PURCHASE_REVOKED`, a refunded transaction that can never be granted; see
    `test_handle_finishes_only_the_two_never_grantable_codes` for the whole policy).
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
    "StoreKitService.handle finishes a failed verify only for PURCHASE_ALREADY_LINKED and "
    "PURCHASE_REVOKED (SDG §9b.3); every other failure must stay unfinished so Apple redelivers it. "
    "A NEW finishable code changes `_FINISHABLE`, this file's mutant table, the AppError half and "
    "the SDG table in the same change."
)


def test_handle_finishes_only_the_two_never_grantable_codes():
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
_SUCCESS = ("// Recorded server-side — now safe to tell Apple we've handled it.\n"
            "            await transaction.finish()\n")


def _once(src: str, old: str, new: str) -> str:
    assert src.count(old) == 1, f"anchor drifted: {old!r} found {src.count(old)}x — re-derive this mutant"
    return src.replace(old, new)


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
}

_HANDLE_BENIGN = {
    "B1 prose naming finish and = true": lambda s: _before_tail_throw(
        s, "// do NOT await transaction.finish() here; isTerminalAndFinishable = true is wrong"),
    "B2 a print string naming finish()": lambda s: _once(
        s, "leaving unfinished: \\(error)", "leaving unfinished (no finish() call): \\(error)"),
    "B3 a block comment naming finish": lambda s: _before_tail_throw(
        s, "/* never `await transaction.finish()` here:\n   Apple must redeliver it */"),
    "B4 a URL in a print string": lambda s: _before_tail_throw(s, "print(\"see https://x\")"),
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
