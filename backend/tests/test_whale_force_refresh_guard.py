"""
force_refresh auth guard on GET /whales/{id}/profile.

`force_refresh` DESTRUCTIVELY deletes the durable `whale_filing_snapshots` store and
drives an unbounded FMP rebuild that is deliberately EXCLUDED from the
`_whale_profile_inflight` coalescing. Without a working guard an unauthenticated caller
could loop `?force_refresh=true` over every whale id to wipe snapshots and drain the
shared FMP quota — and, once FMP was exhausted, the degraded empty-holdings build got
written back into the 24-hour cache, poisoning the profile for PAYING users too.

⚠️ THIS FILE PREVIOUSLY PASSED WHILE THE GUARD WAS DEAD.

The old version called `get_whale_profile(user_id=None)` directly. But the route
resolves through `get_watchlist_identity`, which NEVER yields a None id: a signed-out
caller gets the shared `GUEST_USER_ID` sentinel, and one sending any `X-Guest-Id`
header gets a per-install uuid5. Both are truthy, so the real `user_id is None` guard
never fired for any request the endpoint could actually produce — while this test kept
reporting green against a value the endpoint cannot generate.

The guard now keys on `is_guest` (defaulting to True = deny), and these tests drive the
three identity shapes the dependency ACTUALLY returns.

⚠️ AND THEN "NOT A GUEST" STOPPED MEANING ANYTHING (entitlements SEC-1, 2026-12-21).

Since the account-only wall every identity wrapper stamps `is_guest: False` on EVERY
signed-in account, Free included, so the old positive control here ("a real account may
force a rebuild") pinned exactly the hole: any account could loop the lever over the roster.
The lever is now OPERATOR ONLY (`is_operator`, decided by the route from `users.is_admin` or
the `X-Admin-Token` header; defaults to False). A plain account's flag is ignored and takes
the normal cached path. The operator matrix, the cached-path and coalescing proofs and the
HTTP-level checks live in `test_whale_force_refresh_operator_only.py`.

Pure logic with a chainable fake Supabase shim — no network, no real DB. Run via
`python -m pytest` from backend/.
"""

import asyncio
import inspect
import uuid

import pytest

from app.services import whale_service as wsvc
from app.services.whale_service import WhaleService, _whale_profile_cache

# The shared signed-out sentinel and the per-install synthetic id are BOTH truthy.
# Bound to the real constants so a change over there fails here rather than silently
# re-opening the hole.
from app.dependencies import GUEST_USER_ID, guest_user_id_for


class _Result:
    def __init__(self, data):
        self.data = data


class _Table:
    """Records delete() calls; every chained op returns self; execute() -> []."""

    def __init__(self, name, recorder):
        self.name = name
        self._rec = recorder

    def delete(self):
        self._rec.append((self.name, "delete"))
        return self

    def __getattr__(self, _name):
        def _chain(*args, **kwargs):
            return self
        return _chain

    def execute(self):
        return _Result([])  # whale not found -> build short-circuits to None


class _FakeSB:
    def __init__(self, recorder):
        self._rec = recorder

    def table(self, name):
        return _Table(name, self._rec)


@pytest.fixture(autouse=True)
def _clear_cache():
    _whale_profile_cache.clear()
    yield
    _whale_profile_cache.clear()


def _run(monkeypatch, *, user_id, is_guest, force_refresh=True, is_operator=False):
    recorder: list = []
    monkeypatch.setattr(wsvc, "get_supabase", lambda: _FakeSB(recorder))
    svc = WhaleService.__new__(WhaleService)  # skip __init__ (no FMP client needed)
    result = asyncio.run(
        svc.get_whale_profile(
            "w1", user_id=user_id, force_refresh=force_refresh, is_guest=is_guest,
            is_operator=is_operator,
        )
    )
    return result, recorder


def _destructive(recorder):
    return [
        e for e in recorder
        if e in (("whale_profile_cache", "delete"), ("whale_filing_snapshots", "delete"))
    ]


# ── The three identity shapes get_watchlist_identity can actually return ──────


