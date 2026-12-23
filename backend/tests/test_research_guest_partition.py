"""Guest research reports are partitioned per install (migration 110).

THE LEAK. `/research/*` resolved identity through `get_current_user_or_guest`, which returns the
shared `GUEST_USER_ID` for every signed-out caller, and `GET /research/reports` filters
`.eq("user_id", user["id"])`. So guest A generated a deep-research report on TSLA and guest B —
a different person, a different device — opened the Reports tab and saw it: ticker, executive
summary, overall score, fair-value estimate. B could open it, rate it, and DELETE it. The ticker
someone researches discloses intent, so this is cross-user data exposure, not untidy state.

Same defect migration 108 fixed for watchlists and 066/067 for Learn progress. It was never
extended here because `research_reports.user_id` had an FK to `public.users` and a synthetic
per-install uuid5 has no such row.

Three things must hold together or this is worse than before, and each is pinned below:
  1. the routes resolve a PER-INSTALL identity,
  2. account deletion purges `research_reports` EXPLICITLY (the dropped FK was the cascade that
     used to do it) — the generic guard cannot see this, see the comment on that test,
  3. sign-up CLAIMS the install's reports, so a guest does not spend their one free report and
     then lose it by creating an account.

No network / Supabase.
"""
from __future__ import annotations

import re
from pathlib import Path

import inspect

import pytest

import app.api.v1.endpoints.users as users_ep
from app.dependencies import GUEST_USER_ID, get_research_identity, guest_user_id_for

_REPO = Path(__file__).resolve().parents[2]
_USER = {"id": "11111111-2222-4333-8444-555555555555"}


# ---------------------------------------------------------------------------
# 1. Per-install identity
# ---------------------------------------------------------------------------


class _Users:
    def select(self, *_a): return self
    def eq(self, *_a): return self
    def limit(self, *_a): return self
    def execute(self): return type("R", (), {"data": []})()


class _NoUserSB:
    def table(self, _n): return _Users()


def _strip_py_comments(src: str) -> str:
    """Source with its docstring and every `#` comment removed (testing.md §3 rule 1).

    Load-bearing here: this file's prose narrates the guest history it now asserts is gone,
    so an un-stripped scan for `guest_user_id_for` would fail on a docstring, and one for its
    absence would pass on a docstring after a real revert.
    """
    import ast
    import textwrap

    tree = ast.parse(textwrap.dedent(src))
    fn = tree.body[0]
    body = getattr(fn, "body", None)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        fn.body = body[1:] or [ast.Pass()]
    return ast.unparse(tree)


@pytest.mark.asyncio
async def test_a_signed_in_account_passes_through_flagged_not_guest():
    """A real account's row survives the wrapper intact, with `is_guest` present-and-FALSE.

    The surviving half of the old `test_a_signed_in_account_always_wins`. It matters more now,
    not less: `whales.get_whale_profile` reads `bool(user.get("is_guest", True))` — absent means
    DENY — so a wrapper returning a bare account row would classify every signed-in user as a
    guest and silently disable whale force-refresh for the operators too (it is operator-only:
    `whales._is_operator`), with nothing logging or failing.
    """
    got = await get_research_identity(user={"id": "real-user-1", "email": "u@example.com", "tier": "pro"})
    assert got["id"] == "real-user-1"
    assert got["tier"] == "pro", "the wrapper must not shadow the account's tier"
    assert "is_guest" in got, "callers default is_guest to True (deny) when it is absent"
    assert got.get("is_guest") is False


def test_research_identity_can_no_longer_produce_a_guest():
    """No guest branch survives — neither per-install nor the shared sentinel.

    Replaces the partitioning and stable-identity tests above it. Those asserted the guest
    product that FMP's End-User Display licence ended: their data may be shown only "through
    the Licensee's authenticated platform", and a generated report is built from ~20 FMP calls.

    Source-scanned rather than called, because the absence of a branch is not observable from
    outside — a wrapper can compute a synthetic id and simply never return it on the paths a
    behavioural test exercises. Comment-stripped, because this file's own prose names both
    symbols throughout.
    """
    code = _strip_py_comments(inspect.getsource(get_research_identity))
    assert "guest_user_id_for" not in code
    assert "GUEST_USER_ID" not in code


