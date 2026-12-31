"""Account reads, hardened (2026-12-21): the profile answer, the credit-row contract, the catalogs.

WHY THIS FILE EXISTS
--------------------
1. **Every `UserResponse` route reports how the account signs in** (finding
   contract:F2-USERRESPONSE-AUTH-METHODS-DROPPED, backend half). Only `GET /users/me` read the
   `account_auth_methods` probe; `PATCH /users/me` and `POST`/`DELETE /users/me/avatar` answered
   `has_password: null, auth_providers: null`. iOS adopts each answer WHOLE
   (`appState.user.profile = updated`), so an Apple/Google-only account that renamed itself or
   changed its photo lost "Set a Password": the row fell back to "Change Password", which asks for
   a password the account has never had, until the next GET /me. All four now return through ONE
   builder, `users._user_response`; the AST guard below keeps a fifth construction from drifting.
2. **The credit row survives a kind it does not know** (test idea 43, iOS half): `kind` stays a
   `String` decoded with a default, and both switches keep their `default:` arm — an enum there
   would turn one new backend kind into a decode failure of the WHOLE statement.
3. **The catalog columns behind the strict iOS decoders stay NOT NULL** (test idea 48):
   `PlanDTO` and `CreditPackDTO` decode those fields with no fallback, and the Pydantic models
   require them, so one NULL would turn the paywall or Buy Credits into an error screen.

Hermetic: fakes only; the Swift and SQL are read as text. Source scans strip comments and are
brace-bound to the declaration they pin (testing.md §3); each checker also runs against an
in-memory mutant below, so a vacuous scan fails here rather than passing quietly.
"""
from __future__ import annotations

import ast
import inspect
import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.api.v1.endpoints import users as users_ep
from app.schemas.user import UpdateAvatarRequest, UpdateProfileRequest, UserResponse
from app.services import avatar_service
from app.services.auth_methods_service import auth_methods_service

_REPO = Path(__file__).resolve().parents[2]
_USERS_PY = Path(inspect.getfile(users_ep))
_CREDIT_SWIFT = _REPO / "frontend" / "ios" / "ios" / "Models" / "CreditHistoryModels.swift"
_SNAPSHOT = _REPO / "backend" / "database" / "schema_snapshot.sql"
_MIGRATIONS = _REPO / "backend" / "database" / "migrations"

_UID = "11111111-2222-4333-8444-555555555555"
_ROW = {
    "id": _UID,
    "email": "apple-only@example.com",
    "display_name": "Old Name",
    "avatar_url": None,
    "tier": "pro",
    "created_at": "2026-01-01T00:00:00+00:00",
    "updated_at": "2026-01-01T00:00:00+00:00",
}
_APPLE_ONLY = {"has_password": False, "providers": ["apple"]}
_STORED = f"https://x.supabase.co/storage/v1/object/{avatar_service.BUCKET}/{_UID}/new.jpg"


# ── fakes ────────────────────────────────────────────────────────────────────


class _UsersQuery:
    def __init__(self, sb):
        self._sb = sb
        self._payload = None

    def update(self, payload):
        self._payload = dict(payload)
        return self

    def eq(self, col, val):
        self._sb.filters.append((col, val))
        return self

    def execute(self):
        if self._payload is not None:
            self._sb.row.update(self._payload)
        return SimpleNamespace(data=[dict(self._sb.row)])


class _Rpc:
    def __init__(self, sb, name, params):
        self._sb, self._name, self._params = sb, name, params

    def execute(self):
        self._sb.rpc_calls.append((self._name, dict(self._params)))
        if self._sb.rpc_raises is not None:
            raise self._sb.rpc_raises
        return SimpleNamespace(data=self._sb.methods)


class _UsersSupabase:
    """The `users` table and the `account_auth_methods` RPC: what the four routes touch."""

    def __init__(self, row=None, methods=None, rpc_raises=None):
        self.row = dict(row or _ROW)
        self.methods = methods
        self.rpc_raises = rpc_raises
        self.rpc_calls: list = []
        self.filters: list = []

    def table(self, name):
        assert name == "users", f"unexpected table {name!r}"
        return _UsersQuery(self)

    def rpc(self, name, params):
        return _Rpc(self, name, params)


