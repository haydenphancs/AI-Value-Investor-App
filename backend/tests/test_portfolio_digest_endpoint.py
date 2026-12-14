"""Weekly AI portfolio digest — the two routes (`GET`/`POST /portfolios/{id}/digest`).

Pins the gate order (switch → ownership → plan → consent → service), the account-only wall
(401 with no credential), the per-account rate limit on POST, and that no gate ever lets the
service run early. The service is a stub; the ownership check is the REAL
`_get_portfolio_or_404` over a fake Supabase client.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.v1.endpoints import portfolios as ep
from app.config import settings
from app.database import get_supabase
from app.dependencies import get_current_user_id, get_watchlist_identity
from app.main import app
from app.schemas import portfolio_digest as sch
from app.services import portfolio_digest_service as svc

_OWNED = "b2b2b2b2-0000-4000-8000-000000000002"
_OTHER = "c3c3c3c3-0000-4000-8000-000000000003"
_URL = "/api/v1/portfolios/{}/digest"


class _Query:
    def __init__(self, db, name):
        self.db, self.name, self.filters = db, name, {}

    def select(self, *_a, **_k):
        return self

    def eq(self, col, val):
        self.filters[col] = val
        return self

    def limit(self, _n):
        return self

    def execute(self):
        self.db.reads.append((self.name, dict(self.filters)))
        owned = (self.name == "portfolios" and self.filters.get("id") == _OWNED
                 and self.filters.get("user_id") == self.db.owner)
        return type("R", (), {"data": [{"id": _OWNED, "user_id": self.db.owner}] if owned else []})()


class _FakeSupabase:
    def __init__(self, owner):
        self.owner = owner
        self.reads: list = []

    def table(self, name):
        return _Query(self, name)


class _FakeService:
    def __init__(self):
        self.calls: list = []

    async def read_digest(self, user_id, portfolio_id):
        self.calls.append(("read", user_id, portfolio_id))
        return svc.status_response(sch.STATUS_NONE, portfolio_id, week=svc.current_week())

    async def generate_digest(self, user_id, portfolio_id):
        self.calls.append(("generate", user_id, portfolio_id))
        return svc.status_response(sch.STATUS_READY, portfolio_id, week=svc.current_week())


@pytest.fixture
def world(monkeypatch):
    user_id = str(uuid.uuid4())     # a fresh rate-limit bucket per test
    state = {"tier": "pro"}
    db = _FakeSupabase(owner=user_id)
    service = _FakeService()
    app.dependency_overrides[get_watchlist_identity] = lambda: {
        "id": user_id, "tier": state["tier"], "is_guest": False}
    app.dependency_overrides[get_current_user_id] = lambda: user_id
    app.dependency_overrides[get_supabase] = lambda: db
    monkeypatch.setattr(ep, "get_portfolio_digest_service", lambda: service)
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_ENABLED", True)
    yield type("W", (), {"user_id": user_id, "state": state, "db": db, "service": service,
                         "client": TestClient(app)})
    for dep in (get_watchlist_identity, get_current_user_id, get_supabase):
        app.dependency_overrides.pop(dep, None)


def _post(w, pid=_OWNED, consent="5"):
    headers = {} if consent is None else {"X-AI-Consent-Version": consent}
    return w.client.post(_URL.format(pid), headers=headers)


# ── the account-only wall ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("method", ["get", "post"])
def test_no_credential_is_401_on_both_routes(method):
    r = getattr(TestClient(app), method)(_URL.format(_OWNED))
    assert r.status_code == 401
    assert r.json()["error_code"] == "AUTH_REQUIRED"


# ── the switch ───────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("method", ["get", "post"])
def test_switch_off_is_disabled_and_reads_nothing(world, monkeypatch, method):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_ENABLED", False)
    r = getattr(world.client, method)(_URL.format(_OWNED), headers={"X-AI-Consent-Version": "5"})
    assert r.status_code == 200 and r.json()["status"] == sch.STATUS_DISABLED
    assert world.db.reads == [] and world.service.calls == []


def test_only_exactly_true_turns_the_switch_on(world, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_ENABLED", "true")
    assert _post(world).json()["status"] == sch.STATUS_DISABLED


# ── ownership ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("pid", [_OTHER, "not-a-uuid", "store-shot-sample"])
@pytest.mark.parametrize("method", ["get", "post"])
def test_a_portfolio_the_caller_does_not_own_is_404(world, method, pid):
    r = getattr(world.client, method)(_URL.format(pid), headers={"X-AI-Consent-Version": "5"})
    assert r.status_code == 404 and world.service.calls == []


def test_the_ownership_read_is_scoped_to_the_caller(world):
    world.client.get(_URL.format(_OWNED))
    assert world.db.reads == [("portfolios", {"user_id": world.user_id, "id": _OWNED})]


# ── the plan ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("tier", ["free", None, "", "platinum"])
@pytest.mark.parametrize("method", ["get", "post"])
def test_free_and_unknown_plans_are_locked(world, method, tier):
    world.state["tier"] = tier
    r = getattr(world.client, method)(_URL.format(_OWNED), headers={"X-AI-Consent-Version": "5"})
    body = r.json()
    assert r.status_code == 200 and body["status"] == sch.STATUS_LOCKED
    assert body["required_tier"] == "pro" and body["week"]["label"]
    assert world.service.calls == []


@pytest.mark.parametrize("tier", ["pro", "premium", "PRO"])
def test_pro_and_max_reach_the_service(world, tier):
    world.state["tier"] = tier
    assert world.client.get(_URL.format(_OWNED)).json()["status"] == sch.STATUS_NONE
    assert _post(world).json()["status"] == sch.STATUS_READY
    assert [c[0] for c in world.service.calls] == ["read", "generate"]
    assert all(c[1] == world.user_id and c[2] == _OWNED for c in world.service.calls)


def test_the_plan_is_checked_before_the_consent(world):
    world.state["tier"] = "free"
    assert _post(world, consent=None).json()["status"] == sch.STATUS_LOCKED


# ── consent (POST only) ──────────────────────────────────────────────────────────────────


# Owner 2026-12-13, "New wording, ask once more": the summary needs the screen that says it is
# written each Saturday (v5); a v4 permission — enough for the portfolio chat — is not.
@pytest.mark.parametrize("consent", [None, "", "3", "4", "abc", "5.0", " 5", "1000"])
def test_post_below_the_consent_minimum_is_consent_required(world, consent):
    body = _post(world, consent=consent).json()
    assert body["status"] == sch.STATUS_CONSENT_REQUIRED
    assert body["min_consent_version"] == settings.PORTFOLIO_DIGEST_MIN_CONSENT_VERSION == 5
    assert world.service.calls == []


@pytest.mark.parametrize("consent", ["5", "6", "999"])
def test_post_at_or_above_the_minimum_generates(world, consent):
    assert _post(world, consent=consent).json()["status"] == sch.STATUS_READY


def test_a_raised_minimum_refuses_the_older_consent(world, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_MIN_CONSENT_VERSION", 6)
    body = _post(world, consent="5").json()
    assert body["status"] == sch.STATUS_CONSENT_REQUIRED and body["min_consent_version"] == 6


def test_the_summary_minimum_never_falls_below_the_chat_minimum(world, monkeypatch):
    # The Saturday screen says everything the v4 one did; a raised chat minimum raises both.
    monkeypatch.setattr(settings, "PORTFOLIO_AI_MIN_CONSENT_VERSION", 7)
    body = _post(world, consent="6").json()
    assert body["status"] == sch.STATUS_CONSENT_REQUIRED and body["min_consent_version"] == 7
    assert _post(world, consent="7").json()["status"] == sch.STATUS_READY


def test_get_needs_no_consent_because_it_sends_nothing(world):
    assert world.client.get(_URL.format(_OWNED)).json()["status"] == sch.STATUS_NONE


# ── rate limit + shape ───────────────────────────────────────────────────────────────────


def test_post_is_rate_limited_per_account(world):
    codes = [_post(world).status_code for _ in range(7)]
    assert codes[:6] == [200] * 6 and codes[6] == 429


def test_every_answer_validates_against_the_response_model(world):
    for r in (world.client.get(_URL.format(_OWNED)), _post(world), _post(world, consent=None)):
        sch.PortfolioDigestResponse.model_validate(r.json())
        assert set(r.json()) >= {"status", "portfolio_id"}


def test_the_routes_use_the_strict_identity_and_the_ownership_helper():
    import inspect

    for fn in (ep.get_portfolio_digest, ep.generate_portfolio_digest):
        src = inspect.getsource(fn)
        assert "Depends(get_watchlist_identity)" in src
        assert '_get_portfolio_or_404, supabase, user["id"], portfolio_id' in src


# ── PUT /portfolios/digest/schedule (owner 2026-12-13: "Yes, keep it on the server") ──────────

_SCHEDULE = "/api/v1/portfolios/digest/schedule"


@pytest.fixture
def schedule(world, monkeypatch):
    calls: list = []
    fail = {"on": None, "off": None}

    async def on(user_id, version):
        calls.append(("on", user_id, version))
        if fail["on"]:
            raise fail["on"]

    async def off(user_id):
        calls.append(("off", user_id))
        if fail["off"]:
            raise fail["off"]

    monkeypatch.setattr(ep, "digest_schedule_on", on)
    monkeypatch.setattr(ep, "digest_schedule_off", off)
    world.calls, world.fail = calls, fail
    return world


def _put(w, enabled, consent="5"):
    headers = {} if consent is None else {"X-AI-Consent-Version": consent}
    return w.client.put(_SCHEDULE, json={"enabled": enabled}, headers=headers)


def test_the_schedule_route_is_account_only():
    r = TestClient(app).put(_SCHEDULE, json={"enabled": True}, headers={"X-AI-Consent-Version": "5"})
    assert r.status_code == 401


def test_on_with_the_saturday_permission_records_it(schedule):
    r = _put(schedule, True, consent="5")
    assert r.status_code == 204 and r.content == b""
    assert schedule.calls == [("on", schedule.user_id, 5)]


@pytest.mark.parametrize("consent", [None, "", "3", "4", "abc", "5.0", " 5", "1000"])
def test_on_without_the_saturday_permission_is_refused_and_writes_nothing(schedule, consent):
    r = _put(schedule, True, consent=consent)
    assert r.status_code == 403
    body = r.json()
    assert body["error_code"] == "AI_CONSENT_REQUIRED"
    assert body["details"]["min_consent_version"] == 5
    assert schedule.calls == []


@pytest.mark.parametrize("consent", [None, "3", "5"])
def test_off_always_deletes_whatever_the_permission(schedule, consent):
    r = _put(schedule, False, consent=consent)
    assert r.status_code == 204
    assert schedule.calls == [("off", schedule.user_id)]


@pytest.mark.parametrize("body", [{}, {"enabled": "true"}, {"enabled": 1}, {"enabled": None}, []])
def test_a_body_that_is_not_a_strict_bool_is_422_and_writes_nothing(schedule, body):
    r = schedule.client.put(_SCHEDULE, json=body, headers={"X-AI-Consent-Version": "5"})
    assert r.status_code == 422
    assert schedule.calls == []


# A failed record write has its OWN code (2026-12-14). It used to answer SETTINGS_UNAVAILABLE,
# whose copy ("We couldn't load your settings right now…") the app showed after "Couldn't turn off
# the weekly summary." — wrong verb, wrong object.
_SCHEDULE_CODE = "PORTFOLIO_DIGEST_SCHEDULE_UNAVAILABLE"
_SCHEDULE_COPY = ("We couldn't save your weekly summary setting just now. Caydex will try again "
                  "automatically.")
# Exactly what iOS `APIErrorResponse.init(from:)` reads (Core/Services/APIClient.swift).
_REQUIRED_KEYS = {"error_code", "message", "user_message"}
_OPTIONAL_KEYS = {"action", "details"}
_UPSTREAM = "PGRST205 relation portfolio_digest_schedule host=db.internal.example token=sk-upstream"


def _assert_schedule_unavailable_body(r) -> dict:
    assert r.status_code == 503, r.text
    body = r.json()
    assert _REQUIRED_KEYS <= body.keys() and set(body) <= _REQUIRED_KEYS | _OPTIONAL_KEYS, body
    assert body["error_code"] == _SCHEDULE_CODE
    assert body["user_message"] == _SCHEDULE_COPY
    assert body["action"] == "retry_later"
    assert body["details"] == {}
    assert isinstance(body["message"], str) and body["message"].strip()
    assert "SETTINGS_UNAVAILABLE" not in r.text and "load" not in body["user_message"].lower()
    return body


@pytest.mark.parametrize("which,enabled", [("on", True), ("off", False)])
def test_a_failed_write_is_503_with_its_own_code_and_the_full_error_shape(schedule, caplog, which,
                                                                          enabled):
    import logging

    from app.services.portfolio_digest_schedule import PortfolioDigestScheduleError

    caplog.set_level(logging.WARNING, logger=ep.__name__)
    schedule.fail[which] = PortfolioDigestScheduleError(f"{which.upper()} write failed: {_UPSTREAM}")
    r = _put(schedule, enabled)
    body = _assert_schedule_unavailable_body(r)
    # The write WAS attempted (this is a failed save, not a refusal) …
    assert [c[0] for c in schedule.calls] == [which]
    # … the direction is named for the developer, and no upstream text reaches the client.
    assert which.upper() in body["message"]
    assert "PGRST" not in r.text and "db.internal" not in r.text and "sk-upstream" not in r.text
    # Diagnosable from logs alone: the route marks the answer with the account and direction.
    marks = [rec.getMessage() for rec in caplog.records
             if rec.levelno == logging.WARNING and _SCHEDULE_CODE in rec.getMessage()]
    assert len(marks) == 1 and schedule.user_id in marks[0] and which.upper() in marks[0], marks


@pytest.mark.parametrize("enabled", [True, False])
def test_a_supabase_failure_under_the_real_record_writers_reaches_the_app_as_the_new_code(
        schedule, monkeypatch, enabled):
    """End to end through the REAL `record_on` / `record_off` (only the Supabase client is fake):
    the service's typed wrapping and the route's mapping together give the app the new code."""
    from app.services import portfolio_digest_schedule as sched

    class _Boom:
        def __getattr__(self, _name):          # table / upsert / delete / eq → itself
            return lambda *_a, **_k: self

        def execute(self):
            raise RuntimeError(_UPSTREAM)

    monkeypatch.setattr(sched, "_sb", lambda: _Boom())
    monkeypatch.setattr(ep, "digest_schedule_on", sched.record_on)
    monkeypatch.setattr(ep, "digest_schedule_off", sched.record_off)
    r = _put(schedule, enabled)
    _assert_schedule_unavailable_body(r)
    assert "PGRST" not in r.text and "RuntimeError" not in r.text


def test_the_schedule_code_is_registered_as_a_retryable_503():
    from app.api.error_response import (ErrorCode, _DEFAULT_ACTIONS, _DEFAULT_STATUS,
                                        _USER_MESSAGES)

    code = ErrorCode(_SCHEDULE_CODE)
    assert _DEFAULT_STATUS[code] == 503
    assert _DEFAULT_ACTIONS[code] == "retry_later"
    assert _USER_MESSAGES[code] == _SCHEDULE_COPY
    # The settings-READ code keeps its own copy; the two must never be folded back together.
    assert _USER_MESSAGES[ErrorCode.SETTINGS_UNAVAILABLE] != _SCHEDULE_COPY


def test_the_route_answers_a_failed_write_only_with_the_schedule_code():
    """Source pin on the handler: a revert to SETTINGS_UNAVAILABLE fails here even if the stubbed
    tests above were edited."""
    import inspect

    src = inspect.getsource(ep.set_portfolio_digest_schedule)
    code = "\n".join(line.split("#", 1)[0] for line in src.splitlines())
    code = re.sub(r'"""(.*?)"""', "", code, flags=re.S)        # the docstring names codes too
    assert "ErrorCode.PORTFOLIO_DIGEST_SCHEDULE_UNAVAILABLE" in code
    assert "ErrorCode.SETTINGS_UNAVAILABLE" not in code


# ── the iOS half of the contract (CLAUDE.md invariant 3) — a source scan, no Swift is compiled ──

_APP_ERROR_SWIFT = (Path(__file__).resolve().parents[2]
                    / "frontend" / "ios" / "ios" / "Core" / "Utilities" / "AppError.swift")


def _strip_swift_comments(src: str) -> str:
    r"""Drop `/* … */` blocks, blank `//` lines and trailing `\s//` tails (a bare `//` would
    mangle URL literals). Line numbers are kept."""
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    return "\n".join("" if ln.strip().startswith("//") else re.sub(r"\s//.*$", "", ln)
                     for ln in src.splitlines())


def _swift_block(src: str, header: str) -> str:
    """The balanced `{ … }` body after `header` (brace-bound, testing.md rule 2)."""
    start = src.find(header)
    assert start != -1, f"{header!r} not found in AppError.swift — this scan has drifted"
    i = src.index("{", start + len(header))
    depth = 0
    for j in range(i, len(src)):
        depth += {"{": 1, "}": -1}.get(src[j], 0)
        if depth == 0:
            return src[i + 1:j]
    raise AssertionError(f"unbalanced braces after {header!r}")


def _check_ios_mapping(src: str) -> None:
    case = ".portfolioDigestScheduleUnavailable"
    assert re.search(rf"\bcase portfolioDigestScheduleUnavailable\(message: String\)", src), (
        "the typed AppError case is gone")
    mapper = _swift_block(src, "private static func mapAPIError(")
    branch = _swift_block(mapper, f'if code == "{_SCHEDULE_CODE}"')
    assert f"return {case}(message: message)" in branch, (
        f"{_SCHEDULE_CODE} no longer maps to its typed case (a `.apiError` shows a generic Error "
        "title and a Try Again for a save the app resends by itself)")
    message = _swift_block(src, "var message: String")
    arm = re.search(rf"case {re.escape(case)}\(let message\):(.*?)(?=\n\s*case \.)", message, re.S)
    assert arm and "message.isEmpty" in arm.group(1) and ": message" in arm.group(1), (
        "the case no longer shows the backend's user_message")
    assert f'"{_SCHEDULE_COPY}"' in arm.group(1), "the fallback copy drifted from the backend's"
    action = _swift_block(src, "var suggestedAction: ErrorAction")
    m = re.search(rf"case {re.escape(case)}:\s*return \.(\w+)", action)
    assert m and m.group(1) == "waitAndRetry", (
        "the app resends the record itself — no Try Again button for the user")
    for flag in ("var isAuthError: Bool", "var triggersTokenRefresh: Bool"):
        assert case not in _swift_block(src, flag), (
            f"{flag} names the schedule failure: a 503 save would touch a healthy session")


def test_ios_maps_the_schedule_code_to_its_typed_case():
    _check_ios_mapping(_strip_swift_comments(_APP_ERROR_SWIFT.read_text(encoding="utf-8")))


def _ios_mutations(src: str) -> list:
    case = ".portfolioDigestScheduleUnavailable"
    return [
        ("generic fall-through", src.replace(f"return {case}(message: message)",
                                             "return .apiError(code: code, message: message)")),
        ("branch dropped", src.replace(f'if code == "{_SCHEDULE_CODE}"', 'if code == "X_NEVER_SENT"')),
        ("offers Try Again", re.sub(rf"(case {re.escape(case)}:\s*return )\.waitAndRetry",
                                    r"\1.retry", src)),
        ("auth error", src.replace("case .unauthorized, .tokenExpired, .sessionEnded:",
                                   f"case .unauthorized, .tokenExpired, .sessionEnded, {case}:", 1)),
        ("fallback drifted", src.replace(f'"{_SCHEDULE_COPY}"', '"Something went wrong."')),
        ("backend copy ignored", re.sub(
            rf"(case {re.escape(case)}\(let message\):\s*return )message\.isEmpty",
            r"\1true", src)),
    ]


@pytest.mark.parametrize("idx", range(6))
def test_the_ios_scan_is_not_vacuous(idx):
    src = _strip_swift_comments(_APP_ERROR_SWIFT.read_text(encoding="utf-8"))
    name, mutated = _ios_mutations(src)[idx]
    assert mutated != src, f"{name}: the mutation did not change the source — fix the test"
    _check_ios_mapping(src)
    with pytest.raises(AssertionError):
        _check_ios_mapping(mutated)


def test_the_record_is_kept_while_the_digest_is_switched_off(schedule, monkeypatch):
    # Only a flag is stored; nothing runs until both switches are on.
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_ENABLED", False)
    assert _put(schedule, True).status_code == 204
    assert schedule.calls == [("on", schedule.user_id, 5)]


def test_the_schedule_route_is_rate_limited_per_account(schedule):
    codes = [_put(schedule, False).status_code for _ in range(31)]
    assert codes[:30] == [204] * 30 and codes[30] == 429


def test_the_schedule_path_never_reaches_a_portfolio_route(schedule):
    # "/digest/schedule" must not be read as a portfolio id "digest".
    _put(schedule, True)
    assert schedule.service.calls == [] and schedule.db.reads == []


@pytest.mark.parametrize("raw,expected", [
    (5, 5), (6, 6), (999, 999),
    (4, 5), (0, 5), (1000, 5), (True, 5), ("6", 5), (6.0, 5), (None, 5),
])
def test_a_bad_summary_minimum_reads_as_the_saturday_floor(monkeypatch, caplog, raw, expected):
    import logging

    from app.core import ai_consent

    monkeypatch.setattr(settings, "PORTFOLIO_AI_MIN_CONSENT_VERSION", 4)
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_MIN_CONSENT_VERSION", raw)
    caplog.set_level(logging.WARNING, logger=ai_consent.__name__)
    assert ai_consent.portfolio_digest_min_consent_version() == expected
    warned = any("PORTFOLIO_DIGEST_MIN_CONSENT_VERSION unreadable" in r.getMessage() for r in caplog.records)
    assert warned is (raw != expected)
