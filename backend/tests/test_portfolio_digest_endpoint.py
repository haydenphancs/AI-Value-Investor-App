"""Weekly AI portfolio digest — the two routes (`GET`/`POST /portfolios/{id}/digest`).

Pins the gate order (switch → ownership → plan → consent → service), the account-only wall
(401 with no credential), the per-account rate limit on POST, and that no gate ever lets the
service run early. The service is a stub; the ownership check is the REAL
`_get_portfolio_or_404` over a fake Supabase client.
"""

from __future__ import annotations

import uuid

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


def _post(w, pid=_OWNED, consent="4"):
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
    r = getattr(world.client, method)(_URL.format(_OWNED), headers={"X-AI-Consent-Version": "4"})
    assert r.status_code == 200 and r.json()["status"] == sch.STATUS_DISABLED
    assert world.db.reads == [] and world.service.calls == []


def test_only_exactly_true_turns_the_switch_on(world, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_ENABLED", "true")
    assert _post(world).json()["status"] == sch.STATUS_DISABLED


# ── ownership ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("pid", [_OTHER, "not-a-uuid", "store-shot-sample"])
@pytest.mark.parametrize("method", ["get", "post"])
def test_a_portfolio_the_caller_does_not_own_is_404(world, method, pid):
    r = getattr(world.client, method)(_URL.format(pid), headers={"X-AI-Consent-Version": "4"})
    assert r.status_code == 404 and world.service.calls == []


def test_the_ownership_read_is_scoped_to_the_caller(world):
    world.client.get(_URL.format(_OWNED))
    assert world.db.reads == [("portfolios", {"user_id": world.user_id, "id": _OWNED})]


# ── the plan ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("tier", ["free", None, "", "platinum"])
@pytest.mark.parametrize("method", ["get", "post"])
def test_free_and_unknown_plans_are_locked(world, method, tier):
    world.state["tier"] = tier
    r = getattr(world.client, method)(_URL.format(_OWNED), headers={"X-AI-Consent-Version": "4"})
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


@pytest.mark.parametrize("consent", [None, "", "3", "abc", "4.0", " 4", "1000"])
def test_post_below_the_consent_minimum_is_consent_required(world, consent):
    body = _post(world, consent=consent).json()
    assert body["status"] == sch.STATUS_CONSENT_REQUIRED
    assert body["min_consent_version"] == settings.PORTFOLIO_AI_MIN_CONSENT_VERSION
    assert world.service.calls == []


@pytest.mark.parametrize("consent", ["4", "5", "999"])
def test_post_at_or_above_the_minimum_generates(world, consent):
    assert _post(world, consent=consent).json()["status"] == sch.STATUS_READY


def test_a_raised_minimum_refuses_the_older_consent(world, monkeypatch):
    monkeypatch.setattr(settings, "PORTFOLIO_AI_MIN_CONSENT_VERSION", 5)
    body = _post(world, consent="4").json()
    assert body["status"] == sch.STATUS_CONSENT_REQUIRED and body["min_consent_version"] == 5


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
