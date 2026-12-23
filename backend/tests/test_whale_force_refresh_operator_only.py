"""Whale force_refresh is an OPERATOR lever (entitlements SEC-1, 2026-12-21).

`GET /whales/{id}/profile?force_refresh=true` deletes the whale's `whale_profile_cache` row
and EVERY `whale_filing_snapshots` row, then runs a full FMP rebuild that skips the
`_whale_profile_inflight` coalescing (a politician rebuild is ~30 FMP page calls). Its guard
was `force_refresh and is_guest`, and since the account-only wall every identity wrapper
stamps `is_guest: False` on every signed-in account. So ANY account, Free included, could loop
it over the roster: wipe every whale's stored rows and drain the shared FMP quota, after which
the fallback had nothing left to serve and paying users got empty profiles.

Only an operator may pull it now: `users.is_admin is True`, or an `X-Admin-Token` header equal
to `settings.ADMIN_TOKEN` (the semantics of `admin._authorize_admin`). A plain account's flag
is IGNORED, not refused (no 403, no new error code): it takes the normal Tier-1 / Tier-2 /
in-flight path, so a loop costs at most one build per whale.

Four layers, each through the real code:
  1. `whales._is_operator` agrees with `admin._authorize_admin` on every input;
  2. the service: a plain account's flag deletes nothing, is served from Tier 1 / Tier 2 and
     coalesces with a concurrent same-whale build; an operator still busts and rebuilds;
  3. the route function, fed by the REAL `get_watchlist_identity` over a `users` row;
  4. HTTP through a mini app: the `X-Admin-Token` alias and the query flag really parse, and
     a junk header byte is a 200, not a 500.

Hermetic: a recording fake Supabase and a stubbed build. No FMP, no network.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import logging
import textwrap
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from app.api.v1.endpoints import admin
from app.api.v1.endpoints import whales as ep
from app.config import settings
from app.dependencies import GUEST_USER_ID, get_current_user, get_watchlist_identity
from app.schemas.whale import WhaleBehaviorSummaryResponse, WhaleProfileResponse
from app.services import whale_service as ws
from app.services.whale_service import WhaleService

WHALE = "11111111-1111-4111-8111-111111111111"
_TOKEN = "s3cret-maintenance-token"
_DESTRUCTIVE = {("whale_profile_cache", "delete"), ("whale_filing_snapshots", "delete")}


# ── fakes ────────────────────────────────────────────────────────────────────


class _Query:
    """One PostgREST builder. Records (table, op) on execute; a select answers the table's
    seeded rows, a write answers nothing."""

    def __init__(self, db: "_DB", table: str):
        self.db, self.table, self.op = db, table, "select"

    def delete(self):
        self.op = "delete"
        return self

    def upsert(self, *_a, **_k):
        self.op = "upsert"
        return self

    def __getattr__(self, _name):          # select / eq / order / limit chain to self
        return lambda *_a, **_k: self

    def execute(self):
        self.db.calls.append((self.table, self.op))
        rows = self.db.rows.get(self.table, []) if self.op == "select" else []
        return SimpleNamespace(data=list(rows))


class _DB:
    def __init__(self, **rows):
        self.rows = rows
        self.calls: list = []

    def table(self, name):
        return _Query(self, name)

    def destructive(self):
        return [c for c in self.calls if c in _DESTRUCTIVE]


def _profile(name: str) -> WhaleProfileResponse:
    return WhaleProfileResponse(
        id=WHALE, name=name, title="Fund", description="A fund.",
        behavior_summary=WhaleBehaviorSummaryResponse(
            action="Accumulating", primary_focus="Technology",
            secondary_action="Trimming", secondary_focus="Financials",
        ),
    )


def _fresh_tier2_row(name: str) -> dict:
    return {
        "profile_json": {
            **_profile(name).model_dump(), ws._PROFILE_SHAPE_KEY: ws.WHALE_PROFILE_SHAPE,
        },
        "cached_at": datetime.now(timezone.utc).isoformat(),
    }


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    ws._whale_profile_cache.clear()
    ws._whale_profile_inflight.clear()
    # The route builds `WhaleService()`, whose __init__ asks for the FMP client. Nothing
    # here may construct one: the build is stubbed below.
    monkeypatch.setattr(ws, "get_fmp_client", lambda: None)
    yield
    ws._whale_profile_cache.clear()
    ws._whale_profile_inflight.clear()


@pytest.fixture
def builds(monkeypatch):
    """Stub the expensive FMP build and count it. The sleep holds a build open so that a
    concurrent caller finds it in flight (the coalescing under test)."""
    calls: list = []

    async def _build(self, whale_id, user_id=None):
        calls.append(whale_id)
        self._last_build_degraded = False
        await asyncio.sleep(0.2)
        return _profile("Rebuilt Fund")

    monkeypatch.setattr(WhaleService, "_build_whale_profile", _build)
    return calls


def _use(monkeypatch, db: _DB) -> _DB:
    monkeypatch.setattr(ws, "get_supabase", lambda: db)
    return db


def _svc() -> WhaleService:
    return WhaleService.__new__(WhaleService)      # no FMP client: the build is stubbed


# ── 1. The predicate: `_authorize_admin`'s semantics, as a bool ──────────────


_USERS = [
    None,
    {},
    {"id": "u1", "tier": "free"},                   # a row written before migration 113
    {"id": "u1", "is_admin": True},
    *({"id": "u1", "is_admin": v} for v in (False, None, "false", "true", "True", 0, 1, "", "yes")),
    {"id": GUEST_USER_ID, "email": "guest@local", "tier": "free"},
    {"id": "u1", "email": "admin@caydexinvest.com", "is_admin": False},   # an address is not a credential
    {"id": "u1", "is_guest": True, "is_admin": True},
]
_HEADERS = [
    None, "", " ", _TOKEN, f" {_TOKEN}", f"{_TOKEN} ", _TOKEN.upper(), _TOKEN[:-1],
    f"{_TOKEN}x", "wrong", "tökén", "日本語", "\x80\x81", "ab\ud800c",
]
_SERVER_TOKENS = [None, "", _TOKEN, "tökén-sécret", "abc"]


def _admin_allows(user, header) -> bool:
    try:
        admin._authorize_admin(user, header)
    except HTTPException:
        return False
    return True


def test_is_operator_agrees_with_authorize_admin_on_every_input(monkeypatch):
    """The decision was "reuse `_authorize_admin`'s semantics", so pin the two EQUAL: same
    inputs, same verdict, across the strict-boolean, bytes-compare, surrogate and
    unset-token edges. A drift on either side fails here with every disagreement listed."""
    disagreements = []
    for server in _SERVER_TOKENS:
        monkeypatch.setattr(settings, "ADMIN_TOKEN", server)
        for user in _USERS:
            for header in _HEADERS:
                want = _admin_allows(user, header)
                got = ep._is_operator(user, header)
                if got is not want:
                    disagreements.append((server, user, header, want, got))
    assert not disagreements, "\n".join(map(repr, disagreements))


@pytest.mark.parametrize("value", [False, None, "true", "True", 1, "yes"])
def test_only_a_real_boolean_true_is_an_operator(monkeypatch, value):
    """`is True`, not truthiness: a JSON round trip can deliver the string "true", and a
    NULL column must not read as permission."""
    monkeypatch.setattr(settings, "ADMIN_TOKEN", None)
    assert ep._is_operator({"id": "u1", "is_admin": value}, None) is False


def test_the_admin_flag_is_an_operator(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_TOKEN", None)
    assert ep._is_operator({"id": "u1", "is_admin": True}, None) is True


def test_a_matching_token_is_an_operator_without_the_flag(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_TOKEN", _TOKEN)
    assert ep._is_operator({"id": "u1", "is_admin": False}, _TOKEN) is True


@pytest.mark.parametrize("server, header", [(None, None), (None, ""), ("", ""), ("", None)])
def test_an_unset_server_token_never_matches(monkeypatch, server, header):
    monkeypatch.setattr(settings, "ADMIN_TOKEN", server)
    assert ep._is_operator({"id": "u1"}, header) is False


@pytest.mark.parametrize("header", ["tökén", "日本語", "\x80\x81", "ÿ" * 64])
def test_a_junk_header_is_not_an_operator_and_does_not_raise(monkeypatch, header):
    """Starlette decodes headers as latin-1, and `secrets.compare_digest` raises TypeError
    on a non-ASCII `str`: the compare must run on bytes."""
    monkeypatch.setattr(settings, "ADMIN_TOKEN", _TOKEN)
    assert ep._is_operator({"id": "u1"}, header) is False


def test_the_header_marker_object_is_not_a_token(monkeypatch):
    """Called directly, a route whose default is `Header(...)` (not `Annotated`) hands the
    predicate FastAPI's marker object instead of None. It must read as "no token"."""
    monkeypatch.setattr(settings, "ADMIN_TOKEN", _TOKEN)
    assert ep._is_operator({"id": "u1"}, Header(default=None)) is False