def test_the_rate_limit_bucket_key_survives_the_guest_retirement():
    """`guest_user_id_for` must NOT be deleted along with the guest product.

    `RateLimitChecker` and `identity_key` still use it to bucket unauthenticated callers, and
    after the sign-in wall `/auth/login` and `/auth/register` are the only unauthenticated
    surface in the app — precisely the one that most needs a per-caller key. Delete it and
    every anonymous caller shares one bucket, so one attacker exhausts everyone's allowance.
    """
    assert guest_user_id_for("install-A") == guest_user_id_for("install-A")
    assert guest_user_id_for("install-A") != guest_user_id_for("install-B")


def test_every_research_route_now_requires_an_account():
    """The leak this file was written for is closed by a STRONGER rule than partitioning.

    Guest reports were partitioned per install (migration 110) so one guest could not read
    another's. Generation is now account-only outright, so no guest report is ever created:
    there is nothing to partition, and the credit system — FK-bound to a real `public.users`
    row — replaces an allowance that keyed on a client-supplied `X-Guest-Id` and could be
    reset by rotating the header.

    The per-install machinery below is still exercised because watchlist and Learn continue to
    use it, and because anyone holding guest reports from before this change must still be able
    to claim them.
    """
    src = (_REPO / "backend" / "app" / "api" / "v1" / "endpoints" / "research.py").read_text()
    assert src.count("Depends(get_current_user)") >= 9, (
        "a /research route no longer requires an account — AI generation costs ~17 Gemini + "
        "~20 FMP calls per run and has no other durable meter"
    )
    for leaked in ("get_current_user_or_guest", "get_research_identity"):
        assert f"Depends({leaked})" not in src, (
            f"a /research route still resolves a guest identity via {leaked}"
        )


def test_the_direct_report_path_also_requires_an_account():
    """The gate leaks unless BOTH generation paths are covered.

    `GET /stocks/{ticker}/report` runs the same pipeline for the same cost on a cache miss.
    Leaving it guest-capable would have made the /research gate cosmetic.
    """
    src = (_REPO / "backend" / "app" / "api" / "v1" / "endpoints" / "ticker_report.py").read_text()
    assert "Depends(get_current_user_or_guest)" not in src
    # >= 1 since 2026-09-11: the report-chat route (the file's other strict dependency) was
    # deleted. What matters is that the report door itself still takes get_current_user.
    assert src.count("Depends(get_current_user)") >= 1
    assert "async def get_ticker_report(" in src


def test_no_ai_route_still_claims_the_guest_report_budget():
    """`guest_report_budget` (migration 106) is vestigial now; calling it would re-open the
    rotatable allowance."""
    for name in ("research.py", "ticker_report.py"):
        src = (_REPO / "backend" / "app" / "api" / "v1" / "endpoints" / name).read_text()
        code = "\n".join(
            l for l in src.splitlines()
            if not l.lstrip().startswith("#")
        )
        assert "get_guest_report_budget_service" not in code, name


# ---------------------------------------------------------------------------
# 2. Account deletion
# ---------------------------------------------------------------------------


def test_research_reports_is_purged_explicitly_on_account_deletion():
    """EXPLICIT, because the generic guard in test_account_deletion_completeness.py cannot see
    this one: it classifies tables by regexing `FOREIGN KEY (user_id)` out of
    schema_snapshot.sql, and the snapshot still predates migration 110 — so research_reports
    reads as FK-linked and is skipped. Removing it from the purge list breaks no other test.

    Without the purge, a deleted account's research reports — ticker, thesis, fair value —
    survive, which the privacy policy says they do not.
    """
    assert "research_reports" in users_ep._UNLINKED_USER_TABLES