@pytest.fixture(autouse=True)
def _cold_probe_cache():
    """`auth_methods_service` is a module singleton with a 60 s memo: every test starts cold, and
    leaves nothing for the next file."""
    auth_methods_service._cache.clear()
    yield
    auth_methods_service._cache.clear()


@pytest.fixture
def no_storage(monkeypatch):
    """Storage is decoration here: the avatar bytes, their upload and their signing are stubbed
    on the module the routes call through (`avatar_service.X`)."""
    async def _store(user_id, jpeg):
        return _STORED

    async def _remove(user_id, url):
        return None

    async def _sign(user_id, url):
        return f"signed:{url}" if url else None

    monkeypatch.setattr(avatar_service, "decode_and_validate", lambda _b64: b"\xff\xd8\xffjpeg")
    monkeypatch.setattr(avatar_service, "store_avatar", _store)
    monkeypatch.setattr(avatar_service, "remove_object", _remove)
    monkeypatch.setattr(avatar_service, "signed_avatar_url", _sign)


async def _call(route: str, sb, user=None):
    user = dict(user or _ROW)
    if route == "GET /me":
        return await users_ep.get_current_user_info(user=user, supabase=sb)
    if route == "PATCH /me":
        return await users_ep.update_profile(
            UpdateProfileRequest(display_name="New Name"), user=user, supabase=sb)
    if route == "POST /me/avatar":
        return await users_ep.upload_my_avatar(
            UpdateAvatarRequest(image_base64="aGVsbG8="), user=user, supabase=sb, _rate=None)
    if route == "DELETE /me/avatar":
        return await users_ep.delete_my_avatar(user=user, supabase=sb, _rate=None)
    raise AssertionError(route)


_ROUTES = ["GET /me", "PATCH /me", "POST /me/avatar", "DELETE /me/avatar"]


# ── 1. the four routes agree on how the account signs in ─────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("route", _ROUTES)
async def test_every_user_response_route_reports_how_the_account_signs_in(route, no_storage):
    """🔴 THE regression, per route on a COLD probe cache (so no route can borrow another's
    answer): an Apple-only account stays `has_password: False` after a rename or a photo edit."""
    sb = _UsersSupabase(methods=dict(_APPLE_ONLY))
    out = await _call(route, sb)
    assert isinstance(out, UserResponse), f"{route} answered {out!r}"
    assert (out.has_password, out.auth_providers) == (False, ["apple"]), route
    assert sb.rpc_calls == [("account_auth_methods", {"p_user_id": _UID})], route


@pytest.mark.asyncio
async def test_the_four_answers_are_identical_on_the_sign_in_fields(no_storage):
    sb = _UsersSupabase(methods={"has_password": True, "providers": ["email", "google"]})
    seen = {}
    for route in _ROUTES:
        body = (await _call(route, sb)).model_dump()
        seen[route] = (body["has_password"], body["auth_providers"])
    assert all(v == (True, ["email", "google"]) for v in seen.values()), seen
    # Memoised: the edit routes cost no extra round trip once GET /me has asked.
    assert len(sb.rpc_calls) == 1, sb.rpc_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["raises", "matches no row"])
@pytest.mark.parametrize("route, said, never", [
    ("DELETE /me/avatar", "remove your photo", "save"), ("POST /me/avatar", "save your photo", "remove")])
async def test_a_failed_photo_change_names_what_failed(no_storage, monkeypatch, route, said, never, failure):
    """2026-12-31: a photo that could not be REMOVED was answered "We couldn't save your photo"."""
    def write(*_a):
        if failure == "raises":
            raise RuntimeError("520")
        return SimpleNamespace(data=[])

    monkeypatch.setattr(users_ep, "_write_avatar_url", write)
    answer = await _call(route, _UsersSupabase(methods=dict(_APPLE_ONLY)))
    body = json.loads(answer.body)
    assert (answer.status_code, body["error_code"]) == (503, "AVATAR_UPLOAD_FAILED")
    assert said in body["user_message"] and never not in body["user_message"]


@pytest.mark.asyncio
async def test_the_edit_still_lands_and_the_fields_carry_the_edit(no_storage):
    """The sign-in fields are added, nothing else changes: PATCH still answers the new name,
    POST the new (signed) picture, DELETE no picture."""
    sb = _UsersSupabase(methods=dict(_APPLE_ONLY))
    patched = await _call("PATCH /me", sb)
    assert patched.display_name == "New Name" and patched.id == _UID
    uploaded = await _call("POST /me/avatar", sb)
    assert uploaded.avatar_url == f"signed:{_STORED}"
    removed = await _call("DELETE /me/avatar", sb, user={**_ROW, "avatar_url": _STORED})
    assert removed.avatar_url is None


