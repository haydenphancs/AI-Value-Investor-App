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
    assert "TERMS_VERSION_UNKNOWN" in body    # a never-published version is dropped, not retried
