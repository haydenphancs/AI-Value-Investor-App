"""The app acts on a push only inside the account it was sent to (2026-12-22, auth.md §7).

The server tags every alert with `recipient_tag` (`push_dispatch_service.push_recipient_tag`,
tests/test_push_recipient_tag.py). The app recomputes the tag from the signed-in profile's id
(`PushRecipientTag` in frontend/ios/ios/Models/NotificationModels.swift) and judges every push
against it (`PushRecipientVerdict`): one sent to ANOTHER account never opens, never banners or
badges in the foreground, and never marks a row read here (a dedup key is not unique across
accounts). Before the account is confirmed (`.restoring`, a launch still reading its profile), a
tagged push waits; an untagged one (a server from before the tag) keeps the old rule.

The Foundation + CryptoKit block between `PUSH-RECIPIENT-PURE-BEGIN` / `-END` is cut out of the
Swift file and run under `xcrun swift -` against the server's derivation. ⚠️ The EXECUTED tests
compile Swift: on the owner's Mac this file needs a build slot (CLAUDE.md "Machine safety"), and a
subagent never runs it. A Swift-free run leaves the whole FILE out, found by grep
(`xcrun|swiftc|swift-frontend|xcodebuild`), never by `-k`. Skips when xcrun is missing.

There is no XCTest target, so the rest are source scans: comment-stripped, bound to one
declaration, and every check is run against an in-memory mutant that must FAIL it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services.push_dispatch_service import (
    RECIPIENT_TAG_KEY,
    _RECIPIENT_TAG_DOMAIN,
    push_recipient_tag,
)

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_MODELS = _IOS / "Models" / "NotificationModels.swift"
_DELEGATE = _IOS / "Core" / "AppDelegate.swift"
_INBOX = _IOS / "ViewModels" / "NotificationInboxViewModel.swift"
_CONTENT = _IOS / "ContentView.swift"
_ACTIONS = _IOS / "Core" / "State" / "AppActions.swift"
_STATE = _IOS / "Core" / "State" / "AppState.swift"

_BEGIN = "// ── PUSH-RECIPIENT-PURE-BEGIN"
_END = "// ── PUSH-RECIPIENT-PURE-END"

_ID = "3f6c2b8e-6d1a-4c55-9a8e-2f1b7d0c9e41"
_OTHER = "a1b2c3d4-0000-4000-8000-00000000beef"
_TAG = push_recipient_tag(_ID)


def _strip(src: str) -> str:
    return "\n".join(re.sub(r"(^|\s)//.*$", "", line) for line in src.splitlines())


def _raw(path: Path) -> str:
    assert path.exists(), f"{path} is missing — this guard would otherwise pass vacuously"
    return path.read_text(encoding="utf-8")


def _block(src: str, header: str) -> str:
    """The braces that follow `header`, which must occur exactly once."""
    assert src.count(header) == 1, f"{header!r} occurs {src.count(header)} times"
    start = src.index("{", src.index(header) + len(header) - 1)
    depth = 0
    for i in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start : i + 1]
    raise AssertionError(f"unbalanced braces after {header!r}")


def _ordered(body: str, *tokens: str) -> None:
    at = -1
    for token in tokens:
        nxt = body.find(token, at + 1)
        assert nxt != -1, f"{token!r} is missing, or not after what must precede it"
        at = nxt


def _between(body: str, start: str, end: str) -> str:
    assert body.count(start) == 1 and body.count(end) == 1, (start, end)
    a, b = body.index(start), body.index(end)
    assert a < b, f"{start!r} must come before {end!r}"
    return body[a:b]


def _pure(raw: str) -> str:
    assert raw.count(_BEGIN) == 1 and raw.count(_END) == 1, "the PUSH-RECIPIENT-PURE markers moved"
    start, end = raw.index(_BEGIN), raw.index(_END)
    assert start < end
    return raw[start:end]


# ── the checks (each takes the RAW file text) ────────────────────────────────


def _the_pure_block_stands_alone(raw: str) -> None:
    block = _strip(_pure(raw))
    for app_only in ("AppState", "AppActions", "Logger", "print(", "SwiftUI", "UIKit", "@MainActor"):
        assert app_only not in block, f"{app_only} inside the pure block: it no longer runs alone"
    assert "nonisolated enum PushRecipientTag" in block
    assert "nonisolated enum PushRecipientVerdict" in block


def _the_derivation_is_the_servers(raw: str) -> None:
    block = _strip(_pure(raw))
    key = re.findall(r'static let payloadKey = "([^"]*)"', block)
    domain = re.findall(r'private static let domain = "([^"]*)"', block)
    assert key == [RECIPIENT_TAG_KEY], key
    assert domain == [_RECIPIENT_TAG_DOMAIN], domain
    _ordered(
        _block(block, "static func of(accountId: String) -> String"),
        "accountId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()",
        "SHA256.hash(data: Data((domain + normalized).utf8))",
        "digest.prefix(16)", 'String(format: "%02x", $0)', ".joined()",
    )


def _the_verdict_never_guesses(raw: str) -> None:
    block = _strip(_pure(raw))
    _ordered(
        _block(block, "static func tag(in userInfo: [AnyHashable: Any]) -> String?"),
        "guard let raw = userInfo[payloadKey] else { return nil }",
        '((raw as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()',
    )
    _ordered(
        _block(block, "static func names(_ tag: String, accountId: String) -> Bool"),
        "!accountId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty",
        "&& tag == of(accountId: accountId)",
    )
    _ordered(
        _block(block, "static func of(sentTo: String?, signedInAccount: String?) -> PushRecipientVerdict"),
        "guard let sentTo else { return .untagged }",
        "guard let account = signedInAccount,",
        "!account.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return .unconfirmed }",
        "return PushRecipientTag.names(sentTo, accountId: account) ? .signedInAccount : .anotherAccount",
    )


def _a_tapped_push_keeps_its_tag_out_of_its_route(raw: str) -> None:
    pushed = _block(_strip(raw), "struct PushedNotification: Identifiable, Equatable, Sendable")
    assert "let recipientTag: String?" in pushed
    init = _block(pushed, "init(")
    _ordered(
        init, 'key != "aps", key != PushRecipientTag.payloadKey', "self.route = flat",
        "self.recipientTag = PushRecipientTag.tag(in: userInfo)",
    )


def _another_accounts_push_shows_nothing_in_the_foreground(raw: str) -> None:
    present = _block(_strip(raw), "willPresent notification: UNNotification")
    assert present.count("syncBadge(from: info)") == 1
    assert present.count("noteCreditMovingPush(info)") == 1
    _ordered(
        present, "let sentTo = PushRecipientTag.tag(in: info)",
        "guard AppActions.shared.pushRecipient(sentTo) != .anotherAccount else { return false }",
        "syncBadge(from: info)", "noteCreditMovingPush(info)", "return true",
        "guard forThisSession else { return [] }", "return [.banner, .list, .badge, .sound]",
    )


def _the_mark_read_action_names_the_account(raw: str) -> None:
    received = _block(_strip(raw), "didReceive response: UNNotificationResponse")
    action = _block(received, "if response.actionIdentifier == Action.markRead")
    _ordered(
        action, "markReadFromNotificationAction(", 'dedupKey: info["dedup_key"] as? String,',
        "sentTo: PushRecipientTag.tag(in: info)",
    )


def _a_read_never_crosses_accounts(raw: str) -> None:
    src = _strip(raw)
    mark = _block(src, "func markReadFromNotificationAction(dedupKey: String?, sentTo: String?) async")
    _ordered(
        mark, "let session = sessionEpoch", "switch AppActions.shared.pushRecipient(sentTo) {",
        "case .anotherAccount:", "case .unconfirmed:", "case .signedInAccount, .untagged:",
        "currentAuthToken()", "repository.markRead(dedupKeys:",
    )
    other = _between(mark, "case .anotherAccount:", "case .unconfirmed:")
    # `return false`: nothing was written, so the caller owes no recount (review 2026-12-24, item A).
    assert other.rstrip().endswith("return false") and "holdRead" not in other, "another account's read"
    unconfirmed = _between(mark, "case .unconfirmed:", "case .signedInAccount, .untagged:")
    _ordered(unconfirmed, "holdRead(dedupKey, sentTo: sentTo, session: session)", "return")
    held = _block(src, "private struct HeldRead: Hashable")
    assert "let dedupKey: String" in held and "let sentTo: String?" in held
    assert "heldReadKeys.insert(HeldRead(dedupKey: dedupKey, sentTo: sentTo))" in _block(
        src, "private func holdRead(_ dedupKey: String, sentTo: String?, session: Int)")
    assert (
        "markReadFromNotificationAction(dedupKey: read.dedupKey, sentTo: read.sentTo)"
        in _block(src, "func retryHeldReads() async")
    ), "a held read must be judged again as the account its push named"


def _an_opened_push_marks_read_as_its_account(raw: str) -> None:
    opened = _block(_strip(raw), "private func presentTappedPush(_ pushed: PushedNotification)")
    _ordered(opened, "markReadFromNotificationAction(", "dedupKey: pushed.dedupKey, sentTo: pushed.recipientTag")


def _only_a_confirmed_account_names_the_recipient(raw: str) -> None:
    """The profile, and only while `.authenticated`: a sign-in never resets the profile, so in
    `.restoring` it can be an earlier session's while another account's credential heals."""
    body = _block(_strip(raw), "func pushRecipient(_ sentTo: String?) -> PushRecipientVerdict")
    _ordered(
        body, "let account = auth.status == .authenticated ? user.profile?.id : nil",
        "return PushRecipientVerdict.of(sentTo: sentTo, signedInAccount: account)",
    )
    for guess in ("endedSessionUserId", "stampOrLaunchOwner", "deviceStoresOwner", "launchCredential",
                  "adoptedSessionOwner", "lastAuthenticatedUserId"):
        assert guess not in body, f"{guess} is a guess about the phone's owner, never the signed-in account"


def _arms(switch_block: str) -> dict[str, list[str]]:
    """`case …:` label → its statements, for the `{ … }` of one switch."""
    parts = re.split(r"\n\s*(case [^\n]*:|default:)", switch_block[1:-1])
    return {
        parts[i].strip(): [line.strip() for line in parts[i + 1].splitlines() if line.strip()]
        for i in range(1, len(parts) - 1, 2)
    }


def _a_parked_push_opens_only_for_its_account(raw: str) -> None:
    gate = _block(_strip(raw), "func canOpenParkedPush(now: Date = Date()) -> Bool")
    arms = _arms(_block(gate, "switch pushRecipient(pushParkedFor)"))
    assert sorted(arms) == ["case .anotherAccount:", "case .signedInAccount:", "case .unconfirmed:",
                            "case .untagged:"], f"one arm per verdict, no default: {sorted(arms)}"
    assert arms["case .signedInAccount:"] == ["return true"], "a push sent to this account must open"
    for refused in ("case .anotherAccount:", "case .unconfirmed:"):
        assert arms[refused][-1] == "return false" and "return true" not in arms[refused], (
            f"{refused} opens a push that is not confirmed to be this account's")
    assert arms["case .untagged:"] == ["break"], "only an untagged push may fall through to the old guess"


def _the_bridge_asks_the_session_or_nobody(raw: str) -> None:
    bridge = _block(_strip(raw), "func pushRecipient(_ sentTo: String?) -> PushRecipientVerdict")
    _ordered(
        bridge, "guard let appState else {",
        "return PushRecipientVerdict.of(sentTo: sentTo, signedInAccount: nil)",
        "return appState.pushRecipient(sentTo)",
    )


_CASES = [
    (_the_pure_block_stands_alone, _MODELS, [
        ("    static let payloadKey = \"recipient_tag\"\n",
         "    static let payloadKey = \"recipient_tag\"\n    static let probe = AppState.self\n"),
    ]),
    (_the_derivation_is_the_servers, _MODELS, [
        ('domain = "caydex.push-recipient.v1:"', 'domain = "caydex.push-recipient.v2:"'),
        ("digest.prefix(16)", "digest.prefix(15)"),
        ("accountId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()",
         "accountId.trimmingCharacters(in: .whitespacesAndNewlines)"),
        ('static let payloadKey = "recipient_tag"', 'static let payloadKey = "recipientTag"'),
    ]),
    (_the_verdict_never_guesses, _MODELS, [
        ("else { return .unconfirmed }", "else { return .signedInAccount }"),
        ("guard let sentTo else { return .untagged }", "guard let sentTo else { return .signedInAccount }"),
        ("!accountId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty\n            && ", ""),
        ('return ((raw as? String) ?? "")', "return ((raw as? String) ?? PushRecipientTag.payloadKey)"),
    ]),
    (_a_tapped_push_keeps_its_tag_out_of_its_route, _MODELS, [
        (', key != PushRecipientTag.payloadKey\n', "\n"),
        ("self.recipientTag = PushRecipientTag.tag(in: userInfo)", "self.recipientTag = nil"),
    ]),
    (_another_accounts_push_shows_nothing_in_the_foreground, _DELEGATE, [
        ("guard AppActions.shared.pushRecipient(sentTo) != .anotherAccount else { return false }\n", ""),
        ("        guard forThisSession else { return [] }\n", ""),
        ("            let sentTo = PushRecipientTag.tag(in: info)\n",
         "            syncBadge(from: info)\n            let sentTo = PushRecipientTag.tag(in: info)\n"),
    ]),
    (_the_mark_read_action_names_the_account, _DELEGATE, [
        ("sentTo: PushRecipientTag.tag(in: info)\n", "sentTo: nil\n"),
    ]),
    (_a_read_never_crosses_accounts, _INBOX, [
        ("the push was sent to another account\")\n            return false\n",
         "the push was sent to another account\")\n"),
        ("whose push it is is not known yet\")\n            holdRead(dedupKey, sentTo: sentTo, session: session)\n",
         "whose push it is is not known yet\")\n"),
        ("await markReadFromNotificationAction(dedupKey: read.dedupKey, sentTo: read.sentTo)",
         "await markReadFromNotificationAction(dedupKey: read.dedupKey, sentTo: nil)"),
        ("heldReadKeys.insert(HeldRead(dedupKey: dedupKey, sentTo: sentTo))",
         "heldReadKeys.insert(HeldRead(dedupKey: dedupKey, sentTo: nil))"),
    ]),
    (_an_opened_push_marks_read_as_its_account, _CONTENT, [
        ("dedupKey: pushed.dedupKey, sentTo: pushed.recipientTag", "dedupKey: pushed.dedupKey, sentTo: nil"),
    ]),
    (_only_a_confirmed_account_names_the_recipient, _STATE, [
        ("let account = auth.status == .authenticated ? user.profile?.id : nil",
         "let account = user.profile?.id"),
        ("return PushRecipientVerdict.of(sentTo: sentTo, signedInAccount: account)",
         "return PushRecipientVerdict.of(sentTo: sentTo, signedInAccount: account ?? endedSessionUserId)"),
    ]),
    (_a_parked_push_opens_only_for_its_account, _STATE, [
        ("        case .signedInAccount:\n            return true\n",
         "        case .signedInAccount:\n            return false\n"),
        ("it was sent to another account\")\n            return false\n",
         "it was sent to another account\")\n            return true\n"),
        ("whose push it is was not known\")\n            return false\n",
         "whose push it is was not known\")\n            return true\n"),
        ("        case .untagged:\n            break\n",
         "        case .untagged:\n            break\n        default:\n            return true\n"),
        ("        case .signedInAccount:\n", "        case .signedInAccount, .unconfirmed:\n"),
    ]),
    (_the_bridge_asks_the_session_or_nobody, _ACTIONS, [
        ("return PushRecipientVerdict.of(sentTo: sentTo, signedInAccount: nil)",
         "return PushRecipientVerdict.of(sentTo: sentTo, signedInAccount: currentAccountId)"),
    ]),
]


@pytest.mark.parametrize("check, path", [(c, p) for c, p, _ in _CASES],
                         ids=[c.__name__.strip("_") for c, _, _ in _CASES])
def test_the_rule_holds(check, path):
    check(_raw(path))


_MUTANTS = [(c, p, old, new) for c, p, ms in _CASES for old, new in ms]


@pytest.mark.parametrize("check, path, old, new", _MUTANTS,
                         ids=[f"{c.__name__.strip('_')}-{i}" for i, (c, _, _, _) in enumerate(_MUTANTS)])
def test_each_check_catches_its_mutant(check, path, old, new):
    raw = _raw(path)
    if raw.count(old) != 1:
        # The anchor of a mutation that only proves a check notices it must match exactly once;
        # one that no longer matches is re-derived against the new source, never deleted.
        pytest.fail(f"mutation anchor {old[:60]!r} occurs {raw.count(old)}x in {path.name}")
    with pytest.raises(AssertionError):
        check(raw.replace(old, new, 1))


# ── executed: the app's derivation IS the server's (needs a build slot) ──────

_HARNESS = r'''
struct HarnessVerdictCase: Decodable { let sentTo: String?; let account: String? }
struct HarnessCases: Decodable {
    let ids: [String]
    let names: [[String]]
    let verdicts: [HarnessVerdictCase]
}
let harnessCases = try! JSONDecoder().decode(HarnessCases.self, from: Data(casesJSON.utf8))
for (i, id) in harnessCases.ids.enumerated() {
    print("TAG|\(i)|\(PushRecipientTag.of(accountId: id))")
}
let harnessPayloads = try! JSONSerialization.jsonObject(with: Data(payloadsJSON.utf8)) as! [[String: Any]]
for (i, payload) in harnessPayloads.enumerated() {
    var info: [AnyHashable: Any] = [:]
    for (key, value) in payload { info[AnyHashable(key)] = value }
    let tag = PushRecipientTag.tag(in: info)
    print("IN|\(i)|\(tag.map { "=" + $0 } ?? "<nil>")")
}
for (i, pair) in harnessCases.names.enumerated() {
    print("NAMES|\(i)|\(PushRecipientTag.names(pair[0], accountId: pair[1]))")
}
for (i, v) in harnessCases.verdicts.enumerated() {
    print("VERDICT|\(i)|\(PushRecipientVerdict.of(sentTo: v.sentTo, signedInAccount: v.account))")
}
print("DONE|\(harnessCases.ids.count + harnessPayloads.count + harnessCases.names.count + harnessCases.verdicts.count)")
'''

_IDS = [_ID, _ID.upper(), f" {_ID}\n", _OTHER, "u1", "", "   ", "Äccount-Ω"]
_PAYLOADS = [
    {RECIPIENT_TAG_KEY: _TAG}, {RECIPIENT_TAG_KEY: _TAG.upper()}, {RECIPIENT_TAG_KEY: f" {_TAG}\n"},
    {}, {"kind": "ticker_move"}, {RECIPIENT_TAG_KEY: ""}, {RECIPIENT_TAG_KEY: 7},
    {RECIPIENT_TAG_KEY: None}, {RECIPIENT_TAG_KEY: [1]},
]
_NAMES = [
    [_TAG, _ID], [_TAG, _ID.upper()], [_TAG, _OTHER], [push_recipient_tag(""), ""],
    [push_recipient_tag("  "), "  "], ["", _ID],
]
_VERDICTS = [
    (None, _ID), (None, None), (_TAG, None), (_TAG, ""), (_TAG, " \n"), (_TAG, _ID),
    (_TAG, _ID.upper()), (_TAG, _OTHER), ("", _ID), ("zz", _ID),
]


def _twin_verdict(sent_to, account) -> str:
    """What `PushRecipientVerdict.of` must answer, written from the rule, not from the Swift."""
    if sent_to is None:
        return "untagged"
    if account is None or not account.strip():
        return "unconfirmed"
    return "signedInAccount" if sent_to == push_recipient_tag(account) else "anotherAccount"


def _expected() -> list[str]:
    out = [f"TAG|{i}|{push_recipient_tag(x)}" for i, x in enumerate(_IDS)]
    for i, payload in enumerate(_PAYLOADS):
        if RECIPIENT_TAG_KEY not in payload:
            out.append(f"IN|{i}|<nil>")
        else:
            raw = payload[RECIPIENT_TAG_KEY]
            out.append(f"IN|{i}|={(raw if isinstance(raw, str) else '').strip().lower()}")
    for i, (tag, account) in enumerate(_NAMES):
        named = bool(account.strip()) and tag == push_recipient_tag(account)
        out.append(f"NAMES|{i}|{'true' if named else 'false'}")
    out += [f"VERDICT|{i}|{_twin_verdict(s, a)}" for i, (s, a) in enumerate(_VERDICTS)]
    return out


def _compare(output: str) -> list[str]:
    got = [line for line in output.splitlines() if line.split("|", 1)[0] in ("TAG", "IN", "NAMES", "VERDICT")]
    want = _expected()
    problems = [f"want {w!r}" for w in want if w not in got]
    problems += [f"unexpected {g!r}" for g in got if g not in want]
    if f"DONE|{len(want)}" not in output.splitlines():
        problems.append(f"no DONE|{len(want)} line: the harness did not finish every case")
    return problems


def _swift_source() -> str:
    cases = json.dumps({"ids": _IDS, "names": _NAMES,
                        "verdicts": [{"sentTo": s, "account": a} for s, a in _VERDICTS]})
    payloads = json.dumps(_PAYLOADS)
    assert '"""#' not in cases + payloads
    return (
        "import CryptoKit\nimport Foundation\n\n" + _pure(_raw(_MODELS)) + "\n"
        + 'let casesJSON = #"""\n' + cases + '\n"""#\n'
        + 'let payloadsJSON = #"""\n' + payloads + '\n"""#\n'
        + _HARNESS
    )