@pytest.mark.asyncio
@pytest.mark.parametrize("route", _ROUTES)
@pytest.mark.parametrize("failure", ["rpc-raises", "rpc-null", "rpc-garbage"])
async def test_an_unknown_answer_is_none_never_false_and_never_fails_the_edit(
    route, failure, no_storage,
):
    """FAIL-OPEN. A probe error, an account the RPC cannot see (SQL NULL) or a shape it does
    not understand is UNKNOWN: both fields None (iOS keeps the classic row), never `False`
    (which would offer "Set a Password" to someone who has one), and the edit is still served."""
    sb = {
        "rpc-raises": _UsersSupabase(rpc_raises=RuntimeError("PostgREST is down")),
        "rpc-null": _UsersSupabase(methods=None),
        "rpc-garbage": _UsersSupabase(methods={"has_password": "yes", "providers": "apple"}),
    }[failure]
    out = await _call(route, sb)
    assert isinstance(out, UserResponse), f"{route}/{failure}: {out!r}"
    assert out.has_password is None and out.auth_providers is None, (route, failure)


@pytest.mark.asyncio
async def test_a_probe_that_raises_despite_its_contract_never_500s_a_landed_edit(
    monkeypatch, no_storage, caplog,
):
    """`auth_methods_service.get` promises never to raise; the builder does not rely on it. On
    PATCH the name is already WRITTEN, so a 500 here would tell the user it failed."""
    async def _boom(*_a, **_k):
        raise RuntimeError("probe bug")

    monkeypatch.setattr(auth_methods_service, "get", _boom)
    sb = _UsersSupabase(methods=dict(_APPLE_ONLY))
    with caplog.at_level(logging.WARNING, logger=users_ep.logger.name):
        out = await _call("PATCH /me", sb)
    assert isinstance(out, UserResponse) and out.display_name == "New Name"
    assert out.has_password is None and out.auth_providers is None
    warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any(_UID in m and "RuntimeError" in m for m in warned), warned


@pytest.mark.asyncio
async def test_the_probe_is_keyed_on_the_callers_verified_id_not_a_rows(no_storage):
    """The update is scoped `.eq("id", caller)`, so the row IS the caller's — but the sign-in
    methods of an account are never looked up by an id read back from a row."""
    sb = _UsersSupabase(row={**_ROW, "id": "row-says-someone-else"}, methods=dict(_APPLE_ONLY))
    await _call("PATCH /me", sb)
    assert sb.rpc_calls == [("account_auth_methods", {"p_user_id": _UID})]


def test_over_the_wire_the_patch_body_carries_the_sign_in_fields(monkeypatch, no_storage):
    """The JSON iOS decodes, not just the model: `"has_password": false` survives serialization."""
    from fastapi.testclient import TestClient

    from app.database import get_supabase
    from app.dependencies import get_current_user
    from app.main import app

    sb = _UsersSupabase(methods=dict(_APPLE_ONLY))
    app.dependency_overrides[get_current_user] = lambda: dict(_ROW)
    app.dependency_overrides[get_supabase] = lambda: sb
    try:
        resp = TestClient(app).patch("/api/v1/users/me", json={"display_name": "Wire Name"})
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_supabase, None)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["display_name"] == "Wire Name"
    assert body["has_password"] is False and body["auth_providers"] == ["apple"]


# ── 1b. the anti-drift guard: ONE construction, inside the builder ───────────


def _callee(node: ast.AST) -> str:
    func = getattr(node, "func", None)
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _awaited_callees(fn: ast.AST) -> set:
    return {_callee(n.value) for n in ast.walk(fn)
            if isinstance(n, ast.Await) and isinstance(n.value, ast.Call)}


def _user_response_routes(tree: ast.Module) -> dict:
    routes = {}
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        for deco in fn.decorator_list:
            if isinstance(deco, ast.Call) and any(
                kw.arg == "response_model" and isinstance(kw.value, ast.Name)
                and kw.value.id == "UserResponse" for kw in deco.keywords
            ):
                routes[fn.name] = fn
    return routes


