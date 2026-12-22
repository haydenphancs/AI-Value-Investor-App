"""The forced update (owner, 2026-12-19): `MIN_SUPPORTED_APP_VERSION` locks out older app versions.

What must hold: off by default; fails OPEN on anything unreadable; an outdated app still keeps its
session, finishes a charged purchase, signs out and deletes its account; the refusal is a 403 (a 401
signs 1.0-1.04 out, and their chat stream drops a 426's body); and the app half really is wired up.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from app.config import Settings, settings
from app.core import app_version_gate as gate

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_API = "/api/v1"


@pytest.fixture
def client():
    reached = []

    async def ok(request):
        reached.append((request.method, request.url.path))
        return JSONResponse({"ok": True})

    async def stream(request):
        async def chunks():
            yield b"data: a\n\n"
            yield b"data: b\n\n"
        return StreamingResponse(chunks(), media_type="text/event-stream")

    inner = Starlette(routes=[
        Route("/api/v1/widget/stream", stream),
        Route("/{path:path}", ok, methods=["GET", "POST", "PUT", "PATCH", "DELETE"]),
    ])
    test_client = TestClient(gate.AppVersionGateMiddleware(inner))
    test_client.reached = reached
    return test_client


def _set(monkeypatch, value):
    monkeypatch.setattr(settings, "MIN_SUPPORTED_APP_VERSION", value)
    monkeypatch.setattr(gate, "_reported_bad_value", None)


def _get(client, path=f"{_API}/home/dashboard", version="1.04", method="GET"):
    headers = {} if version is None else {"X-App-Version": version}
    return client.request(method, path, headers=headers)


def test_the_gate_ships_off(client, monkeypatch):
    assert Settings.model_fields["MIN_SUPPORTED_APP_VERSION"].default == ""
    for blank in ("", "   "):
        _set(monkeypatch, blank)
        response = _get(client, version="1.0")
        assert response.status_code == 200
        assert gate.MIN_VERSION_HEADER not in response.headers


@pytest.mark.parametrize(
    "version", ["1.0", "1.01", "1.02", "1.03", "1.04", "1.4", "1", "0.9", "1.1", "1.4.9"]
)
def test_an_older_app_is_refused_before_the_route_runs(client, monkeypatch, version):
    _set(monkeypatch, "1.05")
    response = _get(client, version=version, method="POST", path=f"{_API}/research/generate")
    assert response.status_code == 403
    assert response.headers[gate.MIN_VERSION_HEADER] == "1.05"
    body = response.json()
    assert body["error_code"] == "APP_UPDATE_REQUIRED"
    assert "App Store" in body["user_message"]
    # 1.0-1.04 draw it as plain text: the steps, never a link that cannot be tapped.
    assert "tap Update" in body["user_message"]
    assert "http" not in body["user_message"] and "itms" not in body["user_message"]
    assert body["details"] == {"minimum_version": "1.05"}
    assert set(body) == {"error_code", "message", "user_message", "action", "details"}
    assert client.reached == []  # nothing ran, so nothing was charged


@pytest.mark.parametrize("version", ["1.05", "1.5", "1.05.1", "1.06", "1.10", "2.0"])
def test_the_minimum_and_newer_pass_untouched(client, monkeypatch, version):
    _set(monkeypatch, "1.05")
    response = _get(client, version=version)
    assert response.status_code == 200
    assert gate.MIN_VERSION_HEADER not in response.headers


@pytest.mark.parametrize(
    "version", [None, "", "abc", "1.0 (10)", "v1", "1.2.3.4", "-1", "1." + "0" * 40]
)
def test_a_caller_with_no_readable_version_is_never_old(client, monkeypatch, version):
    _set(monkeypatch, "1.05")
    assert _get(client, version=version).status_code == 200


@pytest.mark.parametrize("bad", ["latest", "v1.05", "1.05 (19)", "1,05", "1.2.3.4"])
def test_an_unreadable_minimum_is_off_and_logged_once(client, monkeypatch, caplog, bad):
    _set(monkeypatch, bad)
    with caplog.at_level(logging.ERROR, logger=gate.__name__):
        assert _get(client, version="1.0").status_code == 200
        assert _get(client, version="1.0").status_code == 200
    assert len([r for r in caplog.records if "update gate is OFF" in r.getMessage()]) == 1


def test_a_padded_minimum_is_trimmed_in_the_header(client, monkeypatch):
    _set(monkeypatch, " 1.05 ")
    assert _get(client).headers[gate.MIN_VERSION_HEADER] == "1.05"


@pytest.mark.parametrize("method,path", [
    ("POST", "auth/refresh"), ("POST", "auth/logout"), ("POST", "auth/sign-out-all"),
    ("POST", "auth/reauthenticate"), ("POST", "billing/verify"), ("POST", "users/me/claim-guest-data"),
    ("GET", "users/me"), ("DELETE", "users/me"), ("POST", "events"), ("POST", "users/me/devices"),
    ("GET", "widget/holdings-mover"), ("POST", "widget/holdings-grant/revoke"),
])
def test_an_old_app_can_still_leave_and_finish_a_purchase(client, monkeypatch, method, path):
    _set(monkeypatch, "1.05")
    response = _get(client, path=f"{_API}/{path}", method=method)
    assert response.status_code == 200
    assert response.headers[gate.MIN_VERSION_HEADER] == "1.05"  # still told to update


@pytest.mark.parametrize("method,path", [
    ("PATCH", "users/me"), ("GET", "users/me/credits"), ("POST", "auth/login"),
    ("POST", "auth/forgot-password"),
    ("POST", "auth/oauth"), ("GET", "widgetry"), ("GET", "events"), ("GET", "billing/plans"),
    ("POST", "billing/verify/x"),
])
def test_the_exemptions_do_not_leak(client, monkeypatch, method, path):
    _set(monkeypatch, "1.05")
    assert _get(client, path=f"{_API}/{path}", method=method).status_code == 403


@pytest.mark.parametrize(
    "path", ["/health/live", "/health", "/privacy", "/", "/go/x", "/auth/confirm"]
)
def test_root_routes_only_carry_the_signal(client, monkeypatch, path):
    _set(monkeypatch, "1.05")
    response = _get(client, path=path)
    assert response.status_code == 200
    assert response.headers[gate.MIN_VERSION_HEADER] == "1.05"


def test_a_stream_passes_through_whole(client, monkeypatch):
    _set(monkeypatch, "1.05")
    assert _get(client, path=f"{_API}/widget/stream").text == "data: a\n\ndata: b\n\n"


def test_every_exempt_route_exists_in_the_real_app():
    """A renamed route would silently lose its exemption (and lock old apps out of deletion)."""
    from app.main import app

    real = {(m, r.path) for r in app.routes for m in (getattr(r, "methods", None) or ())}
    for method, path in gate._EXEMPT:
        assert (method, f"{_API}/{path}") in real, (method, path)


def test_the_real_app_refuses_and_flags_the_probe(monkeypatch):
    from app.main import app

    _set(monkeypatch, "1.05")
    real = TestClient(app)  # no `with`: the lifespan (background loops) must not start
    refused = real.get(f"{_API}/home/dashboard", headers={"X-App-Version": "1.04"})
    assert refused.status_code == 403
    assert refused.json()["error_code"] == "APP_UPDATE_REQUIRED"
    assert refused.headers["X-Content-Type-Options"] == "nosniff"
    assert "X-Request-ID" in refused.headers
    probe = real.get("/health/live", headers={"X-App-Version": "1.04"})
    assert probe.status_code == 200 and probe.headers[gate.MIN_VERSION_HEADER] == "1.05"
    # A current app reaches the ordinary auth gate.
    current = real.get(f"{_API}/home/dashboard", headers={"X-App-Version": "1.05"})
    assert current.status_code == 401


# ── the app half (source scans: there is no XCTest target) ────────────────────

def _swift(relative: str) -> str:
    source = (_IOS / relative).read_text(encoding="utf-8")
    return "\n".join(line for line in source.splitlines() if not line.strip().startswith("//"))


def _block(source: str, opening: str) -> str:
    start = source.index(opening)
    depth = 0
    for i in range(source.index("{", start), len(source)):
        depth += {"{": 1, "}": -1}.get(source[i], 0)
        if depth == 0:
            return source[start:i + 1]
    raise AssertionError(f"unbalanced: {opening}")


def test_the_app_reads_the_same_header_on_every_response():
    gate_swift = _swift("Core/Services/AppUpdateGate.swift")
    assert f'minimumVersionHeader = "{gate.MIN_VERSION_HEADER}"' in gate_swift
    api = _swift("Core/Services/APIClient.swift")
    for function in ("private func validateResponse(", "private func openStreamOnce("):
        assert "Self.noteMinimumVersion(" in _block(api, function), function
    probe = _block(api, "func checkMinimumVersion()")
    assert '"health/live"' in probe and '"X-App-Version"' in probe
    assert re.search(
        r"if required \{\s*AppUpdateGate\.shared\.require\(\)\s*\} else \{\s*"
        r"AppUpdateGate\.shared\.clear\(\)\s*\}", probe)


def test_the_app_compares_the_right_way_round():
    """Swapped operands would block every CURRENT app and no old one."""
    rule = _block(_swift("Core/Services/AppUpdateGate.swift"), "static func isUpdateRequired(")
    assert "else { return false }" in rule  # unreadable never blocks
    assert "return current.lexicographicallyPrecedes(minimum)" in rule


def test_a_dead_scene_does_not_leave_the_app_uncovered_and_the_lock_stays_quiet():
    gate_swift = _swift("Core/Services/AppUpdateGate.swift")
    assert "guard !isCovering else { return }" in _block(gate_swift, "func require()")
    assert "connectedScenes.contains" in _block(gate_swift, "var isCovering")
    assert "!AppUpdateGate.shared.isCovering" in _block(
        _swift("Views/Screens/AppLockView.swift"), "private func promptIfOwed() async")


def test_the_probe_runs_once_per_foreground():
    app = _swift("iosApp.swift")
    assert app.count("checkMinimumVersion()") == 1
    active = app[app.index("UIApplication.didBecomeActiveNotification"):
                 app.index("UIApplication.didEnterBackgroundNotification")]
    assert active.index("ServerEnvironmentManager.shared.resolve()") < active.index(
        "checkMinimumVersion()")


def test_the_screen_is_a_window_above_the_lock_and_leads_to_the_store():
    require = _block(_swift("Core/Services/AppUpdateGate.swift"), "func require()")
    assert "UIWindow(windowScene:" in require and ".alert + 2" in require
    assert "AppUpdateRequiredView()" in require
    assert ".alert + 1" in _swift("Core/Services/AppLockManager.swift")
    view = _swift("Views/Screens/AppUpdateRequiredView.swift")
    assert "AppInfo.appStoreURL" in view and "AppUpdateGate.shared" not in view


def test_the_app_maps_the_code():
    mapping = _swift("Core/Utilities/AppError.swift")
    assert re.search(
        r'if code == "APP_UPDATE_REQUIRED" \{\s*return \.appUpdateRequired\(', mapping)