def test_the_predicate_never_reads_an_email():
    """An email claim is not a credential (`admin._authorize_admin`'s docstring;
    `tests/test_admin_authorization.py` guards admin.py the same way). AST-bounded to
    `_is_operator` with its docstring dropped, so the prose cannot trip or satisfy it."""
    fn = ast.parse(textwrap.dedent(inspect.getsource(ep._is_operator))).body[0]
    body = fn.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    seen = set()
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                seen.add(node.value.lower())
            elif isinstance(node, ast.Attribute):
                seen.add(node.attr.lower())
            elif isinstance(node, ast.Name):
                seen.add(node.id.lower())
    assert "is_admin" in seen, "anti-vacuity: the scan must see the flag the predicate reads"
    assert not [t for t in seen if "email" in t or "@" in t], sorted(seen)


# ── 2. The service: ignored means the normal cached path ─────────────────────


def test_plain_account_force_refresh_is_served_from_tier1(monkeypatch, builds):
    db = _use(monkeypatch, _DB())
    ws._cache_set(ws._whale_profile_cache, f"profile:{WHALE}", _profile("Cached Fund"))

    got = asyncio.run(_svc().get_whale_profile(
        WHALE, user_id="u-free", force_refresh=True, tier="free", is_guest=False,
    ))

    assert got.name == "Cached Fund"
    assert db.destructive() == [] and builds == []


