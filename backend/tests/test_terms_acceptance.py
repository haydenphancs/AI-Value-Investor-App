"""Terms of Use acceptance record (migration 218, owner 2026-12-08: "Text + record acceptance").

Covers the route `POST /api/v1/users/me/terms-acceptance`, the service, the version parity across
backend / published page / iOS, and source-scan guards on the iOS call sites. Hermetic: the
Supabase client is a fake; nothing leaves the process.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.dependencies import get_current_user_id
from app.legal_versions import TERMS_VERSION, TERMS_VERSIONS
from app.main import app
from app.services import terms_acceptance_service as svc

_BACKEND = Path(__file__).resolve().parents[1]
_IOS = _BACKEND.parent / "frontend" / "ios" / "ios"
_ROUTE = "/api/v1/users/me/terms-acceptance"


# ── fakes ───────────────────────────────────────────────────────────────────────────────

class _FakeTable:
    def __init__(self, sink: list, fail: Exception | None):
        self._sink, self._fail, self._row = sink, fail, None

    def insert(self, row):
        self._row = row
        return self

    def execute(self):
        if self._fail is not None:
            raise self._fail
        self._sink.append(self._row)
        return type("R", (), {"data": [self._row]})()


class _FakeSupabase:
    def __init__(self, fail: Exception | None = None):
        self.rows: list[dict] = []
        self.tables: list[str] = []
        self._fail = fail

    def table(self, name):
        self.tables.append(name)
        return _FakeTable(self.rows, self._fail)


@pytest.fixture
def client():
    yield TestClient(app)   # no context manager: the lifespan reaches Supabase


def _as(user_id: str):
    app.dependency_overrides[get_current_user_id] = lambda: user_id


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_current_user_id, None)


# ── route ──────────────────────────────────────────────────────────────────────────────

def test_an_acceptance_is_recorded_with_server_time_and_client_headers(client, monkeypatch):
    fake = _FakeSupabase()
    monkeypatch.setattr(svc, "get_supabase", lambda: fake)
    _as("u-record")
    r = client.post(
        _ROUTE,
        json={"terms_version": TERMS_VERSION, "surface": "apple"},
        headers={"X-App-Version": "1.05", "X-Platform": "iOS"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recorded"] is True and body["terms_version"] == TERMS_VERSION
    datetime.fromisoformat(body["accepted_at"])   # ISO-8601, server-stamped
    assert fake.tables == ["terms_acceptances"]
    (row,) = fake.rows
    assert row == {
        "user_id": "u-record", "terms_version": TERMS_VERSION, "surface": "apple",
        "app_version": "1.05", "platform": "iOS", "accepted_at": body["accepted_at"],
    }


def test_a_version_never_published_is_refused_and_nothing_is_written(client, monkeypatch):
    fake = _FakeSupabase()
    monkeypatch.setattr(svc, "get_supabase", lambda: fake)
    _as("u-unknown")
    r = client.post(_ROUTE, json={"terms_version": "1999-01-01", "surface": "sign_in"})
    assert r.status_code == 422
    body = r.json()
    assert body["error_code"] == "TERMS_VERSION_UNKNOWN"
    assert body["details"] == {"current_version": TERMS_VERSION}
    assert fake.rows == [] and fake.tables == []


@pytest.mark.parametrize("payload", [
    {"terms_version": TERMS_VERSION, "surface": "restore"},        # not an acceptance act
    {"terms_version": TERMS_VERSION, "surface": ""},
    {"terms_version": "December 8, 2026", "surface": "sign_in"},   # wrong format
    {"terms_version": TERMS_VERSION + "x", "surface": "sign_in"},
    {"surface": "sign_in"},
    {"terms_version": TERMS_VERSION},
    {"terms_version": None, "surface": "sign_in"},
])
def test_a_malformed_body_is_a_422_and_writes_nothing(client, monkeypatch, payload):
    fake = _FakeSupabase()
    monkeypatch.setattr(svc, "get_supabase", lambda: fake)
    _as("u-malformed")
    r = client.post(_ROUTE, json=payload)
    assert r.status_code == 422, r.text
    assert fake.rows == []


def test_no_credential_is_a_401_auth_required(client, monkeypatch):
    fake = _FakeSupabase()
    monkeypatch.setattr(svc, "get_supabase", lambda: fake)
    r = client.post(_ROUTE, json={"terms_version": TERMS_VERSION, "surface": "sign_in"})
    assert r.status_code == 401
    assert r.json()["error_code"] == "AUTH_REQUIRED"
    assert fake.rows == []


def test_a_write_failure_is_a_retryable_503_logged_with_the_user(client, monkeypatch, caplog):
    fake = _FakeSupabase(fail=RuntimeError("relation terms_acceptances does not exist"))
    monkeypatch.setattr(svc, "get_supabase", lambda: fake)
    _as("u-down")
    with caplog.at_level(logging.ERROR, logger=svc.__name__):
        r = client.post(_ROUTE, json={"terms_version": TERMS_VERSION, "surface": "google"})
    assert r.status_code == 503
    body = r.json()
    assert body["error_code"] == "TERMS_ACCEPTANCE_UNAVAILABLE"
    assert body["action"] == "retry_later"
    assert any("u-down" in rec.getMessage() and "218" in rec.getMessage() for rec in caplog.records)


def test_the_route_is_rate_limited_per_account():
    from app.api.v1.endpoints import users
    import inspect

    src = inspect.getsource(users.record_terms_acceptance)
    assert "TermsAcceptanceRateLimit" in src
    assert "get_current_user_id" in src          # strict: never the guest-tolerant wrappers


# ── service ────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value, limit, expected", [
    ("1.05", 32, "1.05"),
    ("  1.05  ", 32, "1.05"),
    ("", 32, None),
    ("   ", 32, None),
    (None, 32, None),
    (123, 32, None),
    ("x" * 500, 32, "x" * 32),       # never trips the column CHECK
    ("iPadOS-long-name", 16, "iPadOS-long-name"),
    ("iPadOS-longer-name!", 16, "iPadOS-longer-na"),
])
def test_client_headers_are_clipped_to_the_column_bounds(value, limit, expected):
    assert svc._clip(value, limit) == expected


# ── version parity ─────────────────────────────────────────────────────────────────────

def _published_terms_date() -> str:
    html = (_BACKEND / "app" / "templates" / "legal" / "terms.html").read_text(encoding="utf-8")
    m = re.search(r"Last updated:\s*([A-Z][a-z]+ \d{1,2}, \d{4})", html)
    assert m, "terms.html has no 'Last updated' line"
    return datetime.strptime(m.group(1), "%B %d, %Y").strftime("%Y-%m-%d")


def test_the_current_version_is_the_published_terms_date():
    assert TERMS_VERSION == _published_terms_date(), (
        "Bump the Terms' 'Last updated' date and APPEND it to TERMS_VERSIONS together "
        "(app/legal_versions.py), and set LegalVersions.terms in the iOS app to it."
    )


def test_every_published_version_is_a_real_date_in_order_and_unique():
    parsed = [datetime.strptime(v, "%Y-%m-%d") for v in TERMS_VERSIONS]
    assert parsed == sorted(parsed) and len(set(TERMS_VERSIONS)) == len(TERMS_VERSIONS)
    assert TERMS_VERSIONS[-1] == TERMS_VERSION


def test_the_app_sends_the_current_version():
    src = _strip_comments((_IOS / "Core/Services/TermsAcceptanceRecorder.swift").read_text())
    m = re.search(r'enum LegalVersions\s*\{[^}]*static let terms\s*=\s*"([^"]+)"', src)
    assert m, "LegalVersions.terms not found"
    assert m.group(1) == TERMS_VERSION


# ── iOS source guards ──────────────────────────────────────────────────────────────────

def _strip_comments(src: str) -> str:
    out, i, n, in_str = [], 0, len(src), False
    while i < n:
        c = src[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            in_str = c != '"'
            i += 1
            continue
        if c == '"':
            in_str = True
        elif src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j == -1 else j
            continue
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _func_body(src: str, signature: str) -> str:
    """The brace-bound body of the first declaration starting with `signature`."""
    start = src.find(signature)
    assert start != -1, f"{signature!r} not found"
    open_ = src.find("{", start)
    depth, i = 0, open_
    while i < len(src):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[open_:i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces after {signature!r}")


def _auth_src() -> str:
    return _strip_comments((_IOS / "Core/Services/AuthService.swift").read_text(encoding="utf-8"))


@pytest.mark.parametrize("signature, surface", [
    ("func signIn(email:", ".signIn"),
    ("func confirmEmail(", ".signUp"),
    ("func signUp(", ".signUp"),
    ("func signInWithProvider(", ".apple"),
    ("func exchangeSupabaseSession(", ".google"),
])
def test_every_explicit_sign_in_path_notes_the_acceptance(signature, surface):
    body = _func_body(_auth_src(), signature)
    assert "TermsAcceptanceRecorder.shared.noteAcceptance(" in body, signature
    assert surface in body, f"{signature} does not note surface {surface}"
    # Noted only once the new session's token is armed, or the send goes out unauthenticated.
    assert body.index("setAuthToken(") < body.index("noteAcceptance("), signature


@pytest.mark.parametrize("signature", [
    "func refreshToken(",
    "func fetchCurrentUser(",
    "func changePassword(",
    "func setPassword(",
    "func loadStoredToken(",
])
def test_a_silent_or_non_sign_in_path_never_notes_an_acceptance(signature):
    assert "noteAcceptance(" not in _func_body(_auth_src(), signature), signature


def test_the_queue_is_dropped_when_a_session_ends_and_retried_on_foreground():
    src = _strip_comments((_IOS / "Core/State/AppState.swift").read_text(encoding="utf-8"))
    assert "TermsAcceptanceRecorder.shared.clearForEndedSession()" in _func_body(
        src, "private func discardDataForEndedSession("
    )
    assert re.search(
        r"didBecomeActiveNotification[\s\S]{0,600}TermsAcceptanceRecorder\.shared\.flush\(for:", src
    ), "the foreground observer no longer retries a queued acceptance"


def test_the_recorder_only_sends_for_the_account_it_belongs_to():
    src = _strip_comments((_IOS / "Core/Services/TermsAcceptanceRecorder.swift").read_text())
    body = _func_body(src, "func flush(for accountId:")
    assert "pending.accountId == accountId" in body
    # An unknown version is KEPT for a bounded time, then dropped (review b2 #13; pinned below).
    assert "TERMS_VERSION_UNKNOWN" in body


# ── An unknown version is kept for a bounded time (review b2 #13) ───────────────────────
#
# A build that reaches users before the backend publishing its Terms date gets 422
# TERMS_VERSION_UNKNOWN. Dropping the acceptance at once lost the legal record for every
# sign-in in that window; it is now kept for 30 days from when it was queued and sent again
# only on the existing triggers (a sign-in, a foreground), never from a timer or a loop.

_RECORDER = _IOS / "Core/Services/TermsAcceptanceRecorder.swift"
_UNKNOWN_BRANCH = 'if case .apiError(let code, _) = AppError.from(error), code == "TERMS_VERSION_UNKNOWN" {'
_KEEP_SECONDS = 30 * 24 * 60 * 60


def _check_unknown_version_is_kept_for_a_bounded_time(src: str) -> None:
    """`src` is comment-stripped recorder source."""
    pending = _func_body(src, "private struct Pending: Codable, Equatable")
    assert re.search(r"\blet queuedAt: Date\?", pending), "the queued payload carries no queued-at date"
    keys = _func_body(pending, "enum CodingKeys: String, CodingKey")
    assert re.search(r"case id, accountId, version, surface, queuedAt\b", keys), (
        "the payload keys moved: an older build's queued payload no longer decodes"
    )
    decode = _func_body(pending, "init(from decoder: Decoder) throws")
    for field in ("id", "accountId", "version", "surface"):
        assert f"{field} = try c.decode(String.self, forKey: .{field})" in decode, (
            f"`{field}` is no longer decoded strictly"
        )
    lossy = _func_body(decode, "do {")
    assert "stamp = try c.decodeIfPresent(Date.self, forKey: .queuedAt)" in lossy, (
        "a payload with no queued-at date (an older build's) no longer decodes"
    )
    after_do = decode[decode.index(lossy) + len(lossy):]
    catch = _func_body(after_do, "catch {")
    assert "stamp = nil" in catch and "decodeLog.warning(" in catch, (
        "an unreadable queued-at date must decode as nil, and say so"
    )
    assert "queuedAt = stamp" in decode

    note = _func_body(src, "func noteAcceptance(")
    assert "queuedAt: Date()" in note, "a new acceptance is queued without its date"

    m = re.search(r"static let unknownVersionKeepSeconds: TimeInterval = ([0-9_]+)\s*\n", src)
    assert m and int(m.group(1).replace("_", "")) == _KEEP_SECONDS, "the keep window is not 30 days"
    keeps = _func_body(src, "static func keepsUnknownVersion(queuedAt: Date?, now: Date) -> Bool")
    assert "guard let queuedAt else { return false }" in keeps, "a payload with no date is kept forever"
    assert "let age: TimeInterval = now.timeIntervalSince(queuedAt)" in keeps
    assert "guard age.isFinite, age >= -86_400 else { return false }" in keeps, (
        "a queued date far in the future (a moved clock) would keep the acceptance forever"
    )
    assert "return age < unknownVersionKeepSeconds" in keeps

    flush = _func_body(src, "func flush(for accountId:")
    branch = _func_body(flush, _UNKNOWN_BRANCH)
    keep_at = "if Self.keepsUnknownVersion(queuedAt: pending.queuedAt, now: Date()) {"
    kept = _func_body(branch, keep_at)
    assert "removeIfStill(" not in kept, "a fresh unknown-version acceptance is dropped at once"
    assert "log.error(" in kept, "keeping an unknown-version acceptance must be logged loudly"
    after_keep = branch[branch.index(kept) + len(kept):]
    dropped = _func_body(after_keep, "else {")
    assert "removeIfStill(pending)" in dropped and "log.error(" in dropped, (
        "an expired unknown-version acceptance is never dropped (or silently)"
    )
    assert branch.count("removeIfStill(") == 1
    assert re.search(r"\breturn\b", branch[branch.index(dropped) + len(dropped):]), (
        "the unknown-version branch falls through to the generic retry log"
    )

    # Never a tight loop: no timer, sleep or loop anywhere in the recorder, and `flush` is
    # started only by `noteAcceptance` here (the foreground observer lives in AppState).
    for token in ("Task.sleep", "Timer", "asyncAfter", "while ", "repeat {"):
        assert token not in src, f"the recorder retries on its own ({token})"
    assert "flush(for:" not in flush[1:], "flush re-runs itself"
    assert src.count("flush(for: ") == 1 and "flush(for: accountId)" in note


def test_an_unknown_version_is_kept_for_a_bounded_time_then_dropped():
    _check_unknown_version_is_kept_for_a_bounded_time(_strip_comments(_RECORDER.read_text(encoding="utf-8")))


_UNKNOWN_MUTATIONS = [
    # (label, old, new) — applied to the RAW source, then comment-stripped like the real check.
    ("dropped-at-once",
     "                if Self.keepsUnknownVersion(queuedAt: pending.queuedAt, now: Date()) {\n",
     "                if Self.keepsUnknownVersion(queuedAt: pending.queuedAt, now: Date()) {\n"
     "                    removeIfStill(pending)\n"),
    ("never-dropped",
     "                    removeIfStill(pending)\n                    log.error(\"terms acceptance refused: version",
     "                    log.error(\"terms acceptance refused: version"),
    ("kept-silently",
     "log.error(\"terms acceptance refused: version \\(pending.version, privacy: .public) unknown to the server; kept",
     "log.debug(\"terms acceptance refused: version \\(pending.version, privacy: .public) unknown to the server; kept"),
    ("no-date-kept-forever", "guard let queuedAt else { return false }", "guard let queuedAt else { return true }"),
    ("future-date-kept-forever", "guard age.isFinite, age >= -86_400 else { return false }",
     "guard age.isFinite else { return false }"),
    ("window-90-days", "TimeInterval = 2_592_000", "TimeInterval = 7_776_000"),
    ("unbounded", "return age < unknownVersionKeepSeconds", "return true"),
    ("old-payload-unreadable", "stamp = try c.decodeIfPresent(Date.self, forKey: .queuedAt)",
     "stamp = try c.decode(Date.self, forKey: .queuedAt)"),
    ("key-renamed", "case id, accountId, version, surface, queuedAt", "case id, accountId = \"account_id\", version, surface, queuedAt"),
    ("not-stamped", "            queuedAt: Date()\n", "            queuedAt: nil\n"),
    ("retry-loop", "        Task { await self.flush(for: accountId) }\n",
     "        Task { while true { await self.flush(for: accountId); try? await Task.sleep(nanoseconds: 1_000_000_000) } }\n"),
    ("revert-kept-as-trailing-comment",
     "                if Self.keepsUnknownVersion(queuedAt: pending.queuedAt, now: Date()) {\n",
     "                if Self.keepsUnknownVersion(queuedAt: pending.queuedAt, now: Date()) {\n"
     "                    removeIfStill(pending) // was: kept\n"),
]


@pytest.mark.parametrize("label, old, new", _UNKNOWN_MUTATIONS, ids=[m[0] for m in _UNKNOWN_MUTATIONS])
def test_the_unknown_version_guard_fails_on_its_mutation(label, old, new):
    raw = _RECORDER.read_text(encoding="utf-8")
    assert raw.count(old) == 1, f"[{label}] the mutation anchor moved: update the mutation, not the guard"
    _check_unknown_version_is_kept_for_a_bounded_time(_strip_comments(raw))
    with pytest.raises(AssertionError):
        _check_unknown_version_is_kept_for_a_bounded_time(_strip_comments(raw.replace(old, new, 1)))


# ── A Terms bump (2026-12-10) never forces a re-accept ──────────────────────────────────
#
# Owner 2026-12-08: no re-accept screen. A new Terms date is APPENDED to TERMS_VERSIONS, so a
# build in the field that still sends an older published date keeps recording it (the truth: it
# shows that build's bundled Terms), and nothing in the app or the backend compares a user's
# accepted version with the current one to gate a screen or a route.

@pytest.mark.parametrize("version", TERMS_VERSIONS)
def test_every_published_version_is_still_recorded(client, monkeypatch, version):
    fake = _FakeSupabase()
    monkeypatch.setattr(svc, "get_supabase", lambda: fake)
    _as(f"u-{version}")
    r = client.post(_ROUTE, json={"terms_version": version, "surface": "sign_in"})
    assert r.status_code == 200, r.text
    assert r.json()["terms_version"] == version
    (row,) = fake.rows
    assert row["terms_version"] == version


def test_the_previous_terms_version_stays_published():
    """The 2026-12-08 Terms shipped with builds that send "2026-12-08"; removing it would turn every
    one of their sign-ins into a TERMS_VERSION_UNKNOWN."""
    assert "2026-12-08" in TERMS_VERSIONS
    assert len(TERMS_VERSIONS) >= 2


def _swift_files_naming(token: str) -> list:
    root = _BACKEND.parent / "frontend" / "ios"
    hits = []
    for path in sorted(root.rglob("*.swift")):
        if "/build/" in str(path) or "DerivedData" in str(path):
            continue
        if token in _strip_comments(path.read_text(encoding="utf-8", errors="replace")):
            hits.append(path.relative_to(root).as_posix())
    return hits


def test_a_terms_bump_never_gates_the_app_behind_a_re_accept_screen():
    """`LegalVersions` is read in exactly one place, the recorder that sends it after an explicit
    sign-in. A second reader (a screen comparing a stored acceptance with the current date) is the
    re-accept gate the owner declined; adding one needs that decision first."""
    assert _swift_files_naming("LegalVersions") == ["ios/Core/Services/TermsAcceptanceRecorder.swift"]
    src = _strip_comments((_IOS / "Core/Services/TermsAcceptanceRecorder.swift").read_text())
    uses = [m.start() for m in re.finditer(r"\bLegalVersions\.terms\b", src)]
    assert len(uses) == 1, "LegalVersions.terms is read somewhere besides noteAcceptance"
    assert uses[0] > src.index("func noteAcceptance(")


_TERMS_NAMES = ("TERMS_VERSION", "TERMS_VERSIONS")


def _reads_terms_versions(tree) -> bool:
    """True when a module can reach the published Terms versions by ANY spelling: a bare name
    (`from app.legal_versions import TERMS_VERSION`), an attribute (`legal_versions.TERMS_VERSION`,
    `app.legal_versions.TERMS_VERSIONS`), or any import of the module itself (`from app import
    legal_versions`, `import app.legal_versions as lv`, a relative import, or its dotted name as
    a string for `importlib`). A bare-name scan alone missed the attribute form (skeptic
    2026-12-10)."""
    import ast as _ast

    for n in _ast.walk(tree):
        if isinstance(n, _ast.Name) and n.id in _TERMS_NAMES:
            return True
        if isinstance(n, _ast.Attribute) and n.attr in _TERMS_NAMES:
            return True
        if isinstance(n, _ast.ImportFrom):
            module = n.module or ""
            if module == "legal_versions" or module.endswith(".legal_versions"):
                return True
            if any(a.name == "legal_versions" for a in n.names):
                return True
        if isinstance(n, _ast.Import) and any(
            a.name == "legal_versions" or a.name.endswith(".legal_versions") for a in n.names
        ):
            return True
        if isinstance(n, _ast.Constant) and n.value == "app.legal_versions":
            return True
    return False


def test_the_terms_version_reader_scan_sees_every_spelling():
    """Guard against the guard: each spelling below is a reader, and a module that only mentions
    the name in a comment or a longer identifier is not."""
    import ast as _ast

    readers = [
        "from app.legal_versions import TERMS_VERSION\n",
        "from app import legal_versions\nx = legal_versions.TERMS_VERSION\n",
        "import app.legal_versions as lv\n",
        "import app\nx = app.legal_versions.TERMS_VERSIONS\n",
        "from ..legal_versions import TERMS_VERSIONS\n",
        "from .. import legal_versions\n",
        "import importlib\nm = importlib.import_module('app.legal_versions')\n",
        "def f(mod):\n    return mod.TERMS_VERSIONS\n",
    ]
    for src in readers:
        assert _reads_terms_versions(_ast.parse(src)), src
    clean = [
        "# TERMS_VERSION is read only by users.py\nx = 1\n",
        "TERMS_VERSION_UNKNOWN = 'TERMS_VERSION_UNKNOWN'\n",
        "from app.api.error_response import ErrorCode\nc = ErrorCode.TERMS_VERSION_UNKNOWN\n",
    ]
    for src in clean:
        assert not _reads_terms_versions(_ast.parse(src)), src


def test_the_backend_reads_the_terms_versions_only_to_validate_a_recorded_acceptance():
    import ast as _ast

    readers = []
    scanned = 0
    for path in sorted((_BACKEND / "app").rglob("*.py")):
        if path.name == "legal_versions.py":
            continue
        scanned += 1
        if _reads_terms_versions(_ast.parse(path.read_text(encoding="utf-8"))):
            readers.append(path.relative_to(_BACKEND).as_posix())
    assert scanned > 200, f"scanned only {scanned} app modules"
    assert readers == ["app/api/v1/endpoints/users.py"], readers
    from app.api.v1.endpoints import users
    import inspect

    module_src = inspect.getsource(users)
    route_src = inspect.getsource(users.record_terms_acceptance)
    for name in ("TERMS_VERSIONS", "TERMS_VERSION"):
        outside = module_src.replace(route_src, "").replace(
            "from app.legal_versions import TERMS_VERSION, TERMS_VERSIONS", "")
        assert not re.search(rf"\b{name}\b", outside), f"{name} is read outside the acceptance route"