def test_the_migration_that_dropped_the_cascade_exists():
    mig = _REPO / "backend" / "database" / "migrations" / "110_research_reports_guest_partition.sql"
    assert mig.exists(), "the code assumes the FK is gone; the migration must ship with it"
    sql = mig.read_text()
    assert "DROP CONSTRAINT IF EXISTS research_reports_user_id_fkey" in sql
    assert "COMMENT ON COLUMN public.research_reports.user_id" in sql, (
        "record the no-FK design in the schema itself, as migration 108 did"
    )


def test_the_migration_adds_no_duplicate_index():
    """`idx_reports_user (user_id, created_at DESC)` already exists; `IF NOT EXISTS` matches on
    NAME, so a differently-named copy would silently duplicate it."""
    sql = (
        _REPO / "backend" / "database" / "migrations" / "110_research_reports_guest_partition.sql"
    ).read_text()
    assert "CREATE INDEX" not in sql.upper().replace("CREATE INDEX IF NOT EXISTS", "")


# ---------------------------------------------------------------------------
# 3. The claim
# ---------------------------------------------------------------------------


class _Q:
    def __init__(self, store, table):
        self.store, self.table = store, table
        self._op = None
        self._payload = None
        self._filter = None

    def select(self, *_a): self._op = "select"; return self
    def update(self, payload): self._op = "update"; self._payload = payload; return self
    def delete(self): self._op = "delete"; return self
    def eq(self, col, val): self._filter = ("eq", col, val); return self
    def in_(self, col, vals): self._filter = ("in", col, list(vals)); return self

    def execute(self):
        rows = self.store.setdefault(self.table, [])
        kind, col, val = self._filter
        match = (lambda r: r.get(col) == val) if kind == "eq" else (lambda r: r.get(col) in val)
        hit = [r for r in rows if match(r)]
        if self._op == "update":
            for r in hit:
                r.update(self._payload)
        elif self._op == "delete":
            self.store[self.table] = [r for r in rows if not match(r)]
        return type("R", (), {"data": [dict(r) for r in hit]})()


class _SB:
    def __init__(self, store): self.store = store
    def table(self, name): return _Q(self.store, name)


async def _claim(store, guest_id="install-A"):
    return await users_ep.claim_guest_data(user=_USER, x_guest_id=guest_id, supabase=_SB(store))


def _empty_store(**extra):
    base = {"watchlist_items": [], "portfolios": [], "user_learn_progress": [], "research_reports": []}
    base.update(extra)
    return base


@pytest.mark.asyncio
async def test_signing_up_claims_this_installs_reports():
    """A guest spends their ONE free monthly report, then creates an account. Losing it there
    is the worst possible moment — they paid the allowance to get the thing they signed up for."""
    bucket = guest_user_id_for("install-A")
    store = _empty_store(research_reports=[{"id": "r1", "user_id": bucket}])
    res = await _claim(store)
    assert res["claimed"]["research_reports"] == 1
    assert store["research_reports"][0]["user_id"] == _USER["id"]


# ---------------------------------------------------------------------------
# 3a. The claim carries the report's Storage PDF with it
#
# `pdf_path` is stamped `reports/<user_id>/<id>.pdf` with the id the report had at GENERATION
# time — for a guest-era report, the per-install bucket — and account deletion
# (`_purge_research_pdfs`) lists `reports/<account id>/` and nothing else. The claim used to
# clear `pdf_path` and leave the object where it was, under a test named
# `test_claiming_resets_the_pdf_so_deletion_can_still_find_it`. It did the opposite: it erased
# the only handle on the object and kept its bytes (ticker, thesis, fair value) in Storage
# forever. That test asserted row fields only and had no Storage at all, so it could not see it.
# ---------------------------------------------------------------------------

_GENERATED_AT = "2026-08-01T00:00:00+00:00"


