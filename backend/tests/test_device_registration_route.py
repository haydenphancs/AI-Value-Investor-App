"""POST / DELETE /users/me/devices: only a real APNs token is stored, and a failed write says so.

The app took any 2xx for success, so `200 {"registered": false}` on a database failure left a phone
that could not be reached (or a signed-out one still getting the account's alerts) with no retry.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.api.v1.endpoints.users as users
from app.dependencies import get_current_user

TOKEN = "ab12" * 16


class _Service:
    ok = True
    calls: list = []

    def register_device(self, **kw):
        self.calls.append(("register", kw["token"]))
        return self.ok

    def unregister_device(self, user_id, token):
        self.calls.append(("unregister", token))
        return self.ok and bool(token.strip())


@pytest.fixture
def client(monkeypatch):
    _Service.ok, _Service.calls = True, []
    monkeypatch.setattr(users, "UserSettingsService", _Service)
    app = FastAPI()
    app.include_router(users.router, prefix="/users")
    app.dependency_overrides[get_current_user] = lambda: {"id": "u1"}
    return TestClient(app)


def _delete(client, token):
    return client.request("DELETE", "/users/me/devices", json={"token": token})


def test_a_good_token_is_registered_and_detached(client):
    r = client.post("/users/me/devices", json={"token": f" {TOKEN} ", "environment": "production"})
    assert (r.status_code, r.json()) == (200, {"registered": True})
    assert (_delete(client, TOKEN).json()) == {"registered": False}
    assert _Service.calls == [("register", TOKEN), ("unregister", TOKEN)]


@pytest.mark.parametrize("token", ["ab", "AB12" * 8, "0" * 400])
def test_any_even_length_hex_up_to_the_ceiling_is_taken(client, token):
    assert client.post("/users/me/devices", json={"token": token}).status_code == 200


@pytest.mark.parametrize("token", [
    "", "   ", "abc", "zz" * 32, "0" * 402, "ab/../cd", "ab?x=1", "ab\ncd", "ａｂ" * 8, None, 12, ["ab"]])
def test_anything_else_is_refused_before_a_write(client, token):
    assert client.post("/users/me/devices", json={"token": token}).status_code == 422
    assert _Service.calls == []


def test_junk_stored_before_the_check_can_still_be_detached(client):
    assert _delete(client, "made-up token").json() == {"registered": False}


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_a_failed_write_is_a_typed_503(client, method):
    _Service.ok = False
    r = client.request(method, "/users/me/devices", json={"token": TOKEN})
    body = r.json()
    assert r.status_code == 503 and body["error_code"] == "NOTIFICATIONS_UNAVAILABLE"
    assert "this device" in body["user_message"] and TOKEN not in r.text


def test_detaching_an_empty_token_is_not_a_retryable_failure(client):
    r = _delete(client, "  ")
    assert (r.status_code, r.json()) == (200, {"registered": True})