def test_anonymous_guest_sentinel_cannot_force_refresh(monkeypatch):
    """Signed out, no X-Guest-Id: a TRUTHY sentinel id. This is the shape the old
    `user_id is None` guard let straight through."""
    result, recorder = _run(monkeypatch, user_id=GUEST_USER_ID, is_guest=True)
    assert result is None
    assert _destructive(recorder) == [], (
        f"the shared guest sentinel must not delete, got {recorder}"
    )


def test_per_install_guest_cannot_force_refresh(monkeypatch):
    """Signed out WITH a client-chosen X-Guest-Id: a per-install uuid5 that never
    equals the sentinel — so an `== GUEST_USER_ID` check would ALSO be wrong here.
    See .claude/rules/auth.md §1a."""
    per_install = guest_user_id_for(str(uuid.uuid4()))
    assert str(per_install) != str(GUEST_USER_ID), "premise: these must differ"
    result, recorder = _run(monkeypatch, user_id=per_install, is_guest=True)
    assert result is None
    assert _destructive(recorder) == [], (
        f"a per-install guest must not delete, got {recorder}"
    )


def test_plain_account_cannot_force_refresh(monkeypatch):
    """Signed in, NOT an operator: the shape `get_watchlist_identity` returns for EVERY
    account since the wall (Free included). This was the old positive control, and it
    pinned the hole: a Free account looping `?force_refresh=true` over the roster."""
    result, recorder = _run(monkeypatch, user_id="u1", is_guest=False)
    assert result is None
    assert _destructive(recorder) == [], (
        f"a plain account must not delete, got {recorder}"
    )


def test_operator_may_force_refresh(monkeypatch):
    """An operator IS allowed to force a rebuild — the positive control that stops this
    file from passing by simply refusing everything."""
    result, recorder = _run(monkeypatch, user_id="u1", is_guest=False, is_operator=True)
    assert result is None
    assert ("whale_profile_cache", "delete") in recorder
    assert ("whale_filing_snapshots", "delete") in recorder


def test_operator_flag_cannot_arm_the_lever_for_a_guest(monkeypatch):
    """Both halves must hold. A guest shape is unreachable on this strict route, but a
    future caller passing `is_operator=True` with a guest identity still gets no delete."""
    result, recorder = _run(monkeypatch, user_id=GUEST_USER_ID, is_guest=True, is_operator=True)
    assert result is None
    assert _destructive(recorder) == [], f"a guest must not delete, got {recorder}"


def test_no_force_refresh_never_deletes(monkeypatch):
    """Control isolating the query parameter as the trigger: even an operator deletes
    nothing without it."""
    _, recorder = _run(
        monkeypatch, user_id="u1", is_guest=False, is_operator=True, force_refresh=False
    )
    assert _destructive(recorder) == []


# ── Fail-closed by construction ───────────────────────────────────────────────


def test_is_guest_defaults_to_deny():
    """An omitted `is_guest` must DISARM the destructive lever, not enable it.

    Asserted on the signature rather than on behaviour so that adding a new call site
    which forgets the argument cannot quietly re-open the hole.
    """
    for fn in (WhaleService.get_whale_profile, WhaleService._get_whale_profile_ungated):
        param = inspect.signature(fn).parameters["is_guest"]
        assert param.default is True, (
            f"{fn.__qualname__}.is_guest must default to True (deny); "
            f"got {param.default!r}"
        )


def test_is_operator_defaults_to_deny():
    """Same rule for the operator half: an omitted `is_operator` must DISARM the lever.
    Since the account wall `is_guest` is False for every account, this default is the
    one that actually protects a forgetful new call site."""
    for fn in (WhaleService.get_whale_profile, WhaleService._get_whale_profile_ungated):
        param = inspect.signature(fn).parameters["is_operator"]
        assert param.default is False, (
            f"{fn.__qualname__}.is_operator must default to False (deny); "
            f"got {param.default!r}"
        )