def test_plain_account_force_refresh_is_served_from_tier2(monkeypatch, builds):
    db = _use(monkeypatch, _DB(whale_profile_cache=[_fresh_tier2_row("Stored Fund")]))

    got = asyncio.run(_svc().get_whale_profile(
        WHALE, user_id="u-free", force_refresh=True, tier="free", is_guest=False,
    ))

    assert got.name == "Stored Fund"
    assert db.destructive() == [] and builds == []


def test_plain_force_refresh_coalesces_with_a_concurrent_same_whale_build(monkeypatch, builds):
    """Two accounts racing `?force_refresh=true` and a third opening the profile normally
    make ONE build between them, not one each, and leave the stored snapshots alone."""
    db = _use(monkeypatch, _DB())

    async def race():
        return await asyncio.gather(
            _svc().get_whale_profile(
                WHALE, user_id="u-a", force_refresh=True, tier="free", is_guest=False,
            ),
            _svc().get_whale_profile(
                WHALE, user_id="u-b", force_refresh=True, tier="free", is_guest=False,
            ),
            _svc().get_whale_profile(WHALE, user_id="u-c", tier="free", is_guest=False),
        )

    results = asyncio.run(race())

    assert [r.name for r in results] == ["Rebuilt Fund"] * 3
    assert builds == [WHALE], f"expected ONE coalesced build, got {len(builds)}"
    assert db.destructive() == []