class _Storage:
    """storage3 stand-in over a flat set of object keys, faithful where the claim relies on it.

    `move` fails when the source is missing or the destination exists (Supabase answers 400 to
    both), `remove` deletes what exists and ignores the rest (Supabase returns 200 either way),
    and `list` is page-capped and non-recursive like the real one — so `_purge_research_pdfs`
    runs against it unmodified.
    """

    def __init__(self, keys=(), *, move_fails=False, remove_fails=False):
        self.keys = set(keys)
        self.move_fails, self.remove_fails = move_fails, remove_fails
        self.calls: list = []
        self.buckets: set = set()

    def from_(self, name):
        self.buckets.add(name)
        return self

    def move(self, src, dst):
        self.calls.append(("move", src, dst))
        if self.move_fails:
            raise RuntimeError("storage unavailable (move)")
        if src not in self.keys:
            raise RuntimeError("Object not found")
        if dst in self.keys:
            raise RuntimeError("The resource already exists")
        self.keys.remove(src)
        self.keys.add(dst)
        return {"message": "Successfully moved"}

    def remove(self, paths):
        self.calls.append(("remove", tuple(paths)))
        if self.remove_fails:
            raise RuntimeError("storage unavailable (remove)")
        for p in paths:
            self.keys.discard(p)
        return []

    def list(self, prefix, options=None):
        limit = (options or {}).get("limit", 100)
        offset = (options or {}).get("offset", 0)
        head = prefix.rstrip("/") + "/"
        names = sorted(
            k[len(head):] for k in self.keys
            if k.startswith(head) and "/" not in k[len(head):]
        )
        return [{"name": n} for n in names[offset: offset + limit]]

    def under(self, prefix: str) -> set:
        return {k for k in self.keys if k.startswith(prefix)}


class _SBStorage(_SB):
    def __init__(self, store, storage):
        super().__init__(store)
        self.storage = storage


async def _claim_with_storage(store, storage, guest_id="install-A"):
    return await users_ep.claim_guest_data(
        user=_USER, x_guest_id=guest_id, supabase=_SBStorage(store, storage),
    )


def _pdf_report(report_id, owner, path, status="ready"):
    return {
        "id": report_id, "user_id": owner, "pdf_path": path,
        "pdf_status": status, "pdf_generated_at": _GENERATED_AT,
    }


def _row(store, report_id):
    return next(r for r in store["research_reports"] if r["id"] == report_id)


@pytest.mark.asyncio
async def test_claiming_carries_the_pdf_to_the_accounts_prefix():
    """The object moves to the key `pdf_report_service` would write for the account, and the
    row points at it. The PDF stays READY — the user does not have to regenerate it."""
    bucket = guest_user_id_for("install-A")
    old = f"reports/{bucket}/r1.pdf"
    new = f"reports/{_USER['id']}/r1.pdf"
    store = _empty_store(research_reports=[_pdf_report("r1", bucket, old)])
    storage = _Storage({old})

    res = await _claim_with_storage(store, storage)

    assert "error" not in res, res
    assert res["claimed"]["research_reports"] == 1
    assert storage.under(f"reports/{bucket}/") == set(), (
        "the PDF was left under the guest prefix — account deletion never lists it"
    )
    assert storage.keys == {new}
    row = _row(store, "r1")
    assert row["user_id"] == _USER["id"]
    assert row["pdf_path"] == new, "the row must name the moved object, not erase its handle"
    assert row["pdf_status"] == "ready"
    assert row["pdf_generated_at"] == _GENERATED_AT
    assert storage.buckets == {"research-pdfs"}


@pytest.mark.asyncio
async def test_account_deletion_after_a_claim_leaves_no_report_pdf_anywhere():
    """The promise the old test's NAME made, checked against Storage end to end: claim, then run
    the real deletion purge, and nothing may survive — the claimed guest PDF included."""
    bucket = guest_user_id_for("install-A")
    guest_pdf = f"reports/{bucket}/r1.pdf"
    own_pdf = f"reports/{_USER['id']}/own.pdf"
    store = _empty_store(research_reports=[
        _pdf_report("r1", bucket, guest_pdf),
        _pdf_report("own", _USER["id"], own_pdf),
    ])
    storage = _Storage({guest_pdf, own_pdf})
    sb = _SBStorage(store, storage)

    await users_ep.claim_guest_data(user=_USER, x_guest_id="install-A", supabase=sb)
    err = users_ep._purge_research_pdfs(sb, _USER["id"])

    assert err is None, err
    assert storage.keys == set(), f"survived account deletion: {sorted(storage.keys)}"