def test_omitting_is_guest_does_not_delete(monkeypatch):
    """Behavioural half of the above: the defaulted call refuses."""
    recorder: list = []
    monkeypatch.setattr(wsvc, "get_supabase", lambda: _FakeSB(recorder))
    svc = WhaleService.__new__(WhaleService)
    asyncio.run(svc.get_whale_profile("w1", user_id="u1", force_refresh=True))
    assert _destructive(recorder) == []


def test_omitting_is_operator_does_not_delete(monkeypatch):
    """The call shape the route used before SEC-1 (`is_guest=False`, no operator flag):
    it must now refuse, which is the whole fix."""
    recorder: list = []
    monkeypatch.setattr(wsvc, "get_supabase", lambda: _FakeSB(recorder))
    svc = WhaleService.__new__(WhaleService)
    asyncio.run(
        svc.get_whale_profile("w1", user_id="u1", force_refresh=True, is_guest=False)
    )
    assert _destructive(recorder) == []


def test_endpoint_passes_is_guest_through():
    """The route must forward the flag; the service default only protects forgetful
    callers, it cannot protect a caller that passes the WRONG thing.

    Source-scanned because there is no DB to drive the real dependency here. Comments
    are stripped first — the explanation next to this call names every token the
    assertion looks for, so an un-stripped scan would pass on prose alone.
    """
    import re
    from pathlib import Path

    src = Path("app/api/v1/endpoints/whales.py").read_text(encoding="utf-8")
    src = re.sub(r'"""(?:.|\n)*?"""', "", src)
    src = re.sub(r"(?m)^\s*#.*$", "", src)
    src = re.sub(r"(?m)\s+#.*$", "", src)

    def _paren_balanced(text: str, start: int) -> str:
        """Slice from `start` to the paren that closes the FIRST '(' after it."""
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "(":
                depth += 1
            elif text[i] == ")":
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
        raise AssertionError("unbalanced parentheses from index %d" % start)

    call = _paren_balanced(src, src.index("service.get_whale_profile("))
    # Mutation-check the EXTRACTOR, not just the assertion: a truncating extractor is
    # how a guard goes vacuous without anyone noticing. `bool(user.get(...))` contains
    # nested parens, so a naive `index(")")` cut the call short and hid the argument.
    assert call.count("(") == call.count(")"), f"unbalanced extraction:\n{call}"
    assert "get_whale_profile" in call
    assert "is_guest=" in call, (
        "GET /whales/{id}/profile must forward is_guest to the service; "
        f"got:\n{call}"
    )
    # SEC-1: the operator flag is forwarded, and it is DERIVED from the caller (the
    # `_is_operator` predicate over the user and the X-Admin-Token header), never a literal:
    # `is_operator=True` here would hand every account the lever again, which is exactly
    # what `is_guest=False` had become. AST, bounded to the route function, so neither a
    # comment nor another function's call can satisfy it.
    import ast

    tree = ast.parse(Path("app/api/v1/endpoints/whales.py").read_text(encoding="utf-8"))
    routes = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "get_whale_profile"
    ]
    assert len(routes) == 1, "expected exactly one `get_whale_profile` route in whales.py"
    service_calls = [
        n for n in ast.walk(routes[0])
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        and n.func.attr == "get_whale_profile"
    ]
    assert len(service_calls) == 1, "the route must call service.get_whale_profile once"
    keywords = {k.arg: k.value for k in service_calls[0].keywords}
    assert "is_operator" in keywords, (
        "GET /whales/{id}/profile must forward is_operator to the service"
    )
    value = keywords["is_operator"]
    assert not isinstance(value, ast.Constant), (
        f"is_operator must not be a constant; got {ast.unparse(value)}"
    )
    predicate_calls = [
        n for n in ast.walk(value)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        and n.func.id == "_is_operator"
    ]
    assert len(predicate_calls) == 1 and [
        a.id for a in predicate_calls[0].args if isinstance(a, ast.Name)
    ] == ["user", "x_admin_token"], (
        "is_operator must come from `_is_operator(user, x_admin_token)`; "
        f"got: is_operator={ast.unparse(value)}"
    )
    assert "user_id is None" not in src, (
        "the dead `user_id is None` predicate must not come back — this dependency "
        "never yields a None id"
    )