def test_operator_force_refresh_still_busts_and_rebuilds(monkeypatch, builds):
    """The positive control: the lever still works for an operator, past a warm Tier 1 and a
    fresh Tier 2 that would otherwise answer."""
    db = _use(monkeypatch, _DB(whale_profile_cache=[_fresh_tier2_row("Stored Fund")]))
    ws._cache_set(ws._whale_profile_cache, f"profile:{WHALE}", _profile("Cached Fund"))

    got = asyncio.run(_svc().get_whale_profile(
        WHALE, user_id="u-admin", force_refresh=True, tier="pro",
        is_guest=False, is_operator=True,
    ))

    assert got.name == "Rebuilt Fund"
    assert set(db.destructive()) == _DESTRUCTIVE
    assert builds == [WHALE]


def test_both_log_lines_name_the_caller(monkeypatch, builds, caplog):
    """Abuse must be attributable from the logs alone: the ignored attempt and the operator's
    real refresh both carry the user id and the whale id."""
    _use(monkeypatch, _DB())
    with caplog.at_level(logging.INFO, logger=ws.logger.name):
        asyncio.run(_svc().get_whale_profile(
            WHALE, user_id="u-free-77", force_refresh=True, tier="free", is_guest=False,
        ))
        asyncio.run(_svc().get_whale_profile(
            WHALE, user_id="u-admin-9", force_refresh=True, tier="free",
            is_guest=False, is_operator=True,
        ))
    ignored = [
        r.getMessage() for r in caplog.records
        if r.levelno == logging.WARNING and "Ignoring force_refresh" in r.getMessage()
    ]
    forced = [r.getMessage() for r in caplog.records if "Force refresh requested" in r.getMessage()]
    assert len(ignored) == 1 and "u-free-77" in ignored[0] and WHALE in ignored[0], ignored
    assert len(forced) == 1 and "u-admin-9" in forced[0] and WHALE in forced[0], forced


# ── 3. The route function, fed by the REAL identity wrapper ──────────────────


def _identity(row: dict) -> dict:
    """The dict the route really receives: the real wrapper over a `users` row."""
    return asyncio.run(get_watchlist_identity(user=row))


_PLAIN_ROWS = [
    {"id": "u-free", "tier": "free"},                       # written before migration 113
    {"id": "u-free", "tier": "free", "is_admin": False},
    {"id": "u-pro", "tier": "pro", "is_admin": None},
    {"id": "u-max", "tier": "max", "is_admin": "true"},     # a string is not permission
]


@pytest.mark.parametrize("row", _PLAIN_ROWS)
def test_route_ignores_a_plain_accounts_force_refresh(monkeypatch, builds, row):
    """The finding's own loop: a signed-in account hammering `?force_refresh=true` gets the
    cached profile (one build, then Tier 1) and deletes nothing."""
    db = _use(monkeypatch, _DB())
    monkeypatch.setattr(settings, "ADMIN_TOKEN", _TOKEN)
    user = _identity(row)
    assert user["is_guest"] is False, "premise: the wall makes every account 'not a guest'"

    for _ in range(3):
        profile = asyncio.run(ep.get_whale_profile(WHALE, user, force_refresh=True))
        assert profile.name == "Rebuilt Fund"

    assert db.destructive() == []
    assert builds == [WHALE], f"a loop must cost ONE build, got {len(builds)}"


def test_route_honours_an_admin_accounts_force_refresh(monkeypatch, builds):
    db = _use(monkeypatch, _DB())
    monkeypatch.setattr(settings, "ADMIN_TOKEN", None)
    user = _identity({"id": "u-admin", "tier": "free", "is_admin": True})

    asyncio.run(ep.get_whale_profile(WHALE, user, force_refresh=True))
    asyncio.run(ep.get_whale_profile(WHALE, user, force_refresh=True))

    assert set(db.destructive()) == _DESTRUCTIVE
    assert builds == [WHALE, WHALE], "each operator force_refresh rebuilds"