@pytest.mark.asyncio
async def test_a_failed_move_removes_the_guest_copy_and_resets_the_row():
    """Degraded path 1: the move fails but Storage is reachable. The guest copy is removed and
    the row reset, so the app regenerates on demand — under the ACCOUNT's prefix."""
    bucket = guest_user_id_for("install-A")
    old = f"reports/{bucket}/r1.pdf"
    store = _empty_store(research_reports=[_pdf_report("r1", bucket, old)])
    storage = _Storage({old}, move_fails=True)

    res = await _claim_with_storage(store, storage)

    assert "error" not in res, "a Storage fault must never fail the claim"
    assert res["claimed"]["research_reports"] == 1
    assert storage.under(f"reports/{bucket}/") == set()
    row = _row(store, "r1")
    assert row["user_id"] == _USER["id"]
    assert row["pdf_path"] is None, "the row must not point at a key the move never wrote"
    assert row["pdf_status"] == "pending"
    assert row["pdf_generated_at"] is None


@pytest.mark.asyncio
async def test_storage_down_still_claims_the_report_and_keeps_the_handle():
    """Degraded path 2: neither move nor remove works. The REPORT is still claimed (the user
    must not lose it to a Storage outage), and `pdf_path` is kept — it is now the only record
    that the object exists, and erasing it is exactly the orphan this fix exists to prevent."""
    bucket = guest_user_id_for("install-A")
    old = f"reports/{bucket}/r1.pdf"
    store = _empty_store(research_reports=[_pdf_report("r1", bucket, old)])
    storage = _Storage({old}, move_fails=True, remove_fails=True)

    res = await _claim_with_storage(store, storage)

    assert "error" not in res, "a Storage fault must never fail the claim"
    assert res["claimed"]["research_reports"] == 1
    row = _row(store, "r1")
    assert row["user_id"] == _USER["id"], "a Storage outage cost the user their report"
    assert row["pdf_path"] == old, "the only handle on a surviving object was erased"
    assert row["pdf_path"] in storage.keys
    assert row["pdf_status"] == "ready"


@pytest.mark.asyncio
async def test_a_pdf_outside_this_installs_prefix_is_never_moved_or_deleted():
    """Negative control. Only an object provably under THIS install's prefix is ours to move or
    delete — another install's key, or one that climbs out of the prefix with `..`, is left
    exactly where it is, and so is the row's handle on it."""
    bucket = guest_user_id_for("install-A")
    foreign = f"reports/{guest_user_id_for('install-B')}/r1.pdf"
    climbing = f"reports/{bucket}/../{guest_user_id_for('install-B')}/r2.pdf"
    store = _empty_store(research_reports=[
        _pdf_report("r1", bucket, foreign),
        _pdf_report("r2", bucket, climbing),
    ])
    storage = _Storage({foreign, climbing})

    res = await _claim_with_storage(store, storage)

    assert res["claimed"]["research_reports"] == 2
    assert storage.calls == [], f"touched an object that is not this install's: {storage.calls}"
    assert storage.keys == {foreign, climbing}
    assert _row(store, "r1")["pdf_path"] == foreign
    assert _row(store, "r2")["pdf_path"] == climbing
    assert {r["user_id"] for r in store["research_reports"]} == {_USER["id"]}


@pytest.mark.asyncio
async def test_reports_without_a_pdf_touch_no_storage():
    """Negative control: the common case (no PDF, or a missing column) makes no Storage call and
    keeps the old reset, so the app regenerates on demand."""
    bucket = guest_user_id_for("install-A")
    store = _empty_store(research_reports=[
        {"id": "r1", "user_id": bucket, "pdf_path": None, "pdf_status": "failed"},
        {"id": "r2", "user_id": bucket},
        {"id": "r3", "user_id": bucket, "pdf_path": ""},
    ])
    storage = _Storage()

    res = await _claim_with_storage(store, storage)

    assert res["claimed"]["research_reports"] == 3
    assert storage.calls == [] and storage.buckets == set()
    for rid in ("r1", "r2", "r3"):
        row = _row(store, rid)
        assert row["user_id"] == _USER["id"]
        assert row["pdf_path"] is None and row["pdf_status"] == "pending"