def test_the_comparator_flags_a_wrong_line():
    """Anti-vacuity, no Swift: the Python twin's own output passes, a changed line does not."""
    good = "\n".join(_expected()) + f"\nDONE|{len(_expected())}\n"
    assert _compare(good) == []
    assert _compare(good.replace(f"TAG|0|{_TAG}", "TAG|0|" + "0" * 32))
    assert _compare(good.replace("VERDICT|2|unconfirmed", "VERDICT|2|signedInAccount"))
    assert _compare(good.replace(f"DONE|{len(_expected())}", "DONE|0"))
    assert "VERDICT|7|anotherAccount" in _expected() and "VERDICT|5|signedInAccount" in _expected()


def test_push_recipient_executed_swift_derives_what_the_server_sends():
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable — Swift cannot be executed on this host")
    try:
        proc = subprocess.run(
            ["xcrun", "swift", "-"], input=_swift_source(), text=True, encoding="utf-8",
            capture_output=True, timeout=300, env={**os.environ},
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    if "DONE|" not in proc.stdout:
        pytest.fail(
            "the Swift harness did not run to completion — usually the pure block stopped "
            "compiling standalone (an app type, a logger or SwiftUI inside the markers).\n"
            f"stdout:\n{proc.stdout[-4000:]}\nstderr:\n{proc.stderr[-4000:]}"
        )
    problems = _compare(proc.stdout)
    assert not problems, "the app and the server disagree on whose push it is:\n  " + "\n  ".join(problems)