def test_route_honours_a_matching_admin_token(monkeypatch, builds):
    db = _use(monkeypatch, _DB())
    monkeypatch.setattr(settings, "ADMIN_TOKEN", _TOKEN)
    user = _identity({"id": "u-free", "tier": "free", "is_admin": False})

    asyncio.run(ep.get_whale_profile(WHALE, user, force_refresh=True, x_admin_token=_TOKEN))

    assert set(db.destructive()) == _DESTRUCTIVE
    assert builds == [WHALE]


@pytest.mark.parametrize("server, header", [
    (_TOKEN, "wrong"), (_TOKEN, ""), (_TOKEN, f"{_TOKEN}x"), (_TOKEN, _TOKEN[:-1]),
    (_TOKEN, "tökén"), (None, ""), ("", ""), (None, "anything"),
])
def test_route_ignores_a_non_matching_admin_token(monkeypatch, builds, server, header):
    db = _use(monkeypatch, _DB())
    monkeypatch.setattr(settings, "ADMIN_TOKEN", server)
    user = _identity({"id": "u-free", "tier": "free"})

    asyncio.run(ep.get_whale_profile(WHALE, user, force_refresh=True, x_admin_token=header))

    assert db.destructive() == [] and builds == [WHALE]


# ── 4. HTTP: the alias and the query flag really parse ───────────────────────


@pytest.fixture
def http(monkeypatch, builds):
    db = _use(monkeypatch, _DB())
    app = FastAPI()
    app.include_router(ep.router, prefix="/whales")
    row = {"id": "u-free", "tier": "free", "is_admin": False}
    # Overriding `get_current_user` keeps the REAL `get_watchlist_identity` in the chain.
    app.dependency_overrides[get_current_user] = lambda: dict(row)
    return SimpleNamespace(client=TestClient(app), db=db, row=row, builds=builds)


def _get(http, *, force=True, headers=None):
    params = {"force_refresh": "true"} if force else {}
    return http.client.get(f"/whales/{WHALE}/profile", params=params, headers=headers or {})


def test_http_plain_account_force_refresh_is_a_200_from_the_cached_path(monkeypatch, http):
    monkeypatch.setattr(settings, "ADMIN_TOKEN", _TOKEN)
    first, second = _get(http), _get(http)
    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json()["name"] == "Rebuilt Fund"
    assert http.db.destructive() == []
    assert http.builds == [WHALE]


def test_http_admin_token_header_arms_the_lever(monkeypatch, http):
    """The `X-Admin-Token` ALIAS really binds: a matching header reaches the predicate."""
    monkeypatch.setattr(settings, "ADMIN_TOKEN", _TOKEN)
    resp = _get(http, headers={"X-Admin-Token": _TOKEN})
    assert resp.status_code == 200
    assert set(http.db.destructive()) == _DESTRUCTIVE


def test_http_admin_flag_arms_the_lever(monkeypatch, http):
    monkeypatch.setattr(settings, "ADMIN_TOKEN", None)
    http.row["is_admin"] = True
    resp = _get(http)
    assert resp.status_code == 200
    assert set(http.db.destructive()) == _DESTRUCTIVE


@pytest.mark.parametrize("raw", [b"t\xf6k\xe9n", b"\xff" * 32, b"s3cret-maintenance-toke\xee"])
def test_http_a_junk_header_byte_is_a_200_not_a_500(monkeypatch, http, raw):
    """A byte > 0x7F arrives as a non-ASCII str: the input that made `compare_digest` raise
    TypeError in admin.py. Here it must simply not match."""
    monkeypatch.setattr(settings, "ADMIN_TOKEN", _TOKEN)
    resp = _get(http, headers={"X-Admin-Token": raw})
    assert resp.status_code == 200
    assert http.db.destructive() == []


def test_http_an_operator_without_the_flag_gets_the_normal_view(monkeypatch, http):
    monkeypatch.setattr(settings, "ADMIN_TOKEN", _TOKEN)
    http.row["is_admin"] = True
    resp = _get(http, force=False, headers={"X-Admin-Token": _TOKEN})
    assert resp.status_code == 200
    assert http.db.destructive() == []