@pytest.mark.asyncio
async def test_each_report_is_relocated_independently():
    """One report's missing object must not decide another's fate: r1 moves, r2 has no PDF,
    and r3's object is already gone (the move 404s, the remove is a no-op, the row resets)."""
    bucket = guest_user_id_for("install-A")
    r1_old = f"reports/{bucket}/r1.pdf"
    store = _empty_store(research_reports=[
        _pdf_report("r1", bucket, r1_old),
        {"id": "r2", "user_id": bucket, "pdf_path": None},
        _pdf_report("r3", bucket, f"reports/{bucket}/r3.pdf"),
    ])
    storage = _Storage({r1_old})

    res = await _claim_with_storage(store, storage)

    assert "error" not in res, res
    assert res["claimed"]["research_reports"] == 3
    assert storage.keys == {f"reports/{_USER['id']}/r1.pdf"}
    assert _row(store, "r1")["pdf_path"] == f"reports/{_USER['id']}/r1.pdf"
    assert _row(store, "r2")["pdf_path"] is None
    assert _row(store, "r3")["pdf_path"] is None
    assert _row(store, "r3")["pdf_status"] == "pending"


@pytest.mark.asyncio
async def test_a_retry_after_a_half_finished_claim_orphans_nothing():
    """A previous claim moved the object and then failed to update the row, so the row still
    sits in the bucket naming the OLD key. The retry's move fails (source gone, destination
    taken); the row resets, and the moved object — under the account's prefix — is still
    found by the deletion purge. No key survives."""
    bucket = guest_user_id_for("install-A")
    moved = f"reports/{_USER['id']}/r1.pdf"
    store = _empty_store(research_reports=[_pdf_report("r1", bucket, f"reports/{bucket}/r1.pdf")])
    storage = _Storage({moved})
    sb = _SBStorage(store, storage)

    res = await users_ep.claim_guest_data(user=_USER, x_guest_id="install-A", supabase=sb)

    assert "error" not in res, res
    assert _row(store, "r1")["user_id"] == _USER["id"]
    assert storage.under(f"reports/{bucket}/") == set()
    assert users_ep._purge_research_pdfs(sb, _USER["id"]) is None
    assert storage.keys == set()


@pytest.mark.asyncio
async def test_the_shared_legacy_bucket_is_still_never_claimed():
    """The security case: those reports belong to other people."""
    store = _empty_store(research_reports=[{"id": "r1", "user_id": GUEST_USER_ID}])
    res = await _claim(store, guest_id=None)
    assert res["claimed"]["research_reports"] == 0
    assert store["research_reports"][0]["user_id"] == GUEST_USER_ID


@pytest.mark.asyncio
async def test_another_installs_reports_are_untouched():
    bucket_b = guest_user_id_for("install-B")
    store = _empty_store(research_reports=[
        {"id": "r1", "user_id": guest_user_id_for("install-A")},
        {"id": "r2", "user_id": bucket_b},
    ])
    await _claim(store)
    other = [r for r in store["research_reports"] if r["id"] == "r2"][0]
    assert other["user_id"] == bucket_b, "claimed another install's reports"


@pytest.mark.asyncio
async def test_the_claim_counter_is_reported():
    res = await _claim(_empty_store())
    assert "research_reports" in res["claimed"]


def test_the_claim_log_names_every_counter():
    """A claim that moved only reports used to log nothing at all."""
    src = (_REPO / "backend" / "app" / "api" / "v1" / "endpoints" / "users.py").read_text()
    block = re.search(r"if any\(claimed\.values\(\)\):(.*?)\n    return", src, re.DOTALL)
    assert block, "the claim success log changed shape"
    assert 'claimed["research_reports"]' in block.group(1)