def _builder_problems(src: str) -> list:
    """Every reason `src` (users.py) could answer a `UserResponse` without the sign-in fields."""
    tree = ast.parse(src)
    problems = []
    constructions = [n for n in ast.walk(tree)
                     if isinstance(n, ast.Call) and _callee(n) == "UserResponse"]
    builder = next((fn for fn in ast.walk(tree)
                    if isinstance(fn, ast.AsyncFunctionDef) and fn.name == "_user_response"), None)
    if builder is None:
        return ["no `async def _user_response` builder"]
    inside = set(map(id, ast.walk(builder)))
    stray = [c.lineno for c in constructions if id(c) not in inside]
    if stray:
        problems.append(f"UserResponse(...) built outside the builder at line(s) {stray}")
    if len(constructions) != 1:
        problems.append(f"{len(constructions)} UserResponse(...) constructions, expected exactly 1")
    for c in constructions:
        missing = {"has_password", "auth_providers"} - {kw.arg for kw in c.keywords}
        if missing:
            problems.append(f"line {c.lineno}: UserResponse(...) does not pass {sorted(missing)}")
    routes = _user_response_routes(tree)
    expected = {"get_current_user_info", "update_profile", "upload_my_avatar", "delete_my_avatar"}
    if not expected <= set(routes):
        problems.append(f"routes with response_model=UserResponse lost: {expected - set(routes)}")
    avatar = next((fn for fn in ast.walk(tree)
                   if isinstance(fn, ast.AsyncFunctionDef) and fn.name == "_avatar_response"), None)
    builders = {"_user_response"}
    if avatar is not None and "_user_response" in _awaited_callees(avatar):
        builders.add("_avatar_response")
    for name, fn in routes.items():
        if not (_awaited_callees(fn) & builders):
            problems.append(f"route {name} does not return through {sorted(builders)}")
    return problems


def test_one_builder_constructs_every_user_response():
    problems = _builder_problems(_USERS_PY.read_text(encoding="utf-8"))
    assert not problems, "\n".join(problems)


def test_the_builder_guard_is_not_vacuous():
    """In-memory mutants of the real file: each must be caught."""
    src = _USERS_PY.read_text(encoding="utf-8")
    direct = re.sub(r"return await _user_response\(\s*supabase, user\[\"id\"\],\s*profile_id=updated",
                    'return UserResponse(\n        id=updated', src, count=1)
    assert direct != src, "mutant 1 did not apply — the PATCH route changed shape; update the guard"
    assert _builder_problems(direct), "a direct UserResponse(...) in PATCH /me was not caught"
    no_kw = src.replace("        has_password=methods.get(\"has_password\") if methods else None,\n",
                        "", 1)
    assert no_kw != src, "mutant 2 did not apply"
    assert _builder_problems(no_kw), "the builder dropping has_password was not caught"


# ── 2. the credit row tolerates a kind it does not know (idea 43, iOS half) ──


def _strip_swift_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for raw in src.splitlines():
        if raw.strip().startswith("//"):
            continue
        out.append(re.sub(r"\s//.*$", "", raw))
    return "\n".join(out)


def _braced(code: str, header_regex: str) -> str:
    m = re.search(header_regex, code)
    assert m, f"{header_regex!r} not found — this guard is stale"
    start = code.index("{", m.start())
    depth = 0
    for i in range(start, len(code)):
        depth += {"{": 1, "}": -1}.get(code[i], 0)
        if depth == 0:
            return code[start:i + 1]
    raise AssertionError(f"unbalanced braces after {header_regex!r}")


def _kind_problems(swift: str) -> list:
    code = _strip_swift_comments(swift)
    dto = _braced(code, r"struct\s+CreditTransactionDTO\b")
    problems = []
    if not re.search(r"\blet\s+kind\s*:\s*String\b", dto):
        problems.append("`kind` is no longer a String — an unknown kind would fail the page")
    if not re.search(r'\bkind\s*=\s*try\s+c\.decodeIfPresent\(String\.self,\s*forKey:\s*\.kind\)'
                     r'\s*\?\?\s*"other"', dto):
        problems.append("`kind` is not decoded leniently (decodeIfPresent(String) ?? \"other\")")
    for prop in ("iconName", "iconColor"):
        body = _braced(dto, rf"\bvar\s+{prop}\s*:\s*\w+\s*\{{")
        if not re.search(r"\bswitch\s+kind\b", body):
            problems.append(f"`{prop}` no longer switches on kind")
        if not re.search(r"\bdefault\s*:", body):
            problems.append(f"`{prop}` has no `default:` arm for a kind it does not know")
    return problems


def test_the_ios_credit_row_tolerates_a_kind_it_does_not_know():
    problems = _kind_problems(_CREDIT_SWIFT.read_text(encoding="utf-8"))
    assert not problems, "\n".join(problems)


def test_the_kind_guard_is_not_vacuous():
    swift = _CREDIT_SWIFT.read_text(encoding="utf-8")
    mutants = {
        "enum kind": swift.replace("    let kind: String\n", "    let kind: CreditKind\n", 1),
        "strict decode": re.sub(r'kind = try c\.decodeIfPresent\(String\.self, forKey: \.kind\)'
                                r' \?\? "other"', "kind = try c.decode(String.self, forKey: .kind)",
                                swift, count=1),
        "no default in iconName": swift.replace(
            '        default:         return "circle.dashed"\n', "", 1),
        # The arm survives only in a comment: the scan must not be fooled by prose.
        "default only in a comment": swift.replace(
            "        default:                            return AppColors.textSecondary\n",
            "        // default: return AppColors.textSecondary\n", 1),
    }
    for name, mutant in mutants.items():
        assert mutant != swift, f"mutant {name!r} did not apply — update the guard"
        assert _kind_problems(mutant), f"mutant {name!r} was not caught"


# ── 3. catalog columns behind the strict iOS decoders stay NOT NULL (idea 48) ──

#: column → why it must never be NULL. `PlanDTO` decodes tier / display_name / monthly_credits /
#: price_cents (and the server-built price_label) with no fallback; `CreditPackDTO` is a
#: synthesized `Codable`, so every field is strict. The Pydantic models require them too, so
#: one NULL is a 500 on the WHOLE catalog — the paywall or Buy Credits as an error screen.
_STRICT_COLUMNS = {
    "plan_credits": ("tier", "display_name", "monthly_credits", "price_cents"),
    "credit_packs": ("product_id", "display_name", "credits", "price_cents", "sort_order"),
}


def _nullable_catalog_columns(snapshot: str) -> list:
    problems = []
    for table, columns in _STRICT_COLUMNS.items():
        m = re.search(rf"CREATE TABLE public\.{table} \((.*?)\n\);", snapshot, flags=re.S)
        if not m:
            problems.append(f"{table}: CREATE TABLE not found in the snapshot")
            continue
        defs = {}
        for line in m.group(1).splitlines():
            parts = line.strip().split()
            if parts and parts[0].upper() != "CONSTRAINT":
                defs[parts[0]] = line
        for col in columns:
            if col not in defs:
                problems.append(f"{table}.{col}: column missing")
            elif "NOT NULL" not in defs[col]:
                problems.append(f"{table}.{col}: nullable")
    return problems


def test_catalog_columns_behind_strict_decoders_are_not_null_in_the_snapshot():
    problems = _nullable_catalog_columns(_SNAPSHOT.read_text(encoding="utf-8"))
    assert not problems, "\n".join(problems)


def test_no_migration_drops_not_null_on_a_catalog_column():
    offenders = []
    for path in sorted(_MIGRATIONS.glob("*.sql")):
        sql = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))
        for stmt in sql.split(";"):
            if re.search(r"\b(plan_credits|credit_packs)\b", stmt) and re.search(
                    r"DROP\s+NOT\s+NULL", stmt, flags=re.I):
                offenders.append(f"{path.name}: {' '.join(stmt.split())[:160]}")
    assert not offenders, "\n".join(offenders)


def test_the_not_null_guard_is_not_vacuous():
    snapshot = _SNAPSHOT.read_text(encoding="utf-8")
    mutant = snapshot.replace("    price_cents integer DEFAULT 0 NOT NULL,\n    display_name text NOT NULL,\n"
                              "    sort_order integer DEFAULT 0 NOT NULL,",
                              "    price_cents integer DEFAULT 0 NOT NULL,\n    display_name text NOT NULL,\n"
                              "    sort_order integer DEFAULT 0,", 1)
    assert mutant != snapshot, "mutant did not apply — the credit_packs DDL changed; update the guard"
    assert _nullable_catalog_columns(mutant) == ["credit_packs.sort_order: nullable"]
