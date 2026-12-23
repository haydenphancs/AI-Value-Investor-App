"""
Marketing run ledger (migration 170 / `app/services/marketing/run_service.py`) — the claim matrix, the
content-addressed paths, and the service against an in-memory PostgREST fake.

No network: the fake below stands in for `get_supabase()` (conftest blocks sockets anyway).
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any, Dict, List, Optional, Tuple

import pytest

from _replacement_rpc_fake import ReplacementRpcFake
from app.schemas import marketing as schemas
from app.services.marketing import run_service as mrs
from app.services.marketing.run_service import (
    ALREADY_DONE,
    ATTEMPTS_EXHAUSTED,
    CLAIMED,
    IN_PROGRESS,
    MEDIA_READY,
    NO_RUN,
    MarketingAssetMissingInStorage,
    MarketingRequestInvalid,
    MarketingRunNotFound,
    MarketingRunNotHeld,
    MarketingRunService,
    claim_window_ok,
    decide_claim,
    held_problem,
    idempotency_key_for,
    next_stage,
    run_date_et,
    storage_path_for,
)

SHA = "a" * 64
NOW = datetime(2026, 9, 17, 21, 30, tzinfo=timezone.utc)


# ── pure helpers ──────────────────────────────────────────────────────────────


def test_run_date_is_the_new_york_calendar_day():
    # 03:30 UTC on the 18th is still the 17th in New York (EDT, UTC-4).
    assert run_date_et(datetime(2026, 9, 18, 3, 30, tzinfo=timezone.utc)) == date(2026, 9, 17)
    # 04:30 UTC is 00:30 ET → the 18th.
    assert run_date_et(datetime(2026, 9, 18, 4, 30, tzinfo=timezone.utc)) == date(2026, 9, 18)
    # Naive input is treated as UTC, never as local time.
    assert run_date_et(datetime(2026, 9, 18, 3, 30)) == date(2026, 9, 17)


def test_next_stage_walks_the_pipeline_and_ends_in_none():
    seq = []
    s: Optional[str] = "planned"
    while s is not None:
        seq.append(s)
        s = next_stage(s)
    assert tuple(seq) == schemas.RUN_STAGES
    with pytest.raises(ValueError):
        next_stage("bogus")


def test_storage_path_is_content_addressed_and_immutable():
    p = storage_path_for(date(2026, 9, 17), "video", SHA, "mp4")
    assert p == "2026-09-17/video-aaaaaaaaaaaaaaaa.mp4"
    # Same bytes → same key; different bytes → different key. Case and dots are normalised.
    assert storage_path_for(date(2026, 9, 17), "video", SHA.upper(), ".MP4") == p
    assert storage_path_for(date(2026, 9, 17), "video", "b" * 64, "mp4") != p
    for bad in [("bogus", SHA, "mp4"), ("video", SHA, "exe"), ("video", "abc", "mp4"),
                # kind and extension are paired: a video row can never point at a JSON object
                ("video", SHA, "json"), ("manifest", SHA, "mp4"), ("card", SHA, "mp3")]:
        with pytest.raises(ValueError):
            storage_path_for(date(2026, 9, 17), *bad)


def test_idempotency_key_is_stable_and_validated():
    assert idempotency_key_for(date(2026, 9, 17), "x", "text") == "2026-09-17:x:text"
    with pytest.raises(ValueError):
        idempotency_key_for(date(2026, 9, 17), "myspace", "text")
    with pytest.raises(ValueError):
        idempotency_key_for(date(2026, 9, 17), "x", "hologram")


@pytest.mark.parametrize(
    "existing, expected",
    [
        (None, CLAIMED),
        ({"status": "published"}, ALREADY_DONE),
        ({"status": "skipped"}, ALREADY_DONE),
        ({"status": "media_ready"}, MEDIA_READY),
        ({"status": "planned"}, CLAIMED),
        ({"status": "failed", "started_at": NOW.isoformat()}, CLAIMED),
        # fresh in_progress → leave it alone
        ({"status": "in_progress", "started_at": (NOW - timedelta(minutes=5)).isoformat()}, IN_PROGRESS),
        # stale in_progress → the container died; re-claim
        ({"status": "in_progress", "started_at": (NOW - timedelta(hours=2)).isoformat()}, CLAIMED),
        # in_progress with no start stamp (malformed) → nothing proves it is alive; re-claim
        ({"status": "in_progress", "started_at": None}, CLAIMED),
        ({"status": "in_progress", "started_at": "not a date"}, CLAIMED),
        # 'Z' suffix and a datetime object both parse
        ({"status": "in_progress", "started_at": (NOW - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")}, IN_PROGRESS),
        ({"status": "in_progress", "started_at": NOW - timedelta(minutes=1)}, IN_PROGRESS),
        # a status a later migration might add: let the worker take it rather than wedge
        ({"status": "something_new"}, CLAIMED),
        # liveness is the LATER of started_at and updated_at: an old start with a fresh
        # checkpoint is alive; an old start with an old checkpoint is dead
        ({"status": "in_progress", "started_at": (NOW - timedelta(hours=3)).isoformat(),
          "updated_at": (NOW - timedelta(minutes=2)).isoformat()}, IN_PROGRESS),
        ({"status": "in_progress", "started_at": (NOW - timedelta(hours=3)).isoformat(),
          "updated_at": (NOW - timedelta(hours=2)).isoformat()}, CLAIMED),
    ],
)
def test_decide_claim_matrix(existing, expected):
    assert decide_claim(existing, now=NOW, stale_seconds=3600) == expected


def test_decide_claim_stale_window_below_cron_period_reclaims_a_killed_run_on_the_next_tick():
    """The invariant behind MARKETING_RUN_STALE_SECONDS=2700: tick-1 claimed at +8 s, the
    container died, tick-2 lands at +3603 s. With a 3600 s window this was a coin flip."""
    started = NOW + timedelta(seconds=8)
    tick2 = NOW + timedelta(seconds=3603)
    row = {"status": "in_progress", "started_at": started.isoformat()}
    assert decide_claim(row, now=tick2, stale_seconds=2700) == CLAIMED
    # and a genuinely alive run (checkpointed 5 minutes ago) is still left alone
    row["updated_at"] = (tick2 - timedelta(minutes=5)).isoformat()
    assert decide_claim(row, now=tick2, stale_seconds=2700) == IN_PROGRESS


def test_decide_claim_attempts_cap_and_nonce():
    dead = {"status": "failed", "attempts": 6}
    assert decide_claim(dead, now=NOW, stale_seconds=60, max_attempts=6) == ATTEMPTS_EXHAUSTED
    assert decide_claim(dead, now=NOW, stale_seconds=60, max_attempts=0) == CLAIMED
    assert decide_claim({"status": "failed", "attempts": 5}, now=NOW, stale_seconds=60, max_attempts=6) == CLAIMED
    # our own fresh claim, response lost → recognised by nonce, not "someone else has it"
    mine = {"status": "in_progress", "started_at": NOW.isoformat(), "metadata": {"claim_nonce": "abc"}}
    assert decide_claim(mine, now=NOW, stale_seconds=3600, claim_nonce="abc") == CLAIMED
    assert decide_claim(mine, now=NOW, stale_seconds=3600, claim_nonce="zzz") == IN_PROGRESS
    assert decide_claim(mine, now=NOW, stale_seconds=3600) == IN_PROGRESS


def test_decide_claim_with_zero_stale_window_always_reclaims_in_progress():
    row = {"status": "in_progress", "started_at": NOW.isoformat()}
    assert decide_claim(row, now=NOW, stale_seconds=0) == CLAIMED
    assert decide_claim(row, now=NOW, stale_seconds=-5) == CLAIMED


# ── an in-memory PostgREST fake ───────────────────────────────────────────────


def _unique_violation(cols) -> Exception:
    # What postgrest-py actually raises for a duplicate key (a str code on the PostgREST path).
    from postgrest.exceptions import APIError

    return APIError({"code": "23505", "message": f"duplicate key value violates unique constraint {cols}",
                     "details": None, "hint": None})


class _Result:
    def __init__(self, data):
        self.data = data


def _same_value(stored: Any, wanted: Any) -> bool:
    a, b = str(stored), str(wanted)
    if a == b:
        return True
    if "T" in a and "T" in b:  # both timestamps: compare instants
        da, db = mrs._parse_ts(a), mrs._parse_ts(b)
        return da is not None and da == db
    return False


def _order_key(value: Any) -> Any:
    """How Postgres orders a value against a filter: a timestamptz by INSTANT (`…+00:00` and `…Z`
    and a missing microsecond part are the same instant), anything else as text (ISO dates sort
    correctly as text)."""
    text = str(value)
    if "T" in text:
        ts = mrs._parse_ts(text)
        if ts is not None:
            return (0, ts)
    return (1, text)


def _sort_value(value: Any) -> Any:
    """An ORDER BY key: a timestamp string by its instant, anything else as itself (one column holds one type)."""
    if isinstance(value, str) and "T" in value:
        ts = mrs._parse_ts(value)
        if ts is not None:
            return (0, ts)
    return (1, value)


def _compare(stored: Any, wanted: Any, op: str) -> bool:
    """`col <op> value` with SQL NULL semantics (a NULL column matches no comparison)."""
    if stored is None:
        return False
    a, b = _order_key(stored), _order_key(wanted)
    if a[0] != b[0]:  # one timestamp, one plain text: compare as text, like a cast would
        a, b = (1, str(stored)), (1, str(wanted))
    return {"lt": a < b, "lte": a <= b, "gt": a > b, "gte": a >= b}[op]


#: Columns the fake reads as their NOT NULL DEFAULT when a row lacks them — mirroring the column default for rows a
#: test appends straight to `.rows` (bypassing `insert`, which applies the table defaults itself). `lane` (migration
#: 210: `marketing_runs.lane` / `marketing_scripts.lane TEXT NOT NULL DEFAULT 'main'`): every row written before the
#: lanes, and every main-lane INSERT (which never sends the column), is the main lane's. `replacement` (migration 215:
#: `marketing_runs.replacement` / `marketing_scripts.replacement SMALLINT NOT NULL DEFAULT 0`): every row the engine
#: wrote before replacements, and every INSERT but a replacement's, is a day's own run (0) — the fake does NOT store
#: it when an INSERT omits it, so a test sees exactly what the INSERT sent.
_READ_DEFAULTS: Dict[str, Any] = {"lane": schemas.RUN_LANE_MAIN, "replacement": 0}


def _col(row: Dict[str, Any], col: str) -> Any:
    """A column, or a PostgREST `json->>key` text path into a JSONB column. A row without a `_READ_DEFAULTS` column
    reads as its default, as the real column would."""
    if col in _READ_DEFAULTS and col not in row:
        return _READ_DEFAULTS[col]
    if "->>" in col:
        base, key = col.split("->>", 1)
        doc = row.get(base)
        value = doc.get(key) if isinstance(doc, dict) else None
        if value is None:
            return None
        # `->>` renders a JSON value as TEXT: a string as itself, anything else as its JSON
        # (`false`, not Python's `False` — the publisher filters on `metadata->>dry_run = 'false'`).
        return value if isinstance(value, str) else json.dumps(value)
    return row.get(col)


class _Query:
    def __init__(self, table: "_Table", op: str, payload=None):
        self.t, self.op, self.payload = table, op, payload
        self.filters: List[Any] = []  # row predicates, AND-ed like PostgREST query params
        self._order: List[tuple] = []
        self._limit: Optional[int] = None
        self._negate = False

    def select(self, *_):
        return self

    @property
    def not_(self):
        self._negate = True
        return self

    def eq(self, col, val):
        # SQL: `NULL = x` is never true, so a NULL column matches no eq filter. A timestamptz
        # compares by INSTANT, not by text: `…+00:00` stored and `…Z` filtered are equal, as in
        # Postgres (the service renders filter timestamps in the `Z` form, see `_ts_filter`).
        # `metadata->>claim_nonce` is PostgREST's JSON text path (the caller-claim fence).
        assert not self._negate, "the fake models not_ only in front of is_ and in_"
        self.filters.append(lambda r, c=col, v=val: _col(r, c) is not None and _same_value(_col(r, c), v))
        return self

    def in_(self, col, values):
        # `col=in.(a,b)`: NULL is in no list — and NOT in no list either (`not.in` never matches a
        # NULL column, as in SQL). `col` may be a `json->>key` text path.
        neg, self._negate = self._negate, False
        wanted = [str(v) for v in values]

        def _in(r, c=col):
            v = _col(r, c)
            if v is None:
                return False
            return (str(v) not in wanted) if neg else (str(v) in wanted)

        self.filters.append(_in)
        return self

    def is_(self, col, val):
        # postgrest-py `is_(col, "null")` → `col=is.null`. Only NULL is modelled; anything else
        # fails loudly instead of being silently mis-simulated. `col` may be a `json->>key` path.
        assert val == "null", f"the fake models is_(col, 'null') only, got {val!r}"
        neg, self._negate = self._negate, False
        self.filters.append(lambda r, c=col: (_col(r, c) is not None) if neg else (_col(r, c) is None))
        return self

    def _cmp_filter(self, op, col, val):
        assert not self._negate, "the fake models not_ only in front of is_ and in_"
        self.filters.append(lambda r, c=col, v=val: _compare(_col(r, c), v, op))
        return self

    def lt(self, col, val):
        # `NULL < x` is never true; timestamps compare by instant, everything else as text.
        return self._cmp_filter("lt", col, val)

    def lte(self, col, val):
        return self._cmp_filter("lte", col, val)

    def gt(self, col, val):
        return self._cmp_filter("gt", col, val)

    def gte(self, col, val):
        return self._cmp_filter("gte", col, val)

    def order(self, col, *, desc=False, nullsfirst=None, **_k):
        self._order.append((col, desc, nullsfirst))
        return self

    def limit(self, n):
        self._limit = n
        return self

    def _matches(self, row):
        return all(f(row) for f in self.filters)

    def _sorted(self, rows):
        # ORDER BY is applied BEFORE LIMIT, as in Postgres, with its NULL placement defaults
        # (ASC → NULLS LAST, DESC → NULLS FIRST). Stable, so earlier keys stay primary. A `_READ_DEFAULTS` column a row
        # lacks orders as its default, as the real column would (migration 215: ORDER BY replacement).
        # A timestamptz orders by INSTANT, as in Postgres (`…-04:00` and `…+00:00` stamps of one run date compare as
        # times, not as text — the request function stamps a replacement's created_at in its own clock's zone).
        for col, desc, nullsfirst in reversed(self._order):
            nulls_first = desc if nullsfirst is None else nullsfirst
            present = sorted((r for r in rows if _col(r, col) is not None),
                             key=lambda r, c=col: _sort_value(_col(r, c)), reverse=desc)
            absent = [r for r in rows if _col(r, col) is None]
            rows = absent + present if nulls_first else present + absent
        return rows

    def execute(self):
        if self.op == "select":
            rows = self._sorted([dict(r) for r in self.t.rows if self._matches(r)])
            return _Result(rows if self._limit is None else rows[: self._limit])
        if self.op == "insert":
            row = dict(self.payload)
            if self.t.generated_id:
                row.setdefault("id", str(uuid.uuid4()))
            # Defaults BEFORE the unique check, as in Postgres; a column the row lacks is compared as its read
            # default (`_col`): the main lane's INSERT never sends `lane`, and its (run_date, 'main') must still
            # meet an existing main row (migration 210).
            for k, v in self.t.defaults.items():
                row.setdefault(k, v() if callable(v) else v)
            if self.t.stamp_created:
                # `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`: the INSERT's own clock — the stamp the service sent
                # (the test's NOW), else the wall clock. `get_run_by_date` orders by it (migration 215, review L7a).
                row.setdefault("created_at", row.get("updated_at") or row.get("started_at")
                               or datetime.now(timezone.utc).isoformat())
            for cols in self.t.unique:
                key = tuple(str(_col(row, c)) for c in cols)
                if any(tuple(str(_col(r, c)) for c in cols) == key for r in self.t.rows):
                    raise _unique_violation(cols)
            self.t.rows.append(row)
            return _Result([dict(row)])
        if self.op == "update":
            if self.t.fail_updates:
                # A test-injected ledger failure (a PostgREST 5xx, a dropped connection) on the
                # NEXT update of this table — nothing is written.
                raise self.t.fail_updates.pop(0)
            out = []
            for r in self.t.rows:
                if self._matches(r):
                    r.update(self.payload)
                    out.append(dict(r))
            return _Result(out)
        raise AssertionError(self.op)


class _Table:
    def __init__(self, unique, defaults=None, *, generated_id=True, stamp_created=False):
        self.rows: List[Dict[str, Any]] = []
        self.unique = unique
        self.defaults = defaults or {}
        #: True for a table whose INSERT stamps `created_at` (marketing_runs: the newest run of a (day, lane) is read by
        #: it, migration 215).
        self.stamp_created = stamp_created
        # False for a table whose PK is a natural key (marketing_scripts: run_id) — it has no
        # `id` column, so the fake must not invent one a caller could come to rely on.
        self.generated_id = generated_id
        #: Exceptions raised (one each, in order) by the next UPDATEs of this table.
        self.fail_updates: List[Exception] = []

    def select(self, *_):
        return _Query(self, "select")

    def insert(self, payload):
        return _Query(self, "insert", payload)

    def update(self, payload):
        return _Query(self, "update", payload)


class _Bucket:
    """An object is a PATH in `store`. Its listed `metadata` (size, mimetype — what Storage
    recorded for the upload) is `meta[path]` when a test set one, else the registered asset row's
    own bytes and content type: an upload that matches what was registered, the normal case."""

    def __init__(self, store, meta, assets):
        self.store, self.meta, self.assets = store, meta, assets

    def create_signed_upload_url(self, path):
        return {"signed_url": f"https://sb.example/upload/sign/marketing-media/{path}?token=t", "token": "t", "path": path}

    def exists(self, path):
        return path in self.store

    def _metadata(self, path):
        if path in self.meta:
            return self.meta[path]
        row = next((r for r in self.assets.rows if r.get("storage_path") == path), None)
        if row is None:
            return {"size": 0, "mimetype": "application/octet-stream"}
        return {"size": row.get("bytes"), "mimetype": row.get("content_type")}

    def list(self, prefix, options=None):
        name = (options or {}).get("search")
        return [{"name": p.rsplit("/", 1)[-1], "metadata": self._metadata(p)} for p in self.store
                if p.rsplit("/", 1)[0] == prefix and (not name or p.endswith(name))]

    def remove(self, paths):
        self.removed.extend(paths)
        for p in paths:
            self.store.discard(p)
        return [{"name": p} for p in paths]


class _Storage:
    def __init__(self, store, meta, assets):
        self.store, self.meta, self.assets = store, meta, assets
        self.removed: list = []

    def from_(self, _bucket):
        bucket = _Bucket(self.store, self.meta, self.assets)
        bucket.removed = self.removed
        return bucket


class FakeSupabase:
    def __init__(self):
        self.objects: set = set()
        #: path -> {"size", "mimetype"} overriding what the listing reports (a mismatch test).
        self.object_meta: dict = {}
        self.tables = {
            # migration 210: one run per (day, lane). `lane` (NOT NULL DEFAULT 'main') is NOT stored by the fake
            # when an INSERT omits it — it reads as 'main' (`_col`, `_READ_DEFAULTS`) — so a test can see exactly
            # what the INSERT sent (the main lane's never sends it). Migration 215: the key is (day, lane,
            # replacement); `replacement` (NOT NULL DEFAULT 0) reads as 0 when absent, exactly like `lane`.
            mrs.RUNS: _Table([("run_date", "lane", "replacement")],
                             {"stage": "planned", "status": "planned", "attempts": 0,
                              "timings": dict, "metadata": dict, "content_class": "A"}, stamp_created=True),
            mrs.ASSETS: _Table([("storage_path",)], {"metadata": dict}),
            # `metrics` defaults to {} like the real column (migration 170: NOT NULL DEFAULT '{}').
            mrs.POSTS: _Table([("idempotency_key",), ("run_id", "platform", "format")],
                              {"attempts": 0, "cost_micros": 0, "metadata": dict, "metrics": dict}),
            # migration 173: run_id is the PRIMARY KEY (first-write-wins selection claim).
            # migration 210: `lane` reads as 'main' when absent (`_READ_DEFAULTS`); insert_script sends it only off
            # the main lane.
            mrs.SCRIPTS: _Table([("run_id",)], {"status": "selected", "fact_sheet": dict,
                                                "violations": list, "generations": 0,
                                                "tokens_used": 0}, generated_id=False),
            # migration 173: PRIMARY KEY (campaign, day); written by smart_link's increment RPC
            # (not modelled — tests seed rows), read by the weekly digest.
            mrs.LINK_HITS: _Table([("campaign", "day")], {"hits": 0}, generated_id=False),
        }
        self.storage = _Storage(self.objects, self.object_meta, self.tables[mrs.ASSETS])
        #: Migration 215's two functions (`rpc`), modelled statement by statement over THIS fake's own rows
        #: (tests/_replacement_rpc_fake.py), so their writes land where the service reads. Its clock is `rpc_clock`
        #: (a test sets it; the wall clock otherwise).
        self.rpc_clock: Optional[datetime] = None
        self.replacement_rpc = ReplacementRpcFake(
            self.tables[mrs.RUNS].rows, self.tables[mrs.SCRIPTS].rows, self.tables[mrs.POSTS].rows,
            clock=lambda: self.rpc_clock or datetime.now(timezone.utc))

    def table(self, name):
        return self.tables[name]

    def rpc(self, name, params):
        return self.replacement_rpc.rpc(name, params)


def _declared_spotlight_lane(monkeypatch, settings_obj) -> None:
    """MARKETING_SPOTLIGHT_ENABLED / _WEEKDAYS / _HOUR_ET at their declared defaults (`Settings.model_fields`)."""
    from app.config import Settings

    for name in ("MARKETING_SPOTLIGHT_ENABLED", "MARKETING_SPOTLIGHT_WEEKDAYS", "MARKETING_SPOTLIGHT_HOUR_ET"):
        monkeypatch.setattr(settings_obj, name, Settings.model_fields[name].default)


@pytest.fixture
def svc(monkeypatch):
    fake = FakeSupabase()
    monkeypatch.setattr(mrs.settings, "MARKETING_RUN_STALE_SECONDS", 3600)
    monkeypatch.setattr(mrs.settings, "MARKETING_MAX_RUN_ATTEMPTS", 6)
    monkeypatch.setattr(mrs.settings, "MARKETING_AUTO_PUBLISH", False)
    # Batch 3: the three new switches at their declared defaults (no extra video post, the four posting days, no
    # trial Reels), whatever this machine's environment says.
    monkeypatch.setattr(mrs.settings, "MARKETING_VIDEO_EXTRA_PLATFORMS", "")
    monkeypatch.setattr(mrs.settings, "MARKETING_POST_WEEKDAYS", "mon,tue,thu,sat")
    monkeypatch.setattr(mrs.settings, "MARKETING_INSTAGRAM_TRIAL_MODE", "off")
    # The spotlight lane (migration 210) at its declared defaults — closed — whatever this machine's environment or
    # backend/.env says: `news_recent_limit()` and every claim gate read it. The tests that need it open say so (`_spot`).
    _declared_spotlight_lane(monkeypatch, mrs.settings)
    service = MarketingRunService(supabase=fake)
    service.fake = fake  # type: ignore[attr-defined]
    return service


def _server_copy(platform: str) -> Dict[str, Any]:
    return {"platform": platform, "title": f"Server title ({platform})",
            "caption": f"server copy for {platform}"}


_NONCES = iter(f"{i:032x}" for i in range(1, 10**6))


def _n() -> str:
    """A fresh claim nonce (hex, the shape the worker mints) — distinct per claim, so two
    claims in one test are two processes unless the test passes the same one on purpose."""
    return next(_NONCES)


def _holder(svc, run_id: str) -> mrs.CallerClaim:
    """The claim of whoever holds `run_id` NOW (its row's attempts + nonce): the caller every
    worker write in this file speaks as. Zombie claims are built explicitly where tested."""
    for r in svc.fake.tables[mrs.RUNS].rows:
        if r.get("id") == run_id:
            meta = r.get("metadata") if isinstance(r.get("metadata"), dict) else {}
            return mrs.CallerClaim(int(r.get("attempts") or 0), meta.get("claim_nonce") or "")
    return mrs.CallerClaim(1, "0" * 32)


def _asset_holder(svc, asset_id: str) -> mrs.CallerClaim:
    for a in svc.fake.tables[mrs.ASSETS].rows:
        if a.get("id") == asset_id:
            return _holder(svc, a.get("run_id"))
    return mrs.CallerClaim(1, "0" * 32)


#: The accepted script's disclaimer card and one card: what a rendered video may draw (§12.8).
_DISCLAIMER_CARD = "Educational only, not advice. Caydex · Sep 17, 2026"
_CARD = {"title": "Why it matters", "body": "A calm plan beats a loud market."}


async def _accept_script(svc, run_id: str, platforms, **extra) -> Dict[str, Any]:
    """Seed the run's ACCEPTED script (migration 173) carrying composed copy for `platforms` —
    what `create_posts` requires before it records any post (the caption is server-authored) —
    judged in `enforce` mode (anything else never becomes a post), with a card and a disclaimer
    card for a video to draw."""
    row = {
        "run_id": run_id, "status": "accepted", "source_ref": "money_moves:test-item",
        "template_id": "checklist", "generation_id": str(uuid.uuid4()),
        "output": {"posts": {p: _server_copy(p) for p in platforms}, "judge": {"mode": "enforce"},
                   "cards": [dict(_CARD)], "disclaimer_card": _DISCLAIMER_CARD},
        **extra,
    }
    created, ours = await svc.insert_script(row)
    assert ours, f"a script already existed for run {run_id}"
    return created


def _ready_voice(svc, run_id: str) -> Dict[str, Any]:
    """A ready, checked narration of `run_id` (seeded directly: its own registration check is
    tested elsewhere) — what a video's burned captions must come from."""
    rows = svc.fake.tables[mrs.ASSETS].rows
    existing = next((a for a in rows if a.get("run_id") == run_id and a.get("kind") == "audio"), None)
    if existing is not None:
        return existing
    voice = {"id": str(uuid.uuid4()), "run_id": run_id, "kind": "audio", "status": "ready",
             "storage_path": f"voice/{run_id}.m4a", "content_type": "audio/mp4", "bytes": 10,
             "sha256": "9" * 64, "metadata": {"words": [{"w": "hi", "s": 0.0, "e": 0.5, "line": 0}]}}
    rows.append(voice)
    return voice


def _video_metadata(svc, run_id: str) -> Dict[str, Any]:
    """What a well-behaved worker declares for a video: every string it drew (the card and the
    disclaimer card of the accepted script, the end card) and the narration its captions burn."""
    return {"onscreen_text": [_CARD["title"], _CARD["body"], _DISCLAIMER_CARD, "caydexinvest.com"],
            "voice_asset_id": _ready_voice(svc, run_id)["id"]}


async def _ready_asset(svc, run_id: str, sha: str = SHA) -> Dict[str, Any]:
    """A `ready` VIDEO of `run_id`: registered, uploaded (object in the fake bucket), verified."""
    asset, _ = await svc.register_asset(run_id, kind="video", ext="mp4", sha256=sha, size_bytes=1,
                                        metadata=_video_metadata(svc, run_id), claim=_holder(svc, run_id))
    svc.fake.objects.add(asset["storage_path"])
    return await svc.complete_asset(asset["id"], claim=_asset_holder(svc, asset["id"]))


# ── claim ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_first_claim_inserts_and_second_claim_sees_in_progress(svc):
    row, reason = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason == CLAIMED and row["status"] == "in_progress" and row["attempts"] == 1
    again, reason2 = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason2 == IN_PROGRESS and again["id"] == row["id"]
    assert len(svc.fake.tables[mrs.RUNS].rows) == 1


@pytest.mark.asyncio
async def test_failed_run_is_reclaimed_with_attempts_bumped_and_error_cleared(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    await svc.update_run(row["id"], status="failed", last_error="boom", finished=True)
    re, reason = await svc.claim_run(date(2026, 9, 17), worker_version="t2", dry_run=False, now=NOW, claim_nonce=_n())
    assert reason == CLAIMED
    assert re["attempts"] == 2 and re["last_error"] is None and re["finished_at"] is None
    assert re["worker_version"] == "t2" and re["dry_run"] is False


@pytest.mark.asyncio
async def test_stale_in_progress_is_reclaimed_but_fresh_is_not(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW - timedelta(hours=3), claim_nonce=_n())
    re, reason = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason == CLAIMED and re["attempts"] == 2
    _, reason2 = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason2 == IN_PROGRESS


@pytest.mark.asyncio
async def test_terminal_runs_are_never_reclaimed(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    await svc.update_run(row["id"], status="skipped", finished=True)
    _, reason = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason == ALREADY_DONE
    await svc.update_run(row["id"], status="media_ready")
    _, reason = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason == MEDIA_READY


@pytest.mark.asyncio
async def test_two_claimers_on_one_stale_snapshot_yield_exactly_one_winner(svc, monkeypatch):
    """Through `claim_run` itself: both claimers read the SAME stale `in_progress` snapshot
    (patched on the instance, which `claim_run` reads through `self`), then both write. The CAS
    is on `attempts` (which the re-claim increments), not on `status` (which the re-claim leaves
    at in_progress — a no-op guard, so both writers used to win). A STALE in_progress row, not a
    failed one: on `failed` the status guard alone would stop the second writer and hide a
    regression that drops `attempts`. Fresh nonces for both, or the nonce-recovery early return
    would skip the CAS altogether."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="orig", dry_run=True,
                                 now=NOW - timedelta(hours=3), claim_nonce="nonce-orig")
    snapshot = dict(svc.fake.tables[mrs.RUNS].rows[0])

    async def stale_read(_run_date, lane="main"):
        return dict(snapshot)

    monkeypatch.setattr(svc, "get_run_by_date", stale_read)
    a_row, a = await svc.claim_run(date(2026, 9, 17), worker_version="worker-a", dry_run=True, now=NOW,
                                   claim_nonce="nonce-aaaa")
    b_row, b = await svc.claim_run(date(2026, 9, 17), worker_version="worker-b", dry_run=True, now=NOW,
                                   claim_nonce="nonce-bbbb")
    assert (a, b) == (CLAIMED, IN_PROGRESS)
    stored = svc.fake.tables[mrs.RUNS].rows[0]
    assert stored["attempts"] == 2 and stored["worker_version"] == "worker-a"
    # the loser reports the WINNER's row (re-read through the unpatched get_run)
    assert b_row["worker_version"] == "worker-a" and b_row["metadata"]["claim_nonce"] == "nonce-aaaa"


@pytest.mark.asyncio
async def test_the_fake_ands_update_filters(svc):
    """Self-check of the fake the CAS tests stand on: a conditional UPDATE on a stale
    snapshot matches nothing once another writer bumped `attempts`."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW - timedelta(hours=3), claim_nonce=_n())
    table = svc.fake.tables[mrs.RUNS]
    # Interleave: both read the same stale snapshot, then both write.
    snap_a = dict(table.rows[0]); snap_b = dict(table.rows[0])

    async def reclaim(snapshot):
        upd = _Query(table, "update", {"status": "in_progress", "attempts": int(snapshot["attempts"]) + 1,
                                       "started_at": NOW.isoformat(), "updated_at": NOW.isoformat()})
        upd.eq("id", snapshot["id"]).eq("status", snapshot["status"]).eq("attempts", snapshot["attempts"])
        return upd.execute().data

    a = await reclaim(snap_a)
    b = await reclaim(snap_b)
    assert (len(a), len(b)) == (1, 0)
    assert table.rows[0]["attempts"] == 2  # not 3, not lost


@pytest.mark.asyncio
async def test_lost_claim_response_is_recovered_by_nonce(svc):
    row, r1 = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce="n0nce123")
    assert r1 == CLAIMED and row["metadata"]["claim_nonce"] == "n0nce123"
    again, r2 = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce="n0nce123")
    assert r2 == CLAIMED and again["id"] == row["id"] and again["attempts"] == 1
    other, r3 = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce="different")
    assert r3 == IN_PROGRESS


@pytest.mark.asyncio
async def test_resume_only_never_creates_and_resumes_a_failed_yesterday(svc):
    run, reason = await svc.claim_run(date(2026, 9, 16), worker_version="t", dry_run=True, now=NOW, resume_only=True, claim_nonce=_n())
    assert run is None and reason == NO_RUN
    assert svc.fake.tables[mrs.RUNS].rows == []
    row, _ = await svc.claim_run(date(2026, 9, 16), worker_version="t", dry_run=True, now=NOW - timedelta(hours=5), claim_nonce=_n())
    await svc.update_run(row["id"], status="failed", last_error="killed", finished=True)
    re, reason = await svc.claim_run(date(2026, 9, 16), worker_version="t", dry_run=True, now=NOW, resume_only=True, claim_nonce=_n())
    assert reason == CLAIMED and re["id"] == row["id"] and re["attempts"] == 2


@pytest.mark.asyncio
async def test_attempts_are_capped(svc, monkeypatch):
    monkeypatch.setattr(mrs.settings, "MARKETING_MAX_RUN_ATTEMPTS", 3)
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    for _ in range(2):
        await svc.update_run(row["id"], status="failed", finished=True)
        _, reason = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
        assert reason == CLAIMED
    await svc.update_run(row["id"], status="failed", finished=True)
    cur, reason = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason == ATTEMPTS_EXHAUSTED and cur["attempts"] == 3


@pytest.mark.asyncio
async def test_raw_ledger_errors_are_wrapped_not_leaked(svc, monkeypatch):
    class Boom(Exception):
        pass

    def explode(self):
        raise Boom("edge 520")

    monkeypatch.setattr(_Query, "execute", explode)
    with pytest.raises(mrs.MarketingRunError, match="get_run_by_date"):
        await svc.get_run_by_date(date(2026, 9, 17))


# ── update ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_update_merges_timings_and_metadata_instead_of_replacing(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    await svc.update_run(row["id"], stage="selected", timings={"select_s": 1.5}, metadata={"a": 1})
    upd = await svc.update_run(row["id"], stage="scripted", timings={"script_s": 2}, metadata={"b": 2})
    assert upd["stage"] == "scripted"
    assert upd["timings"] == {"select_s": 1.5, "script_s": 2.0}
    # The claim's own nonce stays alongside (the merge never drops a key it was not given).
    assert upd["metadata"] == {"a": 1, "b": 2, "claim_nonce": row["metadata"]["claim_nonce"]}
    assert upd.get("finished_at") is None


@pytest.mark.asyncio
async def test_update_rejects_unknown_stage_and_missing_run(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    with pytest.raises(ValueError):
        await svc.update_run(row["id"], stage="teleported")
    with pytest.raises(ValueError):
        await svc.update_run(row["id"], status="vanished")
    with pytest.raises(MarketingRunNotFound):
        await svc.update_run(str(uuid.uuid4()), stage="selected")


@pytest.mark.asyncio
async def test_last_error_is_truncated_to_the_column_budget(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    upd = await svc.update_run(row["id"], status="failed", last_error="x" * 5000)
    assert len(upd["last_error"]) == 2000


# ── assets ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_register_then_complete_asset_requires_the_object_to_exist(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    asset, upload = await svc.register_asset(row["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=12, claim=_holder(svc, row["id"]))
    assert asset["status"] == "pending_upload"
    assert asset["storage_path"] == "2026-09-17/manifest-aaaaaaaaaaaaaaaa.json"
    assert upload["path"] == asset["storage_path"] and upload["token"] == "t"
    assert upload["content_type"] == "application/json" and upload["bucket"] == "marketing-media"
    # The worker claims it uploaded, but nothing is in the bucket → refuse.
    with pytest.raises(MarketingAssetMissingInStorage):
        await svc.complete_asset(asset["id"], claim=_asset_holder(svc, asset["id"]))
    svc.fake.objects.add(asset["storage_path"])
    done = await svc.complete_asset(asset["id"], claim=_asset_holder(svc, asset["id"]))
    assert done["status"] == "ready"


@pytest.mark.asyncio
async def test_storage_outage_on_complete_is_a_ledger_error_not_asset_missing(svc, monkeypatch):
    """storage3.exists() answers False for ANY non-200 HEAD, so a 5xx used to read as 'the
    worker never uploaded' (409, terminal). The LIST (which also carries the size and type the
    object is verified against) raises on an outage."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    asset, _ = await svc.register_asset(row["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=1, claim=_holder(svc, row["id"]))

    def outage(self, prefix, options=None):
        raise RuntimeError("storage 520")

    monkeypatch.setattr(_Bucket, "list", outage)
    with pytest.raises(mrs.MarketingRunError, match="LIST failed"):
        await svc.complete_asset(asset["id"], claim=_asset_holder(svc, asset["id"]))


@pytest.mark.asyncio
async def test_re_registering_identical_bytes_returns_the_row_without_a_new_upload(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    a1, up1 = await svc.register_asset(row["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=1, claim=_holder(svc, row["id"]))
    # Not yet ready: a resumed run gets a FRESH signed URL for the same row.
    a2, up2 = await svc.register_asset(row["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=1, claim=_holder(svc, row["id"]))
    assert a2["id"] == a1["id"] and up2 is not None
    svc.fake.objects.add(a1["storage_path"])
    await svc.complete_asset(a1["id"], claim=_asset_holder(svc, a1["id"]))
    a3, up3 = await svc.register_asset(row["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=1, claim=_holder(svc, row["id"]))
    assert a3["id"] == a1["id"] and a3["status"] == "ready" and up3 is None
    assert len(svc.fake.tables[mrs.ASSETS].rows) == 1


@pytest.mark.asyncio
async def test_pending_row_whose_object_already_landed_is_finished_without_a_new_url(svc):
    """The wedge: PUT succeeded, process died before `complete`. The next tick must not be
    handed a URL it can only 409 against — the row is completed from the bucket's truth."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    a1, up1 = await svc.register_asset(row["id"], kind="audio", ext="m4a", sha256=SHA, size_bytes=1, claim=_holder(svc, row["id"]))
    assert up1 is not None and a1["status"] == "pending_upload"
    svc.fake.objects.add(a1["storage_path"])          # the bytes landed; complete never ran
    a2, up2 = await svc.register_asset(row["id"], kind="audio", ext="m4a", sha256=SHA, size_bytes=1, claim=_holder(svc, row["id"]))
    assert a2["id"] == a1["id"] and a2["status"] == "ready" and up2 is None


@pytest.mark.asyncio
async def test_existence_precheck_failure_still_mints_a_url(svc, monkeypatch):
    """A Storage blip on the pre-check must not block the upload path; the PUT will tell."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())

    def boom(self, prefix, options=None):
        raise RuntimeError("storage 520")

    monkeypatch.setattr(_Bucket, "list", boom)
    a, up = await svc.register_asset(row["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=1, claim=_holder(svc, row["id"]))
    assert a["status"] == "pending_upload" and up is not None


@pytest.mark.asyncio
async def test_register_asset_on_unknown_run_is_loud(svc):
    with pytest.raises(MarketingRunNotFound):
        await svc.register_asset(str(uuid.uuid4()), kind="video", ext="mp4", sha256=SHA, size_bytes=1, claim=_holder(svc, str(uuid.uuid4())))


# ── posts ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_posts_are_born_pending_review_and_recreation_is_idempotent(svc, monkeypatch):
    # A REAL run, so the AUTO_PUBLISH flip below is a live threat, not a dry-run no-op.
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    script = await _accept_script(svc, row["id"], ["x", "bluesky", "tiktok"])
    video = await _ready_asset(svc, row["id"])
    # The worker still sends its own words; the ACCEPTED script's copy is what gets recorded.
    specs = [{"platform": "x", "format": "text", "caption": "hi", "title": "worker title"},
             {"platform": "bluesky", "format": "text", "caption": "hi"},
             {"platform": "tiktok", "format": "video", "caption": "hi", "asset_ids": [video["id"]]}]
    first = await svc.create_posts(row["id"], specs, claim=_holder(svc, row["id"]))
    assert [p["status"] for p in first] == ["pending_review"] * 3
    assert [p["approved_by"] for p in first] == [None] * 3
    assert first[0]["idempotency_key"] == "2026-09-17:x:text"
    assert [p["caption"] for p in first] == [_server_copy(p)["caption"] for p in ("x", "bluesky", "tiktok")]
    assert first[0]["title"] == "Server title (x)"
    assert first[2]["asset_ids"] == [video["id"]]
    assert {p["metadata"]["generation_id"] for p in first} == {script["generation_id"]}

    # An admin approves one; a resumed worker re-sends the pairs → every row comes back
    # untouched: the approval is not reset, AUTO_PUBLISH flipped on in between does not approve
    # the text post that was born pending, and a re-rendered video does not re-point the post.
    await svc.mark_post(first[0]["id"], "approved", approved_by="admin", approved_at=NOW.isoformat())
    monkeypatch.setattr(mrs.settings, "MARKETING_AUTO_PUBLISH", True)
    rerender = await _ready_asset(svc, row["id"], sha="b" * 64)
    before = [dict(r) for r in svc.fake.tables[mrs.POSTS].rows]
    again = await svc.create_posts(row["id"], [*specs[:2], {**specs[2], "asset_ids": [rerender["id"]]}], claim=_holder(svc, row["id"]))
    assert [p["id"] for p in again] == [p["id"] for p in first]
    assert [p["status"] for p in again] == ["approved", "pending_review", "pending_review"]
    assert again[0]["approved_by"] == "admin" and again[2]["asset_ids"] == [video["id"]]
    assert svc.fake.tables[mrs.POSTS].rows == before  # re-creation wrote nothing


@pytest.mark.asyncio
async def test_auto_publish_births_posts_approved(svc, monkeypatch):
    monkeypatch.setattr(mrs.settings, "MARKETING_AUTO_PUBLISH", True)
    # A real (non-dry-run) run is the only one auto-publish may approve.
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    await _accept_script(svc, row["id"], ["bluesky"])
    posts = await svc.create_posts(row["id"], [{"platform": "bluesky", "format": "text"}], claim=_holder(svc, row["id"]))
    assert posts[0]["status"] == "approved" and posts[0]["approved_by"] == "auto"
    assert posts[0]["approved_at"] and posts[0]["caption"] == "server copy for bluesky"


@pytest.mark.asyncio
async def test_a_dry_run_day_never_auto_approves_and_marks_every_row(svc, monkeypatch):
    monkeypatch.setattr(mrs.settings, "MARKETING_AUTO_PUBLISH", True)
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    await _accept_script(svc, row["id"], ["x"])
    # `metadata` is not the worker's to write: it cannot talk a rehearsal out of dry-run.
    (post,) = await svc.create_posts(
        row["id"], [{"platform": "x", "format": "text", "metadata": {"dry_run": False}}], claim=_holder(svc, row["id"]))
    assert post["status"] == "pending_review" and post["metadata"]["dry_run"] is True
    assert post["approved_by"] is None and post["approved_at"] is None
    real, _ = await svc.claim_run(date(2026, 9, 18), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    await _accept_script(svc, real["id"], ["x"])
    (p2,) = await svc.create_posts(real["id"], [{"platform": "x", "format": "text"}], claim=_holder(svc, real["id"]))
    assert p2["status"] == "approved" and p2["metadata"]["dry_run"] is False


_ENFORCED = {"mode": "enforce"}


@pytest.mark.parametrize(
    "script",
    [
        # accepted is the ONLY status whose output may be posted
        {"status": "generating", "output": {"posts": {"x": _server_copy("x")}}},
        {"status": "rejected", "output": {"posts": {"x": _server_copy("x")}}},
        # accepted, but the package is missing or malformed (a hand-edited / truncated row)
        {"status": "accepted", "output": None},
        {"status": "accepted", "output": ["not", "a", "package"]},
        {"status": "accepted", "output": {"posts": [_server_copy("x")], "judge": _ENFORCED}},
        {"status": "accepted", "output": {"posts": {"x": "bare caption string"}, "judge": _ENFORCED}},
        {"status": "accepted", "output": {"posts": {"x": {**_server_copy("x"), "caption": ""}}, "judge": _ENFORCED}},
        {"status": "accepted", "output": {"posts": {"x": {**_server_copy("x"), "caption": None}}, "judge": _ENFORCED}},
    ],
)
@pytest.mark.asyncio
async def test_create_posts_refuses_an_unusable_script_and_writes_nothing(svc, script):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    # A lesson template id (drop 2: the post gate reads the class from the SCRIPT's template id, so a row
    # without one is the 422 class refusal — tested below — not the unusable-copy refusal under test here).
    await svc.insert_script({"run_id": row["id"], "template_id": "checklist", **script})
    # Even a worker caption cannot stand in for the missing server copy.
    with pytest.raises(mrs.MarketingScriptNotReady):
        await svc.create_posts(row["id"], [{"platform": "x", "format": "text", "caption": "hi"}], claim=_holder(svc, row["id"]))
    assert svc.fake.tables[mrs.POSTS].rows == []


@pytest.mark.asyncio
async def test_create_posts_on_an_unknown_run_is_not_found(svc):
    with pytest.raises(MarketingRunNotFound):
        await svc.create_posts(str(uuid.uuid4()), [{"platform": "x", "format": "text"}], claim=_holder(svc, str(uuid.uuid4())))
    assert svc.fake.tables[mrs.POSTS].rows == []


@pytest.mark.asyncio
async def test_mark_post_rejects_unknown_columns_and_statuses(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    await _accept_script(svc, row["id"], ["x"])
    (post,) = await svc.create_posts(row["id"], [{"platform": "x", "format": "text"}], claim=_holder(svc, row["id"]))
    with pytest.raises(ValueError, match="not writable"):
        await svc.mark_post(post["id"], "published", run_id="other")
    with pytest.raises(ValueError, match="unknown post status"):
        await svc.mark_post(post["id"], "teleported")
    ok = await svc.mark_post(post["id"], "published", cost_micros=15000, external_id="tw-1")
    assert ok["cost_micros"] == 15000


@pytest.mark.asyncio
async def test_claim_post_is_atomic_on_status(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    await _accept_script(svc, row["id"], ["x"])
    (post,) = await svc.create_posts(row["id"], [{"platform": "x", "format": "text"}], claim=_holder(svc, row["id"]))
    assert await svc.claim_post(post["id"]) is None  # pending_review is not claimable
    await svc.mark_post(post["id"], "approved")
    first = await svc.claim_post(post["id"])
    assert first["status"] == "queued" and first["claimed_at"]
    assert await svc.claim_post(post["id"]) is None  # second tick loses
    assert [p["id"] for p in await svc.list_posts("queued")] == [post["id"]]


# ── scripts (migration 173) — the ledger primitives script_service builds on ────


@pytest.mark.asyncio
async def test_insert_script_is_first_write_wins(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    mine, ours = await svc.insert_script({"run_id": row["id"], "status": "selected",
                                          "source_ref": "journey:a"})
    assert ours and mine["generations"] == 0 and "id" not in mine  # PK is run_id
    theirs, ours2 = await svc.insert_script({"run_id": row["id"], "status": "rest_day"})
    assert not ours2 and theirs["status"] == "selected" and theirs["source_ref"] == "journey:a"
    assert len(svc.fake.tables[mrs.SCRIPTS].rows) == 1


@pytest.mark.asyncio
async def test_update_script_where_is_a_cas_on_the_observed_columns_null_included(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    rid = row["id"]
    await svc.insert_script({"run_id": rid, "status": "selected"})
    lease = {"status": "generating", "generation_id": "g1", "lease_until": NOW.isoformat()}
    won = await svc.update_script_where(rid, lease, expect={"status": "selected", "generation_id": None})
    assert won["generation_id"] == "g1" and won["updated_at"]
    # A second writer that observed the same NULL generation_id loses (IS NULL, not `= 'None'`).
    assert await svc.update_script_where(rid, {**lease, "generation_id": "g2"},
                                         expect={"generation_id": None}) is None
    # A fenced write carrying a generation id that does not hold the lease is a no-op.
    assert await svc.update_script_where(rid, {"status": "rejected"}, expect={"generation_id": "g2"}) is None
    (stored,) = svc.fake.tables[mrs.SCRIPTS].rows
    assert (stored["status"], stored["generation_id"]) == ("generating", "g1")
    # The holder's own fenced terminal write lands.
    done = await svc.update_script_where(rid, {"status": "accepted", "lease_until": None},
                                         expect={"generation_id": "g1", "status": "generating"})
    assert done["status"] == "accepted" and done["lease_until"] is None


@pytest.mark.asyncio
async def test_recent_source_refs_are_newest_first_strictly_before_the_day_and_skip_rest_days(svc):
    # Read from marketing_scripts (run_date is written in the selecting INSERT). Scrambled
    # insertion order, a rest day (NULL source_ref) as the newest past run, the day itself and
    # a later day present: none of those may leak into "recent". A run whose MIRROR says
    # "mirror-only" but that has no script row is not a pick either — the mirror is never read.
    days = [("2026-09-11", "b"), ("2026-09-15", "future"), ("2026-09-10", "a"),
            ("2026-09-14", "today"), ("2026-09-13", None), ("2026-09-12", "c")]
    for d, ref in days:
        run, _ = await svc.claim_run(date.fromisoformat(d), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
        await svc.insert_script({"run_id": run["id"], "run_date": d,
                                 "status": "selected" if ref else "rest_day", "source_ref": ref})
    ghost, _ = await svc.claim_run(date(2026, 9, 9), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    await svc.update_run(ghost["id"], source_ref="mirror-only")
    before = date(2026, 9, 14)
    assert await svc.recent_source_refs(before, 2) == ["c", "b"]
    assert await svc.recent_source_refs(before, 5) == ["c", "b", "a"]
    assert await svc.recent_source_refs(before, 1) == ["c"]
    assert await svc.recent_source_refs(before, 0) == []
    assert await svc.recent_source_refs(date(2026, 9, 10), 3) == []  # nothing strictly earlier


def test_schema_constants_match_the_migration_check_constraints():
    """The CHECK lists in 170 and the tuples in schemas/marketing.py must agree, or a
    valid-looking request 23514s with a message that names nothing.

    The bucket's MIME allow-list is compared against the LATEST migration that sets it (170's
    INSERT, then 173's UPDATE): an older setter is superseded, not wrong, and asserting against
    170 forever would pin the text/html the worker must no longer be able to upload."""
    import re
    from pathlib import Path

    migrations = Path(__file__).resolve().parents[1] / "database" / "migrations"

    def strip_comments(text: str) -> str:
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        return "\n".join(re.sub(r"--.*$", "", line) for line in text.splitlines())

    sql = strip_comments((migrations / "170_marketing_engine.sql").read_text())

    def check_values(column: str) -> set:
        m = re.search(rf"{column}\s+TEXT[^,]*?CHECK \({column} IN \(([^)]*)\)\)", sql, re.S)
        assert m, f"no CHECK found for {column}"
        return set(re.findall(r"'([a-z_A-Z]+)'", m.group(1)))

    assert check_values("status") == set(schemas.RUN_STATUSES)  # first `status` CHECK is runs
    assert check_values("stage") == set(schemas.RUN_STAGES)
    # content_class: 170's inline CHECK is SUPERSEDED by 190's named one (drop 2 widened it to A/C/F),
    # so it is compared against the LATEST migration that ADDs the named constraint —
    # test_content_class_check_reads_the_latest_migration_that_adds_it. 170's list must stay a subset.
    assert check_values("content_class") <= set(schemas.CONTENT_CLASSES)
    assert check_values("kind") == set(schemas.ASSET_KINDS)
    assert check_values("platform") == set(schemas.POST_PLATFORMS)
    assert check_values("format") == set(schemas.POST_FORMATS)
    # posts.status is the SECOND status CHECK in the file
    statuses = re.findall(r"status\s+TEXT[^,]*?CHECK \(status IN \(([^)]*)\)\)", sql, re.S)
    assert len(statuses) == 3, "expected runs, assets and posts status CHECKs"
    assert set(re.findall(r"'([a-z_]+)'", statuses[1])) == set(schemas.ASSET_STATUSES)
    assert set(re.findall(r"'([a-z_]+)'", statuses[2])) == set(schemas.POST_STATUSES)

    # The bucket's mime allow-list: every `INSERT INTO` / `UPDATE storage.buckets` statement
    # that names the marketing-media bucket and sets allowed_mime_types, in migration order.
    # A setter that is not an ARRAY literal (e.g. `= NULL`, which allows EVERY type) fails
    # here rather than being skipped.
    setters = []
    for path in sorted(migrations.glob("[0-9][0-9][0-9]_*.sql")):
        for stmt in strip_comments(path.read_text()).split(";"):
            if not re.match(r"\s*(?:INSERT\s+INTO|UPDATE)\s+storage\.buckets\b", stmt, re.I):
                continue
            if "'marketing-media'" not in stmt or not re.search(r"\ballowed_mime_types\b", stmt, re.I):
                continue
            arr = re.search(r"ARRAY\s*\[([^\]]*)\]", stmt, re.I)
            assert arr, (
                f"{path.name} sets the marketing-media allowed_mime_types to something that is "
                f"not an ARRAY literal (NULL = every type allowed): {stmt.strip()[:200]}"
            )
            setters.append((path.name, set(re.findall(r"'([^']*)'", arr.group(1)))))
    names = [n for n, _ in setters]
    assert names[:1] == ["170_marketing_engine.sql"] and any(n.startswith("173_") for n in names), (
        f"the bucket-setter scan no longer sees 170's INSERT and 173's UPDATE: {names}"
    )
    latest_name, latest = setters[-1]
    expected = set(schemas.ASSET_EXTENSIONS.values())
    assert latest == expected, (
        f"{latest_name} (the latest setter) allows {sorted(latest)}; ASSET_EXTENSIONS serves "
        f"{sorted(expected)}. Keep them equal: an extra type is an upload nothing registers, a "
        "missing one is a 4xx on the worker's signed PUT."
    )
    assert not any(t.startswith("text/") for t in latest), (
        f"{latest_name}: a PUBLIC brand bucket must not accept text/* — a compromised worker "
        "could host a phishing page under the brand (migration 173 §F)"
    )


def _migration_sql(prefix: str) -> "tuple":
    """(path, SQL with comments stripped) of the ONE migration numbered `prefix`."""
    import re
    from pathlib import Path

    (path,) = sorted(
        (Path(__file__).resolve().parents[1] / "database" / "migrations").glob(f"{prefix}_*.sql")
    )
    text = re.sub(r"/\*.*?\*/", "", path.read_text(), flags=re.S)
    return path, "\n".join(re.sub(r"--.*$", "", line) for line in text.splitlines())


def test_migration_176_adds_the_caps_and_run_date_the_script_service_writes():
    """173 was APPLIED before the hardening review added three columns, and its CREATE TABLE IF
    NOT EXISTS is skipped on an existing table — so the delta lives in 176, and 176 must carry
    it in a form that works on the LIVE table (ALTER … ADD COLUMN IF NOT EXISTS), not only on a
    fresh database:

    * `reject_reason` CHECK ⊆ the reasons the service writes and the worker maps, NULL allowed — a
      SUBSET since 210 added `nothing_qualified` (superseded like content_class; the LATEST migration
      that adds the named CHECK must equal them —
      test_reject_reason_check_reads_the_latest_migration_that_adds_it);
    * `run_date` ends NOT NULL (selection's `recent` reads it) and is backfilled from the run
      BEFORE the constraint, so a pre-existing row cannot fail the migration;
    * `content_rejections` NOT NULL DEFAULT 0 (the content cap counts from it);
    * the recent-picks index on run_date exists."""
    import re

    path, sql = _migration_sql("176")

    def add_column(name: str) -> str:
        m = re.search(rf"ALTER\s+TABLE\s+public\.marketing_scripts\s+ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS\s+"
                      rf"{name}\b(.*?);", sql, re.S | re.I)
        assert m, f"{path.name} does not ADD COLUMN IF NOT EXISTS {name} on public.marketing_scripts"
        return m.group(1)

    rr = add_column("reject_reason")
    assert re.match(r"\s*TEXT\b", rr, re.I), rr
    cm = re.search(r"CHECK\s*\((.*)\)", rr, re.S | re.I)
    assert cm, "no reject_reason CHECK"
    assert set(re.findall(r"'([a-z_]+)'", cm.group(1))) <= set(schemas.SCRIPT_REJECT_REASONS)
    assert set(re.findall(r"'([a-z_]+)'", cm.group(1))) == {
        "content", "writer_unavailable", "empty_pool", "source_ineligible"}     # 176 as applied, frozen
    assert re.search(r"reject_reason\s+IS\s+NULL", cm.group(1), re.I), "reject_reason must allow NULL"

    assert re.search(r"\bINTEGER\s+NOT\s+NULL\s+DEFAULT\s+0", add_column("content_rejections"), re.I)

    assert re.match(r"\s*DATE\s*$", add_column("run_date"), re.I), "run_date is added nullable, then backfilled"
    backfill = re.search(r"UPDATE\s+public\.marketing_scripts\b.*?SET\s+run_date\s*=.*?"
                         r"FROM\s+public\.marketing_runs\b.*?run_date\s+IS\s+NULL\s*;", sql, re.S | re.I)
    not_null = re.search(r"ALTER\s+TABLE\s+public\.marketing_scripts\s+ALTER\s+COLUMN\s+run_date\s+"
                         r"SET\s+NOT\s+NULL\s*;", sql, re.I)
    assert backfill and not_null and backfill.start() < not_null.start(), (
        "run_date must be backfilled from marketing_runs BEFORE SET NOT NULL")

    assert re.search(r"CREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+\w+\s+ON\s+public\.marketing_scripts\s*"
                     r"\(\s*run_date\s*\)", sql, re.I), "the recent-picks read needs its index"
    assert re.search(r"^\s*BEGIN\s*;", sql, re.M) and re.search(r"^\s*COMMIT\s*;", sql, re.M)


def test_migration_173_matches_the_script_statuses_and_the_link_contract():
    """173 against the code that will write it:

    * `marketing_scripts.status` CHECK == `schemas.SCRIPT_STATUSES` (a status the service
      writes that the CHECK lacks is a 23514 on the kick path; one the schema lacks is a row
      the service cannot read back), and `run_id` is the PK (first-write-wins selection);
    * `marketing_link_hits.campaign` CHECK admits every campaign the smart link can emit
      (a platform, or the `other` fallback) and nothing hostile — the value comes from a
      public URL, and a rejected key would fail its flush forever;
    * the increment RPC is INVOKER with a pinned search_path and stays off the public RPC
      surface (INVOKER is why `test_security_definer_grants` does not cover it)."""
    import re
    from pathlib import Path

    (path,) = sorted(
        (Path(__file__).resolve().parents[1] / "database" / "migrations").glob("173_*.sql")
    )
    text = re.sub(r"/\*.*?\*/", "", path.read_text(), flags=re.S)
    sql = "\n".join(re.sub(r"--.*$", "", line) for line in text.splitlines())

    def table_body(name: str) -> str:
        # Bound to ONE CREATE TABLE statement so a CHECK in the other table cannot vouch.
        m = re.search(
            rf"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+public\.{name}\s*\((.*?)\n\)\s*;", sql, re.S | re.I
        )
        assert m, f"{path.name} no longer creates public.{name}"
        return m.group(1)

    scripts = table_body("marketing_scripts")
    m = re.search(r"\bstatus\s+TEXT[^,]*?CHECK\s*\(\s*status\s+IN\s*\(([^)]*)\)\s*\)", scripts, re.S | re.I)
    assert m, "no status CHECK on marketing_scripts"
    assert set(re.findall(r"'([a-z_]+)'", m.group(1))) == set(schemas.SCRIPT_STATUSES)
    default = re.search(r"\bstatus\s+TEXT[^,]*?DEFAULT\s+'([a-z_]+)'", scripts, re.S | re.I)
    assert default and default.group(1) in schemas.SCRIPT_STATUSES, "status DEFAULT outside the CHECK"
    assert re.search(
        r"\brun_id\s+UUID\s+PRIMARY\s+KEY\s+REFERENCES\s+public\.marketing_runs\s*\(\s*id\s*\)"
        r"\s+ON\s+DELETE\s+RESTRICT", scripts, re.I,
    ), "run_id must be the PRIMARY KEY (the selection claim) and RESTRICT like 170's children"
    # 169's lesson, BEFORE the snapshot can see these tables: a service_role policy without a
    # service_role GRANT admits nobody, and RLS must be on.
    for table in ("marketing_scripts", "marketing_link_hits"):
        assert re.search(rf"GRANT\s+ALL\s+ON\s+(?:TABLE\s+)?public\.{table}\s+TO\s+service_role\s*;",
                         sql, re.I), f"{table}: no service_role GRANT"
        assert re.search(rf"ALTER\s+TABLE\s+public\.{table}\s+ENABLE\s+ROW\s+LEVEL\s+SECURITY",
                         sql, re.I), f"{table}: RLS not enabled"

    hits = table_body("marketing_link_hits")
    cm = re.search(r"CHECK\s*\(\s*campaign\s*~\s*'([^']*)'\s*\)", hits, re.I)
    assert cm, "no campaign CHECK on marketing_link_hits"
    pattern = cm.group(1)
    assert pattern.startswith("^") and pattern.endswith("$"), f"campaign CHECK is unanchored: {pattern}"
    # fullmatch on the unanchored body: Python's `$` admits a trailing newline, Postgres' does not.
    campaign = re.compile(pattern[1:-1])
    for ok in (*schemas.POST_PLATFORMS, "other", "a" * 40):
        assert campaign.fullmatch(ok), f"the campaign CHECK rejects {ok!r}, which the smart link emits"
    for bad in ("", "a" * 41, "TikTok", "x/y", "../x", "x\n", "tik tok", "tiktok%2f", "été"):
        assert not campaign.fullmatch(bad), f"the campaign CHECK admits hostile {bad!r}"

    fn = re.search(
        r"CREATE\s+OR\s+REPLACE\s+FUNCTION\s+public\.increment_marketing_link_hits\s*\(.*?\)"
        r"\s*RETURNS\s+BIGINT(.*?)\$\$", sql, re.S | re.I,
    )
    assert fn, f"{path.name} no longer defines increment_marketing_link_hits(...) RETURNS BIGINT"
    assert re.search(r"SECURITY\s+INVOKER", fn.group(1), re.I), "the RPC must stay INVOKER"
    assert not re.search(r"SECURITY\s+DEFINER", fn.group(1), re.I)
    assert re.search(r"SET\s+search_path\s*=\s*public\s*,\s*pg_temp", fn.group(1), re.I)
    rev = re.search(
        r"REVOKE\s+ALL\s+ON\s+FUNCTION\s+public\.increment_marketing_link_hits\s*\([^)]*\)"
        r"\s+FROM\s+([^;]+);", sql, re.I,
    )
    assert rev, "the RPC is not revoked"
    assert {r.strip().lower() for r in rev.group(1).split(",")} >= {"public", "anon", "authenticated"}
    grants = re.findall(
        r"GRANT\s+[A-Z ,]+?\s+ON\s+FUNCTION\s+public\.increment_marketing_link_hits\s*\([^)]*\)"
        r"\s+TO\s+([^;]+);", sql, re.I,
    )
    assert [g.strip().lower() for g in grants] == ["service_role"], grants


# ── held runs: the window + liveness a kick needs before any writer spend ──────


def test_held_problem_matrix():
    today = date(2026, 9, 17)
    fresh = (NOW - timedelta(minutes=5)).isoformat()
    base = {"status": "in_progress", "run_date": today.isoformat(), "started_at": fresh}

    def problem(**over):
        return held_problem({**base, **over}, now=NOW, today=today, stale_seconds=2700)

    assert problem() is None
    assert problem(run_date=(today - timedelta(days=1)).isoformat()) is None  # yesterday's resume
    for bad in ({"status": "skipped"}, {"status": "failed"}, {"status": "planned"},
                {"run_date": (today - timedelta(days=2)).isoformat()},
                {"run_date": (today + timedelta(days=1)).isoformat()},
                {"run_date": "not a date"},
                {"started_at": None},
                {"started_at": (NOW - timedelta(hours=2)).isoformat()}):
        assert problem(**bad) is not None, bad
    # liveness is the LATER of started_at / updated_at, exactly decide_claim's
    assert problem(started_at=(NOW - timedelta(hours=2)).isoformat(),
                   updated_at=(NOW - timedelta(minutes=1)).isoformat()) is None
    assert claim_window_ok(today, today) and not claim_window_ok(today - timedelta(days=2), today)


# ── the attempts cap closes an abandoned day ───────────────────────────────────


@pytest.mark.asyncio
async def test_an_abandoned_run_at_the_cap_is_closed_failed_exactly_once(svc, monkeypatch, caplog):
    import logging

    monkeypatch.setattr(mrs.settings, "MARKETING_MAX_RUN_ATTEMPTS", 2)
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW - timedelta(hours=5), claim_nonce=_n())
    _, r2 = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW - timedelta(hours=4), claim_nonce=_n())
    assert r2 == CLAIMED  # attempt 2 … which is killed too: stale in_progress at the cap
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        cur, reason = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
        again, reason2 = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason == reason2 == ATTEMPTS_EXHAUSTED
    stored = svc.fake.tables[mrs.RUNS].rows[0]
    assert stored["status"] == "failed" and stored["finished_at"] and stored["attempts"] == 2
    assert "attempts exhausted" in stored["last_error"] and cur["status"] == "failed"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "ABANDONED" in r.getMessage()]
    assert len(warnings) == 1  # the transition, not every later tick


@pytest.mark.asyncio
async def test_a_live_run_at_the_cap_is_never_closed_under_its_worker(svc, monkeypatch):
    monkeypatch.setattr(mrs.settings, "MARKETING_MAX_RUN_ATTEMPTS", 1)
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    _, reason = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason == IN_PROGRESS and svc.fake.tables[mrs.RUNS].rows[0]["status"] == "in_progress"


@pytest.mark.asyncio
async def test_closing_an_exhausted_run_loses_cleanly_to_a_late_workers_own_write(svc, monkeypatch):
    """The close is a CAS on the observed (status, attempts): a late worker that recorded its
    own `failed` in between keeps its last_error."""
    monkeypatch.setattr(mrs.settings, "MARKETING_MAX_RUN_ATTEMPTS", 1)
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW - timedelta(hours=5), claim_nonce=_n())
    snapshot = dict(svc.fake.tables[mrs.RUNS].rows[0])  # stale in_progress, attempts 1
    svc.fake.tables[mrs.RUNS].rows[0].update({"status": "failed", "last_error": "late worker: boom"})

    async def stale_read(_d, lane="main"):
        return dict(snapshot)

    monkeypatch.setattr(svc, "get_run_by_date", stale_read)
    cur, reason = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason == ATTEMPTS_EXHAUSTED and cur["last_error"] == "late worker: boom"
    assert svc.fake.tables[mrs.RUNS].rows[0]["last_error"] == "late worker: boom"


# ── the worker writes only its own live run ────────────────────────────────────


@pytest.mark.asyncio
async def test_the_worker_writes_only_its_own_in_progress_run(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW,
                                 claim_nonce="nonce-real")
    rid = row["id"]
    upd = await svc.update_run(rid, stage="selected", worker=True, claim=_holder(svc, rid))
    assert upd["stage"] == "selected"
    for bad in ("in_progress", "planned", "published"):
        with pytest.raises(MarketingRequestInvalid):
            await svc.update_run(rid, status=bad, worker=True, claim=_holder(svc, rid))
    with pytest.raises(MarketingRequestInvalid):
        await svc.update_run(rid, stage="planned", worker=True, claim=_holder(svc, rid))  # backwards
    # claim_nonce is trusted by decide_claim AHEAD of the attempts cap: never the worker's to set
    upd = await svc.update_run(rid, metadata={"claim_nonce": "forged-nonce", "preflight": {"ok": 1}}, worker=True, claim=_holder(svc, rid))
    assert upd["metadata"]["claim_nonce"] == "nonce-real" and upd["metadata"]["preflight"] == {"ok": 1}
    # K1: nor `closed` — close_finished_runs' record of WHY it closed a day, which the weekly digest prints
    upd = await svc.update_run(rid, metadata={"closed": {"reason": "posted", "posts": {"published": 9}},
                                              "voice_asset_id": "a1"}, worker=True, claim=_holder(svc, rid))
    assert "closed" not in upd["metadata"] and upd["metadata"]["voice_asset_id"] == "a1"
    assert "closed" not in svc.fake.tables[mrs.RUNS].rows[0]["metadata"]
    _, reason = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW,
                                    claim_nonce="forged-nonce")
    assert reason == IN_PROGRESS
    await svc.update_run(rid, status="skipped", finished=True, worker=True, claim=_holder(svc, rid))
    with pytest.raises(MarketingRunNotHeld):
        await svc.update_run(rid, status="failed", worker=True, claim=_holder(svc, rid))  # a closed day stays closed
    assert svc.fake.tables[mrs.RUNS].rows[0]["status"] == "skipped"
    # the SERVER's own writes (the selection mirror) are not fenced
    await svc.update_run(rid, source_ref="journey:x")


def test_the_server_owned_run_metadata_keys():
    """K1: `claim_nonce` (trusted by decide_claim ahead of the attempts cap) and `closed` (why
    close_finished_runs closed the day — printed by the weekly digest) are written by the server only.
    Drop 1 (compat F2): so is `worker_capabilities` — what the claiming worker declared it can render."""
    # Drop 2: `series` / `series_trail` (the day's news series and its fallback chain, mirrored from
    # the script's fact sheet) are the server's too.
    # Migration 215 (owner decision 2026-11-27, "🔄 Next company"): the replacement keys, appended LAST — what a run
    # was replaced by / restored from, and on the replacement what it replaces, its notice and why it was closed unrun.
    assert set(schemas.SERVER_OWNED_RUN_METADATA) == {"claim_nonce", "closed", "worker_capabilities",
                                                      "series", "series_trail", "replaced_by", "replacement_request",
                                                      "replacement_reported", "replacement_expired", "restored_from"}
    assert len(set(schemas.SERVER_OWNED_RUN_METADATA)) == len(schemas.SERVER_OWNED_RUN_METADATA)
    assert schemas.RUN_WORKER_CAPABILITIES_KEY in schemas.SERVER_OWNED_RUN_METADATA


@pytest.mark.asyncio
async def test_a_worker_patch_can_never_write_the_replacement_keys(svc, caplog):
    """Migration 215: the worker HOLDS a replacement run, whose metadata says what it replaces (and, later, that the
    owner was told how it ended). A worker PATCH carrying any replacement key is stripped (logged WARNING); the
    keys the server wrote stay, and every other key lands."""
    import logging

    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    rid = row["id"]
    stored = svc.fake.tables[mrs.RUNS].rows[0]
    stored["metadata"]["replacement_request"] = {"at": "2026-09-17T20:00:00+00:00", "from_run_id": "r0",
                                                 "from_source_ref": "news:money_map:NVDA:2026"}
    planted = {key: {"planted": True} for key in schemas.SERVER_OWNED_RUN_METADATA[5:]}
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        upd = await svc.update_run(rid, metadata={**planted, "note": "kept"}, worker=True, claim=_holder(svc, rid))
    meta = upd["metadata"]
    assert meta["note"] == "kept"
    assert meta["replacement_request"]["from_source_ref"] == "news:money_map:NVDA:2026"
    for key in ("replaced_by", "replacement_reported", "replacement_expired", "restored_from"):
        assert key not in meta, key
    warned = [r.getMessage() for r in caplog.records if "server-owned metadata" in r.getMessage()]
    assert warned and all(k in warned[0] for k in planted)


@pytest.mark.asyncio
async def test_a_worker_patch_can_never_plant_a_close_record(svc, caplog):
    """K1: the worker closes its own day `skipped` and smuggles `metadata.closed` with it. The digest reads
    `closed.reason` for a skipped day without a skip_reason, so a planted one would explain the day in
    the least-trusted process's words. The key is dropped (logged WARNING); every other key lands."""
    import logging

    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    rid = row["id"]
    planted = {"closed": {"at": "2026-09-17T22:00:00+00:00", "reason": "posted", "posts": {"published": 9},
                          "skip_reasons": {}},
               "claim_nonce": "f" * 32, "note": "kept"}
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        upd = await svc.update_run(rid, status="skipped", finished=True, metadata=planted, worker=True,
                                   claim=_holder(svc, rid))
    stored = svc.fake.tables[mrs.RUNS].rows[0]
    assert upd["status"] == stored["status"] == "skipped"
    assert "closed" not in stored["metadata"] and stored["metadata"]["note"] == "kept"
    assert stored["metadata"]["claim_nonce"] == row["metadata"]["claim_nonce"]
    assert any("server-owned metadata" in r.getMessage() and "closed" in r.getMessage() for r in caplog.records)
    # a PATCH that carries nothing but server-owned keys writes no metadata at all
    row2, _ = await svc.claim_run(date(2026, 9, 18), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    upd2 = await svc.update_run(row2["id"], stage="selected", metadata={"closed": {"reason": "mixed"}}, worker=True,
                                claim=_holder(svc, row2["id"]))
    assert upd2["stage"] == "selected" and "closed" not in upd2["metadata"]


@pytest.mark.asyncio
async def test_the_worker_fence_is_in_the_update_not_only_in_the_read(svc, monkeypatch):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    snapshot = dict(svc.fake.tables[mrs.RUNS].rows[0])
    svc.fake.tables[mrs.RUNS].rows[0]["status"] = "skipped"  # closed between the read and the write

    async def stale(_rid):
        return dict(snapshot)

    monkeypatch.setattr(svc, "get_run", stale)
    with pytest.raises(MarketingRunNotHeld):
        await svc.update_run(row["id"], status="failed", last_error="zombie", worker=True, claim=_holder(svc, row["id"]))
    assert svc.fake.tables[mrs.RUNS].rows[0]["status"] == "skipped"


@pytest.mark.asyncio
async def test_assets_and_posts_are_refused_on_a_closed_run(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    await _accept_script(svc, row["id"], ["x"])
    await svc.update_run(row["id"], status="skipped", finished=True)
    with pytest.raises(MarketingRunNotHeld):
        await svc.register_asset(row["id"], kind="video", ext="mp4", sha256=SHA, size_bytes=1, claim=_holder(svc, row["id"]))
    with pytest.raises(MarketingRunNotHeld):
        await svc.create_posts(row["id"], [{"platform": "x", "format": "text"}], claim=_holder(svc, row["id"]))
    assert svc.fake.tables[mrs.ASSETS].rows == [] and svc.fake.tables[mrs.POSTS].rows == []


# ── create_posts: the server decides the formats, and writes all or nothing ─────


async def _asset_of(svc, run_id, kind, ext, sha, *, ready=True):
    metadata = _video_metadata(svc, run_id) if kind == "video" else None
    asset, _ = await svc.register_asset(run_id, kind=kind, ext=ext, sha256=sha, size_bytes=1,
                                        metadata=metadata, claim=_holder(svc, run_id))
    if not ready:
        return asset
    svc.fake.objects.add(asset["storage_path"])
    return await svc.complete_asset(asset["id"], claim=_asset_holder(svc, asset["id"]))


@pytest.mark.parametrize("label, bad_spec, exc", [
    ("an outlet the script dropped", {"platform": "threads", "format": "text"}, mrs.MarketingScriptNotReady),
    ("a pending asset", {"platform": "tiktok", "format": "video", "asset_ids": ["PENDING"]},
     MarketingAssetMissingInStorage),
    ("a format the platform does not take", {"platform": "x", "format": "video", "asset_ids": ["VIDEO"]},
     MarketingRequestInvalid),
    ("text on a video-only outlet", {"platform": "tiktok", "format": "text"}, MarketingRequestInvalid),
    ("a media-less video", {"platform": "tiktok", "format": "video"}, MarketingRequestInvalid),
    ("the manifest as video media", {"platform": "tiktok", "format": "video", "asset_ids": ["MANIFEST"]},
     MarketingRequestInvalid),
    ("one pair twice with different media", {"platform": "x", "format": "text", "asset_ids": ["CARD"]},
     MarketingRequestInvalid),
])
@pytest.mark.asyncio
async def test_create_posts_validates_every_spec_before_writing_any(svc, label, bad_spec, exc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    rid = row["id"]
    await _accept_script(svc, rid, ["x", "bluesky", "tiktok"])
    ids = {
        "VIDEO": (await _asset_of(svc, rid, "video", "mp4", "1" * 64))["id"],
        "MANIFEST": (await _asset_of(svc, rid, "manifest", "json", "2" * 64))["id"],
        "CARD": (await _asset_of(svc, rid, "card", "png", "3" * 64))["id"],
        "PENDING": (await _asset_of(svc, rid, "video", "mp4", "4" * 64, ready=False))["id"],
    }
    bad = {**bad_spec, "asset_ids": [ids[a] for a in bad_spec.get("asset_ids", [])]}
    good = [{"platform": "x", "format": "text"}, {"platform": "bluesky", "format": "text"}]
    with pytest.raises(exc):
        await svc.create_posts(rid, [*good, bad], claim=_holder(svc, rid))  # the invalid spec is LAST
    assert svc.fake.tables[mrs.POSTS].rows == [], label


@pytest.mark.asyncio
async def test_only_a_media_less_text_post_is_born_approved(svc, monkeypatch):
    monkeypatch.setattr(mrs.settings, "MARKETING_AUTO_PUBLISH", True)
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    rid = row["id"]
    await _accept_script(svc, rid, ["facebook", "x", "instagram"])
    video = await _asset_of(svc, rid, "video", "mp4", "1" * 64)
    card = await _asset_of(svc, rid, "card", "png", "3" * 64)
    posts = await svc.create_posts(rid, [
        {"platform": "facebook", "format": "text"},
        {"platform": "instagram", "format": "video", "asset_ids": [video["id"]]},
        {"platform": "x", "format": "text", "asset_ids": [card["id"]]},
    ], claim=_holder(svc, rid))
    assert [p["status"] for p in posts] == ["approved", "pending_review", "pending_review"]
    # one caption per platform, at most as many posts as the server's format map allows
    assert {p["caption"] for p in posts if p["platform"] == "facebook"} == {"server copy for facebook"}


@pytest.mark.parametrize("spec", [
    {"platform": "facebook", "format": "video"}, {"platform": "linkedin", "format": "video"},
    {"platform": "instagram", "format": "carousel"},
])
@pytest.mark.asyncio
async def test_a_format_whose_caption_disclaimer_does_not_fit_is_refused(svc, spec):
    """The caption disclaimer is per PLATFORM; a worker (the least-trusted process) asking for a
    narrated video on Facebook/LinkedIn or an image carousel on Instagram is refused by the
    SERVER, whatever render.POST_FORMAT says (review 2026-09-29)."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    rid = row["id"]
    await _accept_script(svc, rid, [spec["platform"]])
    kind, ext = ("video", "mp4") if spec["format"] == "video" else ("carousel", "png")
    media = await _asset_of(svc, rid, kind, ext, "5" * 64)
    with pytest.raises(MarketingRequestInvalid):
        await svc.create_posts(rid, [{**spec, "asset_ids": [media["id"]]}], claim=_holder(svc, rid))
    assert svc.fake.tables[mrs.POSTS].rows == []


def test_every_recordable_format_has_a_caption_disclaimer_that_fits_it():
    """Until news-v25 a video post's caption had to say narration was generated with AI, and no other post could claim
    it (the format map was pinned to the per-platform disclaimer). Since news-v26 (owner 2026-11-28: "i just want
    "Educational, impersonal information — not investment advice." And Date. that's all." and, of the platforms' AI
    labels, "Keep them on (Recommended)") every recordable format — primary and EXTRA — ends with the one sentence and
    the date, for both authorships, and the AI disclosure of a narrated video is its platform flag (`made_with_ai`),
    True on every video post."""
    from datetime import date as _date

    from app.services.marketing import post_copy

    day = _date(2026, 9, 17)
    want = post_copy.disclaimer_text(day)
    field = {"youtube": "youtube_description"}
    for platform, formats in schemas.POST_FORMATS_BY_PLATFORM.items():
        for authorship in post_copy.AUTHORSHIPS:
            assert post_copy.disclaimer_for(field.get(platform, platform), day, authorship) == want, platform
            for fmt in formats:
                if fmt in ("video", "image", "text"):
                    assert post_copy.made_with_ai(authorship, fmt) is (authorship == "ai" or fmt == "video")
    pairs = 0
    for platform, formats in schemas.EXTRA_POST_FORMATS_BY_PLATFORM.items():
        for fmt in formats:
            assert fmt == "video", (platform, fmt)
            for authorship in post_copy.AUTHORSHIPS:
                assert post_copy.disclaimer_for(platform, day, authorship, video=True) == want, (platform, authorship)
                assert post_copy.made_with_ai(authorship, fmt) is True
                pairs += 1
    assert pairs == 2 * len(schemas.EXTRA_VIDEO_PLATFORMS)


def test_the_format_map_covers_exactly_the_outlets_the_writer_composes():
    from app.services.marketing import post_copy

    assert set(schemas.POST_FORMATS_BY_PLATFORM) == set(post_copy.PLATFORMS)
    for platform, formats in schemas.POST_FORMATS_BY_PLATFORM.items():
        assert platform in schemas.POST_PLATFORMS and set(formats) <= set(schemas.POST_FORMATS)
    assert set(schemas.POST_MEDIA_KINDS) == set(schemas.POST_FORMATS)
    for kinds in schemas.POST_MEDIA_KINDS.values():
        assert set(kinds) <= set(schemas.ASSET_KINDS) and not {"manifest", "audio", "script"} & set(kinds)
    assert set(schemas.ASSET_KIND_EXTENSIONS) == set(schemas.ASSET_KINDS)
    for exts in schemas.ASSET_KIND_EXTENSIONS.values():
        assert set(exts) <= set(schemas.ASSET_EXTENSIONS)
    assert set(schemas.WORKER_RUN_STATUSES) <= set(schemas.RUN_STATUSES)
    assert not {"in_progress", "planned", "published"} & set(schemas.WORKER_RUN_STATUSES)


# ── a worker PATCH is idempotent: a retried terminal write replays, never 409s ──
# The worker retries every call after a transport error or a 502/503/504. A terminal PATCH whose
# first attempt COMMITTED but whose response was lost used to come back 409 MARKETING_RUN_NOT_HELD
# on the retry (the run was no longer in_progress), and the worker logged "could not record
# deferral/failure" for a write that had landed.


@pytest.mark.parametrize("terminal", ["failed", "skipped", "media_ready"])
@pytest.mark.asyncio
async def test_a_retried_terminal_patch_replays_and_writes_nothing(svc, terminal):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    rid = row["id"]
    first = await svc.update_run(rid, status=terminal, finished=True, last_error="deferred: slow",
                                 metadata={"skip_reason": "rest_day"}, timings={"a_s": 1.0}, worker=True, claim=_holder(svc, rid))
    assert first["status"] == terminal
    before = dict(svc.fake.tables[mrs.RUNS].rows[0])
    # The same request again (the retry), and one that carries different fields: both are replays
    # of an effect that is already there, and neither may merge anything into the closed run.
    for extra in ({"last_error": "deferred: slow", "metadata": {"skip_reason": "rest_day"}},
                  {"last_error": "a different error", "metadata": {"other": 1}, "timings": {"b_s": 2.0}}):
        again = await svc.update_run(rid, status=terminal, finished=True, worker=True, **extra, claim=_holder(svc, rid))
        assert again["status"] == terminal and again["id"] == rid
        assert svc.fake.tables[mrs.RUNS].rows[0] == before  # not even updated_at moved


@pytest.mark.asyncio
async def test_a_replay_is_only_the_same_terminal_state(svc):
    """The fence still holds for everything that is NOT the effect already present."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    rid = row["id"]
    await svc.update_run(rid, stage="selected", worker=True, claim=_holder(svc, rid))
    await svc.update_run(rid, status="skipped", finished=True, worker=True, claim=_holder(svc, rid))
    before = dict(svc.fake.tables[mrs.RUNS].rows[0])
    for kw in ({"status": "failed"},                        # skipped → failed
               {"status": "media_ready"},                   # skipped → media_ready
               {"stage": "scripted"},                       # a bare checkpoint on a closed run
               {"stage": "selected"},                       # …even one naming the stage it holds
               {"status": "skipped", "stage": "scripted"}):  # the status matches, the stage does not
        with pytest.raises(MarketingRunNotHeld):
            await svc.update_run(rid, worker=True, **kw, claim=_holder(svc, rid))
    with pytest.raises(MarketingRequestInvalid):
        await svc.update_run(rid, status="in_progress", worker=True, claim=_holder(svc, rid))  # a reopen is never a replay
    assert svc.fake.tables[mrs.RUNS].rows[0] == before


@pytest.mark.asyncio
async def test_a_retry_whose_read_raced_its_own_first_attempt_replays(svc, monkeypatch):
    """The retry READ the run while attempt 1 was still in flight (in_progress); attempt 1 then
    committed `failed`, so the retry's fenced UPDATE matches nothing. That is the same replay."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    rid = row["id"]
    snapshot = dict(svc.fake.tables[mrs.RUNS].rows[0])
    await svc.update_run(rid, status="failed", finished=True, last_error="boom", worker=True, claim=_holder(svc, rid))
    real_get = svc.get_run
    reads = []

    async def first_read_is_stale(run_id):
        reads.append(run_id)
        return dict(snapshot) if len(reads) == 1 else await real_get(run_id)

    monkeypatch.setattr(svc, "get_run", first_read_is_stale)
    again = await svc.update_run(rid, status="failed", finished=True, last_error="boom", worker=True, claim=_holder(svc, rid))
    assert again["status"] == "failed" and len(reads) == 2
    # …and a different terminal status in the same race is still refused
    reads.clear()
    with pytest.raises(MarketingRunNotHeld):
        await svc.update_run(rid, status="skipped", worker=True, claim=_holder(svc, rid))


@pytest.mark.asyncio
async def test_a_retried_checkpoint_whose_read_raced_its_first_attempt_lands(svc, monkeypatch):
    """The retry read stage=planned; its own first attempt then committed stage=selected. A fence
    on the observed stage ONLY missed and 409'd a live run (the worker exits, the day waits out
    the stale window). The fence is the observed stage OR the requested one — never "any stage
    ahead": a newer holder that moved further on is not written over."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    rid = row["id"]
    snapshot = dict(svc.fake.tables[mrs.RUNS].rows[0])  # stage planned
    svc.fake.tables[mrs.RUNS].rows[0]["stage"] = "selected"  # attempt 1 committed after the read

    async def stale(_rid):
        return dict(snapshot)

    monkeypatch.setattr(svc, "get_run", stale)
    upd = await svc.update_run(rid, stage="selected", timings={"selected_s": 1.5}, worker=True, claim=_holder(svc, rid))
    assert upd["stage"] == "selected" and upd["timings"] == {"selected_s": 1.5}
    # A newer holder already at `scripted`: the same stale request must not drag it back.
    svc.fake.tables[mrs.RUNS].rows[0]["stage"] = "scripted"
    with pytest.raises(MarketingRunNotHeld):
        await svc.update_run(rid, stage="selected", worker=True, claim=_holder(svc, rid))
    assert svc.fake.tables[mrs.RUNS].rows[0]["stage"] == "scripted"


@pytest.mark.asyncio
async def test_a_reclaim_between_the_workers_read_and_write_is_not_written_over(svc, monkeypatch):
    """The stage `in_` accepts the stage we ask for; a newer holder that re-claimed the run (still
    in_progress) and reached that stage must not have its row merged over by our stale read."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    rid = row["id"]
    snapshot = dict(svc.fake.tables[mrs.RUNS].rows[0])  # attempts 1, stage planned
    svc.fake.tables[mrs.RUNS].rows[0].update(
        {"attempts": 2, "stage": "selected", "timings": {"newer_s": 9.0}, "worker_version": "newer"})

    async def stale(_rid):
        return dict(snapshot)

    monkeypatch.setattr(svc, "get_run", stale)
    with pytest.raises(MarketingRunNotHeld):
        await svc.update_run(rid, stage="selected", timings={"selected_s": 1.0}, worker=True, claim=_holder(svc, rid))
    assert svc.fake.tables[mrs.RUNS].rows[0]["timings"] == {"newer_s": 9.0}


@pytest.mark.asyncio
@pytest.mark.parametrize("reclaimed_attempts", [2, 1], ids=["new-attempts", "same-attempts-new-nonce"])
async def test_the_update_itself_is_fenced_on_the_callers_claim(svc, monkeypatch, reclaimed_attempts):
    """The WRITE-side fence (review 2026-09-26: deleting it left every test green). The zombie's
    claim is fixed BEFORE the re-claim and its read is stale, so the read-side `claim_problem`
    passes; only the conditional UPDATE's `attempts` + `metadata->>claim_nonce` filters stop it.
    The same-attempts case pins the NONCE half (attempts alone collide after a manual reset)."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW,
                                 claim_nonce=_n())
    rid = row["id"]
    zombie = _holder(svc, rid)                            # (1, A): taken before the re-claim
    snapshot = dict(svc.fake.tables[mrs.RUNS].rows[0])     # what the zombie read
    stored = svc.fake.tables[mrs.RUNS].rows[0]
    stored.update({"attempts": reclaimed_attempts, "stage": "selected",
                   "timings": {"newer_s": 9.0}, "worker_version": "newer",
                   "metadata": {**(stored.get("metadata") or {}), "claim_nonce": _n()}})
    before = copy.deepcopy(stored)

    async def stale(_rid):
        return dict(snapshot)

    monkeypatch.setattr(svc, "get_run", stale)
    assert mrs.claim_problem(snapshot, zombie) is None     # the read-side check is satisfied
    with pytest.raises(MarketingRunNotHeld):
        await svc.update_run(rid, stage="selected", timings={"zombie_s": 1.0}, worker=True,
                             claim=zombie)
    assert stored == before


# ── runs abandoned OUTSIDE the claim window are closed by the next claim of any date ──
# `_close_exhausted` runs only from a claim of the run's own date, and the window stops admitting
# that date after yesterday ET: a run killed on its last claimable tick read `in_progress` forever.

_TODAY = date(2026, 9, 17)  # run_date_et(NOW)
assert run_date_et(NOW) == _TODAY


def _seed_run(svc, run_date: date, status: str, *, touched: Optional[datetime], **extra) -> Dict[str, Any]:
    stamp = touched.isoformat() if touched else None
    row = {"id": str(uuid.uuid4()), "run_date": run_date.isoformat(), "status": status,
           "stage": "selected", "attempts": 2, "timings": {}, "metadata": {},
           "started_at": stamp, "updated_at": stamp, **extra}
    svc.fake.tables[mrs.RUNS].rows.append(row)
    return row


def _stored(svc, run_id):
    return next(r for r in svc.fake.tables[mrs.RUNS].rows if r["id"] == run_id)


@pytest.mark.asyncio
async def test_a_run_abandoned_outside_the_window_is_closed_once_by_the_next_claim(svc, caplog):
    import logging

    long_ago = NOW - timedelta(hours=26)
    dead = _seed_run(svc, _TODAY - timedelta(days=2), "in_progress", touched=long_ago)  # the D+1 resume, killed
    never = _seed_run(svc, _TODAY - timedelta(days=3), "planned", touched=None)
    resumable = _seed_run(svc, _TODAY - timedelta(days=1), "in_progress", touched=long_ago)
    alive = _seed_run(svc, _TODAY - timedelta(days=4), "in_progress", touched=NOW - timedelta(minutes=5))
    handed_over = _seed_run(svc, _TODAY - timedelta(days=5), "media_ready", touched=long_ago)
    closed = _seed_run(svc, _TODAY - timedelta(days=6), "failed", touched=long_ago, last_error="boom")
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        today_row, reason = await svc.claim_run(_TODAY, worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
        await svc.claim_run(_TODAY - timedelta(days=1), worker_version="t", dry_run=True, now=NOW,
                            resume_only=True, claim_nonce=_n())
    assert reason == CLAIMED and today_row["run_date"] == _TODAY.isoformat()
    for row in (dead, never):
        stored = _stored(svc, row["id"])
        assert stored["status"] == "failed" and stored["finished_at"], row["run_date"]
        assert stored["attempts"] == 2 and "abandoned outside the claim window" in stored["last_error"]
    assert _stored(svc, resumable["id"])["status"] == "in_progress"  # yesterday is still resumable…
    assert _stored(svc, alive["id"])["status"] == "in_progress"      # …and a touched run is not abandoned
    assert _stored(svc, handed_over["id"])["status"] == "media_ready"  # the publisher's
    assert _stored(svc, closed["id"])["last_error"] == "boom"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING
                and "ABANDONED outside the claim window" in r.getMessage()]
    assert len(warnings) == 2  # the transitions only — the second claim found nothing to close


@pytest.mark.parametrize("label, late_write", [
    ("a worker checkpoint", lambda r: r.update(stage="scripted", updated_at=NOW.isoformat())),
    # attempts only: each conjunct of the CAS is pinned by a write that only it can see
    ("a re-claim", lambda r: r.update(attempts=r["attempts"] + 1)),
    ("a late worker's own failed", lambda r: r.update(status="failed", last_error="late worker")),
])
@pytest.mark.asyncio
async def test_the_sweep_close_is_fenced_on_the_row_it_judged(svc, monkeypatch, label, late_write):
    """A write landing between the sweep's read and its close wins: the close is a CAS on the
    observed (status, attempts, updated_at), never on status alone."""
    dead = _seed_run(svc, _TODAY - timedelta(days=2), "in_progress", touched=NOW - timedelta(hours=26))
    real_exec = mrs._exec

    async def late(query, *, op, **ids):
        res = await real_exec(query, op=op, **ids)
        if op == "sweep_abandoned.select":
            late_write(_stored(svc, dead["id"]))  # lands after the read, before the close
        return res

    monkeypatch.setattr(mrs, "_exec", late)
    await svc.claim_run(_TODAY, worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    stored = _stored(svc, dead["id"])
    assert "abandoned outside" not in str(stored.get("last_error")), label
    assert not stored.get("finished_at"), label


@pytest.mark.asyncio
async def test_a_sweep_failure_never_fails_the_claim(svc, monkeypatch, caplog):
    import logging

    _seed_run(svc, _TODAY - timedelta(days=2), "in_progress", touched=NOW - timedelta(hours=26))
    real_exec = mrs._exec

    async def flaky(query, *, op, **ids):
        if op.startswith("sweep_abandoned"):
            raise mrs.MarketingRunError(f"{op} failed: APIError: 520")
        return await real_exec(query, op=op, **ids)

    monkeypatch.setattr(mrs, "_exec", flaky)
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        row, reason = await svc.claim_run(_TODAY, worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason == CLAIMED and row["status"] == "in_progress"
    assert any("sweep could not read" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_one_sweep_closes_at_most_the_limit_and_the_oldest_first(svc):
    """W3-SWW-2 (b): the sweep runs INSIDE the claim request on the single uvicorn worker, so it
    is bounded (`_SWEEP_LIMIT`) and oldest-first — the rest wait for the next hourly claim. The
    rows are seeded OUT of date order: the fake returns insertion order, so date-ordered seeding
    would let a dropped `.order("run_date")` pass."""
    import random

    extra = 5
    days_back = list(range(2, 2 + mrs._SWEEP_LIMIT + extra))  # never yesterday (still resumable)
    random.Random(17).shuffle(days_back)
    long_ago = NOW - timedelta(hours=26)
    seeded = {_seed_run(svc, _TODAY - timedelta(days=d), "in_progress", touched=long_ago)["id"]: d
              for d in days_back}
    assert list(seeded.values()) != sorted(seeded.values(), reverse=True), "sentinel: shuffled"
    _row, reason = await svc.claim_run(_TODAY, worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason == CLAIMED
    closed = sorted(d for rid, d in seeded.items() if _stored(svc, rid)["status"] == "failed")
    oldest = sorted(days_back)[-mrs._SWEEP_LIMIT:]
    assert len(closed) == mrs._SWEEP_LIMIT, closed
    assert closed == oldest, "the oldest abandoned runs go first"
    assert all(_stored(svc, rid)["status"] == "in_progress"
               for rid, d in seeded.items() if d not in oldest)


# ── Step 0 / Phase 4 (2026-09-29): judge gate, review, object verification, on-screen text ──


@pytest.mark.parametrize("judge", [None, {}, {"mode": "shadow"}, {"mode": "off"}, {"mode": "ENFORCE"},
                                   "enforce", {"mode": None}])
@pytest.mark.asyncio
async def test_create_posts_refuses_a_script_the_judge_did_not_enforce(svc, judge):
    """`shadow` accepts drafts the judge flagged and `off` never asks it: such a package may be
    voiced and rendered, but it never becomes a post — nothing is written."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    output = {"posts": {"x": _server_copy("x")}}
    if judge is not None:
        output["judge"] = judge
    await svc.insert_script({"run_id": row["id"], "status": "accepted", "template_id": "checklist",
                             "output": output})
    with pytest.raises(mrs.MarketingJudgeNotEnforced):
        await svc.create_posts(row["id"], [{"platform": "x", "format": "text"}], claim=_holder(svc, row["id"]))
    assert svc.fake.tables[mrs.POSTS].rows == []


def test_the_judge_refusal_is_its_own_code_and_not_retried():
    from app.api.error_response import ErrorCode, classify_exception

    code, status = classify_exception(mrs.MarketingJudgeNotEnforced("x"))
    assert code == ErrorCode.MARKETING_JUDGE_NOT_ENFORCED and status == 409
    # A mismatching object is "the registered object is not there": retried by the next tick.
    assert classify_exception(mrs.MarketingAssetMismatch("size 1 != 2 timeout")) == (
        ErrorCode.MARKETING_ASSET_MISSING, 409)


async def _pending_post(svc, platform="x", *, dry_run=False, run_date=date(2026, 9, 17)):
    row, _ = await svc.claim_run(run_date, worker_version="t", dry_run=dry_run, now=NOW, claim_nonce=_n())
    await _accept_script(svc, row["id"], [platform])
    (post,) = await svc.create_posts(row["id"], [{"platform": platform, "format": "text"}], claim=_holder(svc, row["id"]))
    assert post["status"] == "pending_review"
    return post


@pytest.mark.asyncio
async def test_review_post_decides_once_and_records_who(svc):
    post = await _pending_post(svc)
    outcome, row = await svc.review_post(post["id"], "approve", reviewed_by="telegram:42")
    assert outcome == "approved" and row["status"] == "approved"
    assert row["approved_by"] == "telegram:42" and row["approved_at"]
    assert row["metadata"]["review"]["decision"] == "approved" and row["metadata"]["dry_run"] is False
    # A double tap, or a late reject, changes nothing.
    assert (await svc.review_post(post["id"], "approve", reviewed_by="telegram:42"))[0] == "already_approved"
    outcome, again = await svc.review_post(post["id"], "reject", reviewed_by="telegram:7")
    assert outcome == "already_approved" and again["status"] == "approved" and again["approved_by"] == "telegram:42"


@pytest.mark.asyncio
async def test_review_post_reject_and_the_edges(svc):
    post = await _pending_post(svc)
    outcome, row = await svc.review_post(post["id"], "reject", reviewed_by="telegram:42")
    assert outcome == "rejected" and row["status"] == "rejected" and row["approved_by"] is None
    assert row["metadata"]["review"]["by"] == "telegram:42"
    assert (await svc.review_post(post["id"], "approve", reviewed_by="x"))[0] == "already_rejected"
    assert await svc.review_post(str(uuid.uuid4()), "approve", reviewed_by="x") == ("not_found", None)
    with pytest.raises(ValueError):
        await svc.review_post(post["id"], "publish", reviewed_by="x")


@pytest.mark.asyncio
async def test_review_post_loses_a_race_without_overwriting_the_winner(svc, monkeypatch):
    """The conditional UPDATE is the authority: another decision landing between our read and our
    write must win, and we must report it rather than flip the row."""
    post = await _pending_post(svc)
    real_get = svc.get_post
    calls = {"n": 0}

    async def racing_get(post_id):
        calls["n"] += 1
        row = await real_get(post_id)
        if calls["n"] == 1:   # after OUR read, a rejection lands
            for r in svc.fake.tables[mrs.POSTS].rows:
                if r["id"] == post_id:
                    r["status"] = "rejected"
        return row

    monkeypatch.setattr(svc, "get_post", racing_get)
    outcome, row = await svc.review_post(post["id"], "approve", reviewed_by="telegram:42")
    assert outcome == "already_rejected" and row["status"] == "rejected" and row.get("approved_by") is None


@pytest.mark.asyncio
async def test_list_posts_filters_before_the_limit(svc):
    """What the publisher asks for: only the platforms it can send and only real (non-rehearsal)
    rows — applied IN the query, so older unsendable rows cannot fill the window."""
    await _pending_post(svc, "x", dry_run=True, run_date=date(2026, 9, 16))
    real = await _pending_post(svc, "x", run_date=date(2026, 9, 17))
    for r in svc.fake.tables[mrs.POSTS].rows:
        r["status"] = "approved"
    rows = await svc.list_posts("approved", limit=1, platforms=["x"], live_only=True)
    assert [r["id"] for r in rows] == [real["id"]]
    assert await svc.list_posts("approved", platforms=[]) == []
    assert await svc.list_posts("approved", platforms=["tiktok"]) == []
    assert len(await svc.list_posts("approved", platforms=["x"])) == 2
    # A row whose metadata carries no dry_run flag at all is a rehearsal to `live_only`.
    for r in svc.fake.tables[mrs.POSTS].rows:
        r["metadata"] = {}
    assert await svc.list_posts("approved", platforms=["x"], live_only=True) == []


@pytest.mark.parametrize("path", ["complete", "register"])
@pytest.mark.parametrize("stored", [{"size": 2, "mimetype": "video/mp4"},
                                    {"size": 1, "mimetype": "text/html"},
                                    {"size": 1, "mimetype": "application/json"}])
@pytest.mark.asyncio
async def test_a_mismatching_object_is_deleted_and_failed_on_both_paths_to_ready(svc, path, stored):
    """Size or content type not what was registered → the object is removed (its immutable key is
    free again), the row is failed, and nothing becomes `ready` — on `complete_asset` AND on
    `register_asset`'s already-in-bucket branch (formerly a second path to ready with no check)."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    await _accept_script(svc, row["id"], ["tiktok"])
    meta = _video_metadata(svc, row["id"])
    asset, _ = await svc.register_asset(row["id"], kind="video", ext="mp4", sha256=SHA, size_bytes=1,
                                        metadata=meta, claim=_holder(svc, row["id"]))
    svc.fake.objects.add(asset["storage_path"])
    svc.fake.object_meta[asset["storage_path"]] = stored
    with pytest.raises(mrs.MarketingAssetMismatch):
        if path == "complete":
            await svc.complete_asset(asset["id"], claim=_asset_holder(svc, asset["id"]))
        else:
            await svc.register_asset(row["id"], kind="video", ext="mp4", sha256=SHA, size_bytes=1,
                                     metadata=meta, claim=_holder(svc, row["id"]))
    assert asset["storage_path"] not in svc.fake.objects
    assert svc.fake.storage.removed == [asset["storage_path"]]
    (stored_row,) = [a for a in svc.fake.tables[mrs.ASSETS].rows if a["id"] == asset["id"]]
    assert stored_row["status"] == "failed"
    # The next tick re-uploads the right bytes to the SAME key and it verifies.
    svc.fake.object_meta.pop(asset["storage_path"])
    again, upload = await svc.register_asset(row["id"], kind="video", ext="mp4", sha256=SHA, size_bytes=1,
                                             metadata=meta, claim=_holder(svc, row["id"]))
    assert upload is not None and again["id"] == asset["id"]
    svc.fake.objects.add(asset["storage_path"])
    assert (await svc.complete_asset(asset["id"], claim=_asset_holder(svc, asset["id"])))["status"] == "ready"


@pytest.mark.parametrize("stored", [{}, {"size": None, "mimetype": "video/mp4"}, {"size": 1, "mimetype": ""},
                                    {"size": "big", "mimetype": "video/mp4"}])
@pytest.mark.asyncio
async def test_an_unknown_size_or_type_is_a_ledger_error_and_deletes_nothing(svc, stored):
    """Storage not reporting what it stored is an unknown, not a mismatch: nothing is deleted,
    nothing becomes ready, and the 503 is retried."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    asset, _ = await svc.register_asset(row["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=1,
                                        claim=_holder(svc, row["id"]))
    svc.fake.objects.add(asset["storage_path"])
    svc.fake.object_meta[asset["storage_path"]] = stored
    with pytest.raises(mrs.MarketingRunError) as info:
        await svc.complete_asset(asset["id"], claim=_asset_holder(svc, asset["id"]))
    assert not isinstance(info.value, mrs.MarketingAssetMismatch)
    assert asset["storage_path"] in svc.fake.objects and svc.fake.storage.removed == []
    assert svc.fake.tables[mrs.ASSETS].rows[0]["status"] == "pending_upload"


@pytest.mark.asyncio
async def test_a_content_type_parameter_is_not_a_mismatch(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    asset, _ = await svc.register_asset(row["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=7,
                                        claim=_holder(svc, row["id"]))
    svc.fake.objects.add(asset["storage_path"])
    svc.fake.object_meta[asset["storage_path"]] = {"size": "7", "mimetype": "Application/JSON; charset=utf-8"}
    assert (await svc.complete_asset(asset["id"], claim=_asset_holder(svc, asset["id"])))["status"] == "ready"


@pytest.mark.parametrize("mutate, match", [
    (lambda md: md.update(onscreen_text=md["onscreen_text"] + ["Buy now"]), "not the accepted script"),
    (lambda md: md.update(onscreen_text=[t for t in md["onscreen_text"] if t != _DISCLAIMER_CARD]),
     "disclaimer card"),
    (lambda md: md.update(onscreen_text=[]), "onscreen_text"),
    (lambda md: md.pop("onscreen_text"), "onscreen_text"),
    (lambda md: md.update(voice_asset_id=str(uuid.uuid4())), "narration"),
    (lambda md: md.pop("voice_asset_id"), "narration"),
    # a card BODY alone is fine to declare only if it is the accepted body — a paraphrase is not
    (lambda md: md.update(onscreen_text=md["onscreen_text"] + [_CARD["body"].upper()]), "not the accepted script"),
])
@pytest.mark.asyncio
async def test_a_video_declaring_text_the_script_does_not_carry_is_refused(svc, mutate, match):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    await _accept_script(svc, row["id"], ["tiktok"])
    meta = _video_metadata(svc, row["id"])
    mutate(meta)
    with pytest.raises(MarketingRequestInvalid, match=match):
        await svc.register_asset(row["id"], kind="video", ext="mp4", sha256=SHA, size_bytes=1,
                                 metadata=meta, claim=_holder(svc, row["id"]))
    assert not [a for a in svc.fake.tables[mrs.ASSETS].rows if a["kind"] == "video"]


@pytest.mark.asyncio
async def test_a_video_whose_narration_is_not_a_ready_checked_audio_is_refused(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    await _accept_script(svc, row["id"], ["tiktok"])
    meta = _video_metadata(svc, row["id"])
    voice = next(a for a in svc.fake.tables[mrs.ASSETS].rows if a["kind"] == "audio")
    for bad in ({"status": "pending_upload"}, {"metadata": {}}, {"kind": "video"}, {"run_id": str(uuid.uuid4())}):
        saved = dict(voice)
        voice.update(bad)
        with pytest.raises(MarketingRequestInvalid, match="narration"):
            await svc.register_asset(row["id"], kind="video", ext="mp4", sha256=SHA, size_bytes=1,
                                     metadata=meta, claim=_holder(svc, row["id"]))
        voice.clear()
        voice.update(saved)


@pytest.mark.asyncio
async def test_a_video_needs_an_accepted_script_to_be_checked_against(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    with pytest.raises(mrs.MarketingScriptNotReady):
        await svc.register_asset(row["id"], kind="video", ext="mp4", sha256=SHA, size_bytes=1,
                                 metadata={"onscreen_text": ["x"], "voice_asset_id": "v"}, claim=_holder(svc, row["id"]))


def test_the_request_schema_requires_and_bounds_onscreen_text():
    base = {"kind": "video", "ext": "mp4", "sha256": SHA, "bytes": 1}
    ok = schemas.AssetRegisterRequest(**base, metadata={"onscreen_text": ["a"], "voice_asset_id": "v"})
    assert ok.metadata["onscreen_text"] == ["a"]
    for metadata in ({}, {"onscreen_text": []}, {"onscreen_text": [""]}, {"onscreen_text": ["  "]},
                     {"onscreen_text": [1]}, {"onscreen_text": "a"},
                     {"onscreen_text": ["x" * (schemas.ONSCREEN_TEXT_MAX_CHARS + 1)]},
                     {"onscreen_text": ["x"] * (schemas.ONSCREEN_TEXT_MAX + 1)}):
        with pytest.raises(ValueError):
            schemas.AssetRegisterRequest(**base, metadata=metadata)
    with pytest.raises(ValueError, match="only a video"):
        schemas.AssetRegisterRequest(kind="manifest", ext="json", sha256=SHA, bytes=1,
                                     metadata={"onscreen_text": ["a"]})


@pytest.mark.asyncio
async def test_read_back_verifies_the_video_pointer_like_the_voice_pointer(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    await _accept_script(svc, row["id"], ["tiktok"])
    video = await _ready_asset(svc, row["id"])
    voice = next(a for a in svc.fake.tables[mrs.ASSETS].rows if a["kind"] == "audio")
    run_row = svc.fake.tables[mrs.RUNS].rows[0]
    run_row["metadata"] = {**run_row["metadata"], "voice_asset_id": voice["id"], "video_asset_id": video["id"]}
    back = await svc.read_back(row["id"], claim=_holder(svc, row["id"]))
    assert back["voice_asset_id"] == voice["id"] and back["video_asset_id"] == video["id"]
    assert all(a["public_url"].endswith(a["storage_path"]) for a in back["assets"])
    # A pointer at the wrong kind (the worker writes run metadata itself) verifies to None.
    run_row["metadata"]["video_asset_id"] = voice["id"]
    run_row["metadata"]["voice_asset_id"] = video["id"]
    back = await svc.read_back(row["id"], claim=_holder(svc, row["id"]))
    assert back["voice_asset_id"] is None and back["video_asset_id"] is None


# ══ Phase 5 — the publisher ledger (design §12.10) ════════════════════════════════════════════
#
# The pure helpers and the fenced, merging writes that the publisher, the review bot and the feed
# build on. Rows are seeded straight into the fake (the publisher's inputs are rows the review
# bot already moved), and every `observed` row is a DEEP COPY — what a real read hands back — so
# a test can make the stored row move on underneath it.

_P5_TODAY = date(2026, 9, 30)
#: Fixed instants well in the past of any clock the suite runs on (a write stamps the real now).
_T0 = "2026-09-01T12:00:00+00:00"
_T1 = "2026-09-01T12:05:00+00:00"
_DEFAULT_META = object()


def _p5_meta() -> Dict[str, Any]:
    """What the review bot leaves on an approved live post — the keys no publisher write may drop."""
    return {"dry_run": False, "review": {"decision": "approved", "by": "telegram:42", "at": _T0},
            "review_notified_at": _T0}


def _p5_post(svc, *, status="approved", platform="x", run_day=_P5_TODAY, fmt="text", updated_at=_T0,
             created_at=None, metadata=_DEFAULT_META, key=None, run_id=None, **extra) -> Dict[str, Any]:
    row = {
        "id": str(uuid.uuid4()), "run_id": run_id or str(uuid.uuid4()), "platform": platform,
        "format": fmt, "status": status,
        "idempotency_key": key if key is not None else f"{run_day.isoformat()}:{platform}:{fmt}",
        "caption": "Three habits that quietly compound.", "attempts": 0, "cost_micros": 0,
        "metadata": _p5_meta() if metadata is _DEFAULT_META else metadata,
        "created_at": created_at or updated_at, "updated_at": updated_at, "claimed_at": None,
        "published_at": None, "approved_at": None, "approved_by": None, "external_id": None,
        "external_url": None, "last_error": None, **extra,
    }
    svc.fake.tables[mrs.POSTS].rows.append(row)
    return row


def _live_post(svc, post_id: str) -> Dict[str, Any]:
    return next(r for r in svc.fake.tables[mrs.POSTS].rows if r["id"] == post_id)


def _read(row: Dict[str, Any]) -> Dict[str, Any]:
    """What a real read hands the caller: a copy that does not move when the stored row does."""
    return copy.deepcopy(row)


def _spy_updates(monkeypatch, svc, table=mrs.POSTS, before=None) -> List[Dict[str, Any]]:
    """Record every UPDATE payload sent to `table`. `before(n)` runs just before the n-th (0-based)
    UPDATE's filters are evaluated — a concurrent writer landing between a read and its write."""
    t = svc.fake.tables[table]
    real = t.update
    calls: List[Dict[str, Any]] = []

    def spy(payload):
        if before is not None:
            before(len(calls))
        calls.append(copy.deepcopy(payload))
        return real(payload)

    monkeypatch.setattr(t, "update", spy)
    return calls


# ── post_run_date / is_fresh / month_start_utc / charges_since (pure) ──────────


@pytest.mark.parametrize("post, expected", [
    ({"idempotency_key": "2026-09-30:x:text"}, date(2026, 9, 30)),
    ({"idempotency_key": "2026-09-29:bluesky:text"}, date(2026, 9, 29)),
    ({"idempotency_key": "2026-02-30:x:text"}, None),     # not a calendar day
    ({"idempotency_key": "2026-9-30:x:text"}, None),      # unpadded: the first 10 chars are no date
    ({"idempotency_key": "garbage"}, None),
    ({"idempotency_key": ""}, None),
    ({"idempotency_key": None}, None),
    ({}, None),
])
def test_post_run_date_reads_the_idempotency_key_and_never_guesses(post, expected):
    assert mrs.post_run_date(post) == expected


@pytest.mark.parametrize("run_day, fresh", [
    (date(2026, 9, 30), True),    # its run day
    (date(2026, 9, 29), True),    # the next day
    (date(2026, 9, 28), False),   # two days on: a backlog, never sent
    (date(2026, 10, 1), False),   # a future day is not a claimable day either
    (date(2025, 9, 30), False),
])
def test_a_post_is_fresh_on_its_run_day_and_the_next_only(run_day, fresh):
    assert mrs.is_fresh({"idempotency_key": f"{run_day.isoformat()}:x:text"}, _P5_TODAY) is fresh


@pytest.mark.parametrize("post", [{}, {"idempotency_key": None}, {"idempotency_key": "x:text"},
                                  {"idempotency_key": "2026-13-01:x:text"}])
def test_a_post_with_an_unreadable_key_is_never_fresh(post):
    assert mrs.is_fresh(post, _P5_TODAY) is False


def test_freshness_turns_over_at_midnight_new_york_not_utc():
    post = {"idempotency_key": "2026-09-29:x:text"}
    last_second = datetime(2026, 10, 1, 3, 59, 59, tzinfo=timezone.utc)    # 23:59:59 EDT on the 30th
    midnight = datetime(2026, 10, 1, 4, 0, 0, tzinfo=timezone.utc)          # 00:00:00 EDT on the 1st
    assert run_date_et(last_second) == date(2026, 9, 30) and mrs.is_fresh(post, run_date_et(last_second))
    assert run_date_et(midnight) == date(2026, 10, 1) and not mrs.is_fresh(post, run_date_et(midnight))
    # 00:00 UTC is still the previous evening in New York: no early expiry on the UTC rollover.
    assert mrs.is_fresh(post, run_date_et(datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc)))


def test_month_start_utc_is_the_utc_month_whatever_the_input_zone():
    utc = timezone.utc
    naive = mrs.month_start_utc(datetime(2026, 9, 15, 12, 34, 56, 789))     # naive = UTC
    assert naive == datetime(2026, 9, 1, tzinfo=utc) and naive.tzinfo == utc
    # 21:00 EDT on Sep 30 is 01:00 UTC on Oct 1: the cap's month is already October ...
    assert mrs.month_start_utc(datetime(2026, 9, 30, 21, 0, tzinfo=mrs.ET)) == datetime(2026, 10, 1, tzinfo=utc)
    # ... while 19:59 EDT (23:59 UTC) is still September.
    assert mrs.month_start_utc(datetime(2026, 9, 30, 19, 59, tzinfo=mrs.ET)) == datetime(2026, 9, 1, tzinfo=utc)
    # the boundary instant belongs to its own month; the year rolls over; microseconds are dropped
    assert mrs.month_start_utc(datetime(2026, 10, 1, tzinfo=utc)) == datetime(2026, 10, 1, tzinfo=utc)
    assert mrs.month_start_utc(datetime(2026, 12, 31, 23, 59, 59, 999999, tzinfo=utc)) == datetime(2026, 12, 1, tzinfo=utc)
    assert mrs.month_start_utc(datetime(2027, 1, 1, 0, 0, 0, 1, tzinfo=utc)) == datetime(2027, 1, 1, tzinfo=utc)
    now = mrs.month_start_utc()
    assert (now.day, now.hour, now.minute, now.second, now.microsecond) == (1, 0, 0, 0, 0)
    assert now.tzinfo == utc and now <= datetime.now(utc)


def test_charges_since_counts_the_window_and_fails_closed_on_an_unreadable_time():
    since = datetime(2026, 10, 1, tzinfo=timezone.utc)
    post = {"metadata": {"charges": [
        {"at": "2026-09-30T23:59:59.999999+00:00", "op": "x_create", "micros": 15000},   # last month
        {"at": "2026-10-01T00:00:00Z", "op": "x_create", "micros": 15000},                # the boundary counts
        {"at": "2026-09-30T21:30:00-04:00", "op": "x_read", "micros": 5000},              # 01:30 UTC Oct 1
        {"at": "2026-10-02T10:00:00+00:00", "op": "x_create_refund", "micros": -15000},   # a refund nets out
        {"at": "not a time", "op": "x_create", "micros": 15000},                          # unreadable: COUNTED
        {"at": None, "op": "x_read", "micros": 7},                                        # no time: counted
        {"op": "x_read", "micros": 3},
        {"at": "2026-10-03T00:00:00+00:00", "op": "x_create", "micros": "15000"},         # numeric text
        "garbage", 42, None, ["x"],                                                       # not entries
        {"at": "2026-10-03T00:00:00+00:00", "micros": "abc"},                             # junk micros
        {"at": "2026-10-03T00:00:00+00:00", "micros": [1]},
        {"at": "2026-10-03T00:00:00+00:00", "micros": {"n": 1}},
        {"at": "2026-10-03T00:00:00+00:00", "micros": None},                              # = 0
    ]}}
    assert mrs.charges_since(post, since) == 15000 + 5000 - 15000 + 15000 + 7 + 3 + 15000


@pytest.mark.parametrize("post", [{}, {"metadata": None}, {"metadata": "junk"}, {"metadata": ["a"]},
                                  {"metadata": {}}, {"metadata": {"charges": None}},
                                  {"metadata": {"charges": []}}])
def test_charges_since_without_a_journal_is_zero(post):
    assert mrs.charges_since(post, datetime(2026, 10, 1, tzinfo=timezone.utc)) == 0


# ── transition_post: fenced, merging, journaled ─────────────────────────────


@pytest.mark.asyncio
async def test_transition_merges_metadata_and_never_drops_the_review_keys(svc):
    meta = {**_p5_meta(), "next_attempt_at": _T1,
            "publish": {"state": "sending", "attempt": 1, "text_sha256": "h1",
                        "bluesky": {"rkey": "3abc", "record": {"text": "t"}}}}
    row = _p5_post(svc, status="queued", metadata=meta)
    out = await svc.transition_post(
        row["id"], expect_status="queued", observed=_read(row), status="published",
        meta={"posted": {"url": "u"}}, publish={"state": "published", "bluesky": {"rkey": "3abc"}},
        unset=("next_attempt_at", "never_there"), external_id="1", external_url="https://x.com/i/1",
        published_at=_T1, last_error=None,
    )
    assert out is not None and out == _live_post(svc, row["id"])
    m = out["metadata"]
    assert m["dry_run"] is False and m["review"] == _p5_meta()["review"] and m["review_notified_at"] == _T0
    assert "next_attempt_at" not in m and m["posted"] == {"url": "u"}
    # metadata.publish merges SHALLOWLY: untouched keys stay, a nested dict passed in replaces its namesake
    assert m["publish"] == {"state": "published", "attempt": 1, "text_sha256": "h1", "bluesky": {"rkey": "3abc"}}
    assert out["status"] == "published" and out["external_id"] == "1" and out["published_at"] == _T1
    assert mrs._parse_ts(out["updated_at"]) > mrs._parse_ts(_T0)


@pytest.mark.asyncio
async def test_unset_runs_before_meta_so_a_key_can_be_replaced(svc):
    row = _p5_post(svc, metadata={**_p5_meta(), "next_attempt_at": _T0, "alert_notified_at": _T0})
    out = await svc.transition_post(row["id"], expect_status="approved", observed=_read(row),
                                    unset=("next_attempt_at", "alert_notified_at"), meta={"next_attempt_at": _T1})
    assert out["metadata"]["next_attempt_at"] == _T1 and "alert_notified_at" not in out["metadata"]
    assert out["status"] == "approved"   # no status given: an annotation only


@pytest.mark.parametrize("bad", [None, "junk", ["a"], 7, {"publish": "junk"}, {"publish": None, "charges": "junk"}])
@pytest.mark.asyncio
async def test_transition_on_malformed_metadata_writes_a_clean_dict(svc, bad):
    row = _p5_post(svc, status="queued", metadata=bad)
    out = await svc.transition_post(row["id"], expect_status="queued", observed=_read(row),
                                    publish={"state": "unknown"}, charge=("x_create", 15000))
    assert out["metadata"]["publish"] == {"state": "unknown"}
    assert [(c["op"], c["micros"]) for c in out["metadata"]["charges"]] == [("x_create", 15000)]
    assert out["cost_micros"] == 15000


@pytest.mark.asyncio
async def test_a_write_that_landed_after_our_read_is_kept_and_the_retry_works_from_the_fresh_row(svc, monkeypatch):
    row = _p5_post(svc, status="queued", cost_micros=15000,
                   metadata={**_p5_meta(), "charges": [{"at": _T0, "op": "x_create", "micros": 15000}]})
    seen = _read(row)
    live = _live_post(svc, row["id"])
    # Meanwhile the feed stamped it and a reconcile read was charged.
    live.update(updated_at=_T1, cost_micros=20000,
                metadata={**live["metadata"], "posted_notified_at": _T1,
                          "charges": live["metadata"]["charges"] + [{"at": _T1, "op": "x_read", "micros": 5000}]})
    calls = _spy_updates(monkeypatch, svc)
    out = await svc.transition_post(row["id"], expect_status="queued", observed=seen,
                                    charge=("x_read_correction", -5000), meta={"note": 1})
    assert len(calls) == 2   # the stale fence lost; the one built from the fresh row won
    assert out["metadata"]["posted_notified_at"] == _T1 and out["metadata"]["note"] == 1
    assert [c["op"] for c in out["metadata"]["charges"]] == ["x_create", "x_read", "x_read_correction"]
    # the concurrent charge is not lost: cost and journal both derive from the FRESH row
    assert out["cost_micros"] == 15000 == sum(c["micros"] for c in out["metadata"]["charges"])


@pytest.mark.asyncio
async def test_with_no_retries_a_lost_fence_is_none_and_writes_nothing(svc, monkeypatch):
    row = _p5_post(svc, status="queued")
    seen = _read(row)
    _live_post(svc, row["id"])["updated_at"] = _T1
    snapshot = _read(_live_post(svc, row["id"]))
    calls = _spy_updates(monkeypatch, svc)
    assert await svc.transition_post(row["id"], expect_status="queued", observed=seen, retries=0,
                                     status="published", meta={"note": 1}, charge=("x_create", 15000)) is None
    assert len(calls) == 1 and _live_post(svc, row["id"]) == snapshot


@pytest.mark.asyncio
async def test_a_concurrent_write_between_the_read_and_the_update_is_retried_once(svc, monkeypatch):
    row = _p5_post(svc, status="queued")

    def land(n):
        if n == 0:
            live = _live_post(svc, row["id"])
            live.update(updated_at=_T1, metadata={**live["metadata"], "alert_notified_at": _T1})

    calls = _spy_updates(monkeypatch, svc, before=land)
    out = await svc.transition_post(row["id"], expect_status="queued", meta={"x": 1})   # reads it itself
    assert len(calls) == 2 and out["metadata"]["alert_notified_at"] == _T1 and out["metadata"]["x"] == 1


@pytest.mark.asyncio
async def test_contention_beyond_the_retry_budget_is_none(svc, monkeypatch):
    row = _p5_post(svc, status="queued")

    def land(n):
        _live_post(svc, row["id"])["updated_at"] = f"2026-09-01T13:{n:02d}:00+00:00"

    calls = _spy_updates(monkeypatch, svc, before=land)
    assert await svc.transition_post(row["id"], expect_status="queued", meta={"x": 1}, retries=1) is None
    assert len(calls) == 2 and "x" not in _live_post(svc, row["id"])["metadata"]


@pytest.mark.asyncio
async def test_transition_returns_none_once_the_status_moved_and_writes_nothing(svc, monkeypatch):
    row = _p5_post(svc, status="queued")
    seen = _read(row)
    _live_post(svc, row["id"]).update(status="published", updated_at=_T1)
    calls = _spy_updates(monkeypatch, svc)
    assert await svc.transition_post(row["id"], expect_status="queued", observed=seen, status="failed",
                                     meta={"x": 1}) is None
    live = _live_post(svc, row["id"])
    assert live["status"] == "published" and "x" not in live["metadata"]
    assert len(calls) == 1   # the fenced attempt; the re-read saw `published` and stopped there
    # An observed row already outside expect_status is refused without any write at all.
    assert await svc.transition_post(row["id"], expect_status="approved", observed=_read(live),
                                     status="queued") is None
    assert len(calls) == 1
    # A post that does not exist.
    assert await svc.transition_post(str(uuid.uuid4()), expect_status="queued", meta={"x": 1}) is None


@pytest.mark.asyncio
async def test_the_fence_compares_instants_handles_a_null_stamp_and_accepts_a_status_tuple(svc):
    row = _p5_post(svc, status="approved", updated_at="2026-09-01T12:00:00+00:00")
    seen = _read(row)
    seen["updated_at"] = "2026-09-01T12:00:00Z"   # the same instant, written the other way
    assert await svc.transition_post(row["id"], expect_status="approved", observed=seen, retries=0,
                                     meta={"a": 1}) is not None
    never = _p5_post(svc, status="pending_review", updated_at=None, created_at=_T0)
    out = await svc.transition_post(never["id"], expect_status=("approved", "pending_review"),
                                    observed=_read(never), status="skipped", retries=0)
    assert out is not None and out["status"] == "skipped" and out["updated_at"]


@pytest.mark.asyncio
async def test_a_charge_is_journaled_and_added_to_cost_micros_in_the_same_write(svc, monkeypatch):
    row = _p5_post(svc, status="approved", cost_micros=None)
    calls = _spy_updates(monkeypatch, svc)
    before = datetime.now(timezone.utc)
    out = await svc.transition_post(row["id"], expect_status="approved", observed=_read(row),
                                    charge=("x_create", 15000))
    after = datetime.now(timezone.utc)
    assert len(calls) == 1
    assert calls[0]["cost_micros"] == 15000 and calls[0]["metadata"]["charges"][-1]["micros"] == 15000
    (entry,) = out["metadata"]["charges"]
    assert set(entry) == {"at", "op", "micros"} and (entry["op"], entry["micros"]) == ("x_create", 15000)
    assert before <= mrs._parse_ts(entry["at"]) <= after
    # One instant: a charge bumps updated_at to its own time, which is what spend_since reads by.
    assert entry["at"] == out["updated_at"]
    for op, micros in (("x_read", 5000), ("x_read_correction", -5000), ("x_create_refund", -15000),
                       ("x_delete", 10000)):
        out = await svc.transition_post(row["id"], expect_status="approved", charge=(op, micros))
    assert len(out["metadata"]["charges"]) == 5
    assert out["cost_micros"] == 10000 == sum(c["micros"] for c in out["metadata"]["charges"])
    assert out["metadata"]["review"] == _p5_meta()["review"]


@pytest.mark.parametrize("kwargs, match", [
    ({"status": "teleported"}, "unknown post status"),
    ({"status": "Published"}, "unknown post status"),
    ({"platform": "tiktok"}, "not writable"),
    ({"run_id": "other"}, "not writable"),
    ({"updated_at": _T1}, "not writable"),
    ({"idempotency_key": "2026-09-30:x:text"}, "not writable"),
    ({"charge": ("x_create", 15000), "cost_micros": 0}, "a charge OR cost_micros"),
    # the metrics document has ONE writer (merge_post_metrics, fenced on its own rev)
    ({"metrics": {"likes": 1}}, "merge_post_metrics"),
    ({"metrics": {}}, "merge_post_metrics"),
    ({"metrics": None}, "merge_post_metrics"),
])
@pytest.mark.asyncio
async def test_transition_refuses_a_bad_request_before_any_io(svc, monkeypatch, kwargs, match):
    row = _p5_post(svc, status="approved")
    snapshot = _read(row)
    calls = _spy_updates(monkeypatch, svc)
    with pytest.raises(ValueError, match=match):
        await svc.transition_post(row["id"], expect_status="approved", observed=_read(row), **kwargs)
    assert calls == [] and _live_post(svc, row["id"]) == snapshot


@pytest.mark.asyncio
async def test_transition_refuses_a_raw_metadata_column_that_would_bypass_the_merge(svc):
    row = _p5_post(svc, status="queued")
    with pytest.raises(ValueError, match="not writable"):
        await svc.transition_post(row["id"], expect_status="queued", observed=_read(row),
                                  charge=("x_create", 15000), metadata={"publish": {"state": "sending"}})


@pytest.mark.asyncio
async def test_a_ledger_failure_is_a_marketing_run_error_naming_the_post_and_writes_nothing(svc):
    row = _p5_post(svc, status="queued")
    snapshot = _read(row)
    svc.fake.tables[mrs.POSTS].fail_updates.append(RuntimeError("520: origin unreachable"))
    with pytest.raises(mrs.MarketingRunError, match="transition_post failed") as info:
        await svc.transition_post(row["id"], expect_status="queued", observed=_read(row), status="published",
                                  charge=("x_create", 15000))
    assert row["id"] in str(info.value) and "RuntimeError" in str(info.value)
    assert _live_post(svc, row["id"]) == snapshot and svc.fake.tables[mrs.POSTS].fail_updates == []


# ── claim_post: the write-ahead ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_claim_is_the_write_ahead_in_one_fenced_update(svc, monkeypatch):
    row = _p5_post(svc, status="approved", attempts=1, cost_micros=15000, metadata={
        **_p5_meta(), "charges": [{"at": _T0, "op": "x_create", "micros": 15000}],
        "publish": {"state": "not_sent", "last_outcome": "not_sent", "attempt": 1}})
    before = _read(row)
    calls = _spy_updates(monkeypatch, svc)
    publish = {"attempt": 2, "started_at": _T1, "state": "sending", "text_sha256": "h"}
    out = await svc.claim_post(row["id"], observed=_read(row), publish=publish, charge=("x_create", 15000))
    assert len(calls) == 1   # ONE write: status, attempts, claimed_at, publish and the charge together
    assert out["status"] == "queued" and out["attempts"] == 2 and mrs._parse_ts(out["claimed_at"]) is not None
    assert out["metadata"]["publish"] == {**before["metadata"]["publish"], **publish}
    assert [c["micros"] for c in out["metadata"]["charges"]] == [15000, 15000] and out["cost_micros"] == 30000
    assert out["metadata"]["review"] == before["metadata"]["review"] and out["metadata"]["dry_run"] is False
    assert out["metadata"]["review_notified_at"] == _T0


@pytest.mark.asyncio
async def test_a_claim_on_a_row_that_changed_since_it_was_read_is_refused_and_not_retried(svc, monkeypatch):
    row = _p5_post(svc, status="approved")
    seen = _read(row)
    _live_post(svc, row["id"]).update(updated_at=_T1)   # e.g. the review sweep re-stamped it
    snapshot = _read(_live_post(svc, row["id"]))
    calls = _spy_updates(monkeypatch, svc)
    assert await svc.claim_post(row["id"], observed=seen, publish={"state": "sending"},
                                charge=("x_create", 15000)) is None
    # No re-read-and-retry: the publisher re-judges the row (fresh? backoff? cap?) on its next pass.
    assert len(calls) == 1 and _live_post(svc, row["id"]) == snapshot


@pytest.mark.asyncio
async def test_two_containers_claiming_the_same_observed_row_charge_and_count_it_once(svc):
    row = _p5_post(svc, status="approved")
    seen = _read(row)
    a = await svc.claim_post(row["id"], observed=_read(seen), publish={"state": "sending"}, charge=("x_create", 15000))
    b = await svc.claim_post(row["id"], observed=_read(seen), publish={"state": "sending"}, charge=("x_create", 15000))
    assert a is not None and b is None
    live = _live_post(svc, row["id"])
    assert live["attempts"] == 1 and live["cost_micros"] == 15000 and len(live["metadata"]["charges"]) == 1


@pytest.mark.parametrize("status", ["pending_review", "queued", "rejected", "published"])
@pytest.mark.asyncio
async def test_only_an_approved_row_can_be_claimed(svc, monkeypatch, status):
    row = _p5_post(svc, status=status)
    calls = _spy_updates(monkeypatch, svc)
    assert await svc.claim_post(row["id"], observed=_read(row), charge=("x_create", 15000)) is None
    assert calls == [] and _live_post(svc, row["id"])["status"] == status


@pytest.mark.asyncio
async def test_a_claim_counts_attempts_from_a_missing_value_and_fails_loudly_on_a_ledger_error(svc):
    row = _p5_post(svc, status="approved", attempts=None)
    out = await svc.claim_post(row["id"], observed=_read(row), publish={"state": "sending"})
    assert out["attempts"] == 1 and "charges" not in out["metadata"] and out["cost_micros"] == 0
    other = _p5_post(svc, status="approved")
    svc.fake.tables[mrs.POSTS].fail_updates.append(ConnectionError("reset by peer"))
    with pytest.raises(mrs.MarketingRunError):   # the publisher must not send without its write-ahead
        await svc.claim_post(other["id"], observed=_read(other), charge=("x_create", 15000))
    assert _live_post(svc, other["id"])["status"] == "approved" and _live_post(svc, other["id"])["attempts"] == 0


@pytest.mark.asyncio
async def test_claim_post_without_observed_keeps_its_old_contract(svc):
    row = _p5_post(svc, status="approved", attempts=1)
    meta_before = _read(row)["metadata"]
    first = await svc.claim_post(row["id"])
    assert first["status"] == "queued" and first["claimed_at"] and first["attempts"] == 1
    assert first["metadata"] == meta_before and first["cost_micros"] == 0
    assert await svc.claim_post(row["id"]) is None
    assert await svc.claim_post(str(uuid.uuid4())) is None


# ── spend_since / any_post_with_meta ─────────────────────────────────────────


def _charges(*pairs) -> List[Dict[str, Any]]:
    return [{"at": at, "op": "x_create", "micros": micros} for at, micros in pairs]


@pytest.mark.asyncio
async def test_spend_since_sums_only_this_platforms_charges_since_the_instant(svc):
    since = mrs.month_start_utc(datetime(2026, 10, 5, tzinfo=timezone.utc))
    # Touched this month but carrying LAST month's charge too: only the new charge counts.
    _p5_post(svc, status="published", updated_at="2026-10-02T09:00:00+00:00", cost_micros=30000,
             metadata={"charges": _charges(("2026-09-30T23:00:00+00:00", 15000), ("2026-10-02T09:00:00+00:00", 15000))})
    # Touched at exactly the month start; an ET-evening charge that is already October in UTC.
    _p5_post(svc, status="queued", updated_at="2026-10-01T00:00:00Z",
             metadata={"charges": _charges(("2026-09-30T21:30:00-04:00", 5000))})
    # An unreadable entry time on a row touched this month counts (fail-closed).
    _p5_post(svc, status="failed", updated_at="2026-10-03T00:00:00+00:00", metadata={"charges": _charges(("??", 7))})
    # A 402 refund nets its charge out.
    _p5_post(svc, status="failed", updated_at="2026-10-04T00:00:01+00:00",
             metadata={"charges": _charges(("2026-10-04T00:00:00+00:00", 15000), ("2026-10-04T00:00:01+00:00", -15000))})
    # Malformed metadata adds nothing and breaks nothing.
    _p5_post(svc, status="failed", updated_at="2026-10-05T00:00:00+00:00", metadata=None)
    # Another platform's charges are not X's.
    _p5_post(svc, platform="bluesky", status="published", updated_at="2026-10-02T00:00:00+00:00",
             metadata={"charges": _charges(("2026-10-02T00:00:00+00:00", 99999))})
    # An X row not touched since the month start is not read at all.
    _p5_post(svc, status="published", updated_at="2026-09-30T23:59:59+00:00",
             metadata={"charges": _charges(("2026-09-30T23:59:59+00:00", 15000))})
    assert await svc.spend_since("x", since) == 15000 + 5000 + 7
    assert await svc.spend_since("bluesky", since) == 99999
    assert await svc.spend_since("threads", since) == 0
    # Last month, read from September: the September charges, and the refunded pair nets to 0.
    assert await svc.spend_since("x", datetime(2026, 9, 1, tzinfo=timezone.utc)) == 15000 + 15000 + 5000 + 7 + 15000


@pytest.mark.asyncio
async def test_spend_since_raises_when_the_read_fails_never_a_silent_zero(svc, monkeypatch):
    async def unavailable(query):
        raise RuntimeError("503 from PostgREST")

    monkeypatch.setattr(mrs, "sb_exec", unavailable)
    with pytest.raises(mrs.MarketingRunError, match="spend_since"):
        await svc.spend_since("x", datetime(2026, 10, 1, tzinfo=timezone.utc))


@pytest.mark.asyncio
async def test_any_post_with_meta_matches_platform_key_and_value(svc):
    _p5_post(svc, status="skipped", metadata={**_p5_meta(), "x_cap_alert_month": "2026-10"})
    _p5_post(svc, platform="bluesky", metadata={"x_cap_alert_month": "2026-11"})
    _p5_post(svc, metadata=None)
    assert await svc.any_post_with_meta("x", "x_cap_alert_month", "2026-10") is True
    assert await svc.any_post_with_meta("x", "x_cap_alert_month", "2026-09") is False   # last month's marker
    assert await svc.any_post_with_meta("x", "x_cap_alert_month", "2026-11") is False   # another platform's
    assert await svc.any_post_with_meta("bluesky", "x_cap_alert_month", "2026-11") is True
    assert await svc.any_post_with_meta("x", "other_marker", "2026-10") is False


# ── expire_stale_posts ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_expiry_closes_only_stale_approved_and_pending_rows(svc):
    t = _P5_TODAY
    stale = [
        _p5_post(svc, status="approved", run_day=t - timedelta(days=2)),
        _p5_post(svc, status="pending_review", run_day=t - timedelta(days=3)),
        _p5_post(svc, status="approved", key="not-a-key"),            # never fresh → never sent
        _p5_post(svc, status="approved", run_day=t + timedelta(days=1)),
    ]
    kept = [
        _p5_post(svc, status="approved", run_day=t - timedelta(days=1)),
        _p5_post(svc, status="pending_review", run_day=t),
        _p5_post(svc, status="queued", run_day=t - timedelta(days=10)),   # its outcome may be live
        _p5_post(svc, status="published", run_day=t - timedelta(days=10)),
        _p5_post(svc, status="failed", run_day=t - timedelta(days=10)),
        _p5_post(svc, status="rejected", run_day=t - timedelta(days=10)),
    ]
    kept_before = [_read(r) for r in kept]
    assert await svc.expire_stale_posts(t) == len(stale)
    for r in stale:
        live = _live_post(svc, r["id"])
        assert live["status"] == "skipped" and live["metadata"]["skip_reason"] == "expired"
        assert mrs._parse_ts(live["metadata"]["expired_at"]) is not None
        assert live["metadata"]["review"] == _p5_meta()["review"] and live["metadata"]["dry_run"] is False
    assert [_live_post(svc, r["id"]) for r in kept] == kept_before
    assert await svc.expire_stale_posts(t) == 0


@pytest.mark.asyncio
async def test_expiry_turns_over_at_midnight_new_york(svc):
    post = _p5_post(svc, status="approved", run_day=date(2026, 9, 29))
    assert await svc.expire_stale_posts(run_date_et(datetime(2026, 10, 1, 3, 59, 59, tzinfo=timezone.utc))) == 0
    assert _live_post(svc, post["id"])["status"] == "approved"
    assert await svc.expire_stale_posts(run_date_et(datetime(2026, 10, 1, 4, 0, tzinfo=timezone.utc))) == 1
    assert _live_post(svc, post["id"])["status"] == "skipped"


@pytest.mark.asyncio
async def test_expiry_drains_a_backlog_oldest_first_within_the_limit(svc):
    rows = [_p5_post(svc, status="approved", run_day=date(2026, 9, 1) + timedelta(days=i),
                     created_at=f"2026-09-{1 + i:02d}T20:00:00+00:00") for i in range(5)]
    svc.fake.tables[mrs.POSTS].rows.reverse()   # stored newest first: the ORDER BY must do the work

    def skipped():
        return [r["id"] for r in rows if _live_post(svc, r["id"])["status"] == "skipped"]

    assert await svc.expire_stale_posts(_P5_TODAY, limit=2) == 2 and skipped() == [r["id"] for r in rows[:2]]
    assert await svc.expire_stale_posts(_P5_TODAY, limit=2) == 2 and skipped() == [r["id"] for r in rows[:4]]
    assert await svc.expire_stale_posts(_P5_TODAY, limit=2) == 1 and skipped() == [r["id"] for r in rows]


@pytest.mark.asyncio
async def test_expiry_loses_cleanly_to_a_review_landing_between_its_read_and_its_write(svc, monkeypatch):
    post = _p5_post(svc, status="pending_review", run_day=date(2026, 9, 27))

    def land(n):
        if n == 0:
            _live_post(svc, post["id"]).update(status="approved", updated_at=_T1, approved_by="telegram:42")

    calls = _spy_updates(monkeypatch, svc, before=land)
    assert await svc.expire_stale_posts(_P5_TODAY) == 0
    live = _live_post(svc, post["id"])
    assert live["status"] == "approved" and "skip_reason" not in live["metadata"] and len(calls) == 1
    # The next pass judges the row afresh — it is still stale, so it closes.
    assert await svc.expire_stale_posts(_P5_TODAY) == 1 and live["status"] == "skipped"


# ── B3S-2 (2026-10-20): an expired EXTRA says what it waited for ─────────────────────────────────────────────────
#
# The publisher holds a Facebook / LinkedIn / Threads EXTRA video while its platform's picture/text post of the run is
# open (D8) and writes nothing on it, so a held extra reaches its day's end with no publish record — and the expiry
# alert used to blame configuration ("publishing was off, dry-run, capped or not wired") on a live day. One read of
# the primary now names what it waited for.

_B3S_CREATED = ("2026-09-28T20:00:00+00:00", "2026-09-28T20:00:01+00:00")


@pytest.fixture
def _publisher_live(monkeypatch):
    """Only the publisher's LIVE pass holds an extra (MARKETING_ENABLED, never in web dry run), so only then does
    the expiry name the wait (RR2-DRY-EXPIRY-ALERT): pinned, whatever this machine's environment says."""
    monkeypatch.setattr(mrs.settings, "MARKETING_ENABLED", True)
    monkeypatch.setattr(mrs.settings, "MARKETING_DRY_RUN", False)


def _held_pair(svc, primary_status, *, primary_meta=None, extra_meta=_DEFAULT_META, extra_extra=None):
    day, rid = _P5_TODAY - timedelta(days=2), str(uuid.uuid4())
    primary = None
    if primary_status is not None:
        primary = _p5_post(svc, status=primary_status, platform="facebook", fmt="image", run_day=day, run_id=rid,
                           created_at=_B3S_CREATED[0], metadata={**_p5_meta(), **(primary_meta or {})})
    extra = _p5_post(svc, status="approved", platform="facebook", fmt="video", run_day=day, run_id=rid,
                     created_at=_B3S_CREATED[1], metadata=extra_meta, **(extra_extra or {}))
    return primary, extra


@pytest.mark.parametrize("primary_status, primary_meta, left", [
    ("pending_review", None, "waiting for your review"),
    ("approved", None, "approved but not yet sent"),
    ("queued", {"publish": {"state": "escalated"}}, "sent with its outcome still unknown"),
], ids=["posts_never_decided", "picture_approved_unsent", "picture_outcome_escalated"])
@pytest.mark.asyncio
@pytest.mark.usefixtures("_publisher_live")
async def test_an_expired_held_extra_says_it_waited_for_its_picture_post(svc, primary_status, primary_meta, left):
    """Mutation-checked (2026-10-20): without the read every row carries the generic configuration reason."""
    primary, extra = _held_pair(svc, primary_status, primary_meta=primary_meta)
    assert await svc.expire_stale_posts(_P5_TODAY) == (1 if primary_status == "queued" else 2)
    live = _live_post(svc, extra["id"])
    assert live["status"] == "skipped" and live["metadata"]["alert_kind"] == "expired"
    text = live["metadata"]["alert_text"]
    assert (f"it waited for its FACEBOOK picture/text post, which goes first and was still {left} when the day "
            f"ended") in text
    assert "publishing was off" not in text and "Three habits" not in text          # never the caption
    # the primary keeps exactly its own treatment (a queued one is never expired)
    assert _live_post(svc, primary["id"])["status"] == ("queued" if primary_status == "queued" else "skipped")


@pytest.mark.parametrize("primary_status", ["published", "failed", "rejected", "retracted", None],
                         ids=["published", "failed", "rejected", "retracted", "no_primary"])
@pytest.mark.asyncio
@pytest.mark.usefixtures("_publisher_live")
async def test_an_expired_extra_whose_picture_post_was_closed_keeps_the_generic_reason(svc, primary_status):
    """Nothing held it (its primary was done): the extra never went out for the reasons any post does."""
    _primary, extra = _held_pair(svc, primary_status)
    await svc.expire_stale_posts(_P5_TODAY)
    text = _live_post(svc, extra["id"])["metadata"]["alert_text"]
    assert "publishing was off, dry-run, capped or not wired" in text and "waited" not in text


@pytest.mark.asyncio
@pytest.mark.usefixtures("_publisher_live")
async def test_an_extras_publish_record_or_a_primary_post_never_reads_the_siblings(svc, monkeypatch):
    """The read is the held extra's only: a publish record says why already, and a primary post is no extra."""
    ops: List[str] = []
    real = mrs._exec

    async def spy(query, *, op, **ids):
        ops.append(op)
        return await real(query, op=op, **ids)

    monkeypatch.setattr(mrs, "_exec", spy)
    _p, refused = _held_pair(svc, "pending_review",
                             extra_meta={**_p5_meta(), "publish": {"state": "refused", "category": "media"}})
    lone = _p5_post(svc, status="approved", platform="facebook", fmt="image", run_day=_P5_TODAY - timedelta(days=2))
    await svc.expire_stale_posts(_P5_TODAY)
    assert "expire_extra_siblings" not in ops
    assert "(media)" in _live_post(svc, refused["id"])["metadata"]["alert_text"]
    assert "publishing was off" in _live_post(svc, lone["id"])["metadata"]["alert_text"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("_publisher_live")
async def test_a_failed_sibling_read_still_expires_the_extra_with_the_generic_reason(svc, monkeypatch, caplog):
    import logging

    real = mrs._exec

    async def flaky(query, *, op, **ids):
        if op == "expire_extra_siblings":
            raise mrs.MarketingRunError("expire_extra_siblings failed: boom")
        return await real(query, op=op, **ids)

    monkeypatch.setattr(mrs, "_exec", flaky)
    _p, extra = _held_pair(svc, "pending_review")
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        assert await svc.expire_stale_posts(_P5_TODAY) == 2
    live = _live_post(svc, extra["id"])
    assert live["status"] == "skipped" and "publishing was off" in live["metadata"]["alert_text"]
    assert any("could not be read" in r.getMessage() and extra["id"] in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("enabled, dry_run", [(True, True), (False, False), (False, True)],
                         ids=["web_dry_run", "publishing_off", "off_and_dry"])
@pytest.mark.parametrize("primary_status", ["pending_review", "approved"])
@pytest.mark.asyncio
async def test_an_extra_the_publisher_never_held_keeps_the_generic_reason(svc, monkeypatch, primary_status,
                                                                          enabled, dry_run):
    """RR2-DRY-EXPIRY-ALERT (round 2, 2026-10-20): with publishing off or in web dry run no pass held the extra
    (B3S-3: a dry pass never holds), so its expiry reads no sibling and keeps the generic reason — never "waited".
    The live twin is test_an_expired_held_extra_says_it_waited_for_its_picture_post."""
    monkeypatch.setattr(mrs.settings, "MARKETING_ENABLED", enabled)
    monkeypatch.setattr(mrs.settings, "MARKETING_DRY_RUN", dry_run)
    ops: List[str] = []
    real = mrs._exec

    async def spy(query, *, op, **ids):
        ops.append(op)
        return await real(query, op=op, **ids)

    monkeypatch.setattr(mrs, "_exec", spy)
    primary, extra = _held_pair(svc, primary_status)
    assert await svc.expire_stale_posts(_P5_TODAY) == 2
    text = _live_post(svc, extra["id"])["metadata"]["alert_text"]
    assert text.endswith("(publishing was off, dry-run, capped or not wired).") and "waited" not in text
    assert "expire_extra_siblings" not in ops and _live_post(svc, primary["id"])["status"] == "skipped"


# ── request_retract (the webhook's only write for `k`) ─────────────────────────


@pytest.mark.asyncio
async def test_request_retract_records_only_the_request(svc, monkeypatch):
    post = _p5_post(svc, status="published", external_id="1")
    outcome, row = await svc.request_retract(post["id"], by="telegram:42")
    assert outcome == "requested" and row["status"] == "published" and row["external_id"] == "1"
    meta = row["metadata"]
    assert mrs._parse_ts(meta["retract_requested_at"]) is not None
    assert meta["retract"] == {"requested_at": meta["retract_requested_at"], "by": "telegram:42",
                               "attempts": 0, "state": "requested"}
    assert meta["review"] == _p5_meta()["review"] and meta["dry_run"] is False
    calls = _spy_updates(monkeypatch, svc)
    again, row2 = await svc.request_retract(post["id"], by="telegram:7")   # a double confirm
    assert again == "already_requested" and row2["metadata"]["retract"]["by"] == "telegram:42" and calls == []


@pytest.mark.parametrize("status", ["pending_review", "approved", "queued", "failed", "skipped", "rejected",
                                    "retracted"])
@pytest.mark.asyncio
async def test_request_retract_never_touches_a_row_that_is_not_published(svc, monkeypatch, status):
    post = _p5_post(svc, status=status)
    snapshot = _read(post)
    calls = _spy_updates(monkeypatch, svc)
    outcome, row = await svc.request_retract(post["id"], by="telegram:42")
    assert outcome == f"already_{status}" and row["id"] == post["id"]
    assert calls == [] and _live_post(svc, post["id"]) == snapshot


@pytest.mark.asyncio
async def test_request_retract_on_a_missing_post(svc):
    assert await svc.request_retract(str(uuid.uuid4()), by="telegram:42") == ("not_found", None)


@pytest.mark.parametrize("landing, expected", [
    (lambda live: live.update(updated_at=_T1, metadata={**live["metadata"], "posted_notified_at": _T1}),
     "requested"),
    (lambda live: live.update(updated_at=_T1, metadata={**live["metadata"], "retract_requested_at": _T1,
                                                         "retract": {"by": "telegram:7"}}),
     "already_requested"),
    (lambda live: live.update(updated_at=_T1, status="retracted"), "already_retracted"),
], ids=["feed-stamp", "other-tap", "retracted"])
@pytest.mark.asyncio
async def test_request_retract_against_a_concurrent_write(svc, monkeypatch, landing, expected):
    post = _p5_post(svc, status="published")

    def land(n):
        if n == 0:
            landing(_live_post(svc, post["id"]))

    _spy_updates(monkeypatch, svc, before=land)
    outcome, row = await svc.request_retract(post["id"], by="telegram:42")
    assert outcome == expected
    if expected == "requested":
        assert row["metadata"]["posted_notified_at"] == _T1 and row["metadata"]["retract"]["by"] == "telegram:42"
    if expected == "already_requested":
        assert row["metadata"]["retract"] == {"by": "telegram:7"}


@pytest.mark.asyncio
async def test_request_retract_under_constant_contention_says_busy_and_writes_nothing(svc, monkeypatch):
    post = _p5_post(svc, status="published")

    def land(n):
        _live_post(svc, post["id"])["updated_at"] = f"2026-09-01T13:{n:02d}:00+00:00"

    calls = _spy_updates(monkeypatch, svc, before=land)
    outcome, row = await svc.request_retract(post["id"], by="telegram:42")
    assert outcome == "busy" and len(calls) == 2
    assert "retract_requested_at" not in _live_post(svc, post["id"])["metadata"]


# ── resolve_unknown (the owner's "It's live" / "Not posted") ─────────────────────


def _escalated(svc, **kw) -> Dict[str, Any]:
    return _p5_post(svc, status="queued", attempts=1, cost_micros=15000, metadata={
        **_p5_meta(), "charges": [{"at": _T0, "op": "x_create", "micros": 15000}],
        "publish": {"state": "escalated", "attempt": 1, "escalated_at": _T0, "text_sha256": "h"}}, **kw)


@pytest.mark.asyncio
async def test_resolve_unknown_live_marks_it_published_with_the_owner_outcome(svc):
    post = _escalated(svc)
    outcome, row = await svc.resolve_unknown(post["id"], "live", by="telegram:42")
    assert outcome == "published" and row["status"] == "published" and mrs._parse_ts(row["published_at"])
    assert row["last_error"] == "owner confirmed it is live; the platform id is unknown"
    owner = row["metadata"]["owner_outcome"]
    assert (owner["decision"], owner["by"]) == ("live", "telegram:42") and mrs._parse_ts(owner["at"])
    assert row["metadata"]["publish"]["state"] == "published" and row["metadata"]["publish"]["text_sha256"] == "h"
    assert row["metadata"]["review"] == _p5_meta()["review"] and row["external_id"] is None
    assert row["cost_micros"] == 15000 and len(row["metadata"]["charges"]) == 1   # an answer costs nothing
    assert (await svc.resolve_unknown(post["id"], "not_posted", by="telegram:42"))[0] == "already_published"


@pytest.mark.asyncio
async def test_resolve_unknown_not_posted_marks_it_failed(svc):
    post = _escalated(svc)
    outcome, row = await svc.resolve_unknown(post["id"], "not_posted", by="telegram:42")
    assert outcome == "failed" and row["status"] == "failed" and row["published_at"] is None
    assert row["last_error"] == "owner confirmed it was not posted"
    assert row["metadata"]["publish"]["state"] == "owner_not_posted"
    assert row["metadata"]["owner_outcome"]["decision"] == "not_posted"
    assert (await svc.resolve_unknown(post["id"], "live", by="telegram:42"))[0] == "already_failed"


@pytest.mark.parametrize("metadata", [
    {"publish": {"state": "sending"}}, {"publish": {"state": "unknown"}}, {"publish": {}},
    {"publish": "escalated"}, {}, None, "junk",
])
@pytest.mark.asyncio
async def test_resolve_unknown_answers_only_an_escalated_row(svc, monkeypatch, metadata):
    post = _p5_post(svc, status="queued", metadata=metadata)
    snapshot = _read(post)
    calls = _spy_updates(monkeypatch, svc)
    for decision in ("live", "not_posted"):
        outcome, row = await svc.resolve_unknown(post["id"], decision, by="telegram:42")
        assert outcome == "not_escalated" and row["id"] == post["id"]
    assert calls == [] and _live_post(svc, post["id"]) == snapshot


@pytest.mark.parametrize("status", ["published", "failed", "skipped", "approved", "retracted"])
@pytest.mark.asyncio
async def test_resolve_unknown_on_a_settled_row_reports_its_status(svc, monkeypatch, status):
    post = _p5_post(svc, status=status, metadata={**_p5_meta(), "publish": {"state": "escalated"}})
    calls = _spy_updates(monkeypatch, svc)
    assert (await svc.resolve_unknown(post["id"], "live", by="telegram:42"))[0] == f"already_{status}"
    assert calls == []


@pytest.mark.parametrize("decision", ["retry", "resend", "LIVE", "", "approve"])
@pytest.mark.asyncio
async def test_resolve_unknown_refuses_any_other_answer_before_reading(svc, monkeypatch, decision):
    post = _escalated(svc)
    snapshot = _read(post)
    with pytest.raises(ValueError, match="unknown resolution"):
        await svc.resolve_unknown(post["id"], decision, by="telegram:42")
    with pytest.raises(ValueError):
        await svc.resolve_unknown(str(uuid.uuid4()), decision, by="telegram:42")
    assert _live_post(svc, post["id"]) == snapshot


@pytest.mark.asyncio
async def test_resolve_unknown_on_a_missing_post(svc):
    assert await svc.resolve_unknown(str(uuid.uuid4()), "live", by="telegram:42") == ("not_found", None)


@pytest.mark.asyncio
async def test_resolve_unknown_loses_to_a_reconcile_that_settled_it_first(svc, monkeypatch):
    post = _escalated(svc)

    def land(n):
        if n == 0:
            _live_post(svc, post["id"]).update(status="published", updated_at=_T1, external_id="99")

    _spy_updates(monkeypatch, svc, before=land)
    outcome, row = await svc.resolve_unknown(post["id"], "not_posted", by="telegram:42")
    assert outcome == "already_published" and row["external_id"] == "99"
    assert _live_post(svc, post["id"])["status"] == "published" and "owner_outcome" not in row["metadata"]


# ── list_posts_filtered ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_posts_filtered_applies_every_filter_in_the_query_before_the_limit(svc):
    def at(day):
        return f"2026-09-{day:02d}T00:00:00+00:00"

    req = {"retract_requested_at": _T0}
    plain = _p5_post(svc, status="published", updated_at=at(1))                                     # no request
    blue = _p5_post(svc, status="published", platform="bluesky", updated_at=at(2), metadata=dict(req))
    _p5_post(svc, status="queued", updated_at=at(3), metadata=dict(req))                             # wrong status
    want = _p5_post(svc, status="published", updated_at=at(5), metadata=dict(req))
    later = _p5_post(svc, status="published", updated_at=at(7), metadata=dict(req))
    tiktok = _p5_post(svc, status="published", platform="tiktok", updated_at=at(8), metadata=None)
    svc.fake.tables[mrs.POSTS].rows.reverse()

    def ids(rows):
        return [r["id"] for r in rows]

    nn = ("metadata->>retract_requested_at",)
    assert ids(await svc.list_posts_filtered(status="published", limit=1, not_null=nn, platforms=["x"])) == [want["id"]]
    assert ids(await svc.list_posts_filtered(status="published", not_null=nn)) == [blue["id"], want["id"], later["id"]]
    assert ids(await svc.list_posts_filtered(status="published", limit=1, null=nn)) == [plain["id"]]
    assert ids(await svc.list_posts_filtered(status="published", null=nn, not_platforms=["x"])) == [tiktok["id"]]
    assert ids(await svc.list_posts_filtered(status="published", limit=1, not_platforms=["x", "tiktok"])) == [blue["id"]]
    assert await svc.list_posts_filtered(status="published", platforms=[]) == []
    assert await svc.list_posts_filtered(status="queued", platforms=["bluesky"]) == []


# ── close_finished_runs ──────────────────────────────────────────────────────


def _run_with_posts(svc, run_day: date, post_statuses, *, status="media_ready") -> Dict[str, Any]:
    run = _seed_run(svc, run_day, status, touched=datetime(2026, 9, 1, tzinfo=timezone.utc))
    for i, s in enumerate(post_statuses):
        _p5_post(svc, status=s, run_id=run["id"], run_day=run_day, fmt=f"f{i}")
    return run


@pytest.mark.asyncio
async def test_close_finished_runs_closes_only_settled_days_before_yesterday(svc):
    d = date
    closes = {
        "published": [_run_with_posts(svc, d(2026, 9, 21), ["published", "failed", "rejected"]),
                      _run_with_posts(svc, d(2026, 9, 22), ["retracted", "skipped"]),
                      _run_with_posts(svc, d(2026, 9, 28), ["published"])],   # the day before yesterday
        "skipped": [_run_with_posts(svc, d(2026, 9, 23), ["failed", "skipped", "rejected"]),
                    _run_with_posts(svc, d(2026, 9, 24), [])],
    }
    stays = [
        _run_with_posts(svc, d(2026, 9, 25), ["published", "approved"]),
        _run_with_posts(svc, d(2026, 9, 26), ["pending_review"]),
        _run_with_posts(svc, d(2026, 9, 27), ["failed", "queued"]),
        _run_with_posts(svc, d(2026, 9, 29), ["published"]),                  # yesterday: still in the window
        _run_with_posts(svc, d(2026, 9, 30), ["published"]),
        _run_with_posts(svc, d(2026, 9, 19), ["published"], status="in_progress"),
        _run_with_posts(svc, d(2026, 9, 18), ["skipped"], status="failed"),
    ]
    stays_before = [_read(_stored(svc, r["id"])) for r in stays]
    assert await svc.close_finished_runs(_P5_TODAY) == 5
    for final, runs in closes.items():
        for r in runs:
            live = _stored(svc, r["id"])
            assert live["status"] == final, (r["run_date"], live["status"])
            assert mrs._parse_ts(live["finished_at"]) is not None and live["updated_at"] == live["finished_at"]
    assert [_stored(svc, r["id"]) for r in stays] == stays_before
    assert await svc.close_finished_runs(_P5_TODAY) == 0


@pytest.mark.parametrize("landing", [
    lambda run: run.update(updated_at="2026-09-02T00:00:00+00:00"),
    lambda run: run.update(status="failed", updated_at="2026-09-02T00:00:00+00:00"),
], ids=["touched", "status-moved"])
@pytest.mark.asyncio
async def test_close_finished_runs_is_a_cas_on_the_run_it_judged(svc, monkeypatch, landing):
    run = _run_with_posts(svc, date(2026, 9, 20), ["published"])

    def land(n):
        if n == 0:
            landing(_stored(svc, run["id"]))

    calls = _spy_updates(monkeypatch, svc, table=mrs.RUNS, before=land)
    assert await svc.close_finished_runs(_P5_TODAY) == 0 and len(calls) == 1
    assert _stored(svc, run["id"])["status"] in ("media_ready", "failed")
    assert "finished_at" not in _stored(svc, run["id"]) or _stored(svc, run["id"])["finished_at"] is None


@pytest.mark.asyncio
async def test_close_finished_runs_is_bounded_and_oldest_first(svc):
    import inspect

    # 50 a tick: runs still holding a queued post (an unanswered escalation) are skipped AFTER the
    # limit, so a smaller window could be filled by them and stop newer runs from ever closing.
    assert inspect.signature(svc.close_finished_runs).parameters["limit"].default == 50
    runs = [_run_with_posts(svc, date(2026, 9, 1) + timedelta(days=i), ["failed"]) for i in range(4)]
    svc.fake.tables[mrs.RUNS].rows.reverse()
    assert await svc.close_finished_runs(_P5_TODAY, limit=3) == 3
    assert [_stored(svc, r["id"])["status"] for r in runs] == ["skipped", "skipped", "skipped", "media_ready"]
    assert await svc.close_finished_runs(_P5_TODAY, limit=3) == 1


# ══ Measurement + run health (2026-10-01): the metrics writer, the digest reads, reject reasons ══
#
# `merge_post_metrics` is the ONLY writer of `marketing_posts.metrics` and must never move the
# publisher's `updated_at` fence; the digest's reads keep every filter in the query; a reject
# reason is a fenced, idempotent annotation of a REJECTED post; a closed run says why.


def _published(svc, **kw) -> Dict[str, Any]:
    kw.setdefault("published_at", _T0)
    return _p5_post(svc, status="published", external_id="1", **kw)


def _bump_likes(old: Dict[str, Any]) -> Dict[str, Any]:
    return {**old, "likes": int(old.get("likes") or 0) + 1}


# ── metrics_rev (pure) ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("metrics, expected", [
    ({}, (None, 1)), (None, (None, 1)), ("junk", (None, 1)), (["rev", 3], (None, 1)),
    ({"rev": None}, (None, 1)),                      # JSON null: `->>` is SQL NULL → IS NULL
    ({"rev": 0}, ("0", 1)), ({"rev": 1}, ("1", 2)), ({"rev": 41}, ("41", 42)),
    # hand-edited revs: fenced on EXACTLY what `->>` renders (or the write could never land), and
    # the counter restarts at 1
    ({"rev": "7"}, ("7", 1)), ({"rev": "abc"}, ("abc", 1)), ({"rev": True}, ("true", 1)),
    ({"rev": False}, ("false", 1)), ({"rev": 2.0}, ("2.0", 1)), ({"rev": -3}, ("-3", 1)),
    ({"rev": [1]}, ("[1]", 1)),
])
def test_metrics_rev_fences_on_the_stored_text_and_counts_only_a_real_int(metrics, expected):
    assert mrs.metrics_rev(metrics) == expected


def test_metrics_rev_text_is_what_the_fake_json_path_renders():
    """Anti-vacuity for the fence tests below: the fake's `->>` (the PostgREST text path) and
    `metrics_rev` render the same stored value identically."""
    for value in (0, 7, "7", "abc", True, 2.0, -3, [1]):
        fence, _ = mrs.metrics_rev({"rev": value})
        assert _col({"metrics": {"rev": value}}, "metrics->>rev") == fence, value


# ── merge_post_metrics: the one writer of the metrics column ──────────────────


@pytest.mark.asyncio
async def test_merge_post_metrics_first_write_is_rev_1_and_each_later_write_bumps_it(svc, monkeypatch):
    row = _published(svc)
    assert "metrics" not in row          # a seeded row: the column absent reads as {} with no rev
    calls = _spy_updates(monkeypatch, svc)
    out = await svc.merge_post_metrics(row["id"], observed=_read(row), merge=_bump_likes)
    assert out["metrics"] == {"likes": 1, "rev": 1}
    for n in (2, 3):
        out = await svc.merge_post_metrics(row["id"], observed=_read(_live_post(svc, row["id"])),
                                           merge=_bump_likes)
        assert out["metrics"] == {"likes": n, "rev": n}
    # ONE column per write: never metadata, never updated_at
    assert [sorted(c) for c in calls] == [["metrics"]] * 3


@pytest.mark.asyncio
async def test_a_post_created_through_the_ledger_starts_from_the_column_default(svc):
    post = await _pending_post(svc)
    assert post["metrics"] == {}          # the fake's default, like the real column's
    _live_post(svc, post["id"]).update(status="published", published_at=_T0)
    out = await svc.merge_post_metrics(post["id"], observed=None, merge=_bump_likes)   # reads it itself
    assert out["metrics"] == {"likes": 1, "rev": 1}


@pytest.mark.asyncio
async def test_a_metrics_write_never_moves_the_publishers_fence(svc):
    row = _published(svc, metadata={**_p5_meta(), "publish": {"state": "published"}})
    publisher_read = _read(row)                    # the publisher read the row BEFORE the metrics write
    await svc.merge_post_metrics(row["id"], observed=_read(row), merge=lambda old: {"likes": 5})
    live = _live_post(svc, row["id"])
    assert live["updated_at"] == _T0 and live["metadata"] == publisher_read["metadata"]
    # …so the publisher's fenced write still lands, and does not clobber the metrics in between
    done = await svc.transition_post(row["id"], expect_status="published", observed=publisher_read, retries=0,
                                     meta={"retract_requested_at": _T1})
    assert done is not None and done["metadata"]["retract_requested_at"] == _T1
    assert done["metrics"] == {"likes": 5, "rev": 1}
    # …and a metrics write whose read predates that publisher write still lands too: its fence is the
    # rev, and it writes only its own column (the publisher's new key survives)
    out = await svc.merge_post_metrics(row["id"], observed=_read(live) | {"metadata": {}, "updated_at": _T0},
                                       merge=_bump_likes)
    assert out["metrics"] == {"likes": 6, "rev": 2}
    assert out["metadata"]["retract_requested_at"] == _T1 and out["updated_at"] == done["updated_at"]


@pytest.mark.asyncio
async def test_a_lost_rev_fence_re_reads_and_re_applies_merge_to_the_fresh_document(svc, monkeypatch):
    row = _published(svc)
    await svc.merge_post_metrics(row["id"], observed=_read(row), merge=lambda old: {"history": ["d1"]})
    stale = _read(_live_post(svc, row["id"]))                                  # rev 1
    await svc.merge_post_metrics(row["id"], observed=_read(stale),
                                 merge=lambda old: {**old, "history": old["history"] + ["d2"]})   # rev 2 lands
    seen: List[Dict[str, Any]] = []

    def merge(old):
        seen.append(copy.deepcopy(old))
        return {**old, "history": old.get("history", []) + ["d3"]}

    calls = _spy_updates(monkeypatch, svc)
    out = await svc.merge_post_metrics(row["id"], observed=stale, merge=merge)
    assert len(calls) == 2 and [s["rev"] for s in seen] == [1, 2]   # re-applied to the FRESH document
    assert out["metrics"] == {"history": ["d1", "d2", "d3"], "rev": 3}   # the concurrent d2 is kept


@pytest.mark.asyncio
async def test_with_no_retries_a_lost_rev_fence_is_none_and_writes_nothing(svc, monkeypatch):
    row = _published(svc)
    seen = _read(row)
    _live_post(svc, row["id"])["metrics"] = {"likes": 9, "rev": 4}      # someone else wrote meanwhile
    calls = _spy_updates(monkeypatch, svc)
    assert await svc.merge_post_metrics(row["id"], observed=seen, merge=_bump_likes, retries=0) is None
    assert len(calls) == 1 and _live_post(svc, row["id"])["metrics"] == {"likes": 9, "rev": 4}


@pytest.mark.asyncio
async def test_constant_rev_contention_is_none_after_the_budget_and_warns(svc, monkeypatch, caplog):
    import logging

    row = _published(svc)

    def land(n):
        _live_post(svc, row["id"])["metrics"] = {"rev": 100 + n}

    calls = _spy_updates(monkeypatch, svc, before=land)
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        assert await svc.merge_post_metrics(row["id"], observed=_read(row), merge=_bump_likes, retries=2) is None
    assert len(calls) == 3 and _live_post(svc, row["id"])["metrics"] == {"rev": 102}
    assert any("metrics NOT written" in r.getMessage() and row["id"] in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("status", ["retracted", "queued", "failed", "pending_review", "skipped"])
@pytest.mark.asyncio
async def test_merge_post_metrics_writes_nothing_once_the_post_left_published(svc, monkeypatch, status):
    row = _published(svc)
    seen = _read(row)
    _live_post(svc, row["id"])["status"] = status        # e.g. retracted between the read and the write
    calls = _spy_updates(monkeypatch, svc)
    assert await svc.merge_post_metrics(row["id"], observed=seen, merge=_bump_likes) is None
    assert len(calls) == 1          # the fenced attempt missed; the re-read saw the new status and stopped
    assert "metrics" not in _live_post(svc, row["id"])
    # an observed row already outside expect_status: no write at all
    assert await svc.merge_post_metrics(row["id"], observed=_read(_live_post(svc, row["id"])),
                                        merge=_bump_likes) is None
    assert len(calls) == 1
    # …unless the caller expects that status too (a status tuple, like transition_post)
    out = await svc.merge_post_metrics(row["id"], observed=None, merge=_bump_likes,
                                       expect_status=("published", status))
    assert out["metrics"] == {"likes": 1, "rev": 1}


@pytest.mark.asyncio
async def test_merge_post_metrics_on_a_missing_post_is_none(svc, monkeypatch):
    calls = _spy_updates(monkeypatch, svc)
    assert await svc.merge_post_metrics(str(uuid.uuid4()), observed=None, merge=_bump_likes) is None
    assert calls == []


@pytest.mark.parametrize("stored", [{"rev": "abc", "likes": 2}, {"rev": True}, {"rev": 2.0}, {"rev": -1},
                                    {"rev": None, "likes": 3}, ["not", "an", "object"], "junk", None])
@pytest.mark.asyncio
async def test_a_hand_edited_or_malformed_metrics_document_is_still_written_and_restarts_the_rev(svc, stored):
    row = _published(svc, metrics=stored)
    out = await svc.merge_post_metrics(row["id"], observed=_read(row), merge=_bump_likes)
    assert out is not None and out["metrics"]["rev"] == 1
    base = stored.get("likes") if isinstance(stored, dict) else None
    assert out["metrics"]["likes"] == int(base or 0) + 1
    again = await svc.merge_post_metrics(row["id"], observed=_read(out), merge=_bump_likes)
    assert again["metrics"]["rev"] == 2


@pytest.mark.asyncio
async def test_the_writer_owns_rev_and_merge_gets_a_private_copy(svc):
    row = _published(svc, metrics={"history": [{"day": "2026-09-01", "likes": 1}], "rev": 3})
    seen = _read(row)

    def vandal(old):
        old["history"].append({"day": "x"})      # mutates its argument…
        return {**old, "rev": 999}              # …and tries to choose the rev

    out = await svc.merge_post_metrics(row["id"], observed=seen, merge=vandal)
    assert out["metrics"]["rev"] == 4
    assert seen["metrics"]["history"] == [{"day": "2026-09-01", "likes": 1}]   # the caller's row untouched


@pytest.mark.parametrize("bad", [None, [], "metrics", 7, ({"likes": 1},)])
@pytest.mark.asyncio
async def test_a_merge_that_returns_no_dict_raises_before_any_write(svc, monkeypatch, bad):
    row = _published(svc)
    calls = _spy_updates(monkeypatch, svc)
    with pytest.raises(ValueError, match="not a dict"):
        await svc.merge_post_metrics(row["id"], observed=_read(row), merge=lambda old: bad)
    assert calls == [] and "metrics" not in _live_post(svc, row["id"])


@pytest.mark.asyncio
async def test_a_metrics_ledger_failure_is_a_marketing_run_error_and_writes_nothing(svc):
    row = _published(svc)
    svc.fake.tables[mrs.POSTS].fail_updates.append(RuntimeError("520: origin unreachable"))
    with pytest.raises(mrs.MarketingRunError, match="merge_post_metrics failed") as info:
        await svc.merge_post_metrics(row["id"], observed=_read(row), merge=_bump_likes)
    assert row["id"] in str(info.value)
    assert "metrics" not in _live_post(svc, row["id"])


@pytest.mark.asyncio
async def test_the_legacy_mark_post_cannot_write_metrics_either(svc, monkeypatch):
    row = _published(svc)
    calls = _spy_updates(monkeypatch, svc)
    with pytest.raises(ValueError, match="not writable"):
        await svc.mark_post(row["id"], "published", metrics={"likes": 1})
    assert calls == [] and "metrics" not in mrs._POST_WRITABLE


# ── marketing_posts carries NO trigger (#19): the database half of merge_post_metrics' fence ──
#
# The payload spies above prove the CODE half: a metrics write sends only `metrics`, never
# `updated_at`. The DATABASE half is that nothing moves `updated_at` behind it — the repo's standard
# `BEFORE UPDATE … update_updated_at_column()` trigger (on users, whales, user_credits, agent_personas)
# would, and every daily metrics write would then break the publisher's `updated_at` fence on the same
# row (a retract request, a reconcile transition read before the measure write would lose its CAS).
# FakeSupabase models no triggers, so only a scan of the schema can see one.

_SQL_COMMENT_RE = re.compile(r"('(?:[^']|'')*')|(--[^\n]*)|(/\*.*?\*/)", re.S)
_CREATE_TRIGGER_RE = re.compile(
    r"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:CONSTRAINT\s+)?TRIGGER\b[^;]*?\bON\s+(?:ONLY\s+)?"
    r"((?:\"?[A-Za-z_][A-Za-z0-9_$]*\"?\s*\.\s*)?\"?[A-Za-z_][A-Za-z0-9_$]*\"?)",
    re.I | re.S,
)


def _sql_without_comments(sql: str) -> str:
    """`sql` with every `--` and `/* */` comment blanked and every string literal kept whole — so a
    `/*` INSIDE a string (the snapshot's `COMMENT ON COLUMN public.users.is_admin IS '…/admin/*. …'`)
    cannot swallow the real SQL after it, which the naive strip of the other scans here would."""
    return _SQL_COMMENT_RE.sub(lambda m: m.group(1) if m.group(1) is not None else " ", sql)


def _trigger_tables(sql: str) -> List[str]:
    """The table of every CREATE TRIGGER in `sql` (comments stripped), as `schema.table` in lower case;
    an unqualified table is `public.<table>` (the migrations' search_path)."""
    out = []
    for m in _CREATE_TRIGGER_RE.finditer(_sql_without_comments(sql)):
        name = re.sub(r'["\s]', "", m.group(1)).lower()
        out.append(name if "." in name else f"public.{name}")
    return out


@pytest.mark.parametrize("sql, tables", [
    ("CREATE TRIGGER t BEFORE UPDATE ON public.marketing_posts FOR EACH ROW EXECUTE FUNCTION f();",
     ["public.marketing_posts"]),
    ("create or replace trigger trg_touch\n  before update\n  on marketing_posts\n  for each row execute function f();",
     ["public.marketing_posts"]),
    ('CREATE CONSTRAINT TRIGGER "t" AFTER UPDATE ON "public"."Marketing_Posts" FOR EACH ROW EXECUTE FUNCTION f();',
     ["public.marketing_posts"]),
    ("CREATE TRIGGER t AFTER INSERT OR UPDATE OF metrics, status ON ONLY public . marketing_posts EXECUTE FUNCTION f();",
     ["public.marketing_posts"]),
    # the trigger name may start with "on_": the ON clause still decides
    ("CREATE TRIGGER on_auth_user_created\n    AFTER INSERT ON auth.users FOR EACH ROW EXECUTE FUNCTION g();",
     ["auth.users"]),
    # commented out — line and block — is not a trigger
    ("-- CREATE TRIGGER t BEFORE UPDATE ON public.marketing_posts FOR EACH ROW EXECUTE FUNCTION f();", []),
    ("/* CREATE TRIGGER t\n BEFORE UPDATE ON public.marketing_posts\n FOR EACH ROW EXECUTE FUNCTION f(); */", []),
    # a `/*` inside a string literal opens no comment: the trigger after it is still seen
    ("COMMENT ON COLUMN public.users.is_admin IS 'see /api/v1/admin/*. it''s fine';\n"
     "CREATE TRIGGER t BEFORE UPDATE ON public.marketing_posts FOR EACH ROW EXECUTE FUNCTION f();\n"
     "/* a later */ SELECT 1;", ["public.marketing_posts"]),
    # neighbours are not the table
    ("CREATE TRIGGER t BEFORE UPDATE ON public.marketing_runs FOR EACH ROW EXECUTE FUNCTION f();",
     ["public.marketing_runs"]),
    ("CREATE TRIGGER t BEFORE UPDATE ON public.marketing_posts_archive FOR EACH ROW EXECUTE FUNCTION f();",
     ["public.marketing_posts_archive"]),
    ("DROP TRIGGER IF EXISTS t ON public.marketing_posts;", []),
])
def test_the_trigger_scanner_reads_real_sql_shapes(sql, tables):
    assert _trigger_tables(sql) == tables


def test_marketing_posts_carries_no_trigger_in_the_snapshot_or_any_migration():
    """#19. If this fails, a migration added a trigger on marketing_posts. `merge_post_metrics` writes the
    `metrics` column ONLY and must never move `updated_at` — the fence of every publisher / review write
    on the same row (rules marketing.md §2: fenced, merging transitions). Drop the trigger, or move the
    metrics document to its own table before adding it."""
    from pathlib import Path

    database = Path(__file__).resolve().parents[1] / "database"
    snapshot = database / "schema_snapshot.sql"
    migrations = sorted((database / "migrations").glob("[0-9][0-9][0-9]_*.sql"))
    snapshot_sql = snapshot.read_text()
    found = {"schema_snapshot.sql": _trigger_tables(snapshot_sql)}
    for path in migrations:
        found[path.name] = _trigger_tables(path.read_text())
    # Anti-vacuity: the scan reads the real files and sees the triggers we know exist, in both formats
    # (pg_dump one-liners and hand-written multi-line migrations).
    assert "CREATE TABLE public.marketing_posts" in snapshot_sql and len(migrations) >= 150
    assert {"public.users", "public.whales", "public.user_credits", "public.agent_personas"} <= set(
        found["schema_snapshot.sql"])
    assert "auth.users" in found["044_auth_trigger_bypass_rls.sql"]
    assert "public.whale_filing_snapshots" in found["143_whale_trades_dedupe.sql"]
    offenders = sorted(name for name, tables in found.items() if "public.marketing_posts" in tables)
    assert offenders == [], (
        f"a CREATE TRIGGER on public.marketing_posts in {offenders}: merge_post_metrics' fence assumes the "
        f"table has none (a trigger moving updated_at breaks the publisher's updated_at CAS on every "
        f"metrics write)")


# ── list_measurable_posts ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_measurable_posts_filters_in_the_query_oldest_published_first(svc):
    since = datetime(2026, 9, 3, tzinfo=timezone.utc)
    at_since = _published(svc, published_at="2026-09-03T00:00:00+00:00")          # the boundary counts
    _published(svc, published_at="2026-09-02T23:59:59.999999+00:00")               # a microsecond early
    later = _published(svc, platform="bluesky", published_at="2026-09-10T12:00:00+00:00")
    mid = _published(svc, published_at="2026-09-05T12:00:00+00:00")
    et_form = _published(svc, published_at="2026-09-04T08:00:00+00:00")            # 04:00 EDT
    _p5_post(svc, status="retracted", published_at="2026-09-06T00:00:00+00:00")
    _p5_post(svc, status="queued", published_at="2026-09-06T00:00:00+00:00")
    _p5_post(svc, status="published", published_at=None)                          # matches no comparison
    svc.fake.tables[mrs.POSTS].rows.reverse()                                       # ORDER BY must do it

    def ids(rows):
        return [r["id"] for r in rows]

    assert ids(await svc.list_measurable_posts(since=since)) == [at_since["id"], et_form["id"], mid["id"],
                                                                  later["id"]]
    # the platform filter is in the query, before the LIMIT
    assert ids(await svc.list_measurable_posts(since=since, platforms=["bluesky"], limit=1)) == [later["id"]]
    assert ids(await svc.list_measurable_posts(since=since, limit=2)) == [at_since["id"], et_form["id"]]
    assert await svc.list_measurable_posts(since=since, platforms=[]) == []
    assert await svc.list_measurable_posts(since=since, platforms=["tiktok"]) == []
    assert await svc.list_measurable_posts(since=since, limit=0) == []
    # the same instant written other ways
    assert ids(await svc.list_measurable_posts(since="2026-09-02T20:00:00-04:00"))[0] == at_since["id"]
    assert ids(await svc.list_measurable_posts(since=datetime(2026, 9, 3)))[0] == at_since["id"]   # naive = UTC


@pytest.mark.asyncio
async def test_list_measurable_posts_on_an_empty_ledger_and_bad_arguments(svc):
    assert await svc.list_measurable_posts(since=datetime(2026, 9, 1, tzinfo=timezone.utc)) == []
    for bad in (date(2026, 9, 1), "2026-09-01", None, 1759000000, "yesterday"):
        with pytest.raises(ValueError):
            await svc.list_measurable_posts(since=bad)


# ── list_posts_created_between ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_posts_created_between_is_half_open_and_any_status(svc):
    start = datetime(2026, 9, 28, 4, 0, tzinfo=timezone.utc)      # Monday 00:00 EDT
    end = datetime(2026, 10, 5, 4, 0, tzinfo=timezone.utc)        # the next Monday 00:00 EDT

    def made(at, status="published"):
        return _p5_post(svc, status=status, created_at=at, updated_at=at)

    at_start = made("2026-09-28T04:00:00+00:00", "rejected")            # included
    made("2026-09-28T03:59:59.999999+00:00")                            # Sunday 23:59 ET: excluded
    inside = [made("2026-10-01T12:00:00+00:00", "skipped"), made("2026-10-03T20:15:00+00:00", "pending_review")]
    made("2026-10-05T04:00:00+00:00")                                   # the end is excluded
    last = made("2026-10-05T03:59:59.999999+00:00", "failed")
    svc.fake.tables[mrs.POSTS].rows.reverse()
    rows = await svc.list_posts_created_between(start, end)
    assert [r["id"] for r in rows] == [at_start["id"], *(r["id"] for r in inside), last["id"]]
    # the same window written as ET strings
    assert [r["id"] for r in await svc.list_posts_created_between("2026-09-28T00:00:00-04:00",
                                                                  "2026-10-05T00:00:00-04:00")] == \
        [r["id"] for r in rows]
    assert [r["id"] for r in await svc.list_posts_created_between(start, end, limit=1)] == [at_start["id"]]


@pytest.mark.asyncio
async def test_list_posts_created_between_reads_nothing_for_an_empty_window(svc, monkeypatch):
    made = _p5_post(svc, created_at="2026-10-01T12:00:00+00:00")
    t = datetime(2026, 10, 1, 12, tzinfo=timezone.utc)
    reads: List[str] = []
    real_exec = mrs._exec

    async def counting(query, *, op, **ids):
        reads.append(op)
        return await real_exec(query, op=op, **ids)

    monkeypatch.setattr(mrs, "_exec", counting)
    assert await svc.list_posts_created_between(t, t) == []                         # empty
    assert await svc.list_posts_created_between(t, t - timedelta(days=1)) == []     # inverted
    assert await svc.list_posts_created_between(t - timedelta(days=1), t, limit=0) == []
    assert reads == []
    assert [r["id"] for r in await svc.list_posts_created_between(t, t + timedelta(microseconds=1))] == [made["id"]]
    for bad in ((date(2026, 10, 1), t), (t, "2026-10-02"), (None, t), (t, 5)):
        with pytest.raises(ValueError):
            await svc.list_posts_created_between(*bad)


@pytest.mark.asyncio
async def test_list_posts_created_between_warns_when_the_limit_may_hide_rows(svc, caplog):
    import logging

    for i in range(3):
        _p5_post(svc, created_at=f"2026-10-01T12:00:0{i}+00:00")
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        rows = await svc.list_posts_created_between(datetime(2026, 10, 1, tzinfo=timezone.utc),
                                                    datetime(2026, 10, 2, tzinfo=timezone.utc), limit=2)
    assert len(rows) == 2 and any("hit the limit" in r.getMessage() for r in caplog.records)


# ── runs by date ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_run_for_date_and_list_runs_between(svc):
    assert await svc.get_run_for_date(date(2026, 9, 28)) is None          # an empty ledger
    assert await svc.list_runs_between(date(2026, 9, 1), date(2026, 9, 30)) == []
    seeded = {d: _seed_run(svc, date(2026, 9, d), "media_ready", touched=datetime(2026, 9, d, tzinfo=timezone.utc))
              for d in (30, 26, 28, 27, 29)}                                # stored out of order
    assert (await svc.get_run_for_date(date(2026, 9, 28)))["id"] == seeded[28]["id"]
    assert (await svc.get_run_for_date("2026-09-28"))["id"] == seeded[28]["id"]
    assert await svc.get_run_for_date(date(2026, 9, 25)) is None
    got = await svc.list_runs_between(date(2026, 9, 27), date(2026, 9, 29))     # inclusive both ends
    assert [r["run_date"] for r in got] == ["2026-09-27", "2026-09-28", "2026-09-29"]
    assert [r["run_date"] for r in await svc.list_runs_between("2026-09-29", "2026-09-29")] == ["2026-09-29"]
    assert [r["run_date"] for r in await svc.list_runs_between(date(2026, 9, 1), date(2026, 12, 31))] == \
        [f"2026-09-{d}" for d in (26, 27, 28, 29, 30)]
    assert await svc.list_runs_between(date(2026, 9, 29), date(2026, 9, 27)) == []   # inverted


@pytest.mark.parametrize("bad", [datetime(2026, 9, 28, tzinfo=timezone.utc), datetime(2026, 9, 28),
                                 "28/09/2026", "2026-09-31", "", None, 20260928])
@pytest.mark.asyncio
async def test_a_run_date_must_be_a_calendar_date(svc, bad):
    """A datetime is refused: which ET day it is depends on a zone the caller did not say."""
    with pytest.raises(ValueError):
        await svc.get_run_for_date(bad)
    with pytest.raises(ValueError):
        await svc.list_runs_between(bad, date(2026, 9, 30))
    with pytest.raises(ValueError):
        await svc.link_hits_between(date(2026, 9, 1), bad)
    # the weekly cost line's script read takes the same calendar days, at either end
    with pytest.raises(ValueError):
        await svc.script_tokens_between(bad, date(2026, 9, 30))
    with pytest.raises(ValueError):
        await svc.script_tokens_between(date(2026, 9, 1), bad)


# ── spend_by_op_since / charges_by_op_since ──────────────────────────────────


_MESSY_JOURNAL = [
    {"at": "2026-09-30T23:59:59.999999+00:00", "op": "x_create", "micros": 15000},   # last month
    {"at": "2026-10-01T00:00:00Z", "op": "x_create", "micros": 15000},                # the boundary counts
    {"at": "2026-10-02T10:00:00+00:00", "op": "x_metrics_read", "micros": 5000},
    {"at": "2026-10-02T10:00:01+00:00", "op": "x_metrics_read_correction", "micros": -4000},
    {"at": "2026-10-02T10:00:02+00:00", "op": "x_account_read", "micros": "10000"},   # numeric text
    {"at": "not a time", "op": "x_create", "micros": 15000},                          # unreadable: COUNTED
    {"op": "x_metrics_read", "micros": 7},                                            # no time: counted
    {"at": "2026-10-03T00:00:00+00:00", "micros": 3},                                 # no op: `unknown`
    {"at": "2026-10-03T00:00:00+00:00", "op": None, "micros": 2},
    {"at": "2026-10-03T00:00:00+00:00", "op": 42, "micros": 1},
    {"at": "2026-10-03T00:00:00+00:00", "op": "   ", "micros": 1},
    {"at": "2026-10-03T00:00:00+00:00", "op": "x_create"},                            # no amount: skipped
    {"at": "2026-10-03T00:00:00+00:00", "op": "x_ghost"},                             # …so no `x_ghost: 0`
    {"at": "2026-10-03T00:00:00+00:00", "op": "x_ghost", "micros": None},
    {"at": "2026-10-03T00:00:00+00:00", "op": "x_ghost", "micros": True},             # a bool is no amount
    {"at": "2026-10-03T00:00:00+00:00", "op": "x_create", "micros": "abc"},           # junk: skipped
    {"at": "2026-10-03T00:00:00+00:00", "op": "x_create", "micros": [1]},
    {"at": "2026-10-03T00:00:00+00:00", "op": "x_create", "micros": float("inf")},    # too large: skipped
    {"at": "2026-10-03T00:00:00+00:00", "op": "x_create", "micros": float("nan")},
    "garbage", 42, None, ["x"],                                                       # not entries
]


@pytest.mark.parametrize("post", [
    {"metadata": {"charges": _MESSY_JOURNAL}},
    {"metadata": {"charges": "junk"}}, {"metadata": {"charges": 5}}, {"metadata": {"charges": {"a": 1}}},
    {"metadata": {"charges": None}}, {"metadata": None}, {"metadata": "junk"}, {},
])
def test_charges_by_op_since_always_sums_to_charges_since(post):
    since = datetime(2026, 10, 1, tzinfo=timezone.utc)
    by_op = mrs.charges_by_op_since(post, since)
    assert sum(by_op.values()) == mrs.charges_since(post, since)
    assert mrs.charges_by_op_since(post, datetime(2026, 10, 1)) == by_op       # a naive since is UTC


def test_charges_by_op_since_breaks_the_messy_journal_down():
    by_op = mrs.charges_by_op_since({"metadata": {"charges": _MESSY_JOURNAL}}, datetime(2026, 10, 1, tzinfo=timezone.utc))
    assert by_op == {"x_create": 15000 + 15000, "x_metrics_read": 5000 + 7,
                     "x_metrics_read_correction": -4000, "x_account_read": 10000,
                     mrs.UNKNOWN_CHARGE_OP: 3 + 2 + 1 + 1}
    assert "x_ghost" not in by_op


@pytest.mark.asyncio
async def test_spend_by_op_since_reads_like_spend_since_and_sums_to_it(svc):
    since = mrs.month_start_utc(datetime(2026, 10, 5, tzinfo=timezone.utc))
    assert await svc.spend_by_op_since("x", since) == {}                       # an empty ledger
    _p5_post(svc, status="published", updated_at="2026-10-03T00:00:00+00:00", metadata={"charges": _MESSY_JOURNAL})
    _p5_post(svc, status="published", updated_at="2026-10-01T00:00:00Z",           # touched at the boundary
             metadata={"charges": [{"at": "2026-10-01T00:00:00+00:00", "op": "x_create", "micros": 15000}]})
    _p5_post(svc, status="failed", updated_at="2026-10-04T00:00:00+00:00", metadata=None)
    _p5_post(svc, status="failed", updated_at="2026-10-04T00:00:00+00:00", metadata={"charges": "junk"})
    _p5_post(svc, platform="bluesky", status="published", updated_at="2026-10-02T00:00:00+00:00",
             metadata={"charges": [{"at": "2026-10-02T00:00:00+00:00", "op": "bluesky_x", "micros": 99}]})
    _p5_post(svc, status="published", updated_at="2026-09-30T23:59:59+00:00",     # not touched since: not read
             metadata={"charges": [{"at": "2026-10-02T00:00:00+00:00", "op": "x_create", "micros": 777}]})
    by_op = await svc.spend_by_op_since("x", since)
    assert by_op == {"x_create": 45000, "x_metrics_read": 5007, "x_metrics_read_correction": -4000,
                     "x_account_read": 10000, mrs.UNKNOWN_CHARGE_OP: 7}
    assert sum(by_op.values()) == await svc.spend_since("x", since)
    assert await svc.spend_by_op_since("bluesky", since) == {"bluesky_x": 99}
    assert await svc.spend_by_op_since("threads", since) == {}


@pytest.mark.parametrize("bad", [date(2026, 10, 1), "2026-10-01", None, 1759276800])
@pytest.mark.asyncio
async def test_spend_by_op_since_refuses_a_since_that_is_not_an_instant(svc, bad):
    with pytest.raises(ValueError):
        await svc.spend_by_op_since("x", bad)


@pytest.mark.asyncio
async def test_spend_by_op_since_reads_a_naive_since_as_utc(svc):
    _p5_post(svc, status="published", updated_at="2026-10-02T00:00:00+00:00",
             metadata={"charges": [{"at": "2026-10-02T00:00:00+00:00", "op": "x_create", "micros": 15000}]})
    assert await svc.spend_by_op_since("x", datetime(2026, 10, 1)) == {"x_create": 15000}
    assert await svc.spend_by_op_since("x", "2026-09-30T20:00:00-04:00") == {"x_create": 15000}


@pytest.mark.asyncio
async def test_spend_by_op_since_raises_when_the_read_fails_never_a_silent_empty(svc, monkeypatch):
    async def unavailable(query):
        raise RuntimeError("503 from PostgREST")

    monkeypatch.setattr(mrs, "sb_exec", unavailable)
    with pytest.raises(mrs.MarketingRunError, match="spend_by_op_since"):
        await svc.spend_by_op_since("x", datetime(2026, 10, 1, tzinfo=timezone.utc))


# ── link_hits_between ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_link_hits_between_is_inclusive_ordered_and_projected(svc):
    assert await svc.link_hits_between(date(2026, 9, 28), date(2026, 10, 4)) == []   # an empty table
    table = svc.fake.tables[mrs.LINK_HITS].rows
    for campaign, day, hits in [("x", "2026-10-04", 5), ("tiktok", "2026-09-27", 1), ("x", "2026-09-28", 2),
                                ("tiktok", "2026-09-28", 3), ("other", "2026-10-05", 9),
                                ("bluesky", "2026-10-01", 0)]:
        table.append({"campaign": campaign, "day": day, "hits": hits, "updated_at": _T0})
    got = await svc.link_hits_between(date(2026, 9, 28), date(2026, 10, 4))
    assert got == [{"campaign": "tiktok", "day": "2026-09-28", "hits": 3},
                   {"campaign": "x", "day": "2026-09-28", "hits": 2},
                   {"campaign": "bluesky", "day": "2026-10-01", "hits": 0},
                   {"campaign": "x", "day": "2026-10-04", "hits": 5}]
    assert await svc.link_hits_between("2026-10-05", "2026-10-05") == [{"campaign": "other", "day": "2026-10-05",
                                                                        "hits": 9}]
    assert await svc.link_hits_between(date(2026, 10, 4), date(2026, 9, 28)) == []    # inverted


# ── record_reject_reason ─────────────────────────────────────────────────────


def _rejected(svc, **kw) -> Dict[str, Any]:
    meta = {"dry_run": False, "review_notified_at": _T0, "review_message_id": 500,
            "review": {"decision": "rejected", "by": "telegram:42", "at": _T0}}
    return _p5_post(svc, status="rejected", metadata=kw.pop("metadata", meta), **kw)


@pytest.mark.asyncio
async def test_record_reject_reason_records_keeps_the_review_and_a_repeat_writes_nothing(svc, monkeypatch):
    post = _rejected(svc)
    before = _read(post)
    assert await svc.record_reject_reason(post["id"], "tone", by="telegram:42") == "recorded"
    live = _live_post(svc, post["id"])
    review = live["metadata"]["review"]
    assert {k: review[k] for k in ("decision", "by", "at")} == before["metadata"]["review"]
    assert review["reason"] == "tone" and review["reason_by"] == "telegram:42"
    assert mrs._parse_ts(review["reason_at"]) is not None
    assert {k: v for k, v in live["metadata"].items() if k != "review"} == \
        {k: v for k, v in before["metadata"].items() if k != "review"}            # everything else kept
    assert live["status"] == "rejected" and live["approved_by"] is None
    calls = _spy_updates(monkeypatch, svc)
    assert await svc.record_reject_reason(post["id"], "tone", by="telegram:42") == "unchanged"   # a double tap
    assert calls == []
    # a different later reason wins
    assert await svc.record_reject_reason(post["id"], "weak", by="telegram:7") == "recorded"
    review = _live_post(svc, post["id"])["metadata"]["review"]
    assert (review["reason"], review["reason_by"], review["decision"]) == ("weak", "telegram:7", "rejected")
    assert len(calls) == 1


@pytest.mark.parametrize("status", ["pending_review", "approved", "queued", "published", "failed", "skipped",
                                    "retracted"])
@pytest.mark.asyncio
async def test_record_reject_reason_never_touches_a_post_that_is_not_rejected(svc, monkeypatch, status):
    post = _p5_post(svc, status=status)
    snapshot = _read(post)
    calls = _spy_updates(monkeypatch, svc)
    assert await svc.record_reject_reason(post["id"], "accuracy", by="telegram:42") == f"already_{status}"
    assert calls == [] and _live_post(svc, post["id"]) == snapshot


@pytest.mark.asyncio
async def test_record_reject_reason_on_a_missing_post(svc):
    assert await svc.record_reject_reason(str(uuid.uuid4()), "other", by="telegram:42") == "not_found"


@pytest.mark.parametrize("reason", ["", "Tone", "TONE", "tone ", "spam", "reason_tone", "t", None, 1, ["tone"]])
@pytest.mark.asyncio
async def test_an_unknown_reason_is_refused_before_any_read(svc, monkeypatch, reason):
    post = _rejected(svc)
    snapshot = _read(post)
    reads: List[str] = []
    real_exec = mrs._exec

    async def counting(query, *, op, **ids):
        reads.append(op)
        return await real_exec(query, op=op, **ids)

    monkeypatch.setattr(mrs, "_exec", counting)
    with pytest.raises(ValueError, match="unknown reject reason"):
        await svc.record_reject_reason(post["id"], reason, by="telegram:42")
    assert reads == [] and _live_post(svc, post["id"]) == snapshot


@pytest.mark.parametrize("metadata", [None, "junk", {}, {"review": "junk"}, {"review": None},
                                      {"review": {"decision": "rejected", "reason": 5}}])
@pytest.mark.asyncio
async def test_a_reason_on_malformed_metadata_writes_a_clean_review(svc, metadata):
    post = _rejected(svc, metadata=metadata)
    assert await svc.record_reject_reason(post["id"], "compliance", by="telegram:42") == "recorded"
    review = _live_post(svc, post["id"])["metadata"]["review"]
    assert isinstance(review, dict) and review["reason"] == "compliance" and review["reason_by"] == "telegram:42"


@pytest.mark.asyncio
async def test_a_reason_write_that_loses_its_fence_once_is_retried_from_a_fresh_read(svc, monkeypatch):
    post = _rejected(svc)

    def land(n):
        if n == 0:   # the review sweep re-stamped the row between our read and our write
            live = _live_post(svc, post["id"])
            live.update(updated_at=_T1, metadata={**live["metadata"], "other_key": 1})

    calls = _spy_updates(monkeypatch, svc, before=land)
    assert await svc.record_reject_reason(post["id"], "other", by="telegram:42") == "recorded"
    meta = _live_post(svc, post["id"])["metadata"]
    assert len(calls) == 2 and meta["other_key"] == 1 and meta["review"]["reason"] == "other"


@pytest.mark.asyncio
async def test_a_reason_under_constant_contention_is_busy_and_writes_nothing(svc, monkeypatch):
    post = _rejected(svc)

    def land(n):
        _live_post(svc, post["id"])["updated_at"] = f"2026-09-01T13:{n:02d}:00+00:00"

    calls = _spy_updates(monkeypatch, svc, before=land)
    assert await svc.record_reject_reason(post["id"], "tone", by="telegram:42") == "busy"
    assert len(calls) == 2 and "reason" not in _live_post(svc, post["id"])["metadata"]["review"]


@pytest.mark.parametrize("landing, expected", [
    # the same reason recorded by a concurrent tap: nothing left to do
    (lambda live: live.update(updated_at=_T1, metadata={**live["metadata"], "review": {
        **live["metadata"]["review"], "reason": "tone"}}), "unchanged"),
    # a hand edit moved it out of rejected
    (lambda live: live.update(updated_at=_T1, status="skipped"), "already_skipped"),
], ids=["same-reason", "status-moved"])
@pytest.mark.asyncio
async def test_a_reason_against_a_concurrent_write(svc, monkeypatch, landing, expected):
    post = _rejected(svc)

    def land(n):
        if n == 0:
            landing(_live_post(svc, post["id"]))

    _spy_updates(monkeypatch, svc, before=land)
    assert await svc.record_reject_reason(post["id"], "tone", by="telegram:42") == expected


@pytest.mark.asyncio
async def test_a_reason_ledger_failure_raises_and_writes_nothing(svc):
    post = _rejected(svc)
    snapshot = _read(post)
    svc.fake.tables[mrs.POSTS].fail_updates.append(RuntimeError("PostgREST 520"))
    with pytest.raises(mrs.MarketingRunError):
        await svc.record_reject_reason(post["id"], "tone", by="telegram:42")
    assert _live_post(svc, post["id"]) == snapshot


# ── expire_stale_posts records where a post expired FROM ─────────────────────


@pytest.mark.asyncio
async def test_expiry_records_the_status_each_post_expired_from(svc):
    t = _P5_TODAY
    approved = _p5_post(svc, status="approved", run_day=t - timedelta(days=2))
    pending = _p5_post(svc, status="pending_review", run_day=t - timedelta(days=3),
                       metadata={"dry_run": False, "review_notified_at": _T0})
    preview = _p5_post(svc, status="pending_review", run_day=t - timedelta(days=3), fmt="video",
                       metadata={"dry_run": False, "review_preview_at": _T0})
    assert await svc.expire_stale_posts(t) == 3
    expect = {approved["id"]: "approved", pending["id"]: "pending_review", preview["id"]: "pending_review"}
    for pid, was in expect.items():
        meta = _live_post(svc, pid)["metadata"]
        assert meta["expired_from"] == was and meta["skip_reason"] == "expired"
    assert [mrs.expired_unreviewed(_live_post(svc, pid)) for pid in expect] == [False, True, True]


# ── close_summary / expired_unreviewed (pure) ───────────────────────────────


def _row(status, **meta):
    return {"status": status, "metadata": meta}


_ASKED = {"review_notified_at": _T0}
_PREVIEW_EXPIRED = _row("skipped", skip_reason="expired", expired_from="pending_review", review_preview_at=_T0)
_APPROVED = {**_ASKED, "review": {"decision": "approved", "by": "telegram:1", "at": _T0}}
#: Approved, never claimed (the X cap, a dry run, an unwired platform) — `expire_stale_posts`.
_APPROVED_EXPIRED = _row("skipped", skip_reason="expired", expired_from="approved", **_APPROVED)
#: Approved, sent with an unknown outcome the platform turned out not to hold, past its day — reconcile.
_QUEUED_EXPIRED = _row("skipped", skip_reason="expired", expired_from="queued", **_APPROVED,
                       publish={"state": "absent_expired"})


@pytest.mark.parametrize("post, unreviewed", [
    (_row("skipped", skip_reason="expired", expired_from="pending_review"), True),
    (_row("skipped", skip_reason="expired", expired_from="approved"), False),
    # an older row without expired_from: unreviewed iff it carries no review decision
    (_row("skipped", skip_reason="expired"), True),
    (_row("skipped", skip_reason="expired", review={"decision": "approved"}), False),
    (_row("skipped", skip_reason="expired", review="junk"), True),
    # the publisher's expiry of an unknown outcome (queued → skipped) was approved
    (_row("skipped", skip_reason="expired", review={"decision": "approved"}, publish={"state": "absent_expired"}),
     False),
    (_row("skipped", skip_reason="other"), False), (_row("skipped"), False),
    (_row("rejected", skip_reason="expired"), False), ({"status": "skipped", "metadata": None}, False), ({}, False),
])
def test_expired_unreviewed(post, unreviewed):
    assert mrs.expired_unreviewed(post) is unreviewed


@pytest.mark.parametrize("posts, reason", [
    ([], "no_posts"),
    ([_row("published", **_ASKED), _row("rejected", **_ASKED)], "posted"),
    ([_row("retracted", **_ASKED), _row("failed", **_ASKED)], "posted"),
    # the real day: two outlets with buttons, six read-only previews that always expire unreviewed
    ([_row("rejected", **_ASKED), _row("rejected", review={"decision": "rejected"}), *[_PREVIEW_EXPIRED] * 6],
     "all_rejected"),
    ([_row("failed", **_ASKED), _row("failed", **_ASKED), _PREVIEW_EXPIRED], "failed"),
    ([_row("skipped", skip_reason="expired", expired_from="pending_review", **_ASKED), _PREVIEW_EXPIRED],
     "expired_unreviewed"),
    ([_PREVIEW_EXPIRED, _PREVIEW_EXPIRED], "expired_unreviewed"),     # the bot was off: nobody was asked
    ([_row("skipped", skip_reason="expired"), _row("skipped", skip_reason="expired")], "expired_unreviewed"),
    ([_row("rejected", **_ASKED), _row("skipped", skip_reason="expired", expired_from="approved", **_ASKED)],
     "mixed"),
    ([_row("rejected", **_ASKED), _row("failed", **_ASKED)], "mixed"),
    ([_row("rejected"), _row("failed")], "mixed"),
    # #6: every post the owner was asked about was APPROVED and expired unsent — the X cap, a dry run, an
    # unwired platform (expired_from approved), or an unknown outcome the platform did not hold (queued)
    ([_APPROVED_EXPIRED, _APPROVED_EXPIRED, *[_PREVIEW_EXPIRED] * 6], "approved_unsent"),
    ([_APPROVED_EXPIRED, _QUEUED_EXPIRED], "approved_unsent"),
    ([_QUEUED_EXPIRED], "approved_unsent"),
    # an older row without expired_from counts by its review decision
    ([_row("skipped", skip_reason="expired", review={"decision": "approved", "by": "telegram:1"}), _PREVIEW_EXPIRED],
     "approved_unsent"),
    # the bot was off and nothing was asked: the basis is every post — unsent approvals alone still qualify
    ([_row("skipped", skip_reason="expired", expired_from="approved")], "approved_unsent"),
    # …but approved-unsent beside a post the owner never decided, a rejection or a failure is mixed
    ([_APPROVED_EXPIRED, _row("skipped", skip_reason="expired", expired_from="pending_review", **_ASKED)], "mixed"),
    ([_APPROVED_EXPIRED, _row("rejected", **_ASKED)], "mixed"),
    ([_APPROVED_EXPIRED, _row("failed", **_ASKED)], "mixed"),
    # a hand-edited expired_from is neither unreviewed nor approved-unsent: never a reassuring reason
    ([_row("skipped", skip_reason="expired", expired_from="published", **_ASKED)], "mixed"),
    ([_row("skipped", skip_reason="expired", expired_from=7, **_ASKED)], "mixed"),
    # a legacy row whose decision was a rejection (contradictory) is not an approval
    ([_row("skipped", skip_reason="expired", review={"decision": "rejected"})], "mixed"),
    # skipped for a reason other than expiry is not an expiry
    ([_row("skipped", skip_reason="dry_run", expired_from="approved", **_ASKED)], "mixed"),
])
def test_close_summary_reason(posts, reason):
    out = mrs.close_summary(posts, now=_T1)
    assert out["reason"] == reason and reason in mrs.CLOSE_REASONS and out["at"] == _T1


@pytest.mark.parametrize("post, unsent", [
    (_row("skipped", skip_reason="expired", expired_from="approved"), True),
    (_row("skipped", skip_reason="expired", expired_from="queued"), True),
    (_row("skipped", skip_reason="expired", expired_from="pending_review"), False),
    (_row("skipped", skip_reason="expired", expired_from="Approved"), False),
    (_row("skipped", skip_reason="expired", expired_from=["approved"]), False),
    (_row("skipped", skip_reason="expired", review={"decision": "approved"}), True),      # legacy
    (_row("skipped", skip_reason="expired", review={"decision": "approved"}, expired_from="pending_review"), False),
    (_row("skipped", skip_reason="expired"), False),
    (_row("skipped", skip_reason="expired", review="approved"), False),
    (_row("skipped", skip_reason="other", expired_from="approved"), False),
    (_row("approved", skip_reason="expired", expired_from="approved"), False),
    ({"status": "skipped", "metadata": None}, False), ({}, False),
])
def test_expired_approved_unsent(post, unsent):
    assert mrs.expired_approved_unsent(post) is unsent
    if unsent:
        assert mrs.expired_unreviewed(post) is False     # the two never claim the same post


def test_close_summary_counts_and_never_emits_an_unsafe_key():
    posts = [_row("published"), _row("published"), _row("rejected"), _PREVIEW_EXPIRED,
             _row("skipped", skip_reason="expired"), _row("skipped"), _row("skipped", skip_reason="Bad\nKey"),
             _row("skipped", skip_reason=7), {"status": None}, {"status": "weird status"}, "junk", None, 5]
    out = mrs.close_summary(posts)
    assert out["posts"] == {"published": 2, "rejected": 1, "skipped": 5, "unknown": 2}
    assert out["skip_reasons"] == {"expired": 2, "unknown": 3}
    assert mrs._parse_ts(out["at"]) is not None
    assert json.loads(json.dumps(out)) == out                      # plain JSON for the metadata column


# ── close_finished_runs says why, and keeps the worker's finished_at ───────


def _run_with(svc, run_day: date, posts, **run_extra) -> Dict[str, Any]:
    run = _seed_run(svc, run_day, "media_ready", touched=datetime(2026, 9, 1, tzinfo=timezone.utc), **run_extra)
    for i, (status, meta) in enumerate(posts):
        _p5_post(svc, status=status, run_id=run["id"], run_day=run_day, fmt=f"f{i}",
                 metadata=copy.deepcopy(meta))
    return run


@pytest.mark.asyncio
async def test_close_finished_runs_records_why_and_keeps_the_workers_finished_at(svc):
    worker_finished = "2026-09-21T20:31:07+00:00"
    asked, preview = dict(_ASKED), _PREVIEW_EXPIRED["metadata"]
    runs = {
        "posted": _run_with(svc, date(2026, 9, 21), [("published", asked), ("skipped", preview)],
                            finished_at=worker_finished, metadata={"claim_nonce": "n1", "video_asset_id": "v"}),
        "all_rejected": _run_with(svc, date(2026, 9, 22), [("rejected", asked), ("rejected", asked),
                                                           ("skipped", preview)]),
        "failed": _run_with(svc, date(2026, 9, 23), [("failed", asked)], finished_at=None),
        "expired_unreviewed": _run_with(svc, date(2026, 9, 24), [("skipped", {**asked, "skip_reason": "expired",
                                                                             "expired_from": "pending_review"})]),
        "no_posts": _run_with(svc, date(2026, 9, 25), []),
        "mixed": _run_with(svc, date(2026, 9, 26), [("rejected", asked), ("failed", asked)], metadata="junk"),
        # #6: X approved but capped, Bluesky approved but its unknown outcome expired, six previews
        "approved_unsent": _run_with(svc, date(2026, 9, 20), [("skipped", _APPROVED_EXPIRED["metadata"]),
                                                              ("skipped", _QUEUED_EXPIRED["metadata"]),
                                                              *[("skipped", preview)] * 6]),
    }
    assert await svc.close_finished_runs(_P5_TODAY) == len(runs)
    for reason, run in runs.items():
        live = _stored(svc, run["id"])
        closed = live["metadata"]["closed"]
        assert closed["reason"] == reason, (reason, closed)
        assert closed["at"] == live["updated_at"]
        assert live["status"] == ("published" if reason == "posted" else "skipped")
    posted = _stored(svc, runs["posted"]["id"])
    assert posted["finished_at"] == worker_finished                           # KEPT
    assert posted["metadata"]["claim_nonce"] == "n1" and posted["metadata"]["video_asset_id"] == "v"
    assert posted["metadata"]["closed"]["posts"] == {"published": 1, "skipped": 1}
    assert posted["metadata"]["closed"]["skip_reasons"] == {"expired": 1}
    for reason in ("failed", "all_rejected", "no_posts"):                   # NULL or absent → filled
        live = _stored(svc, runs[reason]["id"])
        assert live["finished_at"] == live["updated_at"] == live["metadata"]["closed"]["at"]
    assert _stored(svc, runs["no_posts"]["id"])["metadata"]["closed"]["posts"] == {}
    assert set(_stored(svc, runs["mixed"]["id"])["metadata"]) == {"closed"}    # junk metadata replaced cleanly
    unsent = _stored(svc, runs["approved_unsent"]["id"])["metadata"]["closed"]
    assert unsent["posts"] == {"skipped": 8} and unsent["skip_reasons"] == {"expired": 8}


@pytest.mark.asyncio
async def test_close_finished_runs_fences_a_null_updated_at_as_null(svc, monkeypatch):
    """The metadata merge rests on the CAS: an observed NULL updated_at is fenced IS NULL (it used to
    be no fence at all), so a write landing in between wins."""
    quiet = _run_with(svc, date(2026, 9, 20), [("failed", dict(_ASKED))], updated_at=None)
    assert await svc.close_finished_runs(_P5_TODAY) == 1
    assert _stored(svc, quiet["id"])["metadata"]["closed"]["reason"] == "failed"
    raced = _run_with(svc, date(2026, 9, 19), [("failed", dict(_ASKED))], updated_at=None)

    def land(n):
        if n == 0:
            _stored(svc, raced["id"]).update(updated_at="2026-09-02T00:00:00+00:00",
                                             metadata={"late": 1})

    calls = _spy_updates(monkeypatch, svc, table=mrs.RUNS, before=land)
    assert await svc.close_finished_runs(_P5_TODAY) == 0 and len(calls) == 1
    live = _stored(svc, raced["id"])
    assert live["status"] == "media_ready" and live["metadata"] == {"late": 1}


# ══ 2026-10-05 — the weekly cost line's ledger half (C4) ═══════════════════════════════════════════
#
# `_charge_entry` is the ONE reading rule for a journal entry, shared by the X cap (`_dated_charges`:
# unchanged and still fail-closed — the charges_since / charges_by_op_since / spend_since tests above
# are its regression guard and stay as they are) and the digest's weekly cost line (`charges_between`,
# which never counts an undated entry and reads an in-window amount it cannot price as UNREADABLE).
# The two new reads never return a partial sum: they ask for limit + 1 rows and RAISE past the limit.

_AT = "2026-10-01T00:00:00Z"
_AT_DT = datetime(2026, 10, 1, tzinfo=timezone.utc)
_WIN_START = datetime(2026, 10, 1, tzinfo=timezone.utc)
_WIN_END = datetime(2026, 10, 4, tzinfo=timezone.utc)
#: Monday 2026-09-21 00:00 EDT — where the digest's X journal read starts (the week before's start).
_PREV_WEEK_START = datetime(2026, 9, 21, 4, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("entry, expected", [
    # the amount: an int, numeric text and a float read (int() truncates); 0 and a negative ARE amounts
    ({"at": _AT, "op": "x_create", "micros": 15000}, ("x_create", 15000, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": "15000"}, ("x_create", 15000, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": 15000.7}, ("x_create", 15000, _AT_DT)),
    ({"at": _AT, "op": "x_create_refund", "micros": -15000}, ("x_create_refund", -15000, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": 0}, ("x_create", 0, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": 2 * 10**9}, ("x_create", 2 * 10**9, _AT_DT)),   # no bound HERE
    # an amount that cannot be read is None — never 0, never a crash
    ({"at": _AT, "op": "x_create"}, ("x_create", None, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": None}, ("x_create", None, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": True}, ("x_create", None, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": False}, ("x_create", None, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": "abc"}, ("x_create", None, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": "15000.7"}, ("x_create", None, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": [1]}, ("x_create", None, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": {"n": 1}}, ("x_create", None, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": float("inf")}, ("x_create", None, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": float("-inf")}, ("x_create", None, _AT_DT)),
    ({"at": _AT, "op": "x_create", "micros": float("nan")}, ("x_create", None, _AT_DT)),
    # the time: any ISO instant, a naive one (text or datetime) read as UTC; anything else is None
    ({"at": "2026-09-30T20:00:00-04:00", "op": "x_create", "micros": 1}, ("x_create", 1, _AT_DT)),
    ({"at": "2026-10-01T00:00:00", "op": "x_create", "micros": 1}, ("x_create", 1, _AT_DT)),
    ({"at": datetime(2026, 10, 1), "op": "x_create", "micros": 1}, ("x_create", 1, _AT_DT)),
    ({"at": "not a time", "op": "x_create", "micros": 1}, ("x_create", 1, None)),
    ({"at": None, "op": "x_create", "micros": 1}, ("x_create", 1, None)),
    ({"at": 7, "op": "x_create", "micros": 1}, ("x_create", 1, None)),
    ({"at": "", "op": "x_create", "micros": 1}, ("x_create", 1, None)),
    ({"at": {}, "op": "x_create", "micros": 1}, ("x_create", 1, None)),
    ({"op": "x_create", "micros": 1}, ("x_create", 1, None)),
    # the op: a missing or junk op is `unknown`; a long one is cut at 64 characters
    ({"at": _AT, "micros": 1}, (mrs.UNKNOWN_CHARGE_OP, 1, _AT_DT)),
    ({"at": _AT, "op": None, "micros": 1}, (mrs.UNKNOWN_CHARGE_OP, 1, _AT_DT)),
    ({"at": _AT, "op": 42, "micros": 1}, (mrs.UNKNOWN_CHARGE_OP, 1, _AT_DT)),
    ({"at": _AT, "op": "   ", "micros": 1}, (mrs.UNKNOWN_CHARGE_OP, 1, _AT_DT)),
    ({"at": _AT, "op": "o" * 100, "micros": 1}, ("o" * 64, 1, _AT_DT)),
    # an entry that is not a dict is no entry at all
    ("garbage", None), (42, None), (None, None), (["x"], None), (("x_create", 1), None),
])
def test_charge_entry_reads_amount_time_and_op_by_the_one_rule(entry, expected):
    assert mrs._charge_entry(entry) == expected


def test_charges_between_is_half_open_and_reports_undated_and_unreadable_apart():
    import dataclasses

    messy = {"metadata": {"charges": _MESSY_JOURNAL}}
    # [10-01, 10-04): 15000 + 5000 - 4000 + 10000 + 3 + 2 + 1 + 1 summed; the two undated entries are
    # REPORTED, never summed (the cap counts them); the eight in-window entries whose amount cannot be
    # read are reported as unreadable (the cap skips them) — a wrong number is never the answer
    assert mrs.charges_between(messy, _WIN_START, _WIN_END) == mrs.ChargeWindow(26_007, 2, 8)
    # a later window holds none of the dated entries — the same two undated ones are reported again,
    # and summed into neither window
    assert mrs.charges_between(messy, _WIN_END, datetime(2026, 10, 5, tzinfo=timezone.utc)) == \
        mrs.ChargeWindow(0, 2, 0)
    # naive instants are UTC; the same window on the New York clock is the same window
    assert mrs.charges_between(messy, datetime(2026, 10, 1), datetime(2026, 10, 4)) == mrs.ChargeWindow(26_007, 2, 8)
    assert mrs.charges_between(messy, datetime(2026, 10, 1), _WIN_END) == mrs.ChargeWindow(26_007, 2, 8)
    assert mrs.charges_between(messy, datetime(2026, 9, 30, 20, tzinfo=mrs.ET),
                               datetime(2026, 10, 3, 20, tzinfo=mrs.ET)) == mrs.ChargeWindow(26_007, 2, 8)

    edges = {"metadata": {"charges": [
        {"at": "2026-10-01T00:00:00Z", "op": "x_create", "micros": 1},                 # exactly the start: in
        {"at": "2026-09-30T23:59:59.999999+00:00", "op": "x_create", "micros": 10},    # a microsecond before: out
        {"at": "2026-10-03T23:59:59.999999+00:00", "op": "x_create", "micros": 100},   # a microsecond before the end: in
        {"at": "2026-10-04T00:00:00+00:00", "op": "x_create", "micros": 1000},         # exactly the end: out
        {"at": "2026-10-03T20:00:00-04:00", "op": "x_create", "micros": 10000},        # the end, New York time: out
        {"at": "2026-09-30T20:00:00-04:00", "op": "x_create", "micros": 100000},       # the start, New York time: in
    ]}}
    within = mrs.charges_between(edges, _WIN_START, _WIN_END)
    assert within == mrs.ChargeWindow(micros=100_101)
    # [t, t) is empty — not even an entry exactly at t
    assert mrs.charges_between(edges, _WIN_START, _WIN_START) == mrs.ChargeWindow()
    # an inverted window holds no dated entry (nor an unreadable one); the undated ones are still
    # reported, never summed
    assert mrs.charges_between(edges, _WIN_END, _WIN_START) == mrs.ChargeWindow()
    assert mrs.charges_between(messy, _WIN_END, _WIN_START) == mrs.ChargeWindow(0, 2, 0)
    # adjacent half-open windows partition the dated entries: each one lands in exactly one week
    before = mrs.charges_between(edges, datetime(2026, 9, 28, tzinfo=timezone.utc), _WIN_START)
    after = mrs.charges_between(edges, _WIN_END, datetime(2026, 10, 7, tzinfo=timezone.utc))
    assert (before.micros, after.micros) == (10, 11_000)
    assert before.micros + within.micros + after.micros == 111_111

    # the result is a frozen (micros, undated, unreadable) triple, all zero by default
    w = mrs.ChargeWindow(1, 2, 3)
    assert (w.micros, w.undated, w.unreadable) == (1, 2, 3)
    assert mrs.ChargeWindow() == mrs.ChargeWindow(0, 0, 0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        w.micros = 5  # type: ignore[misc]


def test_charges_between_reads_an_amount_beyond_a_thousand_dollars_as_unreadable():
    """One journal entry beyond ±$1,000 is a hand edit, not a charge: the cost line says "unreadable"
    for that week instead of printing it. Only inside the window, and never for an undated entry."""
    assert mrs.CHARGE_MICROS_BOUND == 10**9
    day2, day3 = datetime(2026, 10, 2, tzinfo=timezone.utc), datetime(2026, 10, 3, tzinfo=timezone.utc)
    journal = {"metadata": {"charges": [
        {"at": "2026-10-02T00:00:00Z", "op": "x_create", "micros": 10**9},             # $1,000 exactly: readable
        {"at": "2026-10-02T00:00:00Z", "op": "x_create", "micros": 5},
        {"at": "2026-10-02T00:00:00Z", "op": "x_create", "micros": 10**9 + 1},         # one micro over: unreadable
        {"at": "2026-10-02T00:00:00Z", "op": "x_create", "micros": -(10**9 + 1)},
        {"at": "2026-10-02T00:00:00Z", "op": "x_create", "micros": str(10**9 + 1)},    # text, by the one rule
        {"at": "2026-10-02T00:00:00Z", "op": "x_create", "micros": "9" * 5000},        # hostile text: no crash
        {"at": "2026-10-02T00:00:00Z", "op": "x_create", "micros": 1e300},             # a finite float far past it
        {"at": "2026-10-03T00:00:00Z", "op": "x_create_refund", "micros": -10**9},     # -$1,000 exactly: readable
        {"at": "2026-10-10T00:00:00Z", "op": "x_create", "micros": 10**12},            # outside: ignored
        {"op": "x_create", "micros": 10**12},                                          # undated, whatever the amount
    ]}}
    assert mrs.charges_between(journal, day2, day3) == mrs.ChargeWindow(10**9 + 5, 1, 5)
    assert mrs.charges_between(journal, day3, _WIN_END) == mrs.ChargeWindow(-10**9, 1, 0)


def test_charges_between_never_raises_on_the_first_or_last_representable_instant():
    extremes = {"metadata": {"charges": [
        {"at": "0001-01-01T00:00:00+00:00", "op": "x_create", "micros": 1},
        {"at": "0001-01-01T00:00:00+05:00", "op": "x_create", "micros": 2},           # before year 1 in UTC
        {"at": "9999-12-31T23:59:59.999999+00:00", "op": "x_create", "micros": 4},    # the last instant: end-exclusive
        {"at": "9999-12-31T23:59:59-05:00", "op": "x_create", "micros": 8},           # after year 9999 in UTC
    ]}}
    assert mrs.charges_between(extremes, _WIN_START, _WIN_END) == mrs.ChargeWindow()
    widest = (datetime.min.replace(tzinfo=timezone.utc), datetime.max.replace(tzinfo=timezone.utc))
    assert mrs.charges_between(extremes, *widest) == mrs.ChargeWindow(1)
    assert mrs.charges_between(extremes, datetime.min, datetime.max) == mrs.ChargeWindow(1)      # naive = UTC


@pytest.mark.parametrize("post", [
    {}, {"metadata": None}, {"metadata": "junk"}, {"metadata": ["a"]}, {"metadata": {}},
    {"metadata": {"charges": None}}, {"metadata": {"charges": []}}, {"metadata": {"charges": "junk"}},
    {"metadata": {"charges": 5}}, {"metadata": {"charges": {"at": _AT, "micros": 1}}},
    {"metadata": {"charges": ["garbage", 42, None, ["x"]]}},
])
def test_charges_between_without_a_journal_is_an_empty_window(post):
    assert mrs.charges_between(post, _WIN_START, _WIN_END) == mrs.ChargeWindow() == mrs.ChargeWindow(0, 0, 0)


@pytest.mark.asyncio
async def test_the_cap_still_counts_an_out_of_range_or_undated_amount(svc):
    """The ±$1,000 bound is the cost line's alone. The X cap keeps counting every amount it can read,
    and every undated one — an over-count can only pause X early (fail-closed)."""
    since = datetime(2026, 10, 1, tzinfo=timezone.utc)
    journal = [{"at": "2026-10-02T00:00:00+00:00", "op": "x_create", "micros": 2 * 10**9},
               {"op": "x_metrics_read", "micros": 7}]
    post = {"metadata": {"charges": journal}}
    assert mrs.charges_since(post, since) == 2_000_000_007
    assert mrs.charges_by_op_since(post, since) == {"x_create": 2_000_000_000, "x_metrics_read": 7}
    # the cost line reads the same journal as one unreadable and one undated entry — never as a number
    assert mrs.charges_between(post, since, since + timedelta(days=7)) == mrs.ChargeWindow(0, 1, 1)
    # and the cap's own reads through the ledger
    _p5_post(svc, status="published", updated_at="2026-10-02T00:00:00+00:00",
             metadata={"charges": copy.deepcopy(journal)})
    assert await svc.spend_since("x", since) == 2_000_000_007
    assert await svc.spend_by_op_since("x", since) == {"x_create": 2_000_000_000, "x_metrics_read": 7}


# ── list_charge_rows_since / script_tokens_between ───────────────────────────


def _spy_selects(monkeypatch, svc, table) -> List[tuple]:
    """Record the column list of every SELECT on `table`. The fake returns every column whatever the
    select names, so without this a read that stopped asking for a column it needs would pass."""
    t = svc.fake.tables[table]
    real = t.select
    calls: List[tuple] = []

    def spy(*cols):
        calls.append(cols)
        return real(*cols)

    monkeypatch.setattr(t, "select", spy)
    return calls


def _counting_reads(monkeypatch) -> List[str]:
    """The op of every ledger round trip from now on (each one goes through `_exec`)."""
    reads: List[str] = []
    real_exec = mrs._exec

    async def counting(query, *, op, **ids):
        reads.append(op)
        return await real_exec(query, op=op, **ids)

    monkeypatch.setattr(mrs, "_exec", counting)
    return reads


@pytest.mark.asyncio
async def test_list_charge_rows_since_reads_one_platform_touched_since_the_instant(svc, monkeypatch):
    since = _PREV_WEEK_START
    assert await svc.list_charge_rows_since("x", since) == []                     # an empty ledger
    late = _p5_post(svc, status="published", updated_at="2026-10-04T12:00:00+00:00",
                    metadata={"charges": _charges(("2026-10-04T12:00:00+00:00", 15000))})
    at_since = _p5_post(svc, status="published", updated_at="2026-09-21T04:00:00+00:00",   # the boundary: in
                        metadata={"charges": _charges(("2026-09-21T04:00:00+00:00", 15000))})
    quiet = _p5_post(svc, status="failed", updated_at="2026-09-29T09:00:00+00:00", metadata=None)
    # touched before `since`: not read, even carrying an entry dated after it (impossible in production —
    # every journal write bumps updated_at — but it proves the read is bounded by the touch)
    _p5_post(svc, status="published", updated_at="2026-09-21T03:59:59.999999+00:00",
             metadata={"charges": _charges(("2026-09-25T00:00:00+00:00", 777))})
    blue = _p5_post(svc, platform="bluesky", status="published", updated_at="2026-09-30T00:00:00+00:00",
                    metadata={"charges": _charges(("2026-09-30T00:00:00+00:00", 99))})
    selects = _spy_selects(monkeypatch, svc, mrs.POSTS)
    rows = await svc.list_charge_rows_since("x", since)
    assert [r["id"] for r in rows] == [at_since["id"], quiet["id"], late["id"]]         # oldest touch first
    assert rows[0]["metadata"] == at_since["metadata"] and rows[1]["metadata"] is None  # raw rows
    assert selects == [("id,metadata,updated_at",)]                                     # the journal is asked for
    # a naive since is UTC; the same instant on the New York clock, or as text, is the same read
    for same in (datetime(2026, 9, 21, 4, 0), datetime(2026, 9, 21, 0, 0, tzinfo=mrs.ET),
                 "2026-09-21T00:00:00-04:00", "2026-09-21T04:00:00Z"):
        assert [r["id"] for r in await svc.list_charge_rows_since("x", same)] == [r["id"] for r in rows]
    assert [r["id"] for r in await svc.list_charge_rows_since("bluesky", since)] == [blue["id"]]
    assert await svc.list_charge_rows_since("threads", since) == []


@pytest.mark.parametrize("bad", [date(2026, 10, 1), "2026-10-01", None, 1759276800, "2026-10-01Tlate"])
@pytest.mark.asyncio
async def test_list_charge_rows_since_refuses_a_since_that_is_not_an_instant(svc, monkeypatch, bad):
    reads = _counting_reads(monkeypatch)
    with pytest.raises(ValueError):
        await svc.list_charge_rows_since("x", bad)
    assert reads == []                                                              # before any read


@pytest.mark.asyncio
async def test_list_charge_rows_since_raises_when_the_read_fails_never_a_silent_empty(svc, monkeypatch):
    async def unavailable(query):
        raise RuntimeError("503 from PostgREST")

    monkeypatch.setattr(mrs, "sb_exec", unavailable)
    with pytest.raises(mrs.MarketingRunError, match="list_charge_rows_since") as ei:
        await svc.list_charge_rows_since("x", _PREV_WEEK_START)
    assert "platform=x" in str(ei.value) and "RuntimeError: 503 from PostgREST" in str(ei.value)


@pytest.mark.asyncio
async def test_list_charge_rows_since_refuses_a_partial_read(svc, monkeypatch):
    since = _PREV_WEEK_START
    # Another platform's rows and rows untouched since `since` are filtered IN the query, so they never
    # count toward the limit — and they are the oldest rows, the first an unfiltered read would see.
    for i in range(3):
        _p5_post(svc, status="published", updated_at=f"2026-09-20T00:00:0{i}+00:00")
        _p5_post(svc, platform="bluesky", status="published", updated_at=f"2026-09-22T00:00:0{i}+00:00")
    x_rows = [_p5_post(svc, status="published", updated_at=f"2026-09-2{3 + i}T00:00:00+00:00") for i in range(3)]
    with pytest.raises(mrs.MarketingRunError, match="partial") as ei:
        await svc.list_charge_rows_since("x", since, limit=2)
    assert str(ei.value) == ("list_charge_rows_since: more than 2 x posts touched since "
                             "2026-09-21T04:00:00.000000Z — the cost line is never a partial sum")
    # exactly the limit is a complete read (the probe asks for limit + 1)
    assert [r["id"] for r in await svc.list_charge_rows_since("x", since, limit=3)] == [r["id"] for r in x_rows]
    svc.fake.tables[mrs.POSTS].rows.remove(x_rows[-1])
    assert [r["id"] for r in await svc.list_charge_rows_since("x", since, limit=2)] == [r["id"] for r in x_rows[:2]]
    # a limit that could read nothing, or that is not an int, is refused before any read; keyword-only
    reads = _counting_reads(monkeypatch)
    for bad in (0, -1, True, 2.0, "2"):
        with pytest.raises(ValueError):
            await svc.list_charge_rows_since("x", since, limit=bad)
    assert reads == []
    with pytest.raises(TypeError):
        await svc.list_charge_rows_since("x", since, 2)  # type: ignore[misc]


@pytest.mark.asyncio
async def test_list_charge_rows_since_reads_at_most_five_hundred_rows_by_default(svc):
    base = datetime(2026, 9, 22, tzinfo=timezone.utc)
    for i in range(500):
        _p5_post(svc, status="published", updated_at=(base + timedelta(seconds=i)).isoformat())
    assert len(await svc.list_charge_rows_since("x", _PREV_WEEK_START)) == 500
    _p5_post(svc, status="published", updated_at=(base + timedelta(seconds=500)).isoformat())
    with pytest.raises(mrs.MarketingRunError, match="more than 500 x posts"):
        await svc.list_charge_rows_since("x", _PREV_WEEK_START)


@pytest.mark.asyncio
async def test_list_charge_rows_since_probe_fires_under_postgrests_max_rows(svc, monkeypatch):
    """Production PostgREST cuts every answer at max-rows (≈1,000 here) whatever `.limit()` asks, so the
    fake here does too. Review 2026-10-07: at the old limit of 1,000 the probe asked for 1,001 rows, got
    1,000 and read as complete — a silent partial sum. Every limit whose probe fits still fires; a limit
    whose probe cannot fit is refused before any read."""
    real_execute = _Query.execute

    def capped(self):
        res = real_execute(self)
        if self.op == "select":
            res.data = res.data[:mrs.POSTGREST_MAX_ROWS]
        return res

    monkeypatch.setattr(_Query, "execute", capped)
    assert mrs.POSTGREST_MAX_ROWS == 1000
    base = datetime(2026, 9, 22, tzinfo=timezone.utc)
    for i in range(1200):
        _p5_post(svc, status="published", updated_at=(base + timedelta(seconds=i)).isoformat())
    for limit, shown in ((None, 500), (999, 999), (1, 1)):
        kw = {} if limit is None else {"limit": limit}
        with pytest.raises(mrs.MarketingRunError, match=f"more than {shown} x posts"):
            await svc.list_charge_rows_since("x", _PREV_WEEK_START, **kw)
    reads = _counting_reads(monkeypatch)
    for too_big in (1000, 5000):
        with pytest.raises(ValueError, match="does not fit in one PostgREST response"):
            await svc.list_charge_rows_since("x", _PREV_WEEK_START, limit=too_big)
    assert reads == []


def _script_row(svc, run_date: str, tokens: Any, **extra) -> Dict[str, Any]:
    """A `marketing_scripts` row seeded straight into the fake — what the cost line reads back."""
    row = {"run_id": str(uuid.uuid4()), "run_date": run_date, "status": "accepted", "tokens_used": tokens,
           "source_ref": "money_moves:test-item", "template_id": "checklist", "generations": 2,
           "output": {"posts": {"x": _server_copy("x")}, "judge": {"mode": "enforce"}},
           "fact_sheet": {"facts": ["a fact"]}, **extra}
    svc.fake.tables[mrs.SCRIPTS].rows.append(row)
    return row


@pytest.mark.asyncio
async def test_script_tokens_between_is_inclusive_projected_and_ordered(svc, monkeypatch):
    assert await svc.script_tokens_between(date(2026, 9, 28), date(2026, 10, 4)) == []    # an empty table
    for day, tokens in [("2026-10-04", 22_100), ("2026-09-27", 60_000), ("2026-10-01", None),
                        ("2026-09-28", 21_000), ("2026-10-05", 5), ("2026-09-30", "12")]:
        _script_row(svc, day, tokens)                                                      # stored out of order
    selects = _spy_selects(monkeypatch, svc, mrs.SCRIPTS)
    got = await svc.script_tokens_between(date(2026, 9, 28), date(2026, 10, 4))
    # inclusive at both ends, oldest first, four keys only, RAW values (the digest validates each count:
    # a junk one must reach it as junk and read "unreadable", never be coerced to 0 here). claude_usage
    # (migration 206) is NULL unless Claude billed — a row written without it reads None. `lane` (migration
    # 210) is the double-count guard's second key; a row without one is the main lane's.
    assert got == [{"run_date": "2026-09-28", "lane": "main", "tokens_used": 21_000, "claude_usage": None},
                   {"run_date": "2026-09-30", "lane": "main", "tokens_used": "12", "claude_usage": None},
                   {"run_date": "2026-10-01", "lane": "main", "tokens_used": None, "claude_usage": None},
                   {"run_date": "2026-10-04", "lane": "main", "tokens_used": 22_100, "claude_usage": None}]
    # migration 215: `replacement` is read too (the double-count guard's third key); a day's own run's row comes back
    # with exactly its four keys, as before
    assert selects == [("run_date,lane,replacement,tokens_used,claude_usage",)]
    assert await svc.script_tokens_between("2026-09-28", "2026-10-04") == got             # ISO strings
    assert await svc.script_tokens_between(date(2026, 10, 5), date(2026, 10, 5)) == [
        {"run_date": "2026-10-05", "lane": "main", "tokens_used": 5, "claude_usage": None}]   # a one-day window
    # a stored usage comes back raw too, junk included
    usage = {"claude-sonnet-5-5": {"input": 900, "output": 300, "cache_read": 0, "cache_write": 0}}
    for row in svc.fake.tables[mrs.SCRIPTS].rows:
        row["claude_usage"] = {"2026-09-28": usage, "2026-09-30": "junk"}.get(row["run_date"])
    got = await svc.script_tokens_between(date(2026, 9, 28), date(2026, 9, 30))
    assert [r["claude_usage"] for r in got] == [usage, "junk"]
    # an inverted window, and a datetime at either end, read nothing at all
    reads = _counting_reads(monkeypatch)
    assert await svc.script_tokens_between(date(2026, 10, 4), date(2026, 9, 28)) == []
    for bad in (datetime(2026, 9, 28, tzinfo=timezone.utc), datetime(2026, 9, 28)):
        with pytest.raises(ValueError):
            await svc.script_tokens_between(bad, date(2026, 10, 4))
        with pytest.raises(ValueError):
            await svc.script_tokens_between(date(2026, 9, 28), bad)
    assert reads == []


@pytest.mark.asyncio
async def test_script_tokens_between_refuses_more_scripts_than_days(svc):
    """One script per run (PK run_id) and one run per (day, lane) (UNIQUE (run_date, lane), migration 210): more
    rows than days × lanes, or two on one (day, lane), means a day holds a second script of one lane, and a sum
    could count one twice — the read raises instead of returning them. The two LANES of one day are two scripts
    and both count."""
    for day in ("2026-10-01", "2026-10-02", "2026-10-03"):
        _script_row(svc, day, 1000)
    assert len(await svc.script_tokens_between(date(2026, 10, 1), date(2026, 10, 3))) == 3   # one a day
    spot = _script_row(svc, "2026-10-02", 700, lane="spotlight")                # the day's spotlight script
    got = await svc.script_tokens_between(date(2026, 10, 1), date(2026, 10, 3))
    assert [(r["run_date"], r["lane"], r["tokens_used"]) for r in got] == [
        ("2026-10-01", "main", 1000), ("2026-10-02", "main", 1000), ("2026-10-02", "spotlight", 700),
        ("2026-10-03", "main", 1000)]                                           # main before spotlight in a day
    svc.fake.tables[mrs.SCRIPTS].rows.remove(spot)
    _script_row(svc, "2026-10-02", 1000)                       # a second script on one day (a hand edit)
    with pytest.raises(mrs.MarketingRunError,
                       match=r"script_tokens_between: 4 scripts for the 3 days 2026-10-01\.\.2026-10-03"):
        await svc.script_tokens_between(date(2026, 10, 1), date(2026, 10, 3))
    with pytest.raises(mrs.MarketingRunError, match="script_tokens_between"):
        await svc.script_tokens_between(date(2026, 10, 2), date(2026, 10, 2))
    _script_row(svc, "2026-10-03", 1000)                       # past the probe: still refused
    with pytest.raises(mrs.MarketingRunError, match="script_tokens_between"):
        await svc.script_tokens_between(date(2026, 10, 1), date(2026, 10, 3))


@pytest.mark.asyncio
async def test_script_tokens_between_refuses_a_repeated_day_in_a_sparse_window_too(svc):
    """The digest reads 14 days that hold about 8 scripts, so "more rows than days" alone would let a
    second script on one day through and the Gemini part would sum it twice. Two rows on one day are
    refused whatever the window's size (found by the 2026-10-05 test writers)."""
    for day in ("2026-09-22", "2026-09-29", "2026-10-01", "2026-10-03"):
        _script_row(svc, day, 1000)
    assert len(await svc.script_tokens_between(date(2026, 9, 21), date(2026, 10, 4))) == 4
    _script_row(svc, "2026-10-01", 2000, lane="spotlight")     # the day's other LANE: two scripts, both count
    assert len(await svc.script_tokens_between(date(2026, 9, 21), date(2026, 10, 4))) == 5
    _script_row(svc, "2026-10-01", 2000)                       # a second MAIN script on one day (a hand edit)
    with pytest.raises(mrs.MarketingRunError, match=r"6 scripts for the 14 days .* a \(day, lane\) holds two"):
        await svc.script_tokens_between(date(2026, 9, 21), date(2026, 10, 4))
    _script_row(svc, "2026-09-29", 2000, lane="spotlight")
    _script_row(svc, "2026-09-29", 2000, lane="spotlight")     # two SPOTLIGHT scripts on one day: refused too
    with pytest.raises(mrs.MarketingRunError, match=r"a \(day, lane\) holds two"):
        await svc.script_tokens_between(date(2026, 9, 21), date(2026, 9, 30))
    # a window that includes neither repeated (day, lane) is unaffected
    assert len(await svc.script_tokens_between(date(2026, 9, 21), date(2026, 9, 28))) == 1


@pytest.mark.asyncio
async def test_script_tokens_between_raises_when_the_read_fails_never_a_silent_empty(svc, monkeypatch):
    async def unavailable(query):
        raise RuntimeError("503 from PostgREST")

    monkeypatch.setattr(mrs, "sb_exec", unavailable)
    with pytest.raises(mrs.MarketingRunError, match="script_tokens_between"):
        await svc.script_tokens_between(date(2026, 9, 21), date(2026, 10, 4))


# ══ create_posts dispatches on the SCRIPT's content class (2026-10-05 C5; drop 2 D12, 2026-10-09) ═════
#
# The class is `selection.content_class_of(script.template_id)` — a lesson template → "A" (the judge
# gate), a news series → "C"/"F" (the template gate) — and the accepted output must say the same.
# `marketing_runs.content_class` is a MIRROR: a mismatch is a WARNING, never obeyed. Anything else (an
# unknown / retired / mis-cased id, a NULL, an output that contradicts its id) is the 422
# MarketingRequestInvalid, AFTER the hold and accepted-script checks and BEFORE any asset read or INSERT.
# (Before drop 2 the gate read the run's mirror, and every non-"A" mirror was refused.)

_UNGATED_TEMPLATE_IDS = [None, "", "x", "CHECKLIST", " checklist", "checklist ", "lesson", "news:ceo_buys",
                         "ceo-buys", 1, True, ["checklist"], "class-C-template-" * 6]


async def _class_run(svc, template_id: Any, *, mirror: Any = "A", output_extra: Optional[Dict[str, Any]] = None):
    """A real (non-dry-run) run with an ACCEPTED script judged in `enforce` mode and a ready video —
    everything a class-A run needs to become posts — whose script's template id (and optionally its
    run's mirror and its output) is then hand-edited."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    rid = row["id"]
    await _accept_script(svc, rid, ["x", "tiktok"])
    video = await _ready_asset(svc, rid)
    script = next(r for r in svc.fake.tables[mrs.SCRIPTS].rows if r["run_id"] == rid)
    script["template_id"] = template_id
    script["output"].update(output_extra or {})
    _stored(svc, rid)["content_class"] = mirror
    specs = [{"platform": "x", "format": "text"},
             {"platform": "tiktok", "format": "video", "asset_ids": [video["id"]]}]
    return rid, specs


@pytest.mark.parametrize("template_id", _UNGATED_TEMPLATE_IDS, ids=lambda v: repr(v)[:24])
@pytest.mark.asyncio
async def test_create_posts_refuses_a_script_whose_template_has_no_class_and_writes_nothing(
        svc, monkeypatch, caplog, template_id):
    import logging

    from app.api.error_response import ErrorCode, classify_exception

    rid, specs = await _class_run(svc, template_id)

    async def no_asset_read(run_id):
        raise AssertionError("the class refusal must come before any asset read")

    monkeypatch.setattr(svc, "list_assets", no_asset_read)
    before = copy.deepcopy({name: t.rows for name, t in svc.fake.tables.items()})
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(mrs.MarketingRequestInvalid) as ei:
            await svc.create_posts(rid, specs, claim=_holder(svc, rid))
        with pytest.raises(mrs.MarketingRequestInvalid):          # a text-only request, no asset read either way
            await svc.create_posts(rid, specs[:1], claim=_holder(svc, rid))
    shown = str(template_id)[:40]
    assert type(ei.value) is mrs.MarketingRequestInvalid
    assert str(ei.value) == (f"run {rid}: the script's template {shown!r} (class None, output class None) has "
                             "no post gate; nothing recorded")
    assert classify_exception(ei.value) == (ErrorCode.MARKETING_REQUEST_INVALID, 422)
    assert svc.fake.tables[mrs.POSTS].rows == []
    assert {name: t.rows for name, t in svc.fake.tables.items()} == before        # nothing written anywhere
    refused = [r for r in caplog.records if r.levelno == logging.ERROR and "REFUSED" in r.getMessage()]
    assert len(refused) == 2
    assert all(rid in r.getMessage() and f"template {shown!r}" in r.getMessage() for r in refused)


@pytest.mark.parametrize("template_id, output_class", [
    ("checklist", "C"), ("checklist", "F"), ("checklist", "a"), ("checklist", "B"), ("checklist", ["A"]),
    ("ceo_buys", None), ("ceo_buys", "A"), ("ceo_buys", "F"), ("money_map", "C"), ("thirteen_f", " C"),
])
@pytest.mark.asyncio
async def test_an_output_whose_class_contradicts_its_template_is_refused(svc, monkeypatch, template_id,
                                                                          output_class):
    """The output's own class must be the one its template id decides: a lesson package claiming "C",
    or a template package with no class / another class, is a hand edit — 422, nothing written, and
    never the judge's 409 or the template's re-check (both would name the wrong cause)."""
    rid, specs = await _class_run(svc, template_id, output_extra={"content_class": output_class})

    async def no_asset_read(run_id):
        raise AssertionError("the class refusal must come before any asset read")

    monkeypatch.setattr(svc, "list_assets", no_asset_read)
    with pytest.raises(mrs.MarketingRequestInvalid) as ei:
        await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert type(ei.value) is mrs.MarketingRequestInvalid and "has no post gate" in str(ei.value)
    assert svc.fake.tables[mrs.POSTS].rows == []


@pytest.mark.parametrize("mirror", ["C", "F", None, "", "a", "B", 1])
@pytest.mark.asyncio
async def test_the_runs_mirror_never_gates_a_lesson_it_is_only_a_warning(svc, caplog, mirror):
    """The run's `content_class` is the mirror `_heal_mirror` writes: a lesson script whose run says "C"
    (or anything else) still records its posts — the SCRIPT decides — and the disagreement is logged."""
    import logging

    rid, specs = await _class_run(svc, "checklist", mirror=mirror)
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert [(p["platform"], p["format"], p["status"]) for p in posts] == [
        ("x", "text", "pending_review"), ("tiktok", "video", "pending_review")]
    warned = [r for r in caplog.records if r.levelno == logging.WARNING and "the script decides" in r.getMessage()]
    assert len(warned) == 1 and rid in warned[0].getMessage()


@pytest.mark.asyncio
async def test_class_a_judged_in_enforce_mode_still_becomes_posts(svc, caplog):
    """The control for the refusals above: a lesson script, its run mirroring "A", records its posts
    with no warning — and each post carries what it is and its AI flag (drop 2)."""
    import logging

    rid, specs = await _class_run(svc, "checklist")
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert [(p["platform"], p["format"], p["status"]) for p in posts] == [
        ("x", "text", "pending_review"), ("tiktok", "video", "pending_review")]
    assert len(svc.fake.tables[mrs.POSTS].rows) == 2
    assert not [r for r in caplog.records if "REFUSED" in r.getMessage() or "the script decides" in r.getMessage()]
    for p in posts:
        md = p["metadata"]
        assert (md["content_class"], md["series"], md["authorship"], md["series_trail"], md["made_with_ai"]) == (
            "A", "lesson", "ai", [], True)


@pytest.mark.asyncio
async def test_a_lesson_output_claiming_template_authorship_is_refused(svc):
    rid, specs = await _class_run(svc, "checklist", output_extra={"authorship": "template"})
    with pytest.raises(mrs.MarketingRequestInvalid, match="claims authorship 'template'"):
        await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert svc.fake.tables[mrs.POSTS].rows == []


@pytest.mark.parametrize("dry_run", [False, True], ids=["live", "rehearsal"])
@pytest.mark.parametrize("judge", [{"mode": "enforce"}, {"mode": "shadow"}, {"mode": "off"}, None])
@pytest.mark.asyncio
async def test_a_template_script_is_never_judged_its_recheck_decides(svc, monkeypatch, judge, dry_run):
    """The judge decides only inside the class-A branch. A class-C script whose output is not what the
    template composes from its fact sheet is the 409 MarketingTemplateRefused (the worker skips the day
    `template_refused`), never the judge refusal — whose hint would tell the owner to set
    MARKETING_JUDGE_MODE=enforce, false while the judge is enforcing. A rehearsal is refused the same
    way: the class dispatch has no dry-run branch."""
    monkeypatch.setattr(mrs.settings, "MARKETING_CONTENT_CLASSES", "A,C,F")
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=dry_run, now=NOW, claim_nonce=_n())
    output: Dict[str, Any] = {"posts": {"x": _server_copy("x")}, "content_class": "C", "authorship": "template",
                              "series": "ceo_buys"}
    if judge is not None:
        output["judge"] = judge
    await svc.insert_script({"run_id": row["id"], "status": "accepted", "template_id": "ceo_buys",
                             "source_ref": "news:ceo_buys:2026-09-07", "fact_sheet": {}, "output": output})
    with pytest.raises(mrs.MarketingTemplateRefused) as ei:
        await svc.create_posts(row["id"], [{"platform": "x", "format": "text"}], claim=_holder(svc, row["id"]))
    assert type(ei.value) is mrs.MarketingTemplateRefused and "failed its re-check" in str(ei.value)
    assert svc.fake.tables[mrs.POSTS].rows == []


@pytest.mark.parametrize("classes", ["A", "", "A,F", "a, f", "C", "X"])
@pytest.mark.asyncio
async def test_a_template_whose_class_is_switched_off_is_refused_before_its_recheck(svc, monkeypatch, caplog,
                                                                                    classes):
    """Rollback (contract D17): switching MARKETING_CONTENT_CLASSES back to "A" refuses the day's
    accepted template at create_posts (409 → skipped `template_refused`), before any re-check or read."""
    import logging

    from app.api.error_response import ErrorCode, classify_exception

    monkeypatch.setattr(mrs.settings, "MARKETING_CONTENT_CLASSES", classes)
    expect_off = "C" not in mrs.parse_content_classes(classes)

    def recheck(*_a, **_k):
        raise AssertionError("a switched-off class is refused before its re-check")

    monkeypatch.setattr(mrs.news_templates, "revalidate", recheck if expect_off else (lambda *_a, **_k: []))
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    await svc.insert_script({"run_id": row["id"], "status": "accepted", "template_id": "ceo_buys",
                             "source_ref": "news:ceo_buys:2026-09-07", "fact_sheet": {},
                             "output": {"posts": {"x": _server_copy("x")}, "content_class": "C",
                                        "authorship": "template", "series": "ceo_buys"}})
    spec = [{"platform": "x", "format": "text"}]
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        if expect_off:
            with pytest.raises(mrs.MarketingTemplateRefused, match="switched off") as ei:
                await svc.create_posts(row["id"], spec, claim=_holder(svc, row["id"]))
            assert classify_exception(ei.value) == (ErrorCode.MARKETING_TEMPLATE_REFUSED, 409)
            assert any("TEMPLATE REFUSED" in r.getMessage() and row["id"] in r.getMessage() for r in caplog.records)
            assert svc.fake.tables[mrs.POSTS].rows == []
        else:
            (post,) = await svc.create_posts(row["id"], spec, claim=_holder(svc, row["id"]))
            assert post["status"] == "pending_review"


_NEWS_SERIES_DEFAULT = "ceo_buys,insider_buys,thirteen_f,money_map"      # Settings' default (the 2a four)


@pytest.mark.parametrize("series, raw, withdrawn, expect_on", [
    ("congress_count", _NEWS_SERIES_DEFAULT, (), False),     # shipped (2b) but off by default
    ("company_stakes", _NEWS_SERIES_DEFAULT, (), False),
    ("earnings", _NEWS_SERIES_DEFAULT, (), False),
    ("theme_explainer", _NEWS_SERIES_DEFAULT, (), False),
    ("congress_count", "congress_count", (), True),
    ("theme_explainer", " THEME_EXPLAINER ,money_map", (), True),
    ("ceo_buys", _NEWS_SERIES_DEFAULT, (), True),
    ("ceo_buys", "insider_buys,money_map", (), False),       # a 2a series switched off
    ("money_map", "", (), False),
    ("earnings", "earnings", ("earnings",), False),          # listed, but this deploy no longer ships it
])
@pytest.mark.asyncio
async def test_a_template_whose_series_is_switched_off_is_refused_before_its_recheck(
        svc, monkeypatch, caplog, series, raw, withdrawn, expect_on):
    """Drop 2b: the per-series switch is read at create_posts too, like the class switch. A template whose
    series MARKETING_NEWS_SERIES no longer lists — or this deploy no longer ships — is refused 409
    MARKETING_TEMPLATE_REFUSED (the worker skips the day `template_refused`), before its re-check and any
    asset read; nothing is recorded. Listed and shipped, the same script records its post."""
    import logging

    from app.api.error_response import ErrorCode, classify_exception
    from app.services.marketing import selection

    monkeypatch.setattr(mrs.settings, "MARKETING_CONTENT_CLASSES", "A,C,F")
    monkeypatch.setattr(mrs.settings, "MARKETING_NEWS_SERIES", raw)
    if withdrawn:
        monkeypatch.setattr(selection, "SHIPPED_SERIES", selection.SHIPPED_SERIES - set(withdrawn))

    def recheck(*_a, **_k):
        raise AssertionError("a switched-off series is refused before its re-check")

    monkeypatch.setattr(mrs.news_templates, "revalidate", (lambda *_a, **_k: []) if expect_on else recheck)
    klass = selection.content_class_of(series)
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    await svc.insert_script({"run_id": row["id"], "status": "accepted", "template_id": series,
                             "source_ref": f"news:{series}:x", "fact_sheet": {},
                             "output": {"posts": {"x": _server_copy("x")}, "content_class": klass,
                                        "authorship": "template", "series": series}})

    async def no_asset_read(run_id):
        raise AssertionError("the series refusal comes before any asset read")

    monkeypatch.setattr(svc, "list_assets", no_asset_read)
    spec = [{"platform": "x", "format": "text"}]
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        if not expect_on:
            with pytest.raises(mrs.MarketingTemplateRefused, match="switched off") as ei:
                await svc.create_posts(row["id"], spec, claim=_holder(svc, row["id"]))
            assert classify_exception(ei.value) == (ErrorCode.MARKETING_TEMPLATE_REFUSED, 409)
            assert series in str(ei.value) and "MARKETING_NEWS_SERIES" in str(ei.value)
            assert any("TEMPLATE REFUSED" in r.getMessage() and row["id"] in r.getMessage()
                       and series in r.getMessage() for r in caplog.records)
            assert svc.fake.tables[mrs.POSTS].rows == []
        else:
            (post,) = await svc.create_posts(row["id"], spec, claim=_holder(svc, row["id"]))
            assert post["status"] == "pending_review" and post["metadata"]["series"] == series
            assert not [r for r in caplog.records if "REFUSED" in r.getMessage()]


@pytest.mark.asyncio
async def test_the_class_switch_is_checked_before_the_series_switch(svc, monkeypatch):
    """Both switches off: the refusal names the CLASS (the coarser switch, the documented rollback)."""
    monkeypatch.setattr(mrs.settings, "MARKETING_CONTENT_CLASSES", "A")
    monkeypatch.setattr(mrs.settings, "MARKETING_NEWS_SERIES", "")
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    await svc.insert_script({"run_id": row["id"], "status": "accepted", "template_id": "congress_count",
                             "source_ref": "news:congress_count:2026-08", "fact_sheet": {},
                             "output": {"posts": {"x": _server_copy("x")}, "content_class": "C",
                                        "authorship": "template", "series": "congress_count"}})
    with pytest.raises(mrs.MarketingTemplateRefused, match="MARKETING_CONTENT_CLASSES"):
        await svc.create_posts(row["id"], [{"platform": "x", "format": "text"}], claim=_holder(svc, row["id"]))
    assert svc.fake.tables[mrs.POSTS].rows == []


@pytest.mark.parametrize("authorship", [None, "ai", "Template", "templates", 1])
@pytest.mark.asyncio
async def test_a_template_script_without_template_authorship_is_a_422(svc, monkeypatch, authorship):
    monkeypatch.setattr(mrs.settings, "MARKETING_CONTENT_CLASSES", "A,C,F")
    monkeypatch.setattr(mrs.news_templates, "revalidate", lambda *_a, **_k: [])
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    await svc.insert_script({"run_id": row["id"], "status": "accepted", "template_id": "money_map",
                             "output": {"posts": {"x": _server_copy("x")}, "content_class": "F",
                                        "authorship": authorship, "series": "money_map"}})
    with pytest.raises(mrs.MarketingRequestInvalid, match="must carry template authorship"):
        await svc.create_posts(row["id"], [{"platform": "x", "format": "text"}], claim=_holder(svc, row["id"]))
    assert svc.fake.tables[mrs.POSTS].rows == []


@pytest.mark.asyncio
async def test_a_template_whose_output_names_another_series_is_refused(svc, monkeypatch):
    monkeypatch.setattr(mrs.settings, "MARKETING_CONTENT_CLASSES", "A,C,F")
    monkeypatch.setattr(mrs.news_templates, "revalidate", lambda *_a, **_k: [])     # the series check alone
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    await svc.insert_script({"run_id": row["id"], "status": "accepted", "template_id": "insider_buys",
                             "output": {"posts": {"x": _server_copy("x")}, "content_class": "C",
                                        "authorship": "template", "series": "ceo_buys"}})
    with pytest.raises(mrs.MarketingTemplateRefused, match="series_mismatch"):
        await svc.create_posts(row["id"], [{"platform": "x", "format": "text"}], claim=_holder(svc, row["id"]))
    assert svc.fake.tables[mrs.POSTS].rows == []


@pytest.mark.parametrize("auto", [True, False])
@pytest.mark.asyncio
async def test_a_template_post_is_never_auto_approved_and_carries_its_metadata(svc, monkeypatch, auto):
    """MARKETING_AUTO_PUBLISH approves a media-less TEXT post of a JUDGED (class A) script only. A
    template (C/F) text post stays pending_review: a human approves every one. Its metadata records the
    class, the series, the authorship, the selection's trail (≤ 8) and `made_with_ai` False (a fixed
    template wrote it; only a narrated template video is made with AI)."""
    monkeypatch.setattr(mrs.settings, "MARKETING_CONTENT_CLASSES", "A,C,F")
    monkeypatch.setattr(mrs.settings, "MARKETING_AUTO_PUBLISH", auto)
    monkeypatch.setattr(mrs.news_templates, "revalidate", lambda *_a, **_k: [])
    trail = [{"series": f"s{i}", "outcome": "no_candidates", "reason": "r"} for i in range(11)]
    trail.insert(1, "junk")
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    await svc.insert_script({"run_id": row["id"], "status": "accepted", "template_id": "money_map",
                             "source_ref": "news:money_map:COST:2025",
                             "fact_sheet": {"selection": {"plan": "thursday_off", "chain": ["money_map", "lesson"],
                                                          "trail": trail}},
                             "output": {"posts": {"x": _server_copy("x")}, "content_class": "F",
                                        "authorship": "template", "series": "money_map"}})
    (post,) = await svc.create_posts(row["id"], [{"platform": "x", "format": "text"}], claim=_holder(svc, row["id"]))
    assert post["status"] == "pending_review" and post["approved_by"] is None
    md = post["metadata"]
    assert (md["content_class"], md["series"], md["authorship"], md["made_with_ai"]) == (
        "F", "money_map", "template", False)
    assert md["series_trail"] == trail[:1] + trail[2:9] and len(md["series_trail"]) == mrs.SERIES_TRAIL_MAX
    # the control: the same switch DOES approve a class-A text post
    real, _ = await svc.claim_run(date(2026, 9, 18), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    await _accept_script(svc, real["id"], ["x"])
    (lesson,) = await svc.create_posts(real["id"], [{"platform": "x", "format": "text"}], claim=_holder(svc, real["id"]))
    assert lesson["status"] == ("approved" if auto else "pending_review")


@pytest.mark.asyncio
async def test_the_class_refusal_comes_after_the_hold_and_the_script(svc, caplog):
    import logging

    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    rid = row["id"]
    spec = [{"platform": "x", "format": "text"}]
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        # no accepted script yet: the script refusal (409 — the worker waits for the writer)
        with pytest.raises(mrs.MarketingScriptNotReady):
            await svc.create_posts(rid, spec, claim=_holder(svc, rid))
        await _accept_script(svc, rid, ["x"], template_id="retired_template")
        # a zombie whose claim was taken over: not held (409), whatever the class
        with pytest.raises(MarketingRunNotHeld):
            await svc.create_posts(rid, spec, claim=mrs.CallerClaim(1, "f" * 32))
        with pytest.raises(MarketingRunNotFound):
            await svc.create_posts(str(uuid.uuid4()), spec, claim=_holder(svc, rid))
        assert not [r for r in caplog.records if "REFUSED" in r.getMessage()]
        # held, with an accepted script: only now does the class decide
        with pytest.raises(mrs.MarketingRequestInvalid):
            await svc.create_posts(rid, spec, claim=_holder(svc, rid))
        # and once the day is closed, "not held" comes first again
        await svc.update_run(rid, status="skipped", finished=True)
        with pytest.raises(MarketingRunNotHeld):
            await svc.create_posts(rid, spec, claim=_holder(svc, rid))
    assert len([r for r in caplog.records if "REFUSED" in r.getMessage()]) == 1
    assert svc.fake.tables[mrs.POSTS].rows == []


def test_an_ungated_class_is_a_422_and_a_refused_template_a_409_never_a_retried_5xx():
    from app.api.error_response import ErrorCode, classify_exception

    assert classify_exception(mrs.MarketingRequestInvalid("run r: the script's template 'x' has no post gate")) == (
        ErrorCode.MARKETING_REQUEST_INVALID, 422)
    assert classify_exception(mrs.MarketingTemplateRefused("run r: failed its re-check (timeout, 503)")) == (
        ErrorCode.MARKETING_TEMPLATE_REFUSED, 409)
    assert ErrorCode.MARKETING_TEMPLATE_REFUSED.value == "MARKETING_TEMPLATE_REFUSED"


# ══ Drop 1 — image posts: the frozen formats, the post image's text, one post per platform ══════
#
# Contract C2/C6/C7 (2026-10-09). The accepted output freezes each platform's format at write time
# (`post_formats`, script_service); the worker renders ONE post image from `image_post` + the
# code-owned `image_footer` and declares what it drew; the server checks that text at registration,
# verifies the run's pointer to it, and records each platform in exactly its frozen format.

_IMAGE_POST = {"title": "Three habits that compound",
               "paragraphs": ["Small, steady saving adds up over the years.",
                              "Costs you avoid keep working for you."]}
#: news-v23 (restyle 2026-11-19): a lesson picture's footer is the one short line (`post_copy.image_footer`)
_IMAGE_FOOTER = "Not investment advice"
_TEXT_PLATFORMS = ("facebook", "linkedin", "x", "threads", "bluesky")


async def _accept_image_script(svc, run_id: str, formats: Dict[str, str], **output_extra) -> Dict[str, Any]:
    """An accepted script whose output froze `formats` (with copy for each platform), carrying the
    image post and its footer — what `script_service.freeze_post_formats` stores."""
    row = {
        "run_id": run_id, "status": "accepted", "source_ref": "money_moves:test-item",
        "template_id": "checklist", "generation_id": str(uuid.uuid4()),
        "output": {"posts": {p: _server_copy(p) for p in formats}, "judge": {"mode": "enforce"},
                   "cards": [dict(_CARD)], "disclaimer_card": _DISCLAIMER_CARD,
                   "post_formats": dict(formats), "image_post": copy.deepcopy(_IMAGE_POST),
                   "image_footer": _IMAGE_FOOTER, **output_extra},
    }
    created, ours = await svc.insert_script(row)
    assert ours
    return created


def _drawn() -> List[str]:
    return [_IMAGE_POST["title"], *_IMAGE_POST["paragraphs"], _IMAGE_FOOTER]


def _image_meta(**extra) -> Dict[str, Any]:
    return {"onscreen_text": _drawn(), "image_role": schemas.IMAGE_ROLE_POST, **extra}


async def _post_image(svc, run_id: str, sha: str = "c" * 64, *, metadata=None, size: int = 1,
                      point: bool = True) -> Dict[str, Any]:
    """The run's post image: registered (checked), uploaded, verified READY — and, with `point`,
    named by the run's `metadata.image_asset_id` the way the worker's `rendered` PATCH names it."""
    asset, _ = await svc.register_asset(run_id, kind="card", ext="jpg", sha256=sha, size_bytes=size,
                                        metadata=_image_meta() if metadata is None else metadata,
                                        claim=_holder(svc, run_id))
    svc.fake.objects.add(asset["storage_path"])
    ready = await svc.complete_asset(asset["id"], claim=_asset_holder(svc, asset["id"]))
    if point:
        await svc.update_run(run_id, metadata={"image_asset_id": ready["id"]}, worker=True,
                             claim=_holder(svc, run_id))
    return ready


async def _point_video(svc, run_id: str, video_id: str) -> None:
    """Name `video_id` as the run's video the way the worker's `rendered` PATCH does
    (`metadata.video_asset_id`) — the verified pointer every video post of a run must carry (F1)."""
    await svc.update_run(run_id, metadata={"video_asset_id": video_id}, worker=True, claim=_holder(svc, run_id))


async def _image_run(svc, formats: Optional[Dict[str, str]] = None, *, dry_run: bool = False):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=dry_run, now=NOW, claim_nonce=_n())
    formats = formats or {"x": "image", "bluesky": "image", "facebook": "text", "tiktok": "video"}
    await _accept_image_script(svc, row["id"], formats)
    return row["id"]


# ── C2: the format map ────────────────────────────────────────────────────────


def test_the_five_text_platforms_may_take_an_image_and_the_video_platforms_only_video():
    assert schemas.POST_FORMATS_BY_PLATFORM == {
        "tiktok": ("video",), "youtube": ("video",), "instagram": ("video",),
        "facebook": ("text", "image"), "linkedin": ("text", "image"), "x": ("text", "image"),
        "threads": ("text", "image"), "bluesky": ("text", "image"),
    }
    assert set(schemas.FROZEN_POST_FORMATS) == {"video", "image", "text"} <= set(schemas.POST_FORMATS)
    # An image post carries exactly a card (the post image) — never a video or a manifest.
    assert schemas.POST_MEDIA_KINDS["image"] == ("card",) and "image" in schemas.MEDIA_REQUIRED_FORMATS
    assert schemas.ASSET_KIND_EXTENSIONS["card"] == ("png", "jpg") and schemas.POST_IMAGE_EXT == "jpg"
    assert schemas.POST_IMAGE_MAX_BYTES == 950_000 and schemas.IMAGE_ROLES == ("post_image",)


# ── the image_post shape ──────────────────────────────────────────────────────


@pytest.mark.parametrize("value, problem", [
    (None, "not an object"),
    (["t", "p"], "not an object"),
    ("a title", "not an object"),
    ({"paragraphs": ["a", "b"]}, "title"),
    ({"title": "", "paragraphs": ["a", "b"]}, "title"),
    ({"title": "   ", "paragraphs": ["a", "b"]}, "title"),
    ({"title": 7, "paragraphs": ["a", "b"]}, "title"),
    ({"title": "x" * (schemas.ONSCREEN_TEXT_MAX_CHARS + 1), "paragraphs": ["a", "b"]}, "title"),
    ({"title": "t"}, "paragraphs must be a list"),
    ({"title": "t", "paragraphs": "a b"}, "paragraphs must be a list"),
    ({"title": "t", "paragraphs": ["only one"]}, "1 entries"),
    ({"title": "t", "paragraphs": []}, "0 entries"),
    ({"title": "t", "paragraphs": ["a", "b", "c", "d", "e"]}, "5 entries"),
    ({"title": "t", "paragraphs": ["a", None]}, "paragraphs[1]"),
    ({"title": "t", "paragraphs": ["a", " \n"]}, "paragraphs[1]"),
    ({"title": "t", "paragraphs": [{"text": "a"}, "b"]}, "paragraphs[0]"),
    ({"title": "t", "paragraphs": ["a", "x" * (schemas.ONSCREEN_TEXT_MAX_CHARS + 1)]}, "paragraphs[1]"),
])
def test_an_unusable_image_post_names_its_problem_and_normalizes_to_none(value, problem):
    got = schemas.image_post_problem(value)
    assert got is not None and problem in got
    assert schemas.normalize_image_post(value) is None


@pytest.mark.parametrize("n", [2, 3, 4])
def test_a_usable_image_post_keeps_its_strings_verbatim_and_drops_extra_keys(n):
    value = {"title": "  Spaced title ", "paragraphs": [f"Paragraph {i}. " for i in range(n)],
             "verdicts": ["ignored"], "font": "Comic Sans"}
    assert schemas.image_post_problem(value) is None
    got = schemas.normalize_image_post(value)
    assert got == {"title": "  Spaced title ", "paragraphs": value["paragraphs"]}
    got["paragraphs"].append("mutated")   # a copy: the stored package is never aliased
    assert len(value["paragraphs"]) == n


# ── frozen_post_formats ───────────────────────────────────────────────────────


def _with_formats(formats, **extra):
    return {"post_formats": formats, "image_post": copy.deepcopy(_IMAGE_POST), "image_footer": _IMAGE_FOOTER,
            **extra}


@pytest.mark.parametrize("output", [None, [], "x", {}, {"posts": {}}, {"post_formats": None}])
def test_an_output_without_frozen_formats_reads_as_none(output):
    assert mrs.frozen_post_formats(output) is None


def test_frozen_formats_read_back_exactly():
    formats = {"x": "image", "bluesky": "text", "tiktok": "video", "youtube": "video"}
    assert mrs.frozen_post_formats(_with_formats(formats)) == formats
    # text and video alone need no image post beside them
    assert mrs.frozen_post_formats({"post_formats": {"x": "text", "tiktok": "video"}}) == {
        "x": "text", "tiktok": "video"}


@pytest.mark.parametrize("output, match", [
    (_with_formats(["x", "image"]), "not an object"),
    (_with_formats("image"), "not an object"),
    (_with_formats({"x": "carousel"}), "not a format"),
    (_with_formats({"x": "IMAGE"}), "not a format"),
    (_with_formats({"x": None}), "not a format"),
    (_with_formats({"x": ["image"]}), "not a format"),
    (_with_formats({"x": "video"}), "not a format"),           # X never takes a video
    (_with_formats({"tiktok": "image"}), "not a format"),      # TikTok never takes an image here
    (_with_formats({"myspace": "text"}), "not a format"),
    (_with_formats({1: "text"}), "not a format"),
    ({"post_formats": {"x": "image"}}, "no usable image_post"),
    (_with_formats({"x": "image"}, image_post=None), "no usable image_post"),
    (_with_formats({"x": "image"}, image_post={"title": "t", "paragraphs": ["one"]}), "no usable image_post"),
    (_with_formats({"x": "image"}, image_footer=None), "no usable image_post"),
    (_with_formats({"x": "image"}, image_footer="  "), "no usable image_post"),
])
def test_frozen_formats_that_do_not_read_back_raise_never_guess(output, match):
    with pytest.raises(ValueError, match=match):
        mrs.frozen_post_formats(output)


# ── C6: the request schema bounds the post image ──────────────────────────────


def test_the_request_schema_bounds_the_post_image():
    base = {"kind": "card", "ext": "jpg", "sha256": SHA, "bytes": 900_000}
    ok = schemas.AssetRegisterRequest(**base, metadata=_image_meta(render_key="k", card_version=3))
    assert ok.metadata["image_role"] == "post_image"
    assert schemas.AssetRegisterRequest(**{**base, "bytes": schemas.POST_IMAGE_MAX_BYTES}, metadata=_image_meta())
    # an ordinary card (no role, no text) is unchanged
    assert schemas.AssetRegisterRequest(kind="card", ext="png", sha256=SHA, bytes=10).metadata == {}
    bad = [
        (base, {"image_role": "post_image"}, "must declare metadata.onscreen_text"),
        (base, {"image_role": "post_image", "onscreen_text": []}, "non-empty"),
        (base, {"image_role": "post_image", "onscreen_text": [1]}, "characters"),
        ({**base, "ext": "png"}, _image_meta(), r"must be a \.jpg"),
        ({**base, "bytes": schemas.POST_IMAGE_MAX_BYTES + 1}, _image_meta(), "max 950000"),
        (base, {"onscreen_text": _drawn()}, "only a video or a post image"),
        (base, {"onscreen_text": _drawn(), "image_role": "cover"}, "image_role must be one of"),
        (base, {"onscreen_text": _drawn(), "image_role": None}, "image_role must be one of"),
        (base, {"onscreen_text": _drawn(), "image_role": ["post_image"]}, "image_role must be one of"),
        ({"kind": "video", "ext": "mp4", "sha256": SHA, "bytes": 1},
         {"onscreen_text": ["a"], "voice_asset_id": "v", "image_role": "post_image"}, "only a card"),
        ({"kind": "carousel", "ext": "jpg", "sha256": SHA, "bytes": 1}, _image_meta(), "only a card"),
        ({"kind": "audio", "ext": "m4a", "sha256": SHA, "bytes": 1}, {"onscreen_text": ["a"]},
         "only a video or a post image"),
    ]
    for req, metadata, match in bad:
        with pytest.raises(ValueError, match=match):
            schemas.AssetRegisterRequest(**req, metadata=metadata)


# ── C6: what the post image draws ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_post_image_drawing_the_accepted_text_and_its_footer_registers(svc):
    rid = await _image_run(svc)
    image = await _post_image(svc, rid)
    assert image["status"] == "ready" and image["kind"] == "card"
    assert image["metadata"]["image_role"] == "post_image" and image["storage_path"].endswith(".jpg")
    # The footer alone (with nothing else) is a legal, if empty, image.
    rid2 = (await svc.claim_run(date(2026, 9, 16), worker_version="t", dry_run=False, now=NOW,
                                claim_nonce=_n()))[0]["id"]
    await _accept_image_script(svc, rid2, {"x": "image"})
    await _post_image(svc, rid2, sha="d" * 64, metadata=_image_meta(onscreen_text=[_IMAGE_FOOTER]))


@pytest.mark.parametrize("drawn, match", [
    (_drawn() + ["Buy now"], "not the accepted image post"),
    ([t.upper() if i == 0 else t for i, t in enumerate(_drawn())], "not the accepted image post"),
    (_drawn() + [_CARD["title"]], "not the accepted image post"),        # a VIDEO card is not image text
    (_drawn() + [_DISCLAIMER_CARD], "not the accepted image post"),
    # the video's end card neither (news-v23: the brand row's "Caydex" IS allowed — the restyle tests at the end)
    (_drawn() + ["caydexinvest.com"], "not the accepted image post"),
    (_drawn()[:-1], "does not draw its footer"),
    ([_IMAGE_POST["title"]], "does not draw its footer"),
    (_drawn() + [{"t": "x"}], "not the accepted image post"),            # never a TypeError
    ([], "must declare"),
    ("not a list", "must declare"),
])
@pytest.mark.asyncio
async def test_a_post_image_declaring_other_text_or_no_footer_is_refused(svc, drawn, match):
    rid = await _image_run(svc)
    with pytest.raises(MarketingRequestInvalid, match=match):
        await svc.register_asset(rid, kind="card", ext="jpg", sha256="c" * 64, size_bytes=1,
                                 metadata=_image_meta(onscreen_text=drawn), claim=_holder(svc, rid))
    assert not [a for a in svc.fake.tables[mrs.ASSETS].rows if a["kind"] == "card"]


@pytest.mark.parametrize("output_patch, match", [
    ({"image_post": None}, "carries no image post"),
    ({"image_footer": None}, "carries no image post"),
    ({"image_post": {"title": "t", "paragraphs": ["only one"]}}, "carries no image post"),
])
@pytest.mark.asyncio
async def test_a_post_image_needs_an_accepted_image_post_to_be_checked_against(svc, output_patch, match):
    rid = await _image_run(svc)
    script = next(r for r in svc.fake.tables[mrs.SCRIPTS].rows if r["run_id"] == rid)
    script["output"].update(output_patch)
    with pytest.raises(MarketingRequestInvalid, match=match):
        await svc.register_asset(rid, kind="card", ext="jpg", sha256="c" * 64, size_bytes=1,
                                 metadata=_image_meta(), claim=_holder(svc, rid))


@pytest.mark.asyncio
async def test_a_post_image_before_the_script_is_accepted_is_not_ready(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    with pytest.raises(mrs.MarketingScriptNotReady):
        await svc.register_asset(row["id"], kind="card", ext="jpg", sha256="c" * 64, size_bytes=1,
                                 metadata=_image_meta(), claim=_holder(svc, row["id"]))


@pytest.mark.parametrize("ext, size, metadata, match", [
    ("png", 1, _image_meta(), r"\.jpg"),
    ("jpg", schemas.POST_IMAGE_MAX_BYTES + 1, _image_meta(), "at most"),
    ("jpg", 1, {"onscreen_text": _drawn()}, "only as the post image"),
    ("jpg", 1, {"onscreen_text": _drawn(), "image_role": "cover"}, "only as the post image"),
    ("jpg", 1, {"image_role": "post_image"}, "must declare"),
])
@pytest.mark.asyncio
async def test_the_service_fences_the_post_image_even_without_the_request_schema(svc, ext, size, metadata, match):
    """The endpoint's schema checks these first; the service is its own fence (a direct caller)."""
    rid = await _image_run(svc)
    with pytest.raises(MarketingRequestInvalid, match=match):
        await svc.register_asset(rid, kind="card", ext=ext, sha256="c" * 64, size_bytes=size,
                                 metadata=metadata, claim=_holder(svc, rid))
    assert not [a for a in svc.fake.tables[mrs.ASSETS].rows if a["kind"] == "card"]


@pytest.mark.asyncio
async def test_an_ordinary_card_is_not_checked_as_a_post_image(svc):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    # no accepted script at all, and still fine: a card that declares nothing is not text the server
    # vouches for (it can never be an image post's media — that needs the verified pointer)
    asset, upload = await svc.register_asset(row["id"], kind="card", ext="png", sha256="e" * 64,
                                             size_bytes=10, metadata={"render_key": "k"},
                                             claim=_holder(svc, row["id"]))
    assert asset["status"] == "pending_upload" and upload is not None


# ── C6: the read-back's image pointer ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_read_back_verifies_the_image_pointer_kind_role_and_readiness(svc):
    rid = await _image_run(svc)
    image = await _post_image(svc, rid)
    back = await svc.read_back(rid, claim=_holder(svc, rid))
    assert back["image_asset_id"] == image["id"]
    assert back["voice_asset_id"] is None and back["video_asset_id"] is None
    run_row = next(r for r in svc.fake.tables[mrs.RUNS].rows if r["id"] == rid)
    video = await _ready_asset(svc, rid)
    plain = await _asset_of(svc, rid, "card", "png", "f" * 64)
    pending, _ = await svc.register_asset(rid, kind="card", ext="jpg", sha256="9" * 64, size_bytes=1,
                                          metadata=_image_meta(), claim=_holder(svc, rid))
    for wrong in (video["id"], plain["id"], pending["id"], str(uuid.uuid4()), ""):
        run_row["metadata"]["image_asset_id"] = wrong
        assert (await svc.read_back(rid, claim=_holder(svc, rid)))["image_asset_id"] is None, wrong
    # a ready card whose role was edited away no longer verifies
    run_row["metadata"]["image_asset_id"] = image["id"]
    stored = next(a for a in svc.fake.tables[mrs.ASSETS].rows if a["id"] == image["id"])
    stored["metadata"] = {**stored["metadata"], "image_role": "cover"}
    assert (await svc.read_back(rid, claim=_holder(svc, rid)))["image_asset_id"] is None


def test_the_assets_route_carries_the_image_pointer(monkeypatch):
    from fastapi.testclient import TestClient

    import app.api.v1.endpoints.marketing_internal as mi
    from app.main import app

    monkeypatch.setattr(mi.settings, "MARKETING_WORKER_TOKEN", "tok")

    class Svc:
        def __init__(self, back):
            self.back = back

        async def read_back(self, run_id, *, claim):
            return self.back

    headers = {"X-Marketing-Worker-Token": "tok", "X-Marketing-Claim": "1." + "a" * 32}
    client = TestClient(app)
    monkeypatch.setattr(mi, "get_marketing_run_service", lambda: Svc(
        {"voice_asset_id": None, "video_asset_id": None, "image_asset_id": "img-1", "assets": []}))
    r = client.get("/api/v1/internal/marketing/runs/r1/assets", headers=headers)
    assert r.status_code == 200 and r.json()["image_asset_id"] == "img-1"
    # a service that predates the pointer (no key) still answers, with None
    monkeypatch.setattr(mi, "get_marketing_run_service", lambda: Svc(
        {"voice_asset_id": None, "video_asset_id": None, "assets": []}))
    r = client.get("/api/v1/internal/marketing/runs/r1/assets", headers=headers)
    assert r.status_code == 200 and r.json()["image_asset_id"] is None
    # the run's lane rides along (migration 210); a service that predates it (no key) reads as the main lane
    assert r.json()["lane"] == "main"
    monkeypatch.setattr(mi, "get_marketing_run_service", lambda: Svc(
        {"voice_asset_id": None, "video_asset_id": None, "assets": [], "lane": "spotlight"}))
    r = client.get("/api/v1/internal/marketing/runs/r1/assets", headers=headers)
    assert r.status_code == 200 and r.json()["lane"] == "spotlight"


# ── C7: create_posts records each platform in its frozen format ───────────────


@pytest.mark.asyncio
async def test_image_posts_carry_the_runs_verified_image_and_are_born_pending_review(svc, monkeypatch):
    monkeypatch.setattr(mrs.settings, "MARKETING_AUTO_PUBLISH", True)   # a real run, auto-publish on
    rid = await _image_run(svc)
    image = await _post_image(svc, rid)
    video = await _ready_asset(svc, rid)
    await _point_video(svc, rid, video["id"])
    posts = await svc.create_posts(rid, [
        {"platform": "x", "format": "image", "asset_ids": [image["id"]]},
        {"platform": "bluesky", "format": "image", "asset_ids": [image["id"]]},
        {"platform": "facebook", "format": "text"},
        {"platform": "tiktok", "format": "video", "asset_ids": [video["id"]]},
    ], claim=_holder(svc, rid))
    by = {p["platform"]: p for p in posts}
    assert {p: by[p]["format"] for p in by} == {"x": "image", "bluesky": "image", "facebook": "text",
                                               "tiktok": "video"}
    # media posts always wait for a reviewer; only the media-less text post is born approved
    assert by["x"]["status"] == by["bluesky"]["status"] == by["tiktok"]["status"] == "pending_review"
    assert by["facebook"]["status"] == "approved" and by["facebook"]["approved_by"] == "auto"
    assert by["x"]["asset_ids"] == by["bluesky"]["asset_ids"] == [image["id"]]
    # captions unchanged: the platform's own accepted copy
    assert by["x"]["caption"] == _server_copy("x")["caption"] and by["x"]["idempotency_key"] == "2026-09-17:x:image"
    # a resumed worker re-sending the same pairs gets the same rows back, untouched
    before = [dict(r) for r in svc.fake.tables[mrs.POSTS].rows]
    again = await svc.create_posts(rid, [{"platform": "x", "format": "image", "asset_ids": [image["id"]]}],
                                   claim=_holder(svc, rid))
    assert again[0]["id"] == by["x"]["id"] and svc.fake.tables[mrs.POSTS].rows == before


@pytest.mark.parametrize("label, spec", [
    ("text where the run froze an image", {"platform": "x", "format": "text"}),
    ("an image where the run froze text", {"platform": "facebook", "format": "image", "asset_ids": ["IMAGE"]}),
    ("a video platform asked for an image", {"platform": "tiktok", "format": "image", "asset_ids": ["IMAGE"]}),
    ("an image without its asset", {"platform": "x", "format": "image"}),
    ("an image carrying another card", {"platform": "x", "format": "image", "asset_ids": ["CARD"]}),
    ("an image carrying the video", {"platform": "x", "format": "image", "asset_ids": ["VIDEO"]}),
    ("an image carrying two cards", {"platform": "x", "format": "image", "asset_ids": ["IMAGE", "CARD"]}),
    ("an image carrying an unchecked card of the right shape", {"platform": "x", "format": "image",
                                                               "asset_ids": ["UNPOINTED"]}),
])
@pytest.mark.asyncio
async def test_a_spec_off_the_frozen_format_or_the_verified_image_is_refused_and_writes_nothing(svc, label, spec):
    rid = await _image_run(svc)
    ids = {"IMAGE": (await _post_image(svc, rid))["id"],
           "CARD": (await _asset_of(svc, rid, "card", "png", "3" * 64))["id"],
           "VIDEO": (await _ready_asset(svc, rid))["id"],
           "UNPOINTED": (await _post_image(svc, rid, sha="8" * 64, point=False))["id"]}
    bad = {**spec, "asset_ids": [ids[a] for a in spec.get("asset_ids", [])]}
    good = [{"platform": "bluesky", "format": "image", "asset_ids": [ids["IMAGE"]]}]
    with pytest.raises(MarketingRequestInvalid):
        await svc.create_posts(rid, [*good, bad], claim=_holder(svc, rid))   # the invalid spec LAST
    assert svc.fake.tables[mrs.POSTS].rows == [], label


@pytest.mark.parametrize("pointer", ["missing", "a plain card", "the video", "another run's image"])
@pytest.mark.asyncio
async def test_an_image_post_needs_the_runs_own_verified_pointer(svc, pointer):
    rid = await _image_run(svc)
    image = await _post_image(svc, rid, point=False)
    run_row = next(r for r in svc.fake.tables[mrs.RUNS].rows if r["id"] == rid)
    if pointer == "a plain card":
        run_row["metadata"]["image_asset_id"] = (await _asset_of(svc, rid, "card", "png", "3" * 64))["id"]
    elif pointer == "the video":
        run_row["metadata"]["image_asset_id"] = (await _ready_asset(svc, rid))["id"]
    elif pointer == "another run's image":
        # A ready post image of ANOTHER run (its row seeded directly — e.g. the day's other lane's run).
        foreign = dict(image, id=str(uuid.uuid4()), run_id=str(uuid.uuid4()))
        svc.fake.tables[mrs.ASSETS].rows.append(foreign)
        run_row["metadata"]["image_asset_id"] = foreign["id"]
    with pytest.raises(MarketingRequestInvalid, match="no verified post image"):
        await svc.create_posts(rid, [{"platform": "x", "format": "image", "asset_ids": [image["id"]]}],
                               claim=_holder(svc, rid))
    assert svc.fake.tables[mrs.POSTS].rows == []


@pytest.mark.asyncio
async def test_an_image_post_without_frozen_formats_is_refused_exactly_as_before(svc):
    """A script accepted before drop 1 carries no `post_formats`: it validates as it always did (text
    and video), and an `image` spec — newly in the format map — is still refused for it."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    rid = row["id"]
    await _accept_script(svc, rid, ["x", "bluesky"])
    card = await _asset_of(svc, rid, "card", "png", "3" * 64)
    with pytest.raises(MarketingRequestInvalid, match="froze no post formats"):
        await svc.create_posts(rid, [{"platform": "bluesky", "format": "text"},
                                     {"platform": "x", "format": "image", "asset_ids": [card["id"]]}],
                               claim=_holder(svc, rid))
    assert svc.fake.tables[mrs.POSTS].rows == []
    posts = await svc.create_posts(rid, [{"platform": "x", "format": "text"},
                                         {"platform": "bluesky", "format": "text"}], claim=_holder(svc, rid))
    assert [p["format"] for p in posts] == ["text", "text"]


@pytest.mark.parametrize("bad_formats", [{"x": "carousel"}, ["x"], {"x": "image", "tiktok": "image"}])
@pytest.mark.asyncio
async def test_frozen_formats_that_do_not_read_back_refuse_every_post_of_the_run(svc, caplog, bad_formats):
    rid = await _image_run(svc)
    script = next(r for r in svc.fake.tables[mrs.SCRIPTS].rows if r["run_id"] == rid)
    script["output"]["post_formats"] = bad_formats
    import logging

    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(MarketingRequestInvalid, match="do not read back"):
            await svc.create_posts(rid, [{"platform": "facebook", "format": "text"}], claim=_holder(svc, rid))
    assert svc.fake.tables[mrs.POSTS].rows == []
    assert any("do not read back" in r.getMessage() and r.levelno == logging.ERROR for r in caplog.records)


@pytest.mark.asyncio
async def test_one_post_per_platform_within_a_request_and_against_the_ledger(svc):
    # A legacy run (no frozen formats) is where two formats of one platform could otherwise both pass
    # the format map: text, and a hand-made image row already in the ledger.
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    rid = row["id"]
    await _accept_script(svc, rid, ["x", "bluesky"])
    svc.fake.tables[mrs.POSTS].rows.append({
        "id": str(uuid.uuid4()), "run_id": rid, "platform": "x", "format": "image", "status": "skipped",
        "idempotency_key": "2026-09-17:x:image", "asset_ids": [], "metadata": {}})
    with pytest.raises(MarketingRequestInvalid, match=r"already recorded x as \['image'\]"):
        await svc.create_posts(rid, [{"platform": "bluesky", "format": "text"},
                                     {"platform": "x", "format": "text"}], claim=_holder(svc, rid))
    assert [p["platform"] for p in svc.fake.tables[mrs.POSTS].rows] == ["x"]
    # another run's rows do not count
    other, _ = await svc.claim_run(date(2026, 9, 16), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    await _accept_script(svc, other["id"], ["x"])
    (p,) = await svc.create_posts(other["id"], [{"platform": "x", "format": "text"}], claim=_holder(svc, other["id"]))
    assert p["format"] == "text"


@pytest.mark.asyncio
async def test_one_platform_named_in_two_formats_in_one_request_is_refused(svc, monkeypatch):
    rid = await _image_run(svc)
    image = await _post_image(svc, rid)
    with pytest.raises(MarketingRequestInvalid):
        await svc.create_posts(rid, [{"platform": "x", "format": "image", "asset_ids": [image["id"]]},
                                     {"platform": "x", "format": "text"}], claim=_holder(svc, rid))
    assert svc.fake.tables[mrs.POSTS].rows == []
    # The rule on its own (every other check passing): a legacy run under a map that would let X take
    # two media-less formats. Defence in depth — today's map plus the frozen formats already exclude it.
    legacy, _ = await svc.claim_run(date(2026, 9, 16), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    await _accept_script(svc, legacy["id"], ["x"])
    monkeypatch.setitem(mrs.POST_FORMATS_BY_PLATFORM, "x", ("text", "article"))
    with pytest.raises(MarketingRequestInvalid, match="named in 2 formats"):
        await svc.create_posts(legacy["id"], [{"platform": "x", "format": "text"},
                                              {"platform": "x", "format": "article"}],
                               claim=_holder(svc, legacy["id"]))
    assert svc.fake.tables[mrs.POSTS].rows == []


@pytest.mark.asyncio
async def test_an_outlet_the_script_dropped_is_still_script_not_ready_with_frozen_formats(svc):
    rid = await _image_run(svc)   # threads has neither copy nor a frozen format
    with pytest.raises(mrs.MarketingScriptNotReady):
        await svc.create_posts(rid, [{"platform": "threads", "format": "text"}], claim=_holder(svc, rid))


@pytest.mark.asyncio
async def test_a_failed_ledger_read_of_the_recorded_posts_raises_and_writes_nothing(svc, monkeypatch):
    rid = await _image_run(svc)

    async def boom(run_id):
        raise mrs.MarketingRunError(f"create_posts.recorded failed (run_id={run_id})")

    monkeypatch.setattr(svc, "_recorded_formats", boom)
    with pytest.raises(mrs.MarketingRunError, match="recorded"):
        await svc.create_posts(rid, [{"platform": "facebook", "format": "text"}], claim=_holder(svc, rid))
    assert svc.fake.tables[mrs.POSTS].rows == []


# ── server F1: every video post of a run carries the run's ONE verified video ─────
#
# The review bundle shows the owner ONE video for all of a run's video posts and one "Approve all"
# decides them; the server cannot read pixels. So a video post is pinned to the run's verified
# `metadata.video_asset_id` (as an image post is to `image_asset_id`) once the formats are frozen, and a
# script accepted before drop 1 must at least name the same video on every video post.


@pytest.mark.parametrize("case", ["another ready video", "no pointer", "the pointer names a card",
                                  "two videos on one post"])
@pytest.mark.asyncio
async def test_a_video_post_under_frozen_formats_carries_exactly_the_runs_verified_video(svc, case):
    rid = await _image_run(svc, {"tiktok": "video", "youtube": "video", "facebook": "text"})
    video = await _ready_asset(svc, rid)
    other = await _ready_asset(svc, rid, sha="d" * 64)
    if case == "the pointer names a card":
        await _point_video(svc, rid, (await _asset_of(svc, rid, "card", "png", "3" * 64))["id"])
    elif case != "no pointer":
        await _point_video(svc, rid, video["id"])
    youtube = {"another ready video": [other["id"]], "two videos on one post": [video["id"], other["id"]]}.get(
        case, [video["id"]])
    with pytest.raises(MarketingRequestInvalid, match="video"):
        await svc.create_posts(rid, [{"platform": "tiktok", "format": "video", "asset_ids": [video["id"]]},
                                     {"platform": "youtube", "format": "video", "asset_ids": youtube}],
                               claim=_holder(svc, rid))
    assert svc.fake.tables[mrs.POSTS].rows == [], case


@pytest.mark.asyncio
async def test_video_posts_naming_the_runs_verified_video_are_recorded(svc):
    rid = await _image_run(svc, {"tiktok": "video", "youtube": "video", "facebook": "text"})
    video = await _ready_asset(svc, rid)
    await _ready_asset(svc, rid, sha="d" * 64)            # a second ready video nobody names
    await _point_video(svc, rid, video["id"])
    posts = await svc.create_posts(rid, [{"platform": "tiktok", "format": "video", "asset_ids": [video["id"]]},
                                         {"platform": "youtube", "format": "video", "asset_ids": [video["id"]]},
                                         {"platform": "facebook", "format": "text"}], claim=_holder(svc, rid))
    assert [(p["platform"], p["asset_ids"]) for p in posts] == [
        ("tiktok", [video["id"]]), ("youtube", [video["id"]]), ("facebook", [])]


@pytest.mark.asyncio
async def test_a_script_accepted_before_drop_1_still_needs_one_video_for_every_video_post(svc):
    """No frozen formats: no pointer is required (validated as before) — but two video posts naming
    different videos are refused, and nothing is written."""
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    rid = row["id"]
    await _accept_script(svc, rid, ["tiktok", "youtube"])
    a = await _ready_asset(svc, rid)
    b = await _ready_asset(svc, rid, sha="d" * 64)
    with pytest.raises(MarketingRequestInvalid, match="different asset lists"):
        await svc.create_posts(rid, [{"platform": "tiktok", "format": "video", "asset_ids": [a["id"]]},
                                     {"platform": "youtube", "format": "video", "asset_ids": [b["id"]]}],
                               claim=_holder(svc, rid))
    assert svc.fake.tables[mrs.POSTS].rows == []
    posts = await svc.create_posts(rid, [{"platform": "tiktok", "format": "video", "asset_ids": [a["id"]]},
                                         {"platform": "youtube", "format": "video", "asset_ids": [a["id"]]}],
                                   claim=_holder(svc, rid))
    assert [p["asset_ids"] for p in posts] == [[a["id"]], [a["id"]]]


# ── compat F2: the claim records what the holding worker can render ───────────


def _run_meta(svc, run_id: str) -> Dict[str, Any]:
    return next(r for r in svc.fake.tables[mrs.RUNS].rows if r["id"] == run_id)["metadata"]


@pytest.mark.asyncio
async def test_a_claim_records_the_workers_capabilities_and_a_reclaim_replaces_them(svc):
    day = date(2026, 9, 17)
    nonce = _n()
    row, reason = await svc.claim_run(day, worker_version="drop1", dry_run=True, now=NOW, claim_nonce=nonce,
                                      capabilities=("post_image", "post_image"))
    assert reason == CLAIMED and row["metadata"] == {"claim_nonce": nonce, "worker_capabilities": ["post_image"]}
    assert mrs.run_worker_capabilities(row) == {"post_image"}
    rid = row["id"]
    await svc.update_run(rid, metadata={"voice_asset_id": "v-1"}, worker=True, claim=_holder(svc, rid))
    # An OLDER worker re-claims the failed run: the previous holder's capability does not outlive its
    # claim (the key is removed), everything else in metadata is kept.
    await svc.update_run(rid, status="failed", last_error="boom", finished=True)
    old_nonce = _n()
    re, reason = await svc.claim_run(day, worker_version="phase4", dry_run=True, now=NOW, claim_nonce=old_nonce)
    assert reason == CLAIMED and re["attempts"] == 2
    assert _run_meta(svc, rid) == {"claim_nonce": old_nonce, "voice_asset_id": "v-1"}
    assert mrs.run_worker_capabilities(re) == frozenset()
    # …and a drop-1 worker re-claiming it after that declares it again.
    await svc.update_run(rid, status="failed", last_error="boom", finished=True)
    new_nonce = _n()
    re, _ = await svc.claim_run(day, worker_version="drop1", dry_run=True, now=NOW, claim_nonce=new_nonce,
                                capabilities=("post_image",))
    assert _run_meta(svc, rid) == {"claim_nonce": new_nonce, "voice_asset_id": "v-1",
                                   "worker_capabilities": ["post_image"]}


@pytest.mark.asyncio
async def test_an_old_workers_claim_leaves_the_run_exactly_as_before_and_unknowns_are_dropped(svc):
    nonce = _n()
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="phase4", dry_run=True, now=NOW,
                                 claim_nonce=nonce)
    assert row["metadata"] == {"claim_nonce": nonce}
    # A direct caller (the route's schema drops these first) cannot record an unknown capability.
    row2, _ = await svc.claim_run(date(2026, 9, 18), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n(),
                                  capabilities=("carousel", "POST_IMAGE"))
    assert "worker_capabilities" not in row2["metadata"]


@pytest.mark.asyncio
async def test_a_worker_patch_can_never_forge_its_capabilities(svc, caplog):
    import logging

    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="phase4", dry_run=True, now=NOW, claim_nonce=_n())
    rid = row["id"]
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        await svc.update_run(rid, stage="selected", metadata={"worker_capabilities": ["post_image"], "note": "kept"},
                             worker=True, claim=_holder(svc, rid))
    meta = _run_meta(svc, rid)
    assert "worker_capabilities" not in meta and meta["note"] == "kept"
    assert mrs.run_worker_capabilities({"metadata": meta}) == frozenset()
    assert any("server-owned metadata" in r.getMessage() and "worker_capabilities" in r.getMessage()
               for r in caplog.records)


@pytest.mark.parametrize("meta, expected", [
    ({"worker_capabilities": ["post_image"]}, {"post_image"}),
    ({"worker_capabilities": ["post_image", "carousel", 7, None]}, {"post_image"}),
    ({"worker_capabilities": "post_image"}, set()),        # a string is not a list of capabilities
    ({"worker_capabilities": {"post_image": True}}, set()),
    ({"worker_capabilities": None}, set()),
    ({}, set()),
    (None, set()),
])
def test_run_worker_capabilities_reads_only_a_list_of_known_values(meta, expected):
    assert mrs.run_worker_capabilities({"metadata": meta}) == expected
    assert mrs.run_worker_capabilities(None) == frozenset()


def test_drop_2a_adds_the_news_templates_capability():
    assert schemas.WORKER_CAPABILITIES[:2] == ("post_image", "news_templates")
    assert schemas.WORKER_CAPABILITY_NEWS_TEMPLATES == "news_templates"
    assert mrs.run_worker_capabilities({"metadata": {"worker_capabilities": ["news_templates", "x"]}}) == {
        "news_templates"}


@pytest.mark.asyncio
async def test_drop_2b_adds_the_layouts_2b_capability_and_a_claim_records_it(svc):
    """Review R9 (critic): the drop-2b worker declares `layouts_2b` (it draws the `pair` / `grid` template
    images); the server knows it, records it on the claim like any capability, and a re-claim by a drop-2a
    image (news_templates only) removes it — `script_service` then drops the 2b-layout series."""
    assert schemas.WORKER_CAPABILITIES[:3] == ("post_image", "news_templates", "layouts_2b")   # + Batch 2's below
    assert schemas.WORKER_CAPABILITY_LAYOUTS_2B == "layouts_2b" and schemas.WORKER_LAYOUTS_2B == ("pair", "grid")
    day = date(2026, 9, 17)
    nonce = _n()
    row, reason = await svc.claim_run(day, worker_version="drop2b", dry_run=True, now=NOW, claim_nonce=nonce,
                                      capabilities=("post_image", "news_templates", "layouts_2b"))
    assert reason == CLAIMED
    assert row["metadata"]["worker_capabilities"] == ["layouts_2b", "news_templates", "post_image"]
    assert mrs.run_worker_capabilities(row) == {"post_image", "news_templates", "layouts_2b"}
    rid = row["id"]
    await svc.update_run(rid, status="failed", last_error="boom", finished=True)
    re, reason = await svc.claim_run(day, worker_version="drop2a", dry_run=True, now=NOW, claim_nonce=_n(),
                                     capabilities=("post_image", "news_templates"))
    assert reason == CLAIMED and mrs.run_worker_capabilities(re) == {"post_image", "news_templates"}
    assert _run_meta(svc, rid)["worker_capabilities"] == ["news_templates", "post_image"]


_CLAIM_BASE = {"run_date": "2026-11-16", "worker_version": "drop3", "claim_nonce": "ab" * 16}


@pytest.mark.parametrize("declared, kept", [
    (["post_image", "news_templates", "carousel_v2"], ["news_templates", "post_image"]),
    (["carousel_v2"], []),
    (["POST_IMAGE", "post_image"], ["post_image"]),
    (["post_image", "post_image"], ["post_image"]),
])
def test_a_claim_declaring_a_capability_this_web_does_not_know_keeps_the_claim(declared, kept, caplog):
    """Review PW-1: a NEWER worker against an older web (the "web back" rollback) must not lose every
    claim to a 422 — an unknown capability is dropped with a WARNING, never recorded, never credited."""
    import logging

    with caplog.at_level(logging.WARNING, logger=schemas.logger.name):
        req = schemas.RunClaimRequest.model_validate({**_CLAIM_BASE, "capabilities": declared})
    assert req.capabilities == kept
    unknown = sorted({c for c in declared if c not in schemas.WORKER_CAPABILITIES})
    warned = [r.getMessage() for r in caplog.records if "does not know" in r.getMessage()]
    assert len(warned) == (1 if unknown else 0)
    assert all(repr(c) in warned[0] for c in unknown)


@pytest.mark.parametrize("bad", [[42], "post_image", ["post_image"] * 17, None, [None], [["post_image"]]])
def test_a_claim_with_a_malformed_capability_list_is_still_refused(bad):
    """Typed and bounded as before: only an unknown STRING is forgiven."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        schemas.RunClaimRequest.model_validate({**_CLAIM_BASE, "capabilities": bad})


def test_phase3_the_claim_bound_is_sixteen_and_the_worker_still_fits_every_older_webs_eight():
    """news-v23 phase 3 (2026-11-20): the claim takes up to 16 capabilities (a ninth needs this web live first); the
    worker declared at most 8 — the bound of every web before that one — so a deploy in either order never cost it a
    claim (an older web drops the strings it does not know; a list over its bound would be a 422). news-v26
    (2026-11-28): the ninth, `video_v3`, is declared — the 16-bound web has been live since news-v23 phase 3, so a
    nine-capability worker claims against every web it can meet; never roll the web back past that build while it
    runs."""
    from pydantic import ValidationError

    assert schemas.RunClaimRequest.model_validate({**_CLAIM_BASE, "capabilities": ["post_image"] * 16})
    with pytest.raises(ValidationError):
        schemas.RunClaimRequest.model_validate({**_CLAIM_BASE, "capabilities": ["post_image"] * 17})
    # news-v27 (2026-12-04): the tenth, `build_up_bars` (the Money Map build-up), still inside the same 16 bound
    # and 2026-12-05 the eleventh, `video_v4` (the entrance and the sfx, §12.28), and the twelfth, `video_v5` (the
    # series badge, §12.29), still inside it; 2026-12-06 the thirteenth, `video_v6` (the animated Money Map)
    # 2026-12-08 the fourteenth, `build_up_lists` (news-v29: the Congress / Form 4 build-up)
    # 2026-12-10 the fifteenth, `safe_zone_v1` (news-v30: the platform safe zone + the bigger covers)
    # 2026-12-12 the sixteenth and LAST slot, `lesson_v2` (the Myth vs Fact split picture + two-lane animation)
    assert schemas.WORKER_CAPABILITIES[-1] == "lesson_v2"
    assert len(schemas.WORKER_CAPABILITIES) == 16 <= 16 and schemas.WORKER_CAPABILITIES[-2] == "safe_zone_v1"
    assert schemas.WORKER_CAPABILITIES[-3] == "build_up_lists"
    assert schemas.WORKER_CAPABILITIES[-4] == "video_v6"
    assert schemas.WORKER_CAPABILITIES[-5] == "video_v5"
    assert schemas.WORKER_CAPABILITIES[-6] == "video_v4"
    assert schemas.WORKER_CAPABILITIES[-7] == "build_up_bars"
    assert schemas.WORKER_CAPABILITIES[-8] == "video_v3"
    import ast
    import pathlib

    tree = ast.parse(pathlib.Path(__file__).resolve().parents[1].joinpath("marketing", "main.py").read_text())
    declared = [ast.literal_eval(n.value) for n in ast.walk(tree) if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "WORKER_CAPABILITIES" for t in n.targets)]
    assert declared and all(len(d) <= 16 for d in declared)


# ── Drop 2 D1: migration 190 widens marketing_runs.content_class to A/C/F ─────────────────

import re as _re_d1  # noqa: E402  (kept local to this block: the file's own `re` import is shared)
from pathlib import Path as _Path_d1  # noqa: E402

_MIGRATIONS_D1 = _Path_d1(__file__).resolve().parents[1] / "database" / "migrations"
_MIGRATION_190 = _MIGRATIONS_D1 / "190_marketing_company_classes.sql"
_CC_CONSTRAINT = "marketing_runs_content_class_check"


def _strip_sql_comments(text: str) -> str:
    """Drop `--` line comments and `/* */` blocks — but never inside a string literal (the table
    comments carry prose). A small scanner, not a regex, so a quote in a comment cannot confuse it."""
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "'":
            j = i + 1
            while j < n:
                if text[j] == "'" and j + 1 < n and text[j + 1] == "'":
                    j += 2
                    continue
                if text[j] == "'":
                    break
                j += 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


_ADD_CC_RE = _re_d1.compile(
    rf"ADD\s+CONSTRAINT\s+{_CC_CONSTRAINT}\s+CHECK\s*\(\s*content_class\s+IN\s*\(([^)]*)\)\s*\)", _re_d1.I)
_DROP_CC_RE = _re_d1.compile(rf"DROP\s+CONSTRAINT\s+IF\s+EXISTS\s+{_CC_CONSTRAINT}\b", _re_d1.I)


def _latest_content_class_check(migrations: _Path_d1):
    """(file name, class set) of the LATEST migration that ADDs the named content-class CHECK."""
    found = []
    for path in sorted(migrations.glob("[0-9][0-9][0-9]_*.sql")):
        for m in _ADD_CC_RE.finditer(_strip_sql_comments(path.read_text())):
            found.append((path.name, set(_re_d1.findall(r"'([A-Za-z_]+)'", m.group(1)))))
    return found[-1] if found else None


_SAME_LINE = "<same-line literals>"


def _comment_literal(sql: str, target: str) -> Optional[str]:
    """The text of `COMMENT ON <target> IS '…' '…' …;` (adjacent literals joined, '' unescaped), or
    None. Postgres joins adjacent string constants ONLY across a newline — a same-line pair is a
    syntax error — so a separator without one returns `_SAME_LINE`."""
    m = _re_d1.search(rf"COMMENT\s+ON\s+{_re_d1.escape(target)}\s+IS\s+((?:'(?:[^']|'')*'\s*)+);", sql, _re_d1.I)
    if not m:
        return None
    body = m.group(1)
    lits = list(_re_d1.finditer(r"'((?:[^']|'')*)'", body))
    for a, b in zip(lits, lits[1:]):
        if "\n" not in body[a.end():b.start()]:
            return _SAME_LINE
    return "".join(x.group(1).replace("''", "'") for x in lits)


def _without_literals(sql: str) -> str:
    """`sql` with every string literal emptied, so a keyword inside comment prose is not a statement."""
    return _re_d1.sub(r"'(?:[^']|'')*'", "''", sql)


def _static_190_problems(text: str) -> List[str]:
    """Why a migration-190 text breaks its contract (D1), or [] — every check names itself."""
    sql = _strip_sql_comments(text)
    bare = _without_literals(sql)
    stmts = [s.strip() for s in bare.split(";") if s.strip()]
    problems: List[str] = []
    if not stmts or stmts[0].upper() != "BEGIN":
        problems.append("does not open with BEGIN")
    if not stmts or stmts[-1].upper() != "COMMIT":
        problems.append("does not end with COMMIT")
    drop = _DROP_CC_RE.search(sql)
    add = _ADD_CC_RE.search(sql)
    if not drop:
        problems.append("no DROP CONSTRAINT IF EXISTS of the named CHECK (not idempotent)")
    if not add:
        problems.append("no ADD of the named CHECK")
    elif set(_re_d1.findall(r"'([A-Za-z_]+)'", add.group(1))) != set(schemas.CONTENT_CLASSES):
        problems.append("the CHECK does not list exactly CONTENT_CLASSES")
    if drop and add and drop.start() > add.start():
        problems.append("ADD before DROP")
    for bad in (r"\bINSERT\s+INTO\b", r"\bUPDATE\s+\w", r"\bDELETE\s+FROM\b", r"\bDROP\s+TABLE\b",
                r"\bTRUNCATE\b", r"\bGRANT\b", r"\bREVOKE\b", r"\bCREATE\s+TRIGGER\b",
                r"ALTER\s+TABLE\s+(?:public\.)?marketing_scripts\b"):
        if _re_d1.search(bad, bare, _re_d1.I):
            problems.append(f"unexpected statement {bad}")
    assets = _comment_literal(sql, "TABLE public.marketing_assets")
    scripts_c = _comment_literal(sql, "TABLE public.marketing_scripts")
    column = _comment_literal(sql, "COLUMN public.marketing_runs.content_class")
    for name, got in (("marketing_assets", assets), ("marketing_scripts", scripts_c),
                      ("marketing_runs.content_class", column)):
        if got is None:
            problems.append(f"no comment on {name}")
        elif got == _SAME_LINE:
            problems.append(f"the {name} comment joins string literals on one line (a syntax error)")
    if assets and assets != _SAME_LINE:
        if "nothing fmp-licensed" in assets.lower():
            problems.append("the marketing_assets comment still says 'Nothing FMP-licensed'")
        for must in ("never a market price", "price chart", "FMP credit", "logos/"):
            if must.lower() not in assets.lower():
                problems.append(f"the marketing_assets comment does not say {must!r}")
    if scripts_c and scripts_c != _SAME_LINE:
        if "template" not in scripts_c or "accepted" not in scripts_c:
            problems.append("the marketing_scripts comment does not describe template rows")
    if column and column != _SAME_LINE and "mirror" not in column.lower():
        problems.append("the content_class column comment does not call it a mirror")
    return problems


def test_content_class_check_reads_the_latest_migration_that_adds_it():
    """D1: the CHECK the database enforces is the LATEST migration that ADDs the named constraint
    (170 created it inline with A, C; 190 widens it), and it must equal CONTENT_CLASSES — or the 'F'
    mirror write 23514s with a message that names nothing."""
    latest = _latest_content_class_check(_MIGRATIONS_D1)
    assert latest is not None, "no migration ADDs marketing_runs_content_class_check"
    name, classes = latest
    assert int(name[:3]) >= 190, name
    assert classes == set(schemas.CONTENT_CLASSES) == {"A", "C", "F"}, (name, classes)
    # Every migration that ADDs it DROPs it IF EXISTS first (a re-run must not fail 42710).
    for path in sorted(_MIGRATIONS_D1.glob("[0-9][0-9][0-9]_*.sql")):
        sql = _strip_sql_comments(path.read_text())
        add = _ADD_CC_RE.search(sql)
        if add:
            drop = _DROP_CC_RE.search(sql)
            assert drop and drop.start() < add.start(), path.name
    # The DROP names the constraint Postgres actually generated for 170's inline CHECK.
    snapshot = (_MIGRATIONS_D1.parent / "schema_snapshot.sql").read_text()
    assert f"CONSTRAINT {_CC_CONSTRAINT} CHECK" in snapshot


def test_migration_190_is_transactional_idempotent_and_rewords_the_assets_comment():
    text = _MIGRATION_190.read_text()
    assert _static_190_problems(text) == []
    # The why-header is there (the rules require one) and names the deploy order.
    assert text.startswith("-- 190_marketing_company_classes.sql")
    assert "apply BEFORE the drop-2 web deploy" in text


@pytest.mark.parametrize("mutate, expect", [
    (lambda t: t.replace("BEGIN;", "", 1), "does not open with BEGIN"),
    (lambda t: t.replace("COMMIT;", "", 1), "does not end with COMMIT"),
    (lambda t: _re_d1.sub(r"ALTER TABLE public\.marketing_runs DROP CONSTRAINT IF EXISTS "
                          r"marketing_runs_content_class_check;", "", t), "not idempotent"),
    (lambda t: t.replace("('A', 'C', 'F')", "('A', 'C')"), "exactly CONTENT_CLASSES"),
    (lambda t: t.replace("'verified the object (size and content type). Since",
                         "'verified the object. Nothing FMP-licensed may be rendered. Since"),
     "Nothing FMP-licensed"),
    (lambda t: t.replace("COMMIT;", "UPDATE public.marketing_runs SET content_class = 'A';\nCOMMIT;"),
     "unexpected statement"),
    (lambda t: t.replace("'Informational mirror of the day''s content class, written best-effort by "
                         "script_service._heal_mirror: '\n",
                         "'Informational mirror of the day''s content class, written best-effort by "
                         "script_service._heal_mirror: ' "), "one line"),
])
def test_the_190_static_check_fails_on_each_broken_variant(mutate, expect):
    """Guard against the guard: each mutation of the real file is caught, by the named check."""
    original = _MIGRATION_190.read_text()
    broken = mutate(original)
    assert broken != original, "the mutation did not apply — the fixture text moved"
    assert any(expect in p for p in _static_190_problems(broken)), _static_190_problems(broken)


def test_add_before_drop_is_refused_by_the_static_check():
    original = _MIGRATION_190.read_text()
    drop = ("ALTER TABLE public.marketing_runs DROP CONSTRAINT IF EXISTS "
            "marketing_runs_content_class_check;\n")
    moved = original.replace(drop, "", 1).replace("COMMENT ON COLUMN", drop + "COMMENT ON COLUMN", 1)
    assert moved != original
    assert "ADD before DROP" in _static_190_problems(moved)


# ── Spotlight lane (2026-11-15): migration 210 — the (run_date, lane) claim and `nothing_qualified` ────────
# One run per (ET day, lane): marketing_runs.lane + UNIQUE (run_date, lane) replacing UNIQUE (run_date), the same
# lane column on marketing_scripts, and the spotlight's "nothing qualified" reject reason. The owner applies it
# by hand (never Claude); these checks pin its text against the code that will write it.

_MIGRATION_210 = _MIGRATIONS_D1 / "210_marketing_run_lanes.sql"
_RR_CONSTRAINT = "marketing_scripts_reject_reason_valid"
#: Both forms that name the reject-reason CHECK: 176's inline `CONSTRAINT … CHECK (…)` inside its ADD COLUMN, and
#: 210's `ADD CONSTRAINT … CHECK (…)`.
_RR_CHECK_RE = _re_d1.compile(
    rf"CONSTRAINT\s+{_RR_CONSTRAINT}\s+CHECK\s*\(\s*reject_reason\s+IS\s+NULL\s+OR\s+reject_reason\s+IN\s*"
    r"\(([^)]*)\)\s*\)", _re_d1.I)
_RR_DROP_RE = _re_d1.compile(rf"DROP\s+CONSTRAINT\s+IF\s+EXISTS\s+{_RR_CONSTRAINT}\b", _re_d1.I)
_RR_ADD_RE = _re_d1.compile(rf"ADD\s+CONSTRAINT\s+{_RR_CONSTRAINT}\b", _re_d1.I)


def _reject_reason_checks(migrations: _Path_d1) -> List[tuple]:
    """[(file name, reason set)] of every migration that names the reject-reason CHECK, in migration order."""
    found = []
    for path in sorted(migrations.glob("[0-9][0-9][0-9]_*.sql")):
        for m in _RR_CHECK_RE.finditer(_strip_sql_comments(path.read_text())):
            found.append((path.name, set(_re_d1.findall(r"'([a-z_]+)'", m.group(1)))))
    return found


def _static_210_problems(text: str) -> List[str]:
    """Why a migration-210 text breaks its contract, or [] — every check names itself."""
    re_ = _re_d1
    sql = _strip_sql_comments(text)
    bare = _without_literals(sql)
    stmts = [s.strip() for s in bare.split(";") if s.strip()]
    problems: List[str] = []
    if not stmts or stmts[0].upper() != "BEGIN":
        problems.append("does not open with BEGIN")
    if not stmts or stmts[-1].upper() != "COMMIT":
        problems.append("does not end with COMMIT")
    for table in ("marketing_runs", "marketing_scripts"):
        if not re_.search(rf"ALTER\s+TABLE\s+public\.{table}\s+ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS\s+lane\s+TEXT\s+NOT\s+"
                          rf"NULL\s+DEFAULT\s+'{schemas.RUN_LANE_MAIN}'\s*;", sql, re_.I):
            problems.append(f"{table}: no ADD COLUMN IF NOT EXISTS lane TEXT NOT NULL DEFAULT 'main'")
        name = f"{table}_lane_valid"
        drop = re_.search(rf"ALTER\s+TABLE\s+public\.{table}\s+DROP\s+CONSTRAINT\s+IF\s+EXISTS\s+{name}\b", sql, re_.I)
        add = re_.search(rf"ALTER\s+TABLE\s+public\.{table}\s+ADD\s+CONSTRAINT\s+{name}\s+CHECK\s*\(\s*lane\s+IN\s*"
                         r"\(([^)]*)\)\s*\)", sql, re_.I)
        if not add:
            problems.append(f"{table}: no named lane CHECK")
        else:
            if set(re_.findall(r"'([a-z_]+)'", add.group(1))) != set(schemas.RUN_LANES):
                problems.append(f"{table}: the lane CHECK does not list exactly RUN_LANES")
            if not drop or drop.start() > add.start():
                problems.append(f"{table}: the lane CHECK is not DROP IF EXISTS before ADD")
    key_drop = re_.search(r"ALTER\s+TABLE\s+public\.marketing_runs\s+DROP\s+CONSTRAINT\s+IF\s+EXISTS\s+"
                          r"marketing_runs_run_date_lane_key\b", sql, re_.I)
    key_add = re_.search(r"ALTER\s+TABLE\s+public\.marketing_runs\s+ADD\s+CONSTRAINT\s+marketing_runs_run_date_lane_key"
                         r"\s+UNIQUE\s*\(\s*run_date\s*,\s*lane\s*\)", sql, re_.I)
    if not key_add:
        problems.append("no ADD of UNIQUE (run_date, lane)")
    elif not key_drop or key_drop.start() > key_add.start():
        problems.append("the (run_date, lane) key is not DROP IF EXISTS before ADD")
    blocks = list(re_.finditer(r"\bDO\s+\$\$(.*?)\$\$", sql, re_.S | re_.I))
    if len(blocks) != 1:
        problems.append(f"expected ONE DO block dropping the old UNIQUE (run_date), found {len(blocks)}")
    else:
        do = blocks[0]
        for must, why in (
                (r"conrelid\s*=\s*'public\.marketing_runs'::regclass", "the DO block is not bound to marketing_runs"),
                (r"contype\s*=\s*'u'", "the DO block does not select UNIQUE constraints only"),
                (r"pg_get_constraintdef\(\s*oid\s*\)\s*=\s*'UNIQUE \(run_date\)'",
                 "the DO block does not match the old key by its definition"),
                (r"EXECUTE\s+format\(\s*'ALTER TABLE public\.marketing_runs DROP CONSTRAINT %I'",
                 "the DO block does not drop by a quoted identifier")):
            if not re_.search(must, do.group(1), re_.I):
                problems.append(why)
        if key_add and do.start() < key_add.start():
            problems.append("the old UNIQUE (run_date) is dropped before the (run_date, lane) key is added")
    if re_.search(r"DROP\s+CONSTRAINT\s+(?:IF\s+EXISTS\s+)?marketing_runs_run_date_key\b", bare, re_.I):
        problems.append("the old key is dropped by a hard-coded name (the DO block matches its definition)")
    rr = _RR_CHECK_RE.search(sql)
    rr_drop = _RR_DROP_RE.search(sql)
    if not rr:
        problems.append("no reject-reason CHECK")
    else:
        if set(re_.findall(r"'([a-z_]+)'", rr.group(1))) != set(schemas.SCRIPT_REJECT_REASONS):
            problems.append("the reject-reason CHECK does not list exactly SCRIPT_REJECT_REASONS")
        if not rr_drop or rr_drop.start() > rr.start():
            problems.append("the reject-reason CHECK is not DROP IF EXISTS before ADD")
    for bad in (r"\bINSERT\s+INTO\b", r"\bUPDATE\s+\w", r"\bDELETE\s+FROM\b", r"\bDROP\s+TABLE\b", r"\bTRUNCATE\b",
                r"\bGRANT\b", r"\bREVOKE\b", r"\bCREATE\s+TRIGGER\b", r"\bDROP\s+COLUMN\b", r"\bALTER\s+COLUMN\b",
                r"\bmarketing_posts\b", r"\bmarketing_assets\b"):
        if re_.search(bad, bare, re_.I):
            problems.append(f"unexpected statement {bad}")
    comments = {
        "marketing_runs": _comment_literal(sql, "TABLE public.marketing_runs"),
        "marketing_runs.lane": _comment_literal(sql, "COLUMN public.marketing_runs.lane"),
        "marketing_scripts.lane": _comment_literal(sql, "COLUMN public.marketing_scripts.lane"),
        "marketing_scripts.reject_reason": _comment_literal(sql, "COLUMN public.marketing_scripts.reject_reason"),
    }
    for name, got in comments.items():
        if got is None:
            problems.append(f"no comment on {name}")
        elif got == _SAME_LINE:
            problems.append(f"the {name} comment joins string literals on one line (a syntax error)")
    table = comments["marketing_runs"]
    if table and table != _SAME_LINE and ("(run_date, lane)" not in table or "UNIQUE run_date)" in table):
        problems.append("the marketing_runs comment does not describe the (run_date, lane) claim")
    reasons = comments["marketing_scripts.reject_reason"]
    if reasons and reasons != _SAME_LINE and not all(r in reasons for r in schemas.SCRIPT_REJECT_REASONS):
        problems.append("the reject_reason comment does not name every SCRIPT_REJECT_REASONS value")
    return problems


_210_KEY = ("ALTER TABLE public.marketing_runs DROP CONSTRAINT IF EXISTS marketing_runs_run_date_lane_key;\n"
            "ALTER TABLE public.marketing_runs\n"
            "    ADD CONSTRAINT marketing_runs_run_date_lane_key UNIQUE (run_date, lane);\n")


def _move_210_key_after_the_do_block(text: str) -> str:
    """The real file with the (run_date, lane) key added AFTER the DO block drops the old one (a window with no key)."""
    assert _210_KEY in text, "the fixture text moved"
    return text.replace(_210_KEY, "", 1).replace("-- (c) marketing_scripts.lane", _210_KEY + "\n-- (c) marketing_scripts.lane", 1)


def test_migration_210_adds_the_lane_and_the_lane_claim():
    """210 against the code that will write it: `lane` on both tables, ADD COLUMN IF NOT EXISTS … NOT NULL DEFAULT
    'main' (the main lane's INSERT never sends it, so it stays byte for byte today's); each named lane CHECK ==
    RUN_LANES; UNIQUE (run_date, lane) ADDED before the DO block drops the old UNIQUE (run_date), matched by
    DEFINITION (so a re-run finds nothing and the name never matters); the reject-reason CHECK re-created with
    `nothing_qualified`; one transaction; no data, grant or trigger change."""
    text = _MIGRATION_210.read_text()
    assert _static_210_problems(text) == []
    assert text.startswith("-- 210_marketing_run_lanes.sql")
    assert "apply BEFORE the web deploy that carries the spotlight lane" in text
    assert "Verify after applying" in text and "UNIQUE (run_date, lane)" in text


@pytest.mark.parametrize("mutate, expect", [
    (lambda t: t.replace("BEGIN;", "", 1), "does not open with BEGIN"),
    (lambda t: t.replace("COMMIT;", "", 1), "does not end with COMMIT"),
    (lambda t: t.replace("CHECK (lane IN ('main', 'spotlight'))", "CHECK (lane IN ('main'))", 1),
     "marketing_runs: the lane CHECK does not list exactly RUN_LANES"),
    (lambda t: t.replace("ALTER TABLE public.marketing_scripts ADD COLUMN IF NOT EXISTS lane",
                         "ALTER TABLE public.marketing_scripts ADD COLUMN lane", 1),
     "marketing_scripts: no ADD COLUMN IF NOT EXISTS lane"),
    (lambda t: t.replace("lane TEXT NOT NULL DEFAULT 'main';", "lane TEXT NOT NULL DEFAULT 'spotlight';", 1),
     "marketing_runs: no ADD COLUMN IF NOT EXISTS lane"),
    (lambda t: t.replace("ALTER TABLE public.marketing_scripts DROP CONSTRAINT IF EXISTS marketing_scripts_lane_valid;",
                         "", 1), "marketing_scripts: the lane CHECK is not DROP IF EXISTS before ADD"),
    (lambda t: t.replace("UNIQUE (run_date, lane);", "UNIQUE (run_date);", 1), "no ADD of UNIQUE (run_date, lane)"),
    (lambda t: t.replace("pg_get_constraintdef(oid) = 'UNIQUE (run_date)'",
                         "conname = 'marketing_runs_run_date_key'", 1), "by its definition"),
    (lambda t: t.replace("::regclass\n           AND contype = 'u'\n", "::regclass\n", 1), "UNIQUE constraints only"),
    (lambda t: _move_210_key_after_the_do_block(t), "dropped before the (run_date, lane) key is added"),
    (lambda t: t.replace("'source_ineligible', 'nothing_qualified')", "'source_ineligible')", 1),
     "exactly SCRIPT_REJECT_REASONS"),
    (lambda t: t.replace("ALTER TABLE public.marketing_scripts DROP CONSTRAINT IF EXISTS "
                         "marketing_scripts_reject_reason_valid;", "", 1),
     "the reject-reason CHECK is not DROP IF EXISTS before ADD"),
    (lambda t: t.replace("COMMIT;", "UPDATE public.marketing_runs SET lane = 'main';\nCOMMIT;"), "unexpected statement"),
    (lambda t: t.replace("COMMIT;", "ALTER TABLE public.marketing_runs DROP CONSTRAINT IF EXISTS "
                                    "marketing_runs_run_date_key;\nCOMMIT;"), "hard-coded name"),
    (lambda t: t.replace("'§12). The media worker CLAIMS a day''s run by inserting this row (UNIQUE (run_date, lane), '\n",
                         "'§12). The media worker CLAIMS a day''s run by inserting this row (UNIQUE (run_date, lane), ' ",
                         1), "one line"),
    (lambda t: t.replace("(UNIQUE (run_date, lane), '", "(UNIQUE run_date), '", 1), "(run_date, lane) claim"),
])
def test_the_210_static_check_fails_on_each_broken_variant(mutate, expect):
    """Guard against the guard: each mutation of the real file is caught, by the named check."""
    original = _MIGRATION_210.read_text()
    broken = mutate(original)
    assert broken != original, "the mutation did not apply — the fixture text moved"
    assert any(expect in p for p in _static_210_problems(broken)), _static_210_problems(broken)


def test_reject_reason_check_reads_the_latest_migration_that_adds_it():
    """The CHECK the database enforces is the LATEST migration that names `marketing_scripts_reject_reason_valid`
    (176 created it inline; 210 re-creates it with `nothing_qualified`), and it must equal SCRIPT_REJECT_REASONS — a
    reason the service writes that the CHECK lacks is a 23514 on the kick path. The list only ever widens, and every
    `ADD CONSTRAINT` of it follows a DROP … IF EXISTS (176's inline form is skipped on an existing column, so a later
    reason can only arrive that way)."""
    found = _reject_reason_checks(_MIGRATIONS_D1)
    assert [name[:3] for name, _ in found][:1] == ["176"], found
    latest_name, latest = found[-1]
    assert int(latest_name[:3]) >= 210, latest_name
    assert latest == set(schemas.SCRIPT_REJECT_REASONS), (latest_name, latest)
    for (_, older), (_, newer) in zip(found, found[1:]):
        assert older <= newer, (older, newer)
    for path in sorted(_MIGRATIONS_D1.glob("[0-9][0-9][0-9]_*.sql")):
        sql = _strip_sql_comments(path.read_text())
        add = _RR_ADD_RE.search(sql)
        if add:
            drop = _RR_DROP_RE.search(sql)
            assert drop and drop.start() < add.start(), path.name
    snapshot = (_MIGRATIONS_D1.parent / "schema_snapshot.sql").read_text()
    assert f"CONSTRAINT {_RR_CONSTRAINT} CHECK" in snapshot


def test_the_run_lanes_and_the_lane_echo():
    """RUN_LANES (migration 210) and the additive `MarketingRun.lane` echo: a row read before 210 is applied carries no
    column and is the main lane — the column's own default."""
    assert schemas.RUN_LANES == ("main", "spotlight")
    assert (schemas.RUN_LANE_MAIN, schemas.RUN_LANE_SPOTLIGHT) == schemas.RUN_LANES
    row = {"id": "r1", "run_date": "2026-11-17", "status": "in_progress", "stage": "planned", "content_class": "A"}
    assert schemas.MarketingRun.model_validate(row).lane == "main"
    assert schemas.MarketingRun.model_validate({**row, "lane": "spotlight"}).lane == "spotlight"
    assert schemas.MarketingRun.model_validate(row).model_dump()["lane"] == "main"
    assert schemas.SCRIPT_REJECT_REASONS[-1] == "nothing_qualified"
    assert len(set(schemas.SCRIPT_REJECT_REASONS)) == len(schemas.SCRIPT_REJECT_REASONS)


def test_once_210_is_in_the_snapshot_its_lane_checks_and_claim_key_hold_there_too():
    """Forward guard for the re-dump after the owner applies 210: once the snapshot carries the lane, its CHECKs list
    exactly the code's lanes and marketing_runs holds NO run_date-only unique key (the DO block's drop really
    happened). marketing_scripts' CHECK is RUN_LANES; marketing_runs' is LEDGER_LANES, because 222 (applied and
    re-dumped 2026-12-22) widened that one CHECK with the two studio lanes, whose runs have no script row.
    Until then the snapshot is 208's and this checks the pre-210 state is what 210 expects to find."""
    snapshot = (_MIGRATIONS_D1.parent / "schema_snapshot.sql").read_text()
    runs_body = _re_d1.search(r"CREATE TABLE public\.marketing_runs \((.*?)\n\);", snapshot, _re_d1.S).group(1)
    if not _re_d1.search(r"^\s+lane text", runs_body, _re_d1.M):
        # not applied yet: the key 210's DO block matches by definition is the one there
        assert _re_d1.search(r"ALTER TABLE ONLY public\.marketing_runs\s+ADD CONSTRAINT \w+ UNIQUE \(run_date\);",
                             snapshot)
        return
    for table, lanes in (("marketing_runs", schemas.LEDGER_LANES), ("marketing_scripts", schemas.RUN_LANES)):
        m = _re_d1.search(rf"CONSTRAINT {table}_lane_valid CHECK \(\(lane = ANY \(ARRAY\[([^\]]*)\]", snapshot)
        assert m and set(_re_d1.findall(r"'([a-z_]+)'::text", m.group(1))) == set(lanes), table
    # The claim key leads with (run_date, lane): 210's own, or 215's UNIQUE (run_date, lane, replacement) once the
    # re-dump carries it (tests/test_marketing_replacement_sql.py pins which one, and that never both).
    assert _re_d1.search(r"ONLY public\.marketing_runs\s+ADD CONSTRAINT \w+ UNIQUE \(run_date, lane(?:, replacement)?\);",
                         snapshot)
    assert not _re_d1.search(r"ONLY public\.marketing_runs\s+ADD CONSTRAINT \w+ UNIQUE \(run_date\);", snapshot)


# ── Drop 2 D2: content classes, the setting, server-owned keys, WorkerScript ───────────────


def test_content_class_constants():
    assert schemas.CONTENT_CLASSES == ("A", "C", "F")
    assert schemas.NEWS_CLASSES == ("C", "F")
    assert set(schemas.NEWS_CLASSES) < set(schemas.CONTENT_CLASSES) and "A" not in schemas.NEWS_CLASSES
    assert schemas.TEMPLATE_AUTHORSHIP == "template"
    assert schemas.VIDEO_LAYOUT_PER_LINE == "per_line"


@pytest.mark.parametrize("raw, expected, logs_error", [
    (" a , c ", {"A", "C"}, False),
    ("C,F", {"A", "C", "F"}, False),
    ("A,X", {"A"}, True),
    ("f", {"A", "F"}, False),
    ("c,C, c ,f,F", {"A", "C", "F"}, False),
    (",, ,", {"A"}, False),
    ("A;C", {"A"}, True),                 # one unknown token "A;C" — never half-parsed
    ("B,C", {"A", "C"}, True),            # there is no class B, ever
    ("", {"A"}, False),
    (None, {"A"}, False),
    (1, {"A"}, True),
    (True, {"A"}, True),
    (["C", "F"], {"A"}, True),
])
def test_parse_content_classes_fails_closed_to_a(raw, expected, logs_error, caplog):
    import logging

    with caplog.at_level(logging.ERROR, logger=schemas.logger.name):
        got = schemas.parse_content_classes(raw)
    assert isinstance(got, frozenset) and got == expected
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR and r.name == schemas.logger.name]
    assert bool(errors) == logs_error, [r.getMessage() for r in errors]
    for r in errors:
        assert "MARKETING_CONTENT_CLASSES" in r.getMessage()


def test_parse_content_classes_never_echoes_an_unbounded_value(caplog):
    import logging

    with caplog.at_level(logging.ERROR, logger=schemas.logger.name):
        schemas.parse_content_classes(",".join(f"Z{i}{'q' * 500}" for i in range(50)))
    (rec,) = [r for r in caplog.records if r.name == schemas.logger.name]
    assert len(rec.getMessage()) < 400


def test_the_content_classes_setting_is_declared_with_a_lesson_only_default():
    from app.config import Settings, settings

    assert hasattr(settings, "MARKETING_CONTENT_CLASSES")
    assert Settings.model_fields["MARKETING_CONTENT_CLASSES"].default == "A"
    assert schemas.parse_content_classes(Settings.model_fields["MARKETING_CONTENT_CLASSES"].default) == {"A"}


@pytest.mark.parametrize("raw, expected, logs_error", [
    (" c , f ", "A,C,F", False),
    ("C,X", "A,C", True),
    ("", "A", False),
    ("f,F,a", "A,F", False),
    ("A", "A", False),
    ("nope", "A", True),
])
def test_the_setting_normalises_to_the_sorted_set_and_never_fails_the_deploy(monkeypatch, caplog, raw,
                                                                              expected, logs_error):
    import logging

    from app.config import Settings

    monkeypatch.setenv("MARKETING_CONTENT_CLASSES", raw)
    with caplog.at_level(logging.ERROR, logger="app.config"):
        got = Settings().MARKETING_CONTENT_CLASSES
    assert got == expected
    assert schemas.parse_content_classes(got) == set(expected.split(","))
    errors = [r for r in caplog.records if r.name == "app.config" and r.levelno >= logging.ERROR]
    assert bool(errors) == logs_error
    for r in errors:
        assert "MARKETING_CONTENT_CLASSES" in r.getMessage()


def test_a_non_string_setting_reads_as_a(caplog):
    import logging

    from app.config import Settings

    with caplog.at_level(logging.ERROR, logger="app.config"):
        assert Settings(MARKETING_CONTENT_CLASSES=1).MARKETING_CONTENT_CLASSES == "A"
    assert any("MARKETING_CONTENT_CLASSES" in r.getMessage() for r in caplog.records if r.name == "app.config")


def test_the_config_literal_equals_content_classes():
    """config.py imports no app module, so its validator carries an inline copy of CONTENT_CLASSES.
    Read by AST (the literal itself) and by behaviour (every class survives the validator)."""
    import ast

    from app.config import Settings

    src = (_Path_d1(__file__).resolve().parents[1] / "app" / "config.py").read_text()
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "_content_classes_fail_closed")
    literals = [ast.literal_eval(a.value) for a in ast.walk(fn)
                if isinstance(a, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "known" for t in a.targets)]
    assert literals == [schemas.CONTENT_CLASSES]
    assert Settings(MARKETING_CONTENT_CLASSES=",".join(schemas.CONTENT_CLASSES)).MARKETING_CONTENT_CLASSES \
        == ",".join(sorted(schemas.CONTENT_CLASSES))


@pytest.mark.asyncio
async def test_a_worker_patch_can_never_write_the_days_series(svc, caplog):
    """D2: `series` / `series_trail` are mirrored by the server from the script's fact sheet; a
    worker PATCH carrying them is stripped (logged WARNING) and every other key lands."""
    import logging

    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    rid = row["id"]
    planted = {"series": "ceo_buys", "series_trail": [{"series": "ceo_buys", "outcome": "chosen"}], "note": "kept"}
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        await svc.update_run(rid, stage="selected", metadata=planted, worker=True, claim=_holder(svc, rid))
    meta = _run_meta(svc, rid)
    assert "series" not in meta and "series_trail" not in meta and meta["note"] == "kept"
    assert any("server-owned metadata" in r.getMessage() and "series" in r.getMessage() for r in caplog.records)


_D2_WORKER_FIELDS = {
    "content_class": "C",
    "authorship": "template",
    "series": "ceo_buys",
    "video_layout": "per_line",
    "opening_card": {"kicker": "FILED LAST WEEK · FORM 4", "logos": ["GME"], "figure": "$74.4M",
                     "headline": "GameStop's CEO disclosed buying GameStop stock"},
    "image_spec": {"layout": "spotlight", "version": 1, "kicker": "FORM 4", "footer": "f",
                   "header": {"logo": "GME", "name": "GameStop"}, "figure": "$74.4M", "headline": "h",
                   "lines": ["one", "two"]},
    "logos": [{"key": "GME", "name": "GameStop", "url": None, "sha256": None, "bytes": None,
               "width": None, "height": None},
              {"key": "AAPL", "name": "Apple", "url": "https://x.supabase.co/storage/v1/object/public/"
               "marketing-media/logos/" + "a" * 32 + ".png", "sha256": "a" * 64, "bytes": 1234,
               "width": 200, "height": 200}],
}


def test_the_kick_response_round_trip_keeps_every_new_worker_script_field():
    """D2: Pydantic DROPS undeclared keys from ScriptKickResponse, so a worker field missing from
    WorkerScript never reaches the worker. Every drop-2 field survives a dict and a JSON round trip,
    beside the drop-1 ones."""
    script = {"hook": "h", "video_script": ["a", "b", "c", "d"], "cards": [{"title": "t", "body": "b"}] * 4,
              "carousel_slides": [], "disclaimer_card": "d", "outlets": ["x"],
              "post_formats": {"x": "image"}, "image_post": {"title": "t", "paragraphs": ["p", "q"]},
              "image_footer": "Educational only", **_D2_WORKER_FIELDS}
    body = {"status": "accepted", "source_ref": "news:ceo_buys:2026-11-09", "template_id": "ceo_buys",
            "script": script}
    once = schemas.ScriptKickResponse.model_validate(body)
    for key, value in _D2_WORKER_FIELDS.items():
        assert getattr(once.script, key) == value, key
    dumped = once.model_dump()["script"]
    assert {k: dumped[k] for k in _D2_WORKER_FIELDS} == _D2_WORKER_FIELDS
    again = schemas.ScriptKickResponse.model_validate_json(once.model_dump_json())
    assert again.model_dump() == once.model_dump()
    assert set(_D2_WORKER_FIELDS) <= set(schemas.WorkerScript.model_fields)


def test_a_lesson_script_without_the_new_fields_keeps_their_absent_defaults():
    minimal = {"hook": "h", "video_script": ["a"], "cards": [], "carousel_slides": [], "disclaimer_card": "d"}
    got = schemas.WorkerScript.model_validate(minimal)
    assert (got.content_class, got.authorship, got.series, got.video_layout, got.opening_card,
            got.image_spec, got.logos) == (None, None, None, None, None, None, [])
    # A mutable default is never shared between two scripts.
    got.logos.append({"key": "X"})
    assert schemas.WorkerScript.model_validate(minimal).logos == []


# ══ Drop 2 (D13): the worker-only error codes ═══════════════════════════════════════════════════════
#
# /list-error-codes, by hand: every MARKETING_* ErrorCode is emitted only to the media worker (or never
# leaves the web process) — iOS never reaches those routes, so none has an AppError branch BY DESIGN.
# The list below is that set, pinned: a new marketing code must be added here deliberately (and to the
# command's "no iOS branch by design" list), and none may grow a dead iOS branch.

WORKER_ONLY_ERROR_CODES = (
    "MARKETING_NOT_FOUND", "MARKETING_ASSET_MISSING", "MARKETING_LEDGER_ERROR", "MARKETING_SCRIPT_NOT_READY",
    "MARKETING_RUN_NOT_HELD", "MARKETING_REQUEST_INVALID", "MARKETING_JUDGE_NOT_ENFORCED",
    "MARKETING_TEMPLATE_REFUSED", "MARKETING_REVIEW_BOT_UNAVAILABLE", "MARKETING_PUBLISHER_UNAVAILABLE",
)


def test_the_marketing_error_codes_are_exactly_the_worker_only_list_and_none_is_mapped_on_ios():
    from pathlib import Path

    from app.api.error_response import _DEFAULT_STATUS, _USER_MESSAGES, ErrorCode

    marketing = sorted(c.value for c in ErrorCode if c.value.startswith("MARKETING_"))
    assert marketing == sorted(WORKER_ONLY_ERROR_CODES)
    for value in WORKER_ONLY_ERROR_CODES:
        code = ErrorCode(value)
        assert code in _USER_MESSAGES and code in _DEFAULT_STATUS
    assert _DEFAULT_STATUS[ErrorCode.MARKETING_TEMPLATE_REFUSED] == 409          # deterministic: never retried
    swift = Path(__file__).resolve().parents[2] / "frontend/ios/ios/Core/Utilities/AppError.swift"
    src = re.sub(r"//[^\n]*", "", swift.read_text(encoding="utf-8"))           # comments may name a code
    assert [v for v in WORKER_ONLY_ERROR_CODES if f'"{v}"' in src] == []


# ── Batch 1 (2026-10-15): the first comment and the image-fallback notes on each post ─────────
#
# create_posts decides both from the accepted output and the switch read NOW (never the worker):
# `metadata.first_comment` = the code-owned store line on each listed platform's post while the
# output's store state is live ("Download …", news-v26 slice 4, 2026-12-03) / preorder ("Search …"); `metadata.image_fallback` = the reason code on each TEXT post
# of a platform the output's `image_fallback` names. Neither ever gates a post.

import logging  # noqa: E402

from app.services.marketing import post_copy  # noqa: E402

_EVERY_OUTLET = ("x", "bluesky", "facebook", "linkedin", "threads", "tiktok", "youtube", "instagram")
_VIDEO_OUTLETS = ("tiktok", "youtube", "instagram")
_MISSING = object()


def _script_output(svc, run_id: str) -> Dict[str, Any]:
    return next(r for r in svc.fake.tables[mrs.SCRIPTS].rows if r["run_id"] == run_id)["output"]


async def _comment_run(svc, store_state: Any, *, day: date = date(2026, 9, 17)):
    """A run whose accepted (pre-drop-1) script carries copy for every outlet and the given store state
    (`_MISSING` = an output written before the store state existed), with one ready video: the specs
    record every outlet once."""
    row, _ = await svc.claim_run(day, worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    rid = row["id"]
    await _accept_script(svc, rid, list(_EVERY_OUTLET))
    if store_state is not _MISSING:
        _script_output(svc, rid)["store_state"] = store_state
    video = await _ready_asset(svc, rid)
    specs = [{"platform": p, "format": "video", "asset_ids": [video["id"]]} if p in _VIDEO_OUTLETS
             else {"platform": p, "format": "text"} for p in _EVERY_OUTLET]
    return rid, specs


def _notes(posts: List[Dict[str, Any]], key: str) -> Dict[str, Any]:
    return {p["platform"]: p["metadata"].get(key) for p in posts}


@pytest.mark.parametrize("listed", ["", "youtube,tiktok", "facebook,instagram,linkedin,threads,tiktok,youtube"])
@pytest.mark.parametrize("state, on_the_store", [
    ("live", True), ("preorder", True), ("prelaunch", False), (None, False), ("LIVE", False), ("available", False),
    (_MISSING, False),
])
@pytest.mark.asyncio
async def test_the_first_comment_rides_only_on_listed_platforms_while_the_app_is_on_the_store(
        svc, monkeypatch, listed, state, on_the_store):
    monkeypatch.setattr(mrs.settings, "MARKETING_FIRST_COMMENT_PLATFORMS", listed)
    rid, specs = await _comment_run(svc, state)
    posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    got = _notes(posts, schemas.POST_METADATA_FIRST_COMMENT)
    want = {p for p in listed.split(",") if p} if on_the_store else set()
    assert {p for p, text in got.items() if text is not None} == want
    # news-v26 slice 4 (owner 2026-12-03: "change the YouTube description and first comment too"): the LIVE comment
    # is the end card's live line, the pre-order comment keeps "Search …"; one constant each, never a third text.
    want_text = {"live": "Download Caydex on the App Store.", "preorder": "Search Caydex on the App Store."}.get(state)
    assert want_text is None or want_text == post_copy.store_line(state)
    assert all(text == want_text for text in got.values() if text)
    assert got["x"] is None and got["bluesky"] is None          # never: a billed post / a tappable caption
    assert len(posts) == len(_EVERY_OUTLET)                    # a note never costs a post


@pytest.mark.asyncio
async def test_x_and_bluesky_never_get_a_first_comment_even_from_a_raw_setting(svc, monkeypatch, caplog):
    """A value set on the live settings object skips the Settings validator: create_posts re-validates it
    (ERROR) and still never stamps X or Bluesky."""
    monkeypatch.setattr(mrs.settings, "MARKETING_FIRST_COMMENT_PLATFORMS", " X , bluesky,YouTube,pinterest")
    rid, specs = await _comment_run(svc, "live")
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    got = _notes(posts, schemas.POST_METADATA_FIRST_COMMENT)
    assert {p for p, t in got.items() if t} == {"youtube"}
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("refused" in m and "bluesky" in m and "x" in m for m in errors), errors
    assert any("pinterest" in m for m in errors), errors


@pytest.mark.asyncio
async def test_a_prelaunch_day_with_comment_platforms_listed_says_why_none_rides(svc, monkeypatch, caplog):
    monkeypatch.setattr(mrs.settings, "MARKETING_FIRST_COMMENT_PLATFORMS", "youtube")
    rid, specs = await _comment_run(svc, "prelaunch")
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert not any(p["metadata"].get(schemas.POST_METADATA_FIRST_COMMENT) for p in posts)
    assert any("no first comment for youtube" in r.getMessage() and "'prelaunch'" in r.getMessage()
               for r in caplog.records)


@pytest.mark.asyncio
async def test_a_recorded_post_keeps_its_notes_when_the_switch_changes(svc, monkeypatch):
    """Re-creating an existing pair returns the existing row untouched: a note is decided once, at the
    first INSERT — a later switch flip neither adds one nor takes one away."""
    monkeypatch.setattr(mrs.settings, "MARKETING_FIRST_COMMENT_PLATFORMS", "")
    rid, specs = await _comment_run(svc, "live")
    first = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    before = copy.deepcopy(svc.fake.tables[mrs.POSTS].rows)
    monkeypatch.setattr(mrs.settings, "MARKETING_FIRST_COMMENT_PLATFORMS", "youtube,tiktok")
    again = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert [p["id"] for p in again] == [p["id"] for p in first]
    assert svc.fake.tables[mrs.POSTS].rows == before
    assert not any(p["metadata"].get(schemas.POST_METADATA_FIRST_COMMENT) for p in again)


# ── news-v26 slice 4 (owner 2026-12-03: "change the YouTube description and first comment too"): compatibility ──
#
# A LIVE day's store line is "Download Caydex on the App Store." since this release, in the YouTube description (composed
# at WRITE time) and the first comment (stamped here, from the output's store state). What was accepted or recorded
# BEFORE the deploy says "Search …": a lesson's captions are copied verbatim (class A never recomposes), so it posts
# with its old description; a post row already recorded keeps its "Search …" comment, which the outlet still sends.

#: What a live YouTube description said after its body until slice 4 (news-v25 on production: its claim-free product
#: line, the search line, then news-v25's narrated long disclaimer).
_PRE_SLICE4_YOUTUBE_TAIL = (
    "Caydex: AI research on public companies. Search Caydex on the App Store.\n\n"
    "Caydex · Educational, impersonal information — not investment advice, not a recommendation, not an offer. "
    "Investing involves risk, including loss of principal. Script and narration generated with AI. Sep 17, 2026.")


def _upload_post_creds(monkeypatch) -> None:
    from app.services.marketing import outlet_upload_post as oup

    for name, value in (("MARKETING_UPLOAD_POST_API_KEY", "test-key"), ("MARKETING_UPLOAD_POST_USER", "caydex"),
                        ("MARKETING_INSTAGRAM_TRIAL_MODE", "off")):
        monkeypatch.setattr(oup.settings, name, value)


@pytest.mark.asyncio
async def test_news_v26_slice4_a_lesson_accepted_before_the_deploy_posts_verbatim_with_the_live_comment(svc,
                                                                                                    monkeypatch):
    """A lesson accepted on a live day before the deploy (its YouTube description still ends in "Search …" and
    news-v25's disclaimer): create_posts records it — no 409, no 500 — with that caption byte for byte (class A
    captions are server-authored at write time and only copied here), and stamps the first comment it decides NOW
    from the output's store state: the live line, "Download …". The outlet then sends exactly both."""
    from app.services.marketing import outlet_upload_post as oup

    monkeypatch.setattr(mrs.settings, "MARKETING_FIRST_COMMENT_PLATFORMS", "youtube,tiktok")
    rid, specs = await _comment_run(svc, "live")
    old = f"Three habits that compound.\n\n#moneybasics #investing #financialliteracy\n\n{_PRE_SLICE4_YOUTUBE_TAIL}"
    assert post_copy.DOWNLOAD_LINE not in old and old.count(post_copy.SEARCH_LINE) == 1
    _script_output(svc, rid)["posts"]["youtube"]["caption"] = old
    posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert len(posts) == len(_EVERY_OUTLET)
    yt = next(p for p in posts if p["platform"] == "youtube")
    assert yt["status"] == "pending_review" and yt["caption"] == old            # never recomposed, never refused
    comments = _notes(posts, schemas.POST_METADATA_FIRST_COMMENT)
    assert comments["youtube"] == comments["tiktok"] == post_copy.DOWNLOAD_LINE
    assert {p for p, t in comments.items() if t} == {"youtube", "tiktok"}
    _upload_post_creds(monkeypatch)
    fields = oup.platform_fields("youtube", yt)
    assert fields["youtube_description"] == old and fields["youtube_first_comment"] == post_copy.DOWNLOAD_LINE


@pytest.mark.asyncio
async def test_news_v26_slice4_a_post_recorded_with_the_old_comment_keeps_it_and_it_still_sends(svc, monkeypatch):
    """A post row recorded before the deploy carries "Search …" as its first comment. Re-creating the pair after the
    deploy returns that row untouched (a note is decided once, at the first INSERT), and every send-time reader —
    the outlet's field builder and the review message's rule, which is the outlet's — still sends / names it."""
    from app.services.marketing import outlet_upload_post as oup
    from app.services.marketing import review_service

    monkeypatch.setattr(mrs.settings, "MARKETING_FIRST_COMMENT_PLATFORMS", "youtube,tiktok")
    rid, specs = await _comment_run(svc, "live")
    await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    for row in svc.fake.tables[mrs.POSTS].rows:            # as the pre-deploy server stamped them
        if row["metadata"].get(schemas.POST_METADATA_FIRST_COMMENT):
            row["metadata"][schemas.POST_METADATA_FIRST_COMMENT] = post_copy.SEARCH_LINE
    before = copy.deepcopy(svc.fake.tables[mrs.POSTS].rows)
    again = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert svc.fake.tables[mrs.POSTS].rows == before
    old = {p["platform"]: p for p in again if p["metadata"].get(schemas.POST_METADATA_FIRST_COMMENT)}
    assert set(old) == {"youtube", "tiktok"}
    _upload_post_creds(monkeypatch)
    for platform, post in old.items():
        assert post["metadata"][schemas.POST_METADATA_FIRST_COMMENT] == post_copy.SEARCH_LINE
        assert oup.first_comment_of(platform, post) == post_copy.SEARCH_LINE
        assert oup.platform_fields(platform, post)[f"{platform}_first_comment"] == post_copy.SEARCH_LINE
        assert review_service._gets_first_comment(post) is True


@pytest.mark.asyncio
async def test_the_recorded_log_line_names_the_notes(svc, monkeypatch, caplog):
    monkeypatch.setattr(mrs.settings, "MARKETING_FIRST_COMMENT_PLATFORMS", "youtube,facebook")
    rid, specs = await _comment_run(svc, "live")
    _script_output(svc, rid)["image_fallback"] = {"reason": "image_dropped", "platforms": ["facebook", "threads"]}
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    (line,) = [r.getMessage() for r in caplog.records if "marketing posts recorded" in r.getMessage()]
    assert "first_comment=facebook,youtube" in line
    assert "image_fallback=facebook:image_dropped,threads:image_dropped" in line


# ── the image-fallback stamp ───────────────────────────────────────────────────────────────


async def _fallback_run(svc, formats: Dict[str, str], fallback: Any, *, day: date = date(2026, 9, 17)) -> str:
    row, _ = await svc.claim_run(day, worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    await _accept_image_script(svc, row["id"], formats, image_fallback=fallback)
    return row["id"]


@pytest.mark.parametrize("reason", sorted(schemas.IMAGE_FALLBACK_REASONS))
@pytest.mark.asyncio
async def test_each_fallback_reason_is_stamped_on_the_text_posts_it_names(svc, reason):
    formats = {"x": "text", "bluesky": "text", "facebook": "text", "linkedin": "text", "threads": "text",
               "tiktok": "video"}
    rid = await _fallback_run(svc, formats, {"reason": reason,
                                             "platforms": ["bluesky", "facebook", "linkedin", "threads"]})
    video = await _ready_asset(svc, rid)
    await _point_video(svc, rid, video["id"])
    specs = [{"platform": p, "format": f, **({"asset_ids": [video["id"]]} if f == "video" else {})}
             for p, f in formats.items()]
    posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert _notes(posts, schemas.POST_METADATA_IMAGE_FALLBACK) == {
        "x": None, "bluesky": reason, "facebook": reason, "linkedin": reason, "threads": reason, "tiktok": None}


@pytest.mark.asyncio
async def test_a_fallback_is_never_stamped_on_a_picture_post(svc):
    """A row that names a platform the run froze as an IMAGE (hand-edited or contradictory) cannot make
    that picture post say it fell back: only text posts are stamped."""
    formats = {"bluesky": "image", "threads": "text"}
    rid = await _fallback_run(svc, formats, {"reason": "threads_caption_long", "platforms": ["threads", "bluesky"]})
    image = await _post_image(svc, rid)
    posts = await svc.create_posts(rid, [{"platform": "bluesky", "format": "image", "asset_ids": [image["id"]]},
                                         {"platform": "threads", "format": "text"}], claim=_holder(svc, rid))
    assert _notes(posts, schemas.POST_METADATA_IMAGE_FALLBACK) == {"bluesky": None, "threads": "threads_caption_long"}


@pytest.mark.parametrize("bad", [
    "worker_capability",                                            # not an object
    {"reason": "the worker is old", "platforms": ["bluesky"]},      # a reason outside the closed set
    {"reason": None, "platforms": ["bluesky"]},
    {"reason": "image_dropped", "platforms": "bluesky"},            # platforms not a list
    {"reason": "image_dropped"},
    {"platforms": ["bluesky"]},
    ["image_dropped", ["bluesky"]],
])
@pytest.mark.asyncio
async def test_an_image_fallback_that_does_not_read_back_stamps_nothing_and_never_costs_a_post(svc, caplog, bad):
    rid = await _fallback_run(svc, {"bluesky": "text", "facebook": "text"}, bad)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, [{"platform": "bluesky", "format": "text"},
                                             {"platform": "facebook", "format": "text"}], claim=_holder(svc, rid))
    assert len(posts) == 2 and not any(p["metadata"].get(schemas.POST_METADATA_IMAGE_FALLBACK) for p in posts)
    assert any("image_fallback does not read back" in r.getMessage() and rid in r.getMessage()
               for r in caplog.records)


@pytest.mark.asyncio
async def test_unknown_platform_entries_of_an_image_fallback_are_dropped_the_rest_kept(svc, caplog):
    # tiktok posts only video and pinterest has no format here: neither could ever have posted the picture.
    rid = await _fallback_run(svc, {"bluesky": "text", "facebook": "text"},
                              {"reason": "image_dropped", "platforms": ["bluesky", "tiktok", "pinterest", 7, None]})
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, [{"platform": "bluesky", "format": "text"},
                                             {"platform": "facebook", "format": "text"}], claim=_holder(svc, rid))
    assert _notes(posts, schemas.POST_METADATA_IMAGE_FALLBACK) == {"bluesky": "image_dropped", "facebook": None}
    assert any("4 entr(ies)" in r.getMessage() and "could never post a picture" in r.getMessage()
               for r in caplog.records)


def test_only_a_picture_capable_platform_can_be_named_by_a_fallback():
    assert mrs._PICTURE_CAPABLE == {"facebook", "linkedin", "x", "threads", "bluesky"}
    assert set(schemas.IMAGE_PLATFORMS) | {"x"} == mrs._PICTURE_CAPABLE


@pytest.mark.parametrize("output, expected", [
    (None, None), ("text", None), ({}, None), ({"image_fallback": None}, None),
    ({"image_fallback": {"reason": "image_dropped", "platforms": []}}, ("image_dropped", frozenset())),
    ({"image_fallback": {"reason": "freeze_failed", "platforms": ["x", "threads", "threads"]}},
     ("freeze_failed", frozenset({"x", "threads"}))),
])
def test_image_fallback_of_reads_the_contract(output, expected, caplog):
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        assert mrs.image_fallback_of(output, run_id="r") == expected
    assert not caplog.records          # a duplicate entry is no error; nothing here is malformed


def test_image_fallback_of_drops_every_entry_that_could_never_post_a_picture(caplog):
    """The reader's own contract, pinned directly: in create_posts it is not observable today (every
    platform that takes a text post can also take a picture, and only text posts are stamped), so a
    future text-only outlet must not inherit a stamp from a hand-edited row. X stays: it can post one."""
    output = {"image_fallback": {"reason": "image_dropped",
                                 "platforms": ["bluesky", "tiktok", "pinterest", 7, None, "x", "youtube"]}}
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        assert mrs.image_fallback_of(output, run_id="run-9") == ("image_dropped", frozenset({"bluesky", "x"}))
    (line,) = [r.getMessage() for r in caplog.records]
    assert "run-9" in line and "5 entr(ies)" in line and "could never post a picture" in line


@pytest.mark.parametrize("state, commented", [("live", True), ("preorder", True), ("prelaunch", False)])
@pytest.mark.asyncio
async def test_a_template_day_carries_the_same_notes_as_a_lesson(svc, monkeypatch, state, commented):
    """Both notes are decided from the accepted output whatever its class: a Company Weekly TEMPLATE (class
    C — never judged; its gate is the switches and its re-check, stubbed here as passing) carries the store
    state it was composed with and, on a picture day that fell back, its `image_fallback` — so a news
    day's posts get the first comment and the stamp exactly as a lesson's do, and nothing else changes."""
    monkeypatch.setattr(mrs.settings, "MARKETING_CONTENT_CLASSES", "A,C,F")
    monkeypatch.setattr(mrs.settings, "MARKETING_NEWS_SERIES", "ceo_buys")
    monkeypatch.setattr(mrs.settings, "MARKETING_FIRST_COMMENT_PLATFORMS", "facebook,linkedin,youtube")
    monkeypatch.setattr(mrs.news_templates, "revalidate", lambda *_a, **_k: [])
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
    platforms = ("x", "bluesky", "facebook", "linkedin")
    await svc.insert_script({
        "run_id": row["id"], "status": "accepted", "template_id": "ceo_buys",
        "source_ref": "news:ceo_buys:2026-09-07", "fact_sheet": {},
        "output": {"posts": {p: _server_copy(p) for p in platforms}, "content_class": "C",
                   "authorship": "template", "series": "ceo_buys", "store_state": state,
                   "image_fallback": {"reason": "image_spec_invalid",
                                      "platforms": ["bluesky", "facebook", "linkedin"]}},
    })
    posts = await svc.create_posts(row["id"], [{"platform": p, "format": "text"} for p in platforms],
                                   claim=_holder(svc, row["id"]))
    assert sorted(p["platform"] for p in posts) == sorted(platforms)
    assert all(p["metadata"]["content_class"] == "C" and p["metadata"]["authorship"] == "template"
               and p["status"] == "pending_review" for p in posts)          # never auto-approved, as before
    comments = _notes(posts, schemas.POST_METADATA_FIRST_COMMENT)
    assert {p for p, text in comments.items() if text} == ({"facebook", "linkedin"} if commented else set())
    assert _notes(posts, schemas.POST_METADATA_IMAGE_FALLBACK) == {
        "x": None, "bluesky": "image_spec_invalid", "facebook": "image_spec_invalid", "linkedin": "image_spec_invalid"}


# ── MARKETING_FIRST_COMMENT_PLATFORMS: the setting and its reader ──────────────────────────


def test_the_first_comment_setting_is_declared_off_by_default():
    from app.config import Settings, settings

    assert hasattr(settings, "MARKETING_FIRST_COMMENT_PLATFORMS")
    assert Settings.model_fields["MARKETING_FIRST_COMMENT_PLATFORMS"].default == ""
    assert mrs.parse_first_comment_platforms("") == frozenset()
    assert not {"x", "bluesky"} & set(schemas.FIRST_COMMENT_PLATFORMS)


def test_the_config_literal_equals_the_first_comment_platforms():
    """config.py imports no app module, so its validator carries an inline copy of FIRST_COMMENT_PLATFORMS.
    Read by AST (the literal itself) and by behaviour (every platform survives the validator)."""
    import ast

    from app.config import Settings

    src = (_Path_d1(__file__).resolve().parents[1] / "app" / "config.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "_first_comment_platforms_fail_closed")
    literals = [ast.literal_eval(a.value) for a in ast.walk(fn)
                if isinstance(a, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "known" for t in a.targets)]
    assert literals == [schemas.FIRST_COMMENT_PLATFORMS]
    every = ",".join(schemas.FIRST_COMMENT_PLATFORMS)
    assert Settings(MARKETING_FIRST_COMMENT_PLATFORMS=every).MARKETING_FIRST_COMMENT_PLATFORMS == \
        ",".join(sorted(schemas.FIRST_COMMENT_PLATFORMS))


@pytest.mark.parametrize("raw, expected, error_words", [
    (" TikTok , youtube ", "tiktok,youtube", None),
    ("youtube,youtube", "youtube", None),
    ("", "", None),
    (" , ", "", None),
    ("x,youtube", "youtube", "refused"),
    ("bluesky", "", "refused"),
    ("X,Bluesky", "", "refused"),
    ("pinterest,threads", "threads", "unknown"),
    ("youtube;tiktok", "", "unknown"),            # one unknown token — never half-parsed
])
def test_the_first_comment_setting_normalises_and_never_fails_the_deploy(monkeypatch, caplog, raw, expected,
                                                                        error_words):
    from app.config import Settings

    monkeypatch.setenv("MARKETING_FIRST_COMMENT_PLATFORMS", raw)
    with caplog.at_level(logging.ERROR, logger="app.config"):
        got = Settings().MARKETING_FIRST_COMMENT_PLATFORMS
    assert got == expected
    errors = [r.getMessage() for r in caplog.records if r.name == "app.config" and r.levelno >= logging.ERROR]
    assert bool(errors) == (error_words is not None), errors
    assert all("MARKETING_FIRST_COMMENT_PLATFORMS" in m for m in errors)
    if error_words:
        assert any(error_words in m for m in errors), errors
    assert mrs.parse_first_comment_platforms(got) == frozenset(t for t in got.split(",") if t)


@pytest.mark.parametrize("value", [None, 1, ["youtube"]])
def test_a_non_string_first_comment_setting_is_no_platform(caplog, value):
    from app.config import Settings

    with caplog.at_level(logging.ERROR, logger="app.config"):
        assert Settings(MARKETING_FIRST_COMMENT_PLATFORMS=value).MARKETING_FIRST_COMMENT_PLATFORMS == ""
    assert any("MARKETING_FIRST_COMMENT_PLATFORMS" in r.getMessage() for r in caplog.records
               if r.name == "app.config")


@pytest.mark.parametrize("raw, expected, logs", [
    ("youtube,TikTok", frozenset({"youtube", "tiktok"}), False),
    ("", frozenset(), False),
    ("x", frozenset(), True),
    ("bluesky,linkedin", frozenset({"linkedin"}), True),
    ("mastodon", frozenset(), True),
    (None, frozenset(), True),
    (3, frozenset(), True),
    (["youtube"], frozenset(), True),
])
def test_parse_first_comment_platforms_re_validates_a_raw_value(raw, expected, logs, caplog):
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        assert mrs.parse_first_comment_platforms(raw) == expected
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert bool(errors) == logs
    assert all("MARKETING_FIRST_COMMENT_PLATFORMS" in r.getMessage() for r in errors)


# ══ Batch 2 (2026-10-19, "first seconds"): the video features on the server's allow-list ═══════════
#
# The run's FROZEN `video_features` (written once by script_service, read here with the SCRIPT's own
# class) widen what a video may declare — never what it must: a LESSON with `hook_card` may also draw its
# accepted hook, a TEMPLATE with `data_card` may also draw the day's post image (its image_spec's strings,
# logo names and footer; never the alt text). Without the feature frozen those strings are a 422 like any
# other. VIDEO_BRAND_TEXT became a superset (the legacy CTA stays allowed for older workers / rollbacks).

from app.services.marketing import template_onscreen  # noqa: E402
from app.services.marketing import news_templates  # noqa: E402

#: Every accepted template a registration test seeds was composed by THIS code (final review 2026-11-20: a picture or
#: video of a template another TEMPLATE_VERSION composed is refused 409 before any on-screen check).
_TPL_VERSION = news_templates.TEMPLATE_VERSION

_B2_HOOK = "Why do small habits beat big plans?"
#: news-v23 (restyle 2026-11-19): a template picture's footer is its family's one short line
_B2_FOOTER = "Not investment advice · Source: SEC Form 4 · filed Nov 13, 2026"
_B2_LOGOS = [{"key": "GME", "name": "GameStop", "url": None, "sha256": None, "bytes": None, "width": None,
              "height": None}]
_B2_SPEC = {"layout": "spotlight", "version": 1, "kicker": "FORM 4 · LAST WEEK", "footer": _B2_FOOTER,
            "header": {"logo": "GME", "name": "GameStop", "chip": "GME"}, "figure": "$74.4M",
            "headline": "Disclosed buying by its CEO", "lines": ["One filing in the week", "Held directly"]}
_B2_OPENING = {"kicker": "FILED LAST WEEK · FORM 4", "logos": ["GME"], "figure": "$74.4M",
               "headline": "GameStop's CEO disclosed buying GameStop stock"}
_B2_TPL_CARD = {"title": "What was filed", "body": "One Form 4 in the week."}
_B2_TPL_DISCLAIMER = "Built by a fixed template from public data. Caydex · Nov 13, 2026"
#: The template's ALT text (its `image_post`): never drawn, by the post image or by a data card.
_B2_ALT = {"title": "A chief executive disclosed a purchase", "paragraphs": ["One filing.", "Held directly."]}
#: Strings only the post image (so only a data card) draws — none is a card, the opening card or brand text. Since
#: news-v23 (restyle 2026-11-19) the picture's short footer is not among them: every template video card may draw it
#: (the restyle tests at the end of this file).
_B2_IMAGE_ONLY = ["FORM 4 · LAST WEEK", "GME", "Disclosed buying by its CEO", "One filing in the week",
                  "Held directly"]


def test_batch_2_constants_are_pinned():
    # news-v26 (owner decisions 2026-11-28) appended the 13F build-up (templates) and the short end card (both kinds)
    # 2026-12-05 (§12.28) appended the entrance and the sfx, both kinds, for a video_v4 holder; then (§12.29) the
    # series badge, both kinds, for a video_v5 holder; 2026-12-06 the animated Money Map, templates only (a Money Map
    # video), for a video_v6 holder
    # 2026-12-10 the walker, both kinds, for a safe_zone_v1 holder
    assert schemas.VIDEO_FEATURES == ("hook_card", "data_card", "push_in", "build_up", "short_end", "entrance", "sfx",
                                      "series_badge", "mm_animated", "walker")
    assert schemas.LESSON_VIDEO_FEATURES == ("hook_card", "push_in", "short_end", "entrance", "sfx", "series_badge",
                                             "walker")
    assert schemas.TEMPLATE_VIDEO_FEATURES == ("data_card", "push_in", "build_up", "short_end", "entrance", "sfx",
                                               "series_badge", "mm_animated", "walker")
    assert schemas.VIDEO_V3_FEATURES == ("build_up", "short_end")
    assert schemas.VIDEO_V4_FEATURES == ("entrance", "sfx")
    assert schemas.VIDEO_V5_FEATURES == ("series_badge",)
    assert schemas.VIDEO_V6_FEATURES == ("mm_animated",)
    assert schemas.SERIES_BADGE_KEYS == ("id", "text")
    # news-v27 (owner 2026-12-04): the Money Map builds up too — its BARS frames, drawn by a build_up_bars worker
    assert schemas.BUILD_UP_LIST_SERIES == ("thirteen_f", "thirteen_f_spotlight")
    assert schemas.BUILD_UP_BARS_SERIES == ("money_map",)
    # news-v29 (owner 2026-12-08): and the ROSTER lists — Congress Count and the Form 4 series
    assert schemas.BUILD_UP_ROSTER_SERIES == ("congress_count", "ceo_buys", "insider_buys", "insider_spotlight")
    assert schemas.BUILD_UP_SERIES == ("thirteen_f", "thirteen_f_spotlight", "money_map", "congress_count", "ceo_buys",
                                       "insider_buys", "insider_spotlight", "theme_explainer")
    assert (schemas.BUILD_UP_KEY, schemas.END_CARD_KEY) == ("video_build_up", "end_card")
    assert (schemas.ASSET_METADATA_BUILD_UP, schemas.ASSET_METADATA_BUILD_UP_FALLBACK, schemas.ASSET_METADATA_END_LINE) \
        == ("build_up", "build_up_fallback", "end_line")
    assert schemas.BUILD_UP_FALLBACK_REASONS == ("missing_glyphs", "no_fit")
    assert set(schemas.LESSON_VIDEO_FEATURES) | set(schemas.TEMPLATE_VIDEO_FEATURES) == set(schemas.VIDEO_FEATURES)
    assert schemas.VIDEO_FEATURES_KEY == "video_features"
    # The superset: the wordmark, the legacy CTA an older worker draws, owner decision 6's search line — and (news-v26,
    # owner 2026-12-03, "for the last screen. change "Search" to "Download". change for all") the Download CTA, APPENDED
    assert schemas.VIDEO_BRAND_TEXT == ("Caydex", "caydexinvest.com", "Search Caydex on the App Store",
                                        "Download Caydex on the App Store")
    assert schemas.VIDEO_LEGACY_CTA == "caydexinvest.com" and schemas.VIDEO_LEGACY_CTA in schemas.VIDEO_BRAND_TEXT
    # The pre-order end card says exactly the pre-order store line, minus its full stop — the two never drift.
    assert schemas.VIDEO_END_CARD_CTA + "." == post_copy.SEARCH_LINE == post_copy.store_line(post_copy.STORE_PREORDER)
    assert schemas.VIDEO_END_CARD_CTA in schemas.VIDEO_BRAND_TEXT
    # …and the Download CTA exactly the live end card's spoken line, minus its full stop (what is drawn is what is said)
    assert schemas.VIDEO_DOWNLOAD_CTA == "Download Caydex on the App Store"
    assert schemas.VIDEO_DOWNLOAD_CTA + "." == post_copy.END_CARD_VOICE[post_copy.STORE_LIVE]
    assert schemas.VIDEO_STORE_CTAS == (schemas.VIDEO_END_CARD_CTA, schemas.VIDEO_DOWNLOAD_CTA)
    # news-v26 slice 4 (owner 2026-12-03: "change the YouTube description and first comment too"): the YouTube
    # description's / first comment's LIVE store line is the live screen's line too — ONE constant — and the
    # pre-order store line keeps "Search"
    assert schemas.VIDEO_DOWNLOAD_CTA + "." == post_copy.DOWNLOAD_LINE == post_copy.store_line(post_copy.STORE_LIVE)
    assert post_copy.SEARCH_LINE == "Search Caydex on the App Store."
    assert all(t not in schemas.VIDEO_BRAND_TEXT for t in schemas.VIDEO_FEATURES)


@pytest.mark.asyncio
async def test_batch_2_adds_the_video_v2_capability_and_a_claim_records_it(svc):
    """The Batch 2 worker declares `video_v2`; the server knows it (a claim keeps it, never a WARNING) and
    records it like any capability — and a re-claim by a pre-Batch-2 image removes it."""
    assert schemas.WORKER_CAPABILITY_VIDEO_V2 == "video_v2"
    # append-only: 2026-11-15 added `layout_feature` (the spotlight series' `feature` picture) LAST, and 2026-11-16
    # `post_art` (workstream C, the per-post art) after it, then `look_v23` (the restyle) and `theme_angles` (news-v23
    # phase 3, the weekly theme post's angles), then `video_v3` (news-v26: the 13F build-up and the short end card),
    # then `build_up_bars` (news-v27: the Money Map build-up), then `video_v4` (2026-12-05: the entrance and the sfx),
    # then `video_v5` (2026-12-05: the series badge), then `video_v6` (2026-12-06: the animated Money Map), then
    # `build_up_lists` (2026-12-08: the Congress / Form 4 build-up), then `safe_zone_v1` (2026-12-10, news-v30)
    assert schemas.WORKER_CAPABILITIES == ("post_image", "news_templates", "layouts_2b", "video_v2", "layout_feature",
                                           "post_art", "look_v23", "theme_angles", "video_v3", "build_up_bars",
                                           "video_v4", "video_v5", "video_v6", "build_up_lists", "safe_zone_v1",
                                           "lesson_v2")
    assert schemas.WORKER_CAPABILITY_BUILD_UP_BARS == "build_up_bars"
    assert schemas.WORKER_CAPABILITY_VIDEO_V3 == "video_v3"
    req = schemas.RunClaimRequest.model_validate({**_CLAIM_BASE, "capabilities": list(schemas.WORKER_CAPABILITIES)})
    assert req.capabilities == sorted(schemas.WORKER_CAPABILITIES)
    day = date(2026, 9, 17)
    row, reason = await svc.claim_run(day, worker_version="b2", dry_run=True, now=NOW, claim_nonce=_n(),
                                      capabilities=tuple(schemas.WORKER_CAPABILITIES))
    assert reason == CLAIMED and "video_v2" in mrs.run_worker_capabilities(row)
    await svc.update_run(row["id"], status="failed", last_error="boom", finished=True)
    re2, _ = await svc.claim_run(day, worker_version="drop2b", dry_run=True, now=NOW, claim_nonce=_n(),
                                 capabilities=("post_image", "news_templates", "layouts_2b"))
    assert mrs.run_worker_capabilities(re2) == {"post_image", "news_templates", "layouts_2b"}


async def _b2_lesson_run(svc, features: Any = _MISSING, *, hook: Any = _B2_HOOK, store_state: Any = "live",
                         day: date = date(2026, 9, 17)) -> str:
    """A held run whose accepted LESSON script (class A) carries `hook`, the store state and — unless
    `_MISSING` — the frozen `video_features`."""
    row, _ = await svc.claim_run(day, worker_version="b2", dry_run=True, now=NOW, claim_nonce=_n())
    rid = row["id"]
    await _accept_script(svc, rid, ["tiktok"])
    out = _script_output(svc, rid)
    out.update({"hook": hook, "store_state": store_state})
    if features is not _MISSING:
        out[schemas.VIDEO_FEATURES_KEY] = features
    return rid


async def _register_video(svc, rid: str, drawn: List[str]) -> Dict[str, Any]:
    meta = _video_metadata(svc, rid)
    meta["onscreen_text"] = list(drawn)
    asset, _ = await svc.register_asset(rid, kind="video", ext="mp4", sha256=SHA, size_bytes=1, metadata=meta,
                                        claim=_holder(svc, rid))
    return asset


def _lesson_drawn(*extra: str, cta: str = schemas.VIDEO_END_CARD_CTA) -> List[str]:
    return [*extra, _CARD["title"], _CARD["body"], _DISCLAIMER_CARD, cta]


@pytest.mark.parametrize("features", [_MISSING, [], ["hook_card", "push_in"]], ids=["pre_batch_2", "none", "on"])
@pytest.mark.parametrize("cta", [schemas.VIDEO_LEGACY_CTA, schemas.VIDEO_END_CARD_CTA, schemas.VIDEO_DOWNLOAD_CTA,
                                 "both", "all"])
@pytest.mark.asyncio
async def test_either_end_card_cta_is_accepted_whatever_the_features(svc, cta, features):
    """No deploy order can 422 the end card: an older worker (legacy CTA), a Batch 2 worker (the search
    line) and a news-v26 worker on a live day (the Download CTA, owner 2026-12-03) all register, with or without
    features — and a worker drawing several is still inside the list."""
    rid = await _b2_lesson_run(svc, features)
    if cta == "both":
        drawn = _lesson_drawn(cta=schemas.VIDEO_LEGACY_CTA) + [schemas.VIDEO_END_CARD_CTA]
    elif cta == "all":
        drawn = _lesson_drawn(cta=schemas.VIDEO_LEGACY_CTA) + list(schemas.VIDEO_STORE_CTAS)
    else:
        drawn = _lesson_drawn(cta=cta)
    asset = await _register_video(svc, rid, drawn)
    assert asset["kind"] == "video" and asset["status"] == "pending_upload"


@pytest.mark.parametrize("features, allowed", [
    (_MISSING, False),                  # a script accepted before Batch 2: today's allow-list exactly
    ([], False),
    (["push_in"], False),               # the push-in draws no string
    (["hook_card"], True),
    (["hook_card", "push_in"], True),
])
@pytest.mark.asyncio
async def test_a_lesson_video_may_draw_its_hook_only_when_hook_card_is_frozen(svc, features, allowed):
    rid = await _b2_lesson_run(svc, features)
    drawn = _lesson_drawn(_B2_HOOK)
    if allowed:
        await _register_video(svc, rid, drawn)
    else:
        with pytest.raises(MarketingRequestInvalid, match="not the accepted script") as info:
            await _register_video(svc, rid, drawn)
        assert "hook card" not in str(info.value)
        assert not [a for a in svc.fake.tables[mrs.ASSETS].rows if a["kind"] == "video"]


@pytest.mark.asyncio
async def test_a_hook_card_is_allowed_never_required_and_only_the_hook_verbatim(svc):
    rid = await _b2_lesson_run(svc, ["hook_card", "push_in"])
    await _register_video(svc, rid, _lesson_drawn())           # the worker fell back: no hook card drawn
    rid2 = await _b2_lesson_run(svc, ["hook_card"], day=date(2026, 9, 18))
    for variant in (_B2_HOOK.upper(), _B2_HOOK.rstrip("?"), f"{_B2_HOOK} Buy now"):
        with pytest.raises(MarketingRequestInvalid, match="its hook card"):     # the 422 names what was allowed
            await _register_video(svc, rid2, _lesson_drawn(variant))


@pytest.mark.parametrize("bad", [
    "hook_card",                          # a string, not a list
    {"hook_card": True},
    ["hook_card", "hook_card"],           # a duplicate
    ["hook_card", 7],
    ["hook_card", None],
    ["hook_card", "carousel"],            # outside VIDEO_FEATURES
    ["data_card"],                        # a TEMPLATE feature on a lesson (a hand-edited row)
    ["hook_card", "data_card"],
])
@pytest.mark.asyncio
async def test_video_features_that_do_not_read_back_allow_nothing_extra(svc, caplog, bad):
    """Never half-trusted: one bad entry and the whole list reads as none (ERROR) — today's video."""
    import logging

    rid = await _b2_lesson_run(svc, bad)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(MarketingRequestInvalid, match="not the accepted script"):
            await _register_video(svc, rid, _lesson_drawn(_B2_HOOK))
    assert any("video_features do not read back for a lesson" in r.getMessage() and rid in r.getMessage()
               for r in caplog.records)
    await _register_video(svc, rid, _lesson_drawn())                # today's video still registers


@pytest.mark.parametrize("hook", [" Padded hook ", "Two\nlines", "x" * (schemas.ONSCREEN_TEXT_MAX_CHARS + 1),
                                  "See https://caydexinvest.com now"])
@pytest.mark.asyncio
async def test_a_frozen_hook_card_with_an_undrawable_hook_allows_nothing(svc, caplog, hook):
    """The freeze never stores such a row (`hook_card_text`); a hand-edited one allows no hook — ERROR."""
    import logging

    rid = await _b2_lesson_run(svc, ["hook_card"], hook=hook)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(MarketingRequestInvalid, match="not the accepted script"):
            await _register_video(svc, rid, _lesson_drawn(hook))
    assert any("hook_card is frozen, but the accepted hook is not one drawable string" in r.getMessage()
               for r in caplog.records)


async def _b2_template_run(svc, features: Any = _MISSING, *, tamper=None, store_state: Any = "live",
                           day: date = date(2026, 9, 17), capabilities: Tuple[str, ...] = ()) -> str:
    """A held run whose accepted script is a Company Weekly TEMPLATE (class C: ceo_buys) — opening card,
    one text card, the post image (`image_spec` + footer + its logo), the alt text — with its formats frozen
    and, unless `_MISSING`, the frozen `video_features`. Seeded directly: the on-screen check reads no
    fact sheet (the template's own re-check is create_posts', tested in test_marketing_template_flow).
    `capabilities`: what its holder declares on the claim (none by default, as before)."""
    row, _ = await svc.claim_run(day, worker_version="b2", dry_run=True, now=NOW, claim_nonce=_n(),
                                 capabilities=capabilities)
    rid = row["id"]
    output = {"posts": {p: _server_copy(p) for p in ("tiktok", "x")}, "content_class": "C",
              "authorship": "template", "template_version": _TPL_VERSION, "series": "ceo_buys",
              "video_layout": "per_line",
              "hook": "One chief executive disclosed a purchase last week.", "cards": [dict(_B2_TPL_CARD)],
              "disclaimer_card": _B2_TPL_DISCLAIMER, "opening_card": copy.deepcopy(_B2_OPENING),
              "image_spec": copy.deepcopy(_B2_SPEC), "image_footer": _B2_FOOTER, "logos": copy.deepcopy(_B2_LOGOS),
              "image_post": copy.deepcopy(_B2_ALT), "post_formats": {"tiktok": "video", "x": "text"},
              "store_state": store_state}
    if features is not _MISSING:
        output[schemas.VIDEO_FEATURES_KEY] = features
    if tamper is not None:
        tamper(output)
    _, ours = await svc.insert_script({"run_id": rid, "status": "accepted", "source_ref": "news:ceo_buys:2026-11-09",
                                       "template_id": "ceo_buys", "generation_id": str(uuid.uuid4()),
                                       "output": output})
    assert ours
    return rid


def _template_drawn(*extra: str) -> List[str]:
    opening = template_onscreen.opening_strings(_B2_OPENING, _B2_LOGOS)
    return [*opening, _B2_TPL_CARD["title"], _B2_TPL_CARD["body"], *extra, _B2_TPL_DISCLAIMER,
            schemas.VIDEO_END_CARD_CTA]



def test_the_template_fixture_validates_and_its_image_only_strings_are_the_data_cards():
    assert template_onscreen.validate_image_spec(_B2_SPEC, template_onscreen.logo_keys(_B2_LOGOS),
                                                 footer=_B2_FOOTER) is None
    assert template_onscreen.validate_opening_card(_B2_OPENING, template_onscreen.logo_keys(_B2_LOGOS)) is None
    image = template_onscreen.image_strings(_B2_SPEC, _B2_LOGOS)
    assert set(_B2_IMAGE_ONLY) <= set(image) and image[-1] == _B2_FOOTER and _B2_FOOTER not in _B2_IMAGE_ONLY
    others = set(_template_drawn()) | {_B2_TPL_CARD["title"], _B2_TPL_CARD["body"]}
    assert not set(_B2_IMAGE_ONLY) & others                  # each one is drawn ONLY by the picture


@pytest.mark.parametrize("features, allowed", [
    (_MISSING, False), ([], False), (["push_in"], False), (["data_card"], True), (["data_card", "push_in"], True),
])
@pytest.mark.asyncio
async def test_a_template_video_may_draw_its_post_image_only_when_data_card_is_frozen(svc, features, allowed):
    rid = await _b2_template_run(svc, features)
    for one in _B2_IMAGE_ONLY:
        drawn = _template_drawn(one)
        if allowed:
            await _register_video(svc, rid, drawn)
        else:
            with pytest.raises(MarketingRequestInvalid, match="its opening card or the end card"):
                await _register_video(svc, rid, drawn)
    if allowed:      # the whole picture at once, as the worker declares it
        await _register_video(svc, rid, _template_drawn(*template_onscreen.image_strings(_B2_SPEC, _B2_LOGOS)))


@pytest.mark.asyncio
async def test_a_data_card_is_allowed_never_required_and_never_draws_the_alt_text(svc):
    rid = await _b2_template_run(svc, ["data_card", "push_in"])
    await _register_video(svc, rid, _template_drawn())              # the worker kept its text card
    for alt in (_B2_ALT["title"], *_B2_ALT["paragraphs"]):
        with pytest.raises(MarketingRequestInvalid, match="its data card"):
            await _register_video(svc, rid, _template_drawn(*_B2_IMAGE_ONLY, alt))


@pytest.mark.asyncio
async def test_a_data_card_never_stands_in_for_the_opening_card(svc):
    """The opening card's kicker and headline stay REQUIRED: a template video that draws its picture instead
    (or a lesson-shaped one) is refused exactly as before."""
    rid = await _b2_template_run(svc, ["data_card"])
    no_opening = [_B2_TPL_CARD["title"], _B2_TPL_CARD["body"], *_B2_IMAGE_ONLY, _B2_TPL_DISCLAIMER]
    with pytest.raises(MarketingRequestInvalid, match="does not draw its opening card"):
        await _register_video(svc, rid, no_opening)


@pytest.mark.parametrize("tamper", [
    lambda o: o["image_spec"].__setitem__("footer", "Another footer · Caydex"),     # not the output's footer
    lambda o: o.pop("post_formats"),                     # a failed freeze: the read-back sends no footer
    lambda o: o.__setitem__("post_formats", {"x": "carousel"}),                     # formats that do not read back
    lambda o: o.pop("image_footer"),
    lambda o: o["image_spec"].__setitem__("layout", "table"),
    lambda o: o.__setitem__("logos", []),                # the spec names a logo the run does not carry
], ids=["footer_mismatch", "no_formats", "bad_formats", "no_footer", "bad_layout", "no_logos"])
@pytest.mark.asyncio
async def test_a_frozen_data_card_whose_picture_cannot_be_drawn_allows_nothing(svc, caplog, tamper):
    import logging

    rid = await _b2_template_run(svc, ["data_card"], tamper=tamper)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(MarketingRequestInvalid):      # "not the accepted script…" (no_logos: the opening card)
            await _register_video(svc, rid, _template_drawn("Held directly"))
    assert any("data_card is frozen, but the accepted template's post image cannot be drawn" in r.getMessage()
               and rid in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("features", [["hook_card"], ["hook_card", "push_in"], ["data_card", "hook_card"]])
@pytest.mark.asyncio
async def test_a_hook_card_on_a_template_reads_as_no_feature(svc, caplog, features):
    """A template opens on its code-owned opening card: a hook card there is a hand-edited row — the whole
    list reads as none (ERROR), so neither its hook nor its picture is allowed."""
    import logging

    rid = await _b2_template_run(svc, features)
    hook = _script_output(svc, rid)["hook"]
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        for extra in (hook, "Held directly"):
            with pytest.raises(MarketingRequestInvalid, match="not the accepted script"):
                await _register_video(svc, rid, _template_drawn(extra))
    assert any("do not read back for a template" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("state, warned", [("live", False), ("preorder", False), ("prelaunch", True),
                                           (None, True), ("LIVE", True)])
@pytest.mark.asyncio
async def test_the_app_store_end_card_on_an_output_not_on_the_store_is_allowed_but_logged(svc, caplog, state,
                                                                                          warned):
    """Owner decision 6: the search line shows only while the app is on the store. The read-back names the
    end card (`end_card_cta`); a worker that draws the App Store one anyway still registers (no deploy-order
    422) — with a WARNING that says why it should not have."""
    import logging

    rid = await _b2_lesson_run(svc, [], store_state=state)
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        await _register_video(svc, rid, _lesson_drawn())
    hits = [r.getMessage() for r in caplog.records if "draws the App Store end card" in r.getMessage()]
    assert bool(hits) == warned and all(rid in m for m in hits)
    caplog.clear()
    rid2 = await _b2_lesson_run(svc, [], store_state=state, day=date(2026, 9, 18))
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        await _register_video(svc, rid2, _lesson_drawn(cta=schemas.VIDEO_LEGACY_CTA))
    assert not [r for r in caplog.records if "draws the App Store end card" in r.getMessage()]


@pytest.mark.parametrize("state, warned", [("live", None), ("preorder", "web names it only on a live day"),
                                           ("prelaunch", "draws the App Store end card"),
                                           (None, "draws the App Store end card"),
                                           ("LIVE", "draws the App Store end card")])
@pytest.mark.asyncio
async def test_news_v26_the_download_cta_registers_in_every_state_and_off_a_live_day_is_logged(svc, caplog, state,
                                                                                            warned):
    """Owner 2026-12-03 ("change "Search" to "Download""): the web names the Download CTA only on a LIVE day (and only
    to a video_v3 holder). A worker that draws it on another day still registers (VIDEO_BRAND_TEXT: no deploy-order
    422) — with ONE WARNING naming why: prelaunch / unknown (no App Store CTA at all, the existing warning, now naming
    the CTA) or pre-order (a pre-order cannot be downloaded). On a live day: no warning."""
    import logging

    rid = await _b2_lesson_run(svc, [], store_state=state)
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        asset = await _register_video(svc, rid, _lesson_drawn(cta=schemas.VIDEO_DOWNLOAD_CTA))
    assert asset["kind"] == "video" and asset["status"] == "pending_upload"
    hits = [r.getMessage() for r in caplog.records if r.name == mrs.logger.name and "end_card_cta" in r.getMessage()]
    if warned is None:
        assert hits == []
    else:
        assert len(hits) == 1 and warned in hits[0] and rid in hits[0] and schemas.VIDEO_DOWNLOAD_CTA in hits[0]
    # the Search CTA in pre-order is today's read-back: never warned
    caplog.clear()
    rid2 = await _b2_lesson_run(svc, [], store_state=state, day=date(2026, 9, 18))
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        await _register_video(svc, rid2, _lesson_drawn(cta=schemas.VIDEO_END_CARD_CTA))
    hits = [r.getMessage() for r in caplog.records if r.name == mrs.logger.name and "end_card_cta" in r.getMessage()]
    assert bool(hits) == (warned not in (None, "web names it only on a live day"))


# ── the pure readers the read-back and the check share ─────────────────────────────────────


@pytest.mark.parametrize("output, template, expected", [
    (None, False, ()), ("x", False, ()), ({}, False, ()), ({"video_features": None}, True, ()),
    ({"video_features": []}, False, ()),
    ({"video_features": ["push_in", "hook_card"]}, False, ("hook_card", "push_in")),     # sorted
    ({"video_features": ["push_in", "data_card"]}, True, ("data_card", "push_in")),
    ({"video_features": ["push_in"]}, True, ("push_in",)),
    ({"video_features": ["hook_card"]}, True, ()),                                       # the other kind
    ({"video_features": ["data_card"]}, False, ()),
    ({"video_features": ["push_in", "push_in"]}, False, ()),
    ({"video_features": "push_in"}, False, ()),
    ({"video_features": ["Push_In"]}, False, ()),                                        # exact names only
    ({"video_features": ["push_in", {"hook_card": 1}]}, False, ()),                      # unhashable: no raise
    ({"video_features": [["push_in"]]}, True, ()),
    ({"video_features": {"push_in": True}}, True, ()),
])
def test_frozen_video_features_reads_the_contract(output, template, expected):
    assert mrs.frozen_video_features(output, template=template) == expected


def test_data_card_strings_is_the_post_images_allow_list_or_none():
    output = {"authorship": "template", "image_footer": _B2_FOOTER, "image_spec": copy.deepcopy(_B2_SPEC),
              "logos": copy.deepcopy(_B2_LOGOS), "post_formats": {"tiktok": "video"}}
    assert mrs.data_card_strings(output) == template_onscreen.image_strings(_B2_SPEC, _B2_LOGOS)
    assert mrs.data_card_strings(output)[-1] == _B2_FOOTER
    for bad in (None, "x", {}, {**output, "post_formats": None}, {**output, "post_formats": "video"},
                {**output, "image_footer": "  "}, {**output, "image_footer": 3}, {**output, "image_spec": None},
                {**output, "logos": [{"key": "GME", "name": ""}]}):
        assert mrs.data_card_strings(bad) is None


@pytest.mark.parametrize("hook, expected", [
    ("A calm idea.", "A calm idea."), ("", None), ("   ", None), (" padded", None), ("two\nlines", None),
    (None, None), (7, None), ("x" * schemas.ONSCREEN_TEXT_MAX_CHARS, "x" * schemas.ONSCREEN_TEXT_MAX_CHARS),
    ("x" * (schemas.ONSCREEN_TEXT_MAX_CHARS + 1), None), ("Read www.example.com", None),
])
def test_hook_card_text_is_the_hook_verbatim_or_none(hook, expected):
    assert mrs.hook_card_text({"hook": hook}) == expected
    assert mrs.hook_card_text(None) is None


def test_the_kick_response_round_trip_keeps_the_batch_2_fields():
    """Pydantic DROPS undeclared keys: both Batch 2 fields are declared on WorkerScript, survive a dict and a
    JSON round trip, and default to "absent" (an older service shape still validates)."""
    script = {"hook": "h", "video_script": ["a"], "cards": [], "carousel_slides": [], "disclaimer_card": "d",
              "video_features": ["hook_card", "push_in"], "end_card_cta": schemas.VIDEO_END_CARD_CTA,
              "data_card_slot": 1}
    body = {"status": "accepted", "source_ref": "money_moves:x", "template_id": "checklist", "script": script}
    once = schemas.ScriptKickResponse.model_validate(body)
    assert once.script.video_features == ["hook_card", "push_in"]
    assert once.script.end_card_cta == schemas.VIDEO_END_CARD_CTA
    assert once.script.data_card_slot == 1
    again = schemas.ScriptKickResponse.model_validate_json(once.model_dump_json())
    assert again.model_dump() == once.model_dump()
    minimal = schemas.WorkerScript.model_validate({k: script[k] for k in ("hook", "video_script", "cards",
                                                                          "carousel_slides", "disclaimer_card")})
    assert minimal.video_features == [] and minimal.end_card_cta is None and minimal.data_card_slot is None
    minimal.video_features.append("push_in")
    assert schemas.WorkerScript.model_validate({"hook": "h", "video_script": [], "cards": [], "carousel_slides": [],
                                                "disclaimer_card": "d"}).video_features == []
    # the serialised body always CARRIES both keys (the worker's "this web knows the new end card" signal)
    dumped = schemas.ScriptKickResponse.model_validate({**body, "script": {
        k: script[k] for k in ("hook", "video_script", "cards", "carousel_slides", "disclaimer_card")}}).model_dump()
    assert "video_features" in dumped["script"] and "end_card_cta" in dumped["script"]
    assert "data_card_slot" in dumped["script"] and dumped["script"]["data_card_slot"] is None


# ══ Batch 2 fix round (2026-10-20): a hook card must stand alone; the posts say which features ran ═════
#
# B2-COMPL-1: the writer scans the hook with the first narration line as the field a reader meets next, so a
# closing claim that line debunks passes ("Index funds are risk-free." → "Not always. …"). A hook card draws
# the hook ALONE — card 0, its captions hidden, the platforms' pinned 500 ms cover — so `hook_card_text` (the
# ONE predicate of the freeze, the read-back and the on-screen check) refuses a hook whose compliance leans
# on that line: a code the hook draws alone but not beside line 0 (same default scan arguments both sides).
# B2-METRICS-ATTRIBUTION: create_posts stamps the run's frozen video features on each VIDEO post.

from app.services.marketing import compliance  # noqa: E402

#: (hook, a first narration line that debunks it, the codes the hook draws alone): each passes beside its line.
_LEANING_HOOKS = [
    ("Index funds are risk-free.", "Not always. Every fund can lose value.", {"banned_phrase"}),
    ("Diversified portfolios can't lose.", "That's a myth, and every crash has shown why.",
     {"banned_phrase", "promissory"}),
    ("The market always recovers.", "Not always. Some markets took decades to come back.", {"promissory"}),
    ("Stocks always beat bonds.", "Not always. Bonds have won whole decades.", {"promissory"}),
]


@pytest.mark.parametrize("hook, line0, codes", _LEANING_HOOKS, ids=[h for h, _l, _c in _LEANING_HOOKS])
def test_a_hook_that_passes_only_beside_its_first_line_is_no_hook_card(hook, line0, codes):
    # the case itself: compliant beside its debunk (what the writer accepted), not on its own
    assert compliance.scan_text("hook", hook, next_text=line0) == []
    assert {v.code for v in compliance.scan_text("hook", hook)} == codes
    output = {"hook": hook, "video_script": [line0, "A second line of the script."]}
    problem = mrs.hook_card_problem(output)
    assert problem == f"passes the compliance checks only beside its first narration line ({', '.join(sorted(codes))})"
    assert mrs.hook_card_text(output) is None
    assert hook not in problem and line0 not in problem          # codes only, never the model's text


#: RR-B2F-1 (2026-10-20): Journey hooks (the writer scans a Journey item with strict_instruments=False) that pass only
#: beside their line 0 — while a strict-only row of the SAME code ("reward(s) … investors", class_b_forward) fires
#: on BOTH default scans. Compared as code sets the two sides cancelled and the hook card froze: the video opened on
#: the reported forecast, uncorrected, during the hook and on the platforms' pinned cover.
_SAME_CODE_LEANING = [
    ("Markets reward patient investors. Pundits say a recession is coming.",
     "Nobody knows, and Mr. Market changes his mind daily."),
    ("Does the market reward investors? Pundits say a recession is coming.",
     "Nobody knows, and Mr. Market changes his mind daily."),
    ("Patience rewards investors. Some say stocks will rise next year.", "Nobody knows."),
]


@pytest.mark.parametrize("hook, line0", _SAME_CODE_LEANING, ids=["reward_recession", "question_recession",
                                                                  "patience_rise"])
def test_a_same_code_hit_on_both_scans_no_longer_hides_a_leaning_one(hook, line0):
    """Mutation-checked (2026-10-20): comparing code sets again turns every row red."""
    # what the writer accepted: clean beside line 0 under the Journey arguments, a forecast alone
    assert compliance.scan_text("hook", hook, strict_instruments=False, next_text=line0) == []
    assert {v.code for v in compliance.scan_text("hook", hook, strict_instruments=False)} == {"class_b_forward"}
    # the default scans: class_b_forward on BOTH sides (the strict-only reward row) — the code SETS cancel …
    alone = {v.code for v in compliance.scan_text("hook", hook)}
    beside = {v.code for v in compliance.scan_text("hook", hook, next_text=line0)}
    assert "class_b_forward" in alone & beside and alone <= beside
    # … the hits do not: the forecast is drawn alone only
    output = {"hook": hook, "video_script": [line0, "A second line of the script."]}
    assert mrs.hook_card_problem(output) == ("passes the compliance checks only beside its first narration line "
                                             "(class_b_forward)")
    assert mrs.hook_card_text(output) is None


@pytest.mark.parametrize("hook, line0", [
    # a strict-only row fires on BOTH scans (person_named here) and cancels: the hook card stays
    ("Who is Mr. Market and what does he want?", "Mr. Market is a moody business partner."),
    ("Does the market always recover?", "Not always."),          # a question only asks, alone and beside
    ("Why do small habits beat big plans?", "Small habits add up over years."),
    ("Index funds are risk-free.", ""),                          # no first line: nothing to lean on
], ids=["mr_market", "question_then_debunk", "plain", "no_first_line"])
def test_a_hook_that_stands_alone_keeps_its_hook_card(hook, line0):
    output = {"hook": hook, "video_script": [line0, "A second line."]}
    assert mrs.hook_card_problem(output) is None and mrs.hook_card_text(output) == hook
    if hook.startswith("Who is"):
        alone = {v.code for v in compliance.scan_text("hook", hook)}
        assert "person_named" in alone and alone == {v.code for v in compliance.scan_text("hook", hook,
                                                                                            next_text=line0)}


@pytest.mark.parametrize("script", [None, [], "Not always.", [7, "Not always."], {"0": "Not always."}],
                         ids=["absent", "empty", "a_string", "first_not_a_string", "a_dict"])
def test_without_a_readable_first_line_the_hook_is_read_alone_on_both_sides(script):
    """No line 0 to lean on: both scans read the hook alone, so only drawability decides (an accepted lesson
    always has its script — the writer refuses one without)."""
    output = {"hook": "Why do small habits beat big plans?"}
    if script is not None:
        output["video_script"] = script
    assert mrs.hook_card_text(output) == output["hook"]


def _real_hook_pairs() -> List[tuple]:
    """Every real hook with the narration line that followed it: the 40 writer packages of the judge fixture
    and the hooks of the 2026-09-24 real-draft corpus (each with the next corpus row of its item when that is a
    script line — the corpus keeps fields in reading order)."""
    from pathlib import Path

    data = Path(__file__).resolve().parent / "data"
    pairs: List[tuple] = []
    for package in json.loads((data / "marketing_judge_packages_2026_09_26.json").read_text("utf-8"))["packages"]:
        fields = dict((k, v) for k, v in package["fields"])
        if "hook" in fields:
            pairs.append((package["id"], fields["hook"], fields.get("video_script[0]", "")))
    honest = json.loads((data / "marketing_real_drafts_2026_09_24.json").read_text("utf-8"))["honest"]
    for i, (item, field, text, *_rest) in enumerate(honest):
        if field == "hook":
            nxt = honest[i + 1] if i + 1 < len(honest) else None
            line0 = nxt[2] if nxt and nxt[0] == item and nxt[1] == "video_script" else ""
            pairs.append((f"draft:{item}#{i}", text, line0))
    return pairs


def test_every_real_hook_and_its_first_line_keeps_its_hook_card():
    """No over-block: every real hook the writer produced (76: 40 packages + 36 corpus hooks) keeps its hook
    card beside its own first line — the rule refuses only a hook whose compliance leans on that line."""
    pairs = _real_hook_pairs()
    assert len(pairs) >= 70 and sum(1 for _i, _h, line0 in pairs if line0) >= 70
    refused = [(name, mrs.hook_card_problem({"hook": hook, "video_script": [line0]}))
               for name, hook, line0 in pairs if mrs.hook_card_text({"hook": hook, "video_script": [line0]}) != hook]
    assert refused == []


@pytest.mark.parametrize("hook, line0, codes", _LEANING_HOOKS[:3], ids=[h for h, _l, _c in _LEANING_HOOKS[:3]])
@pytest.mark.asyncio
async def test_the_on_screen_check_refuses_a_leaning_hook_even_with_hook_card_frozen(svc, caplog, hook, line0, codes):
    """A row frozen before the check (or hand-edited) keeps `hook_card` in its features: the hook is still not
    allowed on screen (422), the ERROR names why — and today's video, without the hook card, registers."""
    import logging

    rid = await _b2_lesson_run(svc, ["hook_card", "push_in"], hook=hook)
    _script_output(svc, rid)["video_script"] = [line0, "A second line of the script."]
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(MarketingRequestInvalid, match="not the accepted script"):
            await _register_video(svc, rid, _lesson_drawn(hook))
    assert any("hook_card is frozen, but the accepted hook passes the compliance checks only beside its first "
               "narration line" in r.getMessage() and rid in r.getMessage() for r in caplog.records)
    await _register_video(svc, rid, _lesson_drawn())


# ── the video_features note on each video post (B2-METRICS-ATTRIBUTION) ────────────────────────


async def _features_run(svc, features: Any, *, day: date = date(2026, 9, 17)):
    """`_comment_run` (every outlet; video on TikTok, YouTube and Instagram) with the given stored
    `video_features` (`_MISSING` = an output written before Batch 2)."""
    rid, specs = await _comment_run(svc, "live", day=day)
    if features is not _MISSING:
        _script_output(svc, rid)[schemas.VIDEO_FEATURES_KEY] = features
    return rid, specs


@pytest.mark.parametrize("stored, note", [
    (["hook_card", "push_in"], ["hook_card", "push_in"]),
    (["push_in", "hook_card"], ["hook_card", "push_in"]),            # the note is sorted
    (["push_in"], ["push_in"]),
])
@pytest.mark.asyncio
async def test_each_video_post_carries_the_runs_frozen_video_features(svc, stored, note):
    rid, specs = await _features_run(svc, stored)
    posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    got = _notes(posts, schemas.POST_METADATA_VIDEO_FEATURES)
    assert {p: v for p, v in got.items() if v is not None} == {p: note for p in _VIDEO_OUTLETS}
    assert all(schemas.POST_METADATA_VIDEO_FEATURES not in p["metadata"] for p in posts if p["format"] != "video")
    assert len(posts) == len(_EVERY_OUTLET)                    # a note never costs a post
    assert schemas.POST_METADATA_VIDEO_FEATURES == "video_features"


@pytest.mark.parametrize("stored", [_MISSING, None, []], ids=["pre_batch_2", "null", "empty"])
@pytest.mark.asyncio
async def test_no_frozen_feature_stamps_nothing_and_the_rows_keep_their_old_shape(svc, stored):
    rid, specs = await _features_run(svc, stored)
    posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    baseline, base_specs = await _features_run(svc, _MISSING, day=date(2026, 9, 18))
    before = await svc.create_posts(baseline, base_specs, claim=_holder(svc, baseline))
    assert {p["platform"]: sorted(p["metadata"]) for p in posts} == {p["platform"]: sorted(p["metadata"])
                                                                     for p in before}
    assert all(schemas.POST_METADATA_VIDEO_FEATURES not in p["metadata"] for p in posts)


@pytest.mark.parametrize("test_id, note", [("", None), ("nope", None), ("opening_1", {"id": "opening_1", "arm": "today"})])
@pytest.mark.asyncio
async def test_only_the_video_posts_carry_the_running_tests_label(svc, monkeypatch, test_id, note):
    monkeypatch.setattr(mrs.settings, "MARKETING_POST_TEST", test_id)
    rid, specs = await _features_run(svc, _MISSING)
    posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert len(posts) == len(_EVERY_OUTLET)
    for p in posts:
        assert p["metadata"].get(schemas.POST_METADATA_TEST) == (note if p["format"] == "video" else None)
        assert (schemas.POST_METADATA_TEST in p["metadata"]) == (p["format"] == "video" and note is not None)


@pytest.mark.parametrize("stored", [["hook_card", "hook_card"], "push_in", ["data_card"], [7], {"push_in": True},
                                    ["hook_card", "carousel"]])
@pytest.mark.asyncio
async def test_a_stored_feature_list_that_does_not_read_back_stamps_nothing_and_warns(svc, caplog, stored):
    import logging

    rid, specs = await _features_run(svc, stored)
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert len(posts) == len(_EVERY_OUTLET)                    # never a gate
    assert all(schemas.POST_METADATA_VIDEO_FEATURES not in p["metadata"] for p in posts)
    assert any(r.levelno == logging.WARNING and "no video_features note on its video posts" in r.getMessage()
               and rid in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_the_recorded_log_line_names_the_video_posts_with_the_note(svc, caplog):
    import logging

    rid, specs = await _features_run(svc, ["hook_card", "push_in"])
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    (line,) = [r.getMessage() for r in caplog.records if "marketing posts recorded" in r.getMessage()]
    assert "video_features=instagram,tiktok,youtube" in line


@pytest.mark.parametrize("output, template, note", [
    (None, False, None), ("x", False, None), ({}, False, None), ({"video_features": None}, True, None),
    ({"video_features": []}, True, None),
    ({"video_features": ["push_in", "hook_card"]}, False, ["hook_card", "push_in"]),
    ({"video_features": ["data_card", "push_in"]}, True, ["data_card", "push_in"]),
    ({"video_features": ["data_card"]}, False, None),                 # the other kind: no note (warned)
    ({"video_features": ["hook_card"]}, True, None),
])
def test_video_features_note_reads_the_frozen_list_or_nothing(output, template, note):
    got = mrs.video_features_note(output, template=template, run_id="r")
    assert got == note and (got is None or isinstance(got, list))


# ══ Batch 3 (2026-10-20, contract): the EXTRA formats, their helpers and their switch ═══════════════════════
#
# Owner decision 2 (2026-10-15): Facebook and LinkedIn (and Threads, behind its own token) post the day's video
# as a SECOND post beside their picture/text post. The extras live in their own map: POST_FORMATS_BY_PLATFORM
# stays the PRIMARY one-post map every reader keeps (its pin above, `test_the_five_text_platforms_may_take_…`,
# stays untouched), and the web switch MARKETING_VIDEO_EXTRA_PLATFORMS picks which platforms get one — x and
# bluesky refused.


def test_batch3_the_extra_format_map_is_facebook_linkedin_threads_video():
    from app.services.marketing import news_templates

    assert schemas.EXTRA_POST_FORMATS_BY_PLATFORM == {
        "facebook": ("video",), "linkedin": ("video",), "threads": ("video",)}
    assert schemas.EXTRA_VIDEO_PLATFORMS == ("facebook", "linkedin", "threads")       # the append order
    assert set(schemas.EXTRA_VIDEO_PLATFORMS) == set(schemas.EXTRA_POST_FORMATS_BY_PLATFORM)
    # never X (two formats), never Bluesky (deferred), never a platform whose PRIMARY post already is the video
    assert not {"x", "bluesky", "tiktok", "youtube", "instagram"} & set(schemas.EXTRA_POST_FORMATS_BY_PLATFORM)
    for platform, formats in schemas.EXTRA_POST_FORMATS_BY_PLATFORM.items():
        assert platform in schemas.POST_PLATFORMS and platform in schemas.POST_FORMATS_BY_PLATFORM
        for fmt in formats:
            assert fmt in schemas.POST_FORMATS and fmt in schemas.FROZEN_POST_FORMATS
            assert fmt in schemas.MEDIA_REQUIRED_FORMATS                 # an extra video is nothing without it
            assert fmt not in schemas.POST_FORMATS_BY_PLATFORM[platform]  # a SECOND post, never a primary one
    assert schemas.POST_FORMATS_BY_PLATFORM["facebook"] == schemas.POST_FORMATS_BY_PLATFORM["linkedin"] == (
        "text", "image")
    # the accepted-output keys: distinct from every key an output already carries, never compared by the
    # template re-check, never read back by the worker
    keys = {schemas.EXTRA_FORMATS_KEY, schemas.VIDEO_POSTS_KEY}
    assert keys == {"extra_post_formats", "video_posts"}
    assert not keys & {"posts", "post_formats", schemas.VIDEO_FEATURES_KEY, "image_post", "image_footer"}
    assert not keys & set(news_templates.COMPARED_FIELDS)
    assert not keys & set(schemas.WorkerScript.model_fields)
    assert schemas.THREADS_VIDEO_CAPTION_MAX_BYTES == 500


@pytest.mark.parametrize("platform, formats", [
    ("facebook", ("text", "image", "video")),
    ("linkedin", ("text", "image", "video")),
    ("threads", ("text", "image", "video")),
    ("x", ("text", "image")),
    ("bluesky", ("text", "image")),
    ("tiktok", ("video",)),
    ("youtube", ("video",)),
    ("instagram", ("video",)),
    ("pinterest", ()),                        # a ledger platform with no copy
    ("FACEBOOK", ()),
    ("", ()),
    (None, ()),
    (7, ()),
    (["facebook"], ()),                       # unhashable: never reaches a dict lookup
])
def test_batch3_recordable_formats_and_is_extra_format(platform, formats):
    assert schemas.recordable_formats(platform) == formats
    extras = [f for f in schemas.POST_FORMATS if schemas.is_extra_format(platform, f)]
    assert extras == (["video"] if platform in ("facebook", "linkedin", "threads") else [])
    assert set(extras) <= set(formats)
    for junk in (None, 7, "VIDEO", "Video", " video", "", ["video"], True):
        assert schemas.is_extra_format(platform, junk) is False
    # across the whole ledger vocabulary, exactly three pairs are extras
    pairs = {(p, f) for p in schemas.POST_PLATFORMS for f in schemas.POST_FORMATS if schemas.is_extra_format(p, f)}
    assert pairs == {("facebook", "video"), ("linkedin", "video"), ("threads", "video")}


def test_batch3_extra_platforms_setting_is_declared_with_an_empty_default():
    from app.config import Settings, settings

    assert hasattr(settings, "MARKETING_VIDEO_EXTRA_PLATFORMS")
    assert Settings.model_fields["MARKETING_VIDEO_EXTRA_PLATFORMS"].default == ""


def test_batch3_the_config_literal_equals_the_extra_video_platforms():
    """config.py imports no app module, so its validator carries an inline copy of EXTRA_VIDEO_PLATFORMS. Read by
    AST (the literal itself) and by behaviour (every platform survives the validator, together and alone)."""
    import ast

    from app.config import Settings

    src = (_Path_d1(__file__).resolve().parents[1] / "app" / "config.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "_video_extra_platforms_fail_closed")
    literals = [ast.literal_eval(a.value) for a in ast.walk(fn)
                if isinstance(a, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "known" for t in a.targets)]
    assert literals == [schemas.EXTRA_VIDEO_PLATFORMS]
    every = ",".join(schemas.EXTRA_VIDEO_PLATFORMS)
    assert Settings(MARKETING_VIDEO_EXTRA_PLATFORMS=every).MARKETING_VIDEO_EXTRA_PLATFORMS == \
        ",".join(sorted(schemas.EXTRA_VIDEO_PLATFORMS))
    for platform in schemas.EXTRA_VIDEO_PLATFORMS:
        assert Settings(MARKETING_VIDEO_EXTRA_PLATFORMS=platform).MARKETING_VIDEO_EXTRA_PLATFORMS == platform


@pytest.mark.parametrize("raw, expected, error_words", [
    (" LinkedIn , facebook ", "facebook,linkedin", None),
    ("threads,threads", "threads", None),
    ("threads,linkedin,facebook", "facebook,linkedin,threads", None),
    ("", "", None),
    (" , ", "", None),
    ("x,facebook", "facebook", "two formats"),
    ("X", "", "two formats"),
    ("bluesky", "", "not built"),
    ("BlueSky,linkedin", "linkedin", "not built"),
    ("tiktok", "", "unknown"),
    ("instagram,youtube", "", "unknown"),          # their PRIMARY post is the video already
    ("facebook;linkedin", "", "unknown"),          # one unknown token — never half-parsed
])
def test_batch3_extra_platforms_setting_normalises_and_never_fails_the_deploy(monkeypatch, caplog, raw, expected,
                                                                              error_words):
    from app.config import Settings

    monkeypatch.setenv("MARKETING_VIDEO_EXTRA_PLATFORMS", raw)
    with caplog.at_level(logging.ERROR, logger="app.config"):
        got = Settings().MARKETING_VIDEO_EXTRA_PLATFORMS
    assert got == expected
    errors = [r.getMessage() for r in caplog.records if r.name == "app.config" and r.levelno >= logging.ERROR
              and "MARKETING_VIDEO_EXTRA_PLATFORMS" in r.getMessage()]
    assert bool(errors) == (error_words is not None), errors
    if error_words:
        assert any(error_words in m for m in errors), errors
    assert {t for t in got.split(",") if t} <= set(schemas.EXTRA_VIDEO_PLATFORMS)


@pytest.mark.parametrize("value", [None, 1, ["facebook"], {"facebook": True}])
def test_batch3_a_non_string_extra_platforms_setting_is_no_platform(caplog, value):
    from app.config import Settings

    with caplog.at_level(logging.ERROR, logger="app.config"):
        assert Settings(MARKETING_VIDEO_EXTRA_PLATFORMS=value).MARKETING_VIDEO_EXTRA_PLATFORMS == ""
    assert any("MARKETING_VIDEO_EXTRA_PLATFORMS: not a string" in r.getMessage() for r in caplog.records
               if r.name == "app.config")


def test_batch3_the_new_settings_never_echo_an_unbounded_value(monkeypatch, caplog):
    """A pasted blob in any of the three Batch 3 variables is its fail-closed value, and every line it logs is
    bounded (each token cut to 24 characters, at most 10 tokens)."""
    from app.config import Settings

    blob = ",".join(f"z{i}{'q' * 500}" for i in range(50))
    names = ("MARKETING_VIDEO_EXTRA_PLATFORMS", "MARKETING_POST_WEEKDAYS", "MARKETING_INSTAGRAM_TRIAL_MODE")
    for name in names:
        monkeypatch.setenv(name, blob)
    with caplog.at_level(logging.WARNING, logger="app.config"):
        got = Settings()
    assert (got.MARKETING_VIDEO_EXTRA_PLATFORMS, got.MARKETING_POST_WEEKDAYS, got.MARKETING_INSTAGRAM_TRIAL_MODE) == (
        "", "mon,tue,thu,sat", "off")
    msgs = [r.getMessage() for r in caplog.records if r.name == "app.config" and r.getMessage().startswith(names)]
    assert {m.split(":", 1)[0] for m in msgs} == set(names)
    assert all(len(m) < 400 for m in msgs), [len(m) for m in msgs]


# ══ Batch 3 (2026-10-20): create_posts appends the frozen EXTRA video posts ══════════════════════════════════
#
# The accepted output freezes the extras at write time (`extra_post_formats` + `video_posts`); create_posts reads
# them back (`frozen_extra_formats`), re-derives every caption (`post_copy.extra_video_caption` of the platform's
# accepted caption), re-checks a template's, and appends a Facebook / LinkedIn / Threads post of the run's ONE
# verified video after every worker spec passed — always pending review, key `<run_date>:<platform>:video`. The
# worker never names one (a 422, as any pair outside the primary map); a broken extra is skipped, never refused;
# an output without the keys records exactly what it did, with the same reads.

from collections import Counter  # noqa: E402

_B3_DAY = date(2026, 9, 17)
_B3_BODIES = {
    "tiktok": "Three habits that quietly compound over a decade.",
    "youtube_title": "Three habits that compound",
    "youtube_description": "A short lesson on habits that compound over time.",
    "instagram": "Three habits that quietly compound.",
    "facebook": "Three habits that quietly compound over a decade.",
    "x": "Three habits that quietly compound.",
    "threads": "Three habits that quietly compound.",
    "bluesky": "Three habits that quietly compound.",
    "linkedin": "Three habits that quietly compound over a decade.",
}
#: A lesson day as drop 1 + Batch 1 freeze it: the three video platforms, two pictures, three text posts.
_B3_FORMATS = {"tiktok": "video", "youtube": "video", "instagram": "video", "facebook": "image", "bluesky": "image",
               "linkedin": "text", "threads": "text", "x": "text"}


def _b3_posts(platforms, *, run_date: date = _B3_DAY, store_state: str = "live",
              bodies: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """REAL compositions (`post_copy.compose`): the only captions an extra video caption re-derives from."""
    texts = dict(_B3_BODIES, **(bodies or {}))
    return {p: post_copy.compose(p, texts, category="blueprints", run_date=run_date,
                                 store_state=store_state).as_dict() for p in platforms}


def _b3_extras(posts: Dict[str, Any], platforms, *, run_date: date = _B3_DAY) -> Dict[str, Any]:
    """The keys `script_service.freeze_extra_formats` stores for `platforms` (the same derivation)."""
    return {schemas.EXTRA_FORMATS_KEY: {p: "video" for p in platforms},
            schemas.VIDEO_POSTS_KEY: {p: {"title": None, "caption": post_copy.extra_video_caption(
                p, posts[p]["caption"], run_date)} for p in platforms}}


async def _b3_run(svc, extras=("facebook", "linkedin"), *, formats: Optional[Dict[str, str]] = None,
                  day: date = _B3_DAY, dry_run: bool = False, store_state: str = "live", tamper=None,
                  media: bool = True, bodies: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """A held run whose accepted LESSON script froze `formats` (real captions, the picture, the store state) and —
    unless `extras` is empty — the extras of `extras`; with `media`, the run's verified video and post image. Returns
    {rid, video, image, specs}: `specs` are the worker's PRIMARY specs, one per frozen platform."""
    row, _ = await svc.claim_run(day, worker_version="t", dry_run=dry_run, now=NOW, claim_nonce=_n())
    rid = row["id"]
    formats = dict(_B3_FORMATS if formats is None else formats)
    posts = _b3_posts(formats, run_date=day, store_state=store_state, bodies=bodies)
    output: Dict[str, Any] = {"posts": posts, "judge": {"mode": "enforce"}, "cards": [dict(_CARD)],
                              "disclaimer_card": _DISCLAIMER_CARD, "post_formats": formats,
                              "image_post": copy.deepcopy(_IMAGE_POST), "image_footer": _IMAGE_FOOTER,
                              "store_state": store_state}
    if extras:
        output.update(_b3_extras(posts, extras, run_date=day))
    if tamper is not None:
        tamper(output)
    _, ours = await svc.insert_script({"run_id": rid, "status": "accepted", "source_ref": "money_moves:test-item",
                                       "template_id": "checklist", "generation_id": str(uuid.uuid4()),
                                       "output": output})
    assert ours
    video = image = None
    if media:
        video = (await _ready_asset(svc, rid))["id"]
        await _point_video(svc, rid, video)
        image = (await _post_image(svc, rid))["id"]
    specs = [{"platform": p, "format": f, **({"asset_ids": [video if f == "video" else image]} if f != "text" else {})}
             for p, f in formats.items()]
    return {"rid": rid, "video": video, "image": image, "specs": specs, "day": day}


def _b3_rows(svc) -> List[Dict[str, Any]]:
    return [dict(r) for r in svc.fake.tables[mrs.POSTS].rows]


def _op_log(monkeypatch) -> List[str]:
    """Every ledger statement the service runs, by its `op` name, in order."""
    ops: List[str] = []
    real = mrs._exec

    async def spy(query, *, op, **ids):
        ops.append(op)
        return await real(query, op=op, **ids)

    monkeypatch.setattr(mrs, "_exec", spy)
    return ops


_ROW_SHAPE = ("platform", "format", "status", "title", "caption", "asset_ids", "approved_by")


def _shape(row: Dict[str, Any], run: Dict[str, Any]) -> Dict[str, Any]:
    """A post row without what differs between two runs of different days: its ids, timestamps, the run's day (in
    the key and the dated disclaimer) and the run's own media ids."""
    day = run["day"]
    label = f"{day:%b} {day.day}, {day.year}"
    media = {run["video"]: "<video>", run["image"]: "<image>"}
    out = {k: row.get(k) for k in _ROW_SHAPE}
    out["caption"] = str(out["caption"]).replace(label, "<day>")
    out["asset_ids"] = [media.get(a, a) for a in out["asset_ids"] or []]
    out["approved"] = row.get("approved_at") is not None
    out["key_tail"] = str(row.get("idempotency_key"))[10:]
    out["metadata"] = {k: v for k, v in (row.get("metadata") or {}).items() if k != "generation_id"}
    return out


# ── frozen_extra_formats: the read-back ──────────────────────────────────────────────────────


_GOOD_EXTRAS = {"extra_post_formats": {"linkedin": "video", "facebook": "video"},
                "video_posts": {"facebook": {"title": None, "caption": "FB video caption"},
                                "linkedin": {"title": None, "caption": "LI video caption"}}}


def _with_extras(**over) -> Dict[str, Any]:
    out = copy.deepcopy(_GOOD_EXTRAS)
    out.update(over)
    return out


@pytest.mark.parametrize("label, output, formats", [
    ("only extra_post_formats", {"extra_post_formats": {"facebook": "video"}}, _B3_FORMATS),
    ("only video_posts", {"video_posts": {"facebook": {"title": None, "caption": "c"}}}, _B3_FORMATS),
    ("extras null", _with_extras(extra_post_formats=None), _B3_FORMATS),
    ("video_posts a list", _with_extras(video_posts=[["facebook", "c"]]), _B3_FORMATS),
    ("both empty", _with_extras(extra_post_formats={}, video_posts={}), _B3_FORMATS),
    ("different platforms", _with_extras(extra_post_formats={"facebook": "video"}), _B3_FORMATS),
    ("x", _with_extras(extra_post_formats={"x": "video"}, video_posts={"x": {"title": None, "caption": "c"}}),
     _B3_FORMATS),
    ("bluesky", _with_extras(extra_post_formats={"bluesky": "video"},
                             video_posts={"bluesky": {"title": None, "caption": "c"}}), _B3_FORMATS),
    ("tiktok", _with_extras(extra_post_formats={"tiktok": "video"},
                            video_posts={"tiktok": {"title": None, "caption": "c"}}), _B3_FORMATS),
    ("upper case", _with_extras(extra_post_formats={"FACEBOOK": "video"},
                                video_posts={"FACEBOOK": {"title": None, "caption": "c"}}), _B3_FORMATS),
    ("an image extra", _with_extras(extra_post_formats={"facebook": "image", "linkedin": "video"}), _B3_FORMATS),
    ("a text extra", _with_extras(extra_post_formats={"facebook": "text", "linkedin": "video"}), _B3_FORMATS),
    ("a format not a string", _with_extras(extra_post_formats={"facebook": ["video"], "linkedin": "video"}),
     _B3_FORMATS),
    ("a title", _with_extras(video_posts={"facebook": {"title": "T", "caption": "c"},
                                          "linkedin": {"title": None, "caption": "c"}}), _B3_FORMATS),
    ("no title key", _with_extras(video_posts={"facebook": {"caption": "c"},
                                               "linkedin": {"title": None, "caption": "c"}}), _B3_FORMATS),
    ("an extra key", _with_extras(video_posts={"facebook": {"title": None, "caption": "c", "platform": "facebook"},
                                               "linkedin": {"title": None, "caption": "c"}}), _B3_FORMATS),
    ("an empty caption", _with_extras(video_posts={"facebook": {"title": None, "caption": "  "},
                                                   "linkedin": {"title": None, "caption": "c"}}), _B3_FORMATS),
    ("a caption not a string", _with_extras(video_posts={"facebook": {"title": None, "caption": 7},
                                                         "linkedin": {"title": None, "caption": "c"}}), _B3_FORMATS),
    ("a post not an object", _with_extras(video_posts={"facebook": "c", "linkedin": {"title": None, "caption": "c"}}),
     _B3_FORMATS),
    ("no frozen formats", _with_extras(), None),
    ("no video today", _with_extras(), {"facebook": "image", "linkedin": "text", "x": "text"}),
    ("the primary post is not frozen", _with_extras(), {k: v for k, v in _B3_FORMATS.items() if k != "linkedin"}),
])
def test_batch3_frozen_extra_formats_reads_back(label, output, formats):
    with pytest.raises(ValueError):
        mrs.frozen_extra_formats(output, formats)


def test_batch3_frozen_extra_formats_reads_the_good_shape_in_platform_order():
    assert mrs.frozen_extra_formats(_with_extras(), _B3_FORMATS) == {
        "facebook": {"format": "video", "caption": "FB video caption"},
        "linkedin": {"format": "video", "caption": "LI video caption"}}
    assert list(mrs.frozen_extra_formats(_with_extras(), _B3_FORMATS)) == ["facebook", "linkedin"]
    # absent = none: every output before Batch 3, or with the switch empty — whatever the formats say
    for output in ({}, {"posts": {}}, {"extra_post_formats_x": 1}, None, "text", []):
        assert mrs.frozen_extra_formats(output, _B3_FORMATS) == {}
        assert mrs.frozen_extra_formats(output, None) == {}
    # a text picture-day fallback is still a primary post the extra rides beside
    assert set(mrs.frozen_extra_formats(_with_extras(), {**_B3_FORMATS, "facebook": "text"})) == {"facebook", "linkedin"}


# ── create_posts: recording ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_batch3_create_posts_appends_the_frozen_video_posts(svc, monkeypatch, caplog):
    monkeypatch.setattr(mrs.settings, "MARKETING_FIRST_COMMENT_PLATFORMS", "facebook,youtube")
    monkeypatch.setattr(mrs.settings, "MARKETING_AUTO_PUBLISH", True)        # never for an extra
    run = await _b3_run(svc, ("facebook", "linkedin"))
    rid, video = run["rid"], run["video"]
    output = _script_output(svc, rid)
    output["image_fallback"] = {"reason": "image_dropped", "platforms": ["linkedin"]}   # LinkedIn's text post
    output[schemas.VIDEO_FEATURES_KEY] = ["hook_card", "push_in"]
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, run["specs"], claim=_holder(svc, rid))
    n = len(run["specs"])
    assert [(p["platform"], p["format"]) for p in posts[:n]] == [(s["platform"], s["format"]) for s in run["specs"]]
    extra = posts[n:]
    assert [(p["platform"], p["format"]) for p in extra] == [("facebook", "video"), ("linkedin", "video")]
    assert [p["idempotency_key"] for p in extra] == ["2026-09-17:facebook:video", "2026-09-17:linkedin:video"]
    primary = {p["platform"]: p for p in posts[:n]}
    for p in extra:
        assert p["status"] == "pending_review" and p["approved_by"] is None
        assert p["asset_ids"] == [video] and p["title"] is None
        assert p["caption"] == output["video_posts"][p["platform"]]["caption"] == post_copy.extra_video_caption(
            p["platform"], output["posts"][p["platform"]]["caption"], _B3_DAY)
        assert p["caption"].endswith(post_copy.disclaimer_for(p["platform"], _B3_DAY, video=True))
        md = p["metadata"]
        assert md["made_with_ai"] is True and schemas.POST_METADATA_IMAGE_FALLBACK not in md
        # the primary posts' notes, the platform's first-comment rule, the video features (amendment b)
        base = {k: v for k, v in primary[p["platform"]]["metadata"].items()
                if k not in (schemas.POST_METADATA_IMAGE_FALLBACK, "made_with_ai", schemas.POST_METADATA_FIRST_COMMENT)}
        assert {k: md[k] for k in base} == base
        assert md[schemas.POST_METADATA_VIDEO_FEATURES] == ["hook_card", "push_in"]
        # a live day's store line (news-v26 slice 4: "Download …")
        assert (md.get(schemas.POST_METADATA_FIRST_COMMENT) == post_copy.DOWNLOAD_LINE) is (p["platform"] == "facebook")
    assert primary["facebook"]["metadata"].get(schemas.POST_METADATA_FIRST_COMMENT) == post_copy.DOWNLOAD_LINE
    assert primary["linkedin"]["metadata"][schemas.POST_METADATA_IMAGE_FALLBACK] == "image_dropped"
    assert primary["x"]["status"] == "approved"           # the auto rule still holds for a media-less text post
    # exactly two rows per extra platform, one per format; every other platform one
    count = Counter(p["platform"] for p in _b3_rows(svc))
    assert count == {p: 2 if p in ("facebook", "linkedin") else 1 for p in _B3_FORMATS}
    (line,) = [r.getMessage() for r in caplog.records if "marketing posts recorded" in r.getMessage()]
    assert "extras=facebook,linkedin" in line and f"n={n + 2}" in line


@pytest.mark.asyncio
async def test_batch3_threads_extra_is_appended_after_facebook_and_linkedin(svc):
    run = await _b3_run(svc, ("threads", "linkedin", "facebook"))
    posts = await svc.create_posts(run["rid"], run["specs"], claim=_holder(svc, run["rid"]))
    assert [(p["platform"], p["format"]) for p in posts[len(run["specs"]):]] == [
        ("facebook", "video"), ("linkedin", "video"), ("threads", "video")]
    threads = posts[-1]
    assert len(threads["caption"].encode("utf-8")) <= schemas.THREADS_VIDEO_CAPTION_MAX_BYTES
    assert threads["caption"].endswith(post_copy.disclaimer_text(_B3_DAY))


@pytest.mark.asyncio
async def test_batch3_without_extras_create_posts_is_unchanged(svc, monkeypatch):
    """No keys (every output before Batch 3, or with the switch empty): the rows and the reads are exactly
    today's. The pinned op lists are the pre-Batch-3 code path's: a text-only request reads no asset, a day with
    media reads them once. With extras, the PRIMARY rows are identical and the extras are only appended."""
    ops = _op_log(monkeypatch)
    plain = await _b3_run(svc, ())
    ops.clear()
    rows = await svc.create_posts(plain["rid"], plain["specs"], claim=_holder(svc, plain["rid"]))
    n = len(plain["specs"])
    assert ops == ["get_run", "get_script", "list_assets", "create_posts.recorded", *["create_posts.insert"] * n]
    assert [(r["platform"], r["format"]) for r in rows] == [(s["platform"], s["format"]) for s in plain["specs"]]
    assert all(r["format"] != "video" or r["platform"] in ("tiktok", "youtube", "instagram") for r in rows)
    # a text-only request reads no asset at all (as before)
    text_only = await _b3_run(svc, (), day=_B3_DAY - timedelta(days=1), media=False,
                              formats={"x": "text", "linkedin": "text", "threads": "text", "tiktok": "video"})
    ops.clear()
    await svc.create_posts(text_only["rid"], [s for s in text_only["specs"] if s["format"] == "text"],
                           claim=_holder(svc, text_only["rid"]))
    assert ops == ["get_run", "get_script", "create_posts.recorded", *["create_posts.insert"] * 3]
    # the same day WITH extras: the primary rows are the same rows; the extras come after them
    extra = await _b3_run(svc, ("facebook", "linkedin"), day=_B3_DAY - timedelta(days=2))
    with_extras = await svc.create_posts(extra["rid"], extra["specs"], claim=_holder(svc, extra["rid"]))
    assert [_shape(r, extra) for r in with_extras[:n]] == [_shape(r, plain) for r in rows]
    assert [(r["platform"], r["format"]) for r in with_extras[n:]] == [("facebook", "video"), ("linkedin", "video")]


@pytest.mark.asyncio
async def test_batch3_a_text_only_request_reads_the_assets_only_because_of_the_extras(svc, monkeypatch):
    """The extras need the run's verified video: a request naming no media reads the assets once — only then."""
    ops = _op_log(monkeypatch)
    run = await _b3_run(svc, ("facebook",))
    ops.clear()
    posts = await svc.create_posts(run["rid"], [{"platform": "x", "format": "text"}], claim=_holder(svc, run["rid"]))
    assert ops == ["get_run", "get_script", "list_assets", "create_posts.recorded", "create_posts.insert",
                   "create_posts.insert"]
    assert [(p["platform"], p["format"]) for p in posts] == [("x", "text"), ("facebook", "video")]


@pytest.mark.parametrize("spec_platform", ["facebook", "linkedin", "threads"])
@pytest.mark.parametrize("frozen", [True, False], ids=["frozen_with_extras", "legacy_no_formats"])
@pytest.mark.asyncio
async def test_batch3_the_worker_can_never_name_an_extra(svc, spec_platform, frozen):
    """A worker spec naming an extra pair is a 422 — nothing recorded — on a run that froze the extras, and on a
    script accepted before drop 1 (no frozen formats: the primary map is the only thing that refuses it)."""
    if frozen:
        run = await _b3_run(svc, ("facebook", "linkedin", "threads"))
        rid, video = run["rid"], run["video"]
        others = [s for s in run["specs"] if s["platform"] != spec_platform]
    else:
        row, _ = await svc.claim_run(_B3_DAY, worker_version="t", dry_run=False, now=NOW, claim_nonce=_n())
        rid = row["id"]
        await _accept_script(svc, rid, [spec_platform, "tiktok"])
        video = (await _ready_asset(svc, rid))["id"]
        others = [{"platform": "tiktok", "format": "video", "asset_ids": [video]}]
    for specs in ([{"platform": spec_platform, "format": "video", "asset_ids": [video]}],
                  [*others, {"platform": spec_platform, "format": "video", "asset_ids": [video]}]):
        with pytest.raises(MarketingRequestInvalid, match=f"{spec_platform}/video"):
            await svc.create_posts(rid, specs, claim=_holder(svc, rid))
        assert svc.fake.tables[mrs.POSTS].rows == []


@pytest.mark.asyncio
async def test_batch3_a_retry_adopts_every_row_and_refuses_nothing(svc):
    run = await _b3_run(svc, ("facebook", "linkedin", "threads"))
    rid = run["rid"]
    first = await svc.create_posts(rid, run["specs"], claim=_holder(svc, rid))
    before = _b3_rows(svc)
    assert len(first) == len(run["specs"]) + 3
    # the worker's retry (a lost response): every row adopted, in order, nothing written, no 422
    again = await svc.create_posts(rid, run["specs"], claim=_holder(svc, rid))
    assert [p["id"] for p in again] == [p["id"] for p in first]
    assert _b3_rows(svc) == before
    # a partial retry (one spec) still adopts the extras — and Facebook's picture post beside its video is no
    # "other format"
    part = await svc.create_posts(rid, [s for s in run["specs"] if s["platform"] == "facebook"],
                                  claim=_holder(svc, rid))
    assert [(p["platform"], p["format"]) for p in part] == [("facebook", "image"), ("facebook", "video"),
                                                            ("linkedin", "video"), ("threads", "video")]
    assert _b3_rows(svc) == before


# ── create_posts: skips and gates ──────────────────────────────────────────────────────────────


def _skipped(caplog, platform: str, level=logging.ERROR) -> List[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == level
            and f"the extra {platform} video post is SKIPPED" in r.getMessage()]


@pytest.mark.parametrize("label, tamper", [
    ("a word added", lambda o: o["video_posts"]["facebook"].update(
        caption=o["video_posts"]["facebook"]["caption"].replace("Three", "Buy three", 1))),
    # news-v26: the video post's caption IS the text post's (one disclaimer) — the old narrated wording is refused
    ("the news-v25 narrated disclaimer", lambda o: o["video_posts"]["facebook"].update(
        caption=o["posts"]["facebook"]["caption"][:-len(post_copy.disclaimer_text(_B3_DAY))]
        + "Caydex · Educational, impersonal information — not investment advice, not a recommendation, not an offer. "
          "Investing involves risk, including loss of principal. Script and narration generated with AI. "
        + post_copy.disclaimer_text(_B3_DAY).rsplit(". ", 1)[1] + ".")),
    ("another day's", lambda o: o["video_posts"]["facebook"].update(caption=post_copy.extra_video_caption(
        "facebook", post_copy.compose("facebook", _B3_BODIES, category="blueprints", run_date=_B3_DAY + timedelta(days=1),
                                      store_state="live").caption, _B3_DAY + timedelta(days=1)))),
    ("the accepted caption edited", lambda o: o["posts"]["facebook"].update(caption="copy facebook")),
])
@pytest.mark.asyncio
async def test_batch3_a_stored_video_caption_that_is_not_the_derivation_is_skipped(svc, caplog, label, tamper):
    run = await _b3_run(svc, ("facebook", "linkedin"), tamper=tamper)
    rid = run["rid"]
    specs = [s for s in run["specs"] if s["platform"] != "facebook" or label != "the accepted caption edited"]
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert [(p["platform"], p["format"]) for p in posts[len(specs):]] == [("linkedin", "video")]
    assert [(p["platform"], p["format"]) for p in posts[:len(specs)]] == [(s["platform"], s["format"]) for s in specs]
    (msg,) = _skipped(caplog, "facebook")
    assert rid in msg and "Buy three" not in msg


@pytest.mark.parametrize("pointer", ["none", "a card", "not ready"])
@pytest.mark.asyncio
async def test_batch3_no_verified_video_skips_only_the_extras(svc, caplog, pointer):
    run = await _b3_run(svc, ("facebook", "linkedin"), media=False)
    rid = run["rid"]
    if pointer == "a card":
        await _point_video(svc, rid, (await _asset_of(svc, rid, "card", "png", "3" * 64))["id"])
    elif pointer == "not ready":
        await _point_video(svc, rid, (await _asset_of(svc, rid, "video", "mp4", "4" * 64, ready=False))["id"])
    text = [s for s in run["specs"] if s["format"] == "text"]
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, text, claim=_holder(svc, rid))
    assert [(p["platform"], p["format"]) for p in posts] == [(s["platform"], "text") for s in text]
    for platform in ("facebook", "linkedin"):
        (msg,) = _skipped(caplog, platform, logging.WARNING)
        assert "no verified video" in msg and rid in msg


@pytest.mark.parametrize("label, tamper", [
    ("only one key", lambda o: o.pop("video_posts")),
    ("x listed", lambda o: (o["extra_post_formats"].update(x="video"),
                            o["video_posts"].update(x={"title": None, "caption": o["posts"]["x"]["caption"]}))),
    ("bluesky listed", lambda o: (o["extra_post_formats"].update(bluesky="video"),
                                  o["video_posts"].update(bluesky={"title": None, "caption": "c"}))),
    ("an image extra", lambda o: o["extra_post_formats"].update(facebook="image")),
    ("a titled video post", lambda o: o["video_posts"]["linkedin"].update(title="A title")),
    ("not objects", lambda o: o.update(extra_post_formats=["facebook"])),
])
@pytest.mark.asyncio
async def test_batch3_unreadable_extras_are_skipped_never_refused(svc, caplog, label, tamper):
    run = await _b3_run(svc, ("facebook", "linkedin"), tamper=tamper)
    rid = run["rid"]
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, run["specs"], claim=_holder(svc, rid))
    assert [(p["platform"], p["format"]) for p in posts] == [(s["platform"], s["format"]) for s in run["specs"]]
    assert any(r.levelno == logging.ERROR and "extra formats do not read back" in r.getMessage() and rid in r.getMessage()
               for r in caplog.records), label


@pytest.mark.asyncio
async def test_batch3_a_threads_video_caption_over_500_bytes_is_skipped_at_create_posts(svc, caplog):
    """The freeze never stores one (it checks the same cap); a row frozen without it — hand-edited, or by a web
    that had no cap — is skipped here, before anything reaches Upload-Post's video route, which documents no
    long-text field. Characters are not bytes: this caption is under 500 characters and over 500 bytes."""
    run = await _b3_run(svc, ("facebook", "threads"), bodies={"threads": "—" * 120 + " compound."})
    rid = run["rid"]
    stored = _script_output(svc, rid)["video_posts"]["threads"]["caption"]
    assert len(stored) <= 500 < len(stored.encode("utf-8"))
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, run["specs"], claim=_holder(svc, rid))
    assert [(p["platform"], p["format"]) for p in posts[len(run["specs"]):]] == [("facebook", "video")]
    (msg,) = _skipped(caplog, "threads")
    assert "500 UTF-8 bytes" in msg and rid in msg


@pytest.mark.asyncio
async def test_batch3_an_extra_whose_platform_lost_its_copy_is_skipped_saying_so(svc, caplog):
    """A hand-edited script whose LinkedIn copy is gone (its format and its extra kept): the worker cannot name
    LinkedIn's post (no copy), and its extra is skipped with the reason — never a video post with no caption."""
    run = await _b3_run(svc, ("facebook", "linkedin"), tamper=lambda o: o["posts"].pop("linkedin"))
    rid = run["rid"]
    specs = [s for s in run["specs"] if s["platform"] != "linkedin"]
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert [(p["platform"], p["format"]) for p in posts[len(specs):]] == [("facebook", "video")]
    (msg,) = _skipped(caplog, "linkedin")
    assert "carries no copy for the platform" in msg


@pytest.mark.asyncio
async def test_batch3_an_extra_check_that_raises_skips_only_that_extra(svc, monkeypatch, caplog):
    """Whatever goes wrong checking ONE extra (here: the caption derivation raising something unexpected for
    LinkedIn) skips that extra with an ERROR and its stack — never the request, never the other extra."""
    run = await _b3_run(svc, ("facebook", "linkedin"))
    rid = run["rid"]
    real = post_copy.extra_video_caption

    def flaky(platform, *a, **k):
        if platform == "linkedin":
            raise RuntimeError("an unexpected failure")
        return real(platform, *a, **k)

    monkeypatch.setattr(post_copy, "extra_video_caption", flaky)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, run["specs"], claim=_holder(svc, rid))
    assert [(p["platform"], p["format"]) for p in posts[len(run["specs"]):]] == [("facebook", "video")]
    (rec,) = [r for r in caplog.records if "the extra linkedin video post could not be checked" in r.getMessage()]
    assert rec.levelno == logging.ERROR and rec.exc_info is not None and rid in rec.getMessage()


@pytest.mark.asyncio
async def test_batch3_x_never_holds_two_formats(svc, caplog):
    def plant_x(o):
        o["extra_post_formats"] = {"x": "video"}
        o["video_posts"] = {"x": {"title": None, "caption": o["posts"]["x"]["caption"]}}

    run = await _b3_run(svc, ("facebook",), tamper=plant_x)
    rid = run["rid"]
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, run["specs"], claim=_holder(svc, rid))
    assert [p["format"] for p in posts if p["platform"] == "x"] == ["text"]
    assert all(p["format"] != "video" for p in posts if p["platform"] not in ("tiktok", "youtube", "instagram"))
    assert any("extra formats do not read back" in r.getMessage() for r in caplog.records)
    with pytest.raises(MarketingRequestInvalid, match="x/video"):
        await svc.create_posts(rid, [{"platform": "x", "format": "video", "asset_ids": [run["video"]]}],
                               claim=_holder(svc, rid))
    assert Counter(r["platform"] for r in _b3_rows(svc))["x"] == 1
    assert not schemas.is_extra_format("x", "video") and schemas.recordable_formats("x") == ("text", "image")
    assert "x" not in post_copy.EXTRA_VIDEO_FIELDS


@pytest.mark.asyncio
async def test_batch3_a_conflicting_ledger_row_skips_its_extra(svc, caplog):
    """A hand-made row of another format for the platform: the extra is skipped (ERROR); the platform's primary
    spec is refused as before when the worker names it."""
    run = await _b3_run(svc, ("facebook", "linkedin"))
    rid = run["rid"]
    svc.fake.tables[mrs.POSTS].rows.append({"id": str(uuid.uuid4()), "run_id": rid, "platform": "linkedin",
                                            "format": "carousel", "status": "skipped",
                                            "idempotency_key": "2026-09-17:linkedin:carousel", "asset_ids": [],
                                            "metadata": {}})
    specs = [s for s in run["specs"] if s["platform"] != "linkedin"]
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert [(p["platform"], p["format"]) for p in posts[len(specs):]] == [("facebook", "video")]
    (msg,) = _skipped(caplog, "linkedin")
    assert "already recorded linkedin as ['carousel']" in msg


@pytest.mark.parametrize("judge", [None, {"mode": "shadow"}, {"mode": "off"}])
@pytest.mark.asyncio
async def test_batch3_the_judge_gate_still_comes_first(svc, monkeypatch, judge):
    ops = _op_log(monkeypatch)

    def unjudged(o):
        o.pop("judge")
        if judge is not None:
            o["judge"] = judge

    run = await _b3_run(svc, ("facebook", "linkedin"), tamper=unjudged)
    ops.clear()
    with pytest.raises(mrs.MarketingJudgeNotEnforced):
        await svc.create_posts(run["rid"], run["specs"], claim=_holder(svc, run["rid"]))
    assert svc.fake.tables[mrs.POSTS].rows == []
    assert ops == ["get_run", "get_script"]          # refused before any asset read, extras included


@pytest.mark.parametrize("features, asset, draws", [
    (["data_card", "push_in"], {"metadata": {"data_card_slot": 1}}, True),
    (["data_card"], {"metadata": {"data_card_slot": 0}}, True),             # slot 0 is a card (company_stakes)
    (["data_card", "push_in"], {"metadata": {"data_card_slot": None}}, False),   # the worker kept the text card
    (["data_card"], {"metadata": {"data_card_slot": True}}, False),         # a bool is no slot
    (["data_card"], {"metadata": {"data_card_slot": "1"}}, False),
    (["data_card"], {"metadata": {}}, False),                               # an older worker records none
    (["data_card"], {"metadata": None}, False),
    (["data_card"], None, False),                                           # no verified video
    (["push_in"], {"metadata": {"data_card_slot": 1}}, False),              # never frozen: no picture asked for
    (None, {"metadata": {"data_card_slot": 1}}, False),
    (["hook_card"], {"metadata": {"data_card_slot": 1}}, False),            # a lesson's feature: read as none
], ids=["slot_1", "slot_0", "kept_text_card", "bool_slot", "str_slot", "no_slot", "no_metadata", "no_asset",
        "not_frozen", "no_features", "wrong_kind"])
def test_batch3_whether_the_video_draws_the_picture(features, asset, draws):
    """B3-LIVE-1: a template extra whose caption speaks of the picture's rows is recorded only when the run froze
    the data card AND the verified video says which text card it replaced (`metadata.data_card_slot`)."""
    output = {} if features is None else {schemas.VIDEO_FEATURES_KEY: features}
    assert mrs._video_draws_picture(output, asset) is draws


@pytest.mark.asyncio
async def test_batch3_a_template_extra_that_fails_its_recheck_is_skipped_not_409(svc, monkeypatch, caplog):
    """A Company Weekly day whose template passes `revalidate` (the posts are recorded) but whose extra video
    caption fails `news_templates.extra_video_problems`: that extra is skipped (ERROR naming the codes) — never a
    409 for the day. Without the failure the same day records the extra."""
    import json as _json

    import test_marketing_template_flow as TF

    from app.services.marketing import news_templates

    monkeypatch.setattr(mrs.settings, "MARKETING_CONTENT_CLASSES", "A,C,F")
    day = TF.MON
    rec = TF.ceo_week(day)
    out = news_templates.compose(rec, run_date=day, store_state="live", allow_x_url=False)
    out["logos"] = [{"key": r["key"], "name": r["name"], "url": None, "sha256": None, "bytes": None,
                     "width": None, "height": None} for r in news_templates.logo_refs(out)]
    out["post_formats"] = {p: "video" if p in ("tiktok", "youtube", "instagram") else "text" for p in out["posts"]}
    for p in ("facebook", "linkedin"):
        out.setdefault("extra_post_formats", {})[p] = "video"
        out.setdefault("video_posts", {})[p] = {"title": None, "caption": post_copy.extra_video_caption(
            p, out["posts"][p]["caption"], day, "template")}
    out = _json.loads(_json.dumps(out))

    async def template_day(tag):
        row, _ = await svc.claim_run(day, worker_version=tag, dry_run=False,
                                     now=datetime(2026, 11, 16, 21, 30, tzinfo=timezone.utc), claim_nonce=_n())
        svc.fake.tables[mrs.SCRIPTS].rows[:] = [r for r in svc.fake.tables[mrs.SCRIPTS].rows if r["run_id"] != row["id"]]
        _, ours = await svc.insert_script({"run_id": row["id"], "status": "accepted",
                                           "source_ref": TF.R.ledger_key(rec), "template_id": rec.series,
                                           "output": copy.deepcopy(out), "fact_sheet": TF._sheet(rec),
                                           "generation_id": "g"})
        assert ours
        return row["id"]

    rid = await template_day("t1")
    video = str(uuid.uuid4())       # the run's verified video, seeded (its on-screen check is test_marketing_template_flow's)
    svc.fake.tables[mrs.ASSETS].rows.append({"id": video, "run_id": rid, "kind": "video", "status": "ready",
                                             "storage_path": f"v/{video}.mp4", "metadata": {}})
    await _point_video(svc, rid, video)
    specs = [{"platform": p, "format": f, **({"asset_ids": [video]} if f == "video" else {})}
             for p, f in out["post_formats"].items()]
    calls = []

    def failing(output, **kw):
        calls.append(kw["platform"])
        return [{"field": f"video_posts.{kw['platform']}.caption", "code": "banned_word", "detail": "x"}] \
            if kw["platform"] == "facebook" else []

    monkeypatch.setattr(news_templates, "extra_video_problems", failing)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert calls == ["facebook", "linkedin"]
    assert [(p["platform"], p["format"]) for p in posts[len(specs):]] == [("linkedin", "video")]
    assert all(p["status"] == "pending_review" for p in posts)
    (msg,) = _skipped(caplog, "facebook")
    assert "re-check" in msg and "banned_word" in msg
    for p in posts:
        assert p["metadata"]["authorship"] == "template" and p["metadata"]["made_with_ai"] is (p["format"] == "video")


# ── Claude as a second provider (llm_provider, 2026-10-30): the written_by note ──────────────


@pytest.mark.asyncio
async def test_every_post_of_a_claude_written_run_carries_the_written_by_note(svc):
    rid, specs = await _comment_run(svc, "live")
    out = _script_output(svc, rid)
    out["served_by"] = "claude:claude-sonnet-5-5"
    out["judge"] = {**(out.get("judge") or {}), "served_by": "claude:claude-opus-5-5"}
    posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    notes = _notes(posts, schemas.POST_METADATA_WRITTEN_BY)
    assert set(notes) == set(_EVERY_OUTLET)
    assert all(n == {"writer": "claude:claude-sonnet-5-5", "judge": "claude:claude-opus-5-5"}
               for n in notes.values())


@pytest.mark.asyncio
async def test_a_default_gemini_run_writes_no_written_by_note(svc):
    rid, specs = await _comment_run(svc, "live")
    posts = await svc.create_posts(rid, specs, claim=_holder(svc, rid))
    assert all(schemas.POST_METADATA_WRITTEN_BY not in p["metadata"] for p in posts)


# ══ Spotlight lane (migration 210, 2026-11-15): the ledger per (day, lane) ════════════════════════════════════
# The main lane's claim body, keys and paths stay byte for byte; the spotlight run claims its own row through
# `lane=spotlight` (only while `selection.is_spotlight_day`), its keys and objects carry the lane, an existing row
# of ANOTHER run is refused (never adopted), and the readers keyed by run_date see both lanes.

_SPOT_DAY = date(2026, 9, 17)                       # a Thursday: one of the default "tue,thu,sat"
assert _SPOT_DAY.weekday() == 3


#: The per-series switch the spotlight tests claim under: the 2a four plus the insider spotlight. C0 (2026-11-16): a
#: spotlight day needs a series the MAIN lane's chain does not hold that day — on Thursday _SPOT_DAY the main chain
#: is Money Map → lesson, so with the 2a default alone the spotlight would hold no series and not be scheduled.
_SPOT_SERIES = "ceo_buys,insider_buys,thirteen_f,money_map,insider_spotlight"


def _spot(monkeypatch, *, on=True, days="tue,thu,sat", classes="A,C,F", hour=10, attempts=6, run_hour=16,
          series=_SPOT_SERIES, real_start_window=False):
    """The spotlight lane's settings (open by default: 10 + 6 <= 16, a news class and a spotlight series). NOW is 17:30
    ET, past the lane's START window (`spotlight_start_closed`, 2026-11-26), so the start window is held open here
    unless `real_start_window` — the window's own tests (`test_the_spotlight_start_window_*`) use the real rule."""
    for name, value in (("MARKETING_SPOTLIGHT_ENABLED", on), ("MARKETING_SPOTLIGHT_WEEKDAYS", days),
                        ("MARKETING_CONTENT_CLASSES", classes), ("MARKETING_SPOTLIGHT_HOUR_ET", hour),
                        ("MARKETING_MAX_RUN_ATTEMPTS", attempts), ("MARKETING_RUN_HOUR_ET", run_hour),
                        ("MARKETING_NEWS_SERIES", series)):
        monkeypatch.setattr(mrs.settings, name, value)
    if not real_start_window:
        monkeypatch.setattr(mrs, "spotlight_start_closed", lambda run_date, now: False)


async def _claim_lane(svc, lane, *, day=_SPOT_DAY, now=NOW, nonce=None, resume_only=False):
    return await svc.claim_run(day, worker_version="t", dry_run=False, now=now, claim_nonce=nonce or _n(),
                               resume_only=resume_only, lane=lane)



# ── the spotlight START window (2026-11-26): the lane was switched on at 20:00 ET of a spotlight Thursday and the
#    20:16 ET tick claimed — and posted — that day's spotlight; a NEW spotlight run now starts only before
#    MARKETING_RUN_HOUR_ET of its date, while a run that already exists may still finish ──────────────────────────


def _et(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZoneInfo("America/New_York"))


@pytest.mark.asyncio
async def test_the_spotlight_start_window_closes_at_the_main_run_hour(svc, monkeypatch):
    _spot(monkeypatch, real_start_window=True)
    row, reason = await _claim_lane(svc, "spotlight", now=_et(_SPOT_DAY, 15, 59))
    assert reason == CLAIMED and row["lane"] == "spotlight"                     # 15:59 ET: still the morning slot
    svc.fake.tables[mrs.RUNS].rows.clear()
    for late in (_et(_SPOT_DAY, 16, 0), _et(_SPOT_DAY, 20, 16), _et(_SPOT_DAY, 23, 59)):
        row, reason = await _claim_lane(svc, "spotlight", now=late)
        assert (row, reason) == (None, mrs.NOT_SCHEDULED), late
    assert svc.fake.tables[mrs.RUNS].rows == []                                  # nothing inserted
    # the main lane is never gated by it
    main, r_main = await _claim_lane(svc, "main", now=_et(_SPOT_DAY, 20, 16))
    assert r_main == CLAIMED and mrs.run_lane(main) == "main"


@pytest.mark.asyncio
async def test_the_spotlight_start_window_lets_an_existing_run_finish(svc, monkeypatch):
    """Past the window the claim acts as a resume: a stale run of that date is re-claimed (the owner's "runs already in
    progress would still be allowed to finish"), a live one stays its holder's, and a finished one answers its state."""
    _spot(monkeypatch, real_start_window=True)
    morning = _et(_SPOT_DAY, 10, 15)
    started, _ = await _claim_lane(svc, "spotlight", now=morning)
    late = _et(_SPOT_DAY, 17, 15)
    row, reason = await _claim_lane(svc, "spotlight", now=_et(_SPOT_DAY, 10, 20))
    assert reason == IN_PROGRESS and row["id"] == started["id"]                  # live: not hijacked
    row, reason = await _claim_lane(svc, "spotlight", now=late)                  # 7 hours on: stale, re-claimed
    assert reason == CLAIMED and row["id"] == started["id"] and row["attempts"] == 2
    svc.fake.tables[mrs.RUNS].rows[0].update(status="media_ready", stage="assets_ready")
    row, reason = await _claim_lane(svc, "spotlight", now=late)
    assert reason not in (CLAIMED, mrs.NOT_SCHEDULED) and row["id"] == started["id"]
    assert len(svc.fake.tables[mrs.RUNS].rows) == 1


@pytest.mark.asyncio
async def test_the_spotlight_start_window_leaves_resume_only_claims_as_they_were(svc, monkeypatch):
    """A resume-only claim never inserts anyway: with no run it is still NO_RUN, never NOT_SCHEDULED, at any hour."""
    _spot(monkeypatch, real_start_window=True)
    for when in (_et(_SPOT_DAY, 9, 15), _et(_SPOT_DAY, 21, 15)):
        assert await _claim_lane(svc, "spotlight", now=when, resume_only=True) == (None, mrs.NO_RUN)


@pytest.mark.parametrize("day, hour, closed", [
    (date(2026, 7, 16), 15, False), (date(2026, 7, 16), 16, True),             # EDT
    (date(2026, 12, 17), 15, False), (date(2026, 12, 17), 16, True),           # EST: the same local hour
    (date(2026, 11, 1), 15, False), (date(2026, 11, 1), 16, True),             # the fall-back day
    (date(2026, 3, 8), 15, False), (date(2026, 3, 8), 16, True),               # the spring-forward day
])
def test_the_spotlight_start_window_is_the_local_et_hour(monkeypatch, day, hour, closed):
    monkeypatch.setattr(mrs.settings, "MARKETING_RUN_HOUR_ET", 16)
    assert mrs.spotlight_start_closed(day, _et(day, hour, 0).astimezone(timezone.utc)) is closed
    # a claim for an EARLIER date than the clock's is always closed (yesterday's run is never started today)
    assert mrs.spotlight_start_closed(day - timedelta(days=1), _et(day, 0, 5)) is True


@pytest.mark.parametrize("bad", ["16", None, True, -1, 24, 16.5, "x"])
def test_an_unreadable_run_hour_closes_the_spotlight_start(monkeypatch, caplog, bad):
    monkeypatch.setattr(mrs.settings, "MARKETING_RUN_HOUR_ET", bad)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        closed = mrs.spotlight_start_closed(_SPOT_DAY, _et(_SPOT_DAY, 9, 0))
    assert closed is True and any("no new spotlight run" in r.getMessage() for r in caplog.records)


# ── pure: keys, paths, labels ─────────────────────────────────────────────────


def test_main_keys_and_paths_are_byte_for_byte_todays_and_the_spotlight_ones_carry_the_lane():
    d = date(2026, 11, 17)
    # main: exactly the pre-lane shapes (the default lane and the explicit one)
    assert idempotency_key_for(d, "x", "text") == idempotency_key_for(d, "x", "text", lane="main") == "2026-11-17:x:text"
    assert storage_path_for(d, "video", SHA, "mp4") == storage_path_for(d, "video", SHA, "mp4", lane="main") == \
        "2026-11-17/video-aaaaaaaaaaaaaaaa.mp4"
    # spotlight: the lane rides in both, after the date — key[:10] is still the run date
    key = idempotency_key_for(d, "x", "text", lane="spotlight")
    assert key == "2026-11-17:spotlight:x:text" and key[:10] == "2026-11-17"
    assert storage_path_for(d, "video", SHA, "mp4", lane="spotlight") == "2026-11-17/spotlight/video-aaaaaaaaaaaaaaaa.mp4"
    assert storage_path_for(d, "manifest", SHA, "json", lane="spotlight") != storage_path_for(d, "manifest", SHA, "json")
    for bad in ("Spotlight", "", "art", None, 1):
        with pytest.raises(ValueError):
            idempotency_key_for(d, "x", "text", lane=bad)
        with pytest.raises(ValueError):
            storage_path_for(d, "video", SHA, "mp4", lane=bad)
    # Upload-Post's request id pattern takes the spotlight key plus the attempt suffix
    assert re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", f"{key}:a1")


@pytest.mark.parametrize("key, lane", [
    ("2026-11-17:x:text", "main"), ("2026-11-17:spotlight:x:text", "spotlight"),
    ("2026-11-17:facebook:video", "main"), ("2026-11-17:spotlight:linkedin:video", "spotlight"),
    ("2026-11-17:main:x:text", None), ("2026-11-17:spotlight:x", None), ("2026-11-17:myspace:text", None),
    ("2026-11-17:spotlight:x:hologram", None), ("2026-13-40:x:text", None), ("not-a-key", None), ("", None),
    (None, None), ("2026-11-17:x:text:extra", None),
])
def test_post_lane_reads_both_key_shapes_and_nothing_else(key, lane):
    post = {"idempotency_key": key}
    assert mrs.post_lane(post) == lane
    if lane is not None:
        assert mrs.post_run_date(post) == date(2026, 11, 17) and mrs.is_fresh(post, date(2026, 11, 18))


def test_lane_labels_name_the_spotlight_and_leave_main_as_it_was():
    assert mrs.lane_label("2026-11-17", "main") == mrs.lane_label("2026-11-17", None) == "2026-11-17"
    assert mrs.lane_label("2026-11-17", "spotlight") == "2026-11-17 · spotlight"
    assert mrs.run_label({"run_date": "2026-11-17"}) == "2026-11-17"                       # no lane column: main
    assert mrs.run_label({"run_date": "2026-11-17", "lane": "spotlight"}) == "2026-11-17 · spotlight"
    assert mrs.run_label({"run_date": "2026-11-17", "lane": "bogus"}) == "2026-11-17 · ?"   # never guessed as main
    assert mrs.run_label({}) == "?" and mrs.run_label(None) == "? · ?"
    assert mrs.post_run_label({"idempotency_key": "2026-11-17:x:text"}) == "2026-11-17"
    assert mrs.post_run_label({"idempotency_key": "2026-11-17:spotlight:x:text"}) == "2026-11-17 · spotlight"
    # a malformed key renders as it always did (its first 10 characters): the main alert text is unchanged
    assert mrs.post_run_label({"idempotency_key": "not-a-key"}) == "not-a-key"
    assert mrs.post_run_label({}) == ""


def test_run_lane_reads_a_missing_lane_as_main_and_refuses_an_unknown_one():
    assert mrs.run_lane({}) == mrs.run_lane({"lane": None}) == "main"
    assert mrs.run_lane({"lane": "spotlight"}) == "spotlight"
    for bad in ({"lane": "Spotlight"}, {"lane": ""}, {"lane": 1}, {"lane": ["main"]}, None, "main"):
        with pytest.raises(ValueError):
            mrs.run_lane(bad)


# ── the claim, per lane ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_main_and_spotlight_claims_of_one_day_are_two_rows(svc, monkeypatch):
    _spot(monkeypatch)
    main, r1 = await _claim_lane(svc, "main")
    spot, r2 = await _claim_lane(svc, "spotlight")
    assert (r1, r2) == (CLAIMED, CLAIMED) and main["id"] != spot["id"]
    rows = svc.fake.tables[mrs.RUNS].rows
    assert len(rows) == 2 and all(r["run_date"] == "2026-09-17" for r in rows)
    # the main INSERT never sends `lane` (byte for byte today's body); the spotlight's does
    assert "lane" not in rows[0] and rows[1]["lane"] == "spotlight"
    assert mrs.run_lane(main) == "main" and mrs.run_lane(spot) == "spotlight"
    # each lane's second claim meets its OWN row
    _, again_main = await _claim_lane(svc, "main")
    again, again_spot = await _claim_lane(svc, "spotlight")
    assert (again_main, again_spot) == (IN_PROGRESS, IN_PROGRESS) and again["id"] == spot["id"]
    # each lane's reader answers its own row
    assert (await svc.get_run_by_date(_SPOT_DAY))["id"] == main["id"]
    assert (await svc.get_run_by_date(_SPOT_DAY, "spotlight"))["id"] == spot["id"]
    assert (await svc.get_run_for_date("2026-09-17", lane="spotlight"))["id"] == spot["id"]
    assert (await svc.get_run_for_date("2026-09-17"))["id"] == main["id"]
    with pytest.raises(MarketingRequestInvalid, match="unknown lane"):
        await svc.get_run_by_date(_SPOT_DAY, "bogus")
    with pytest.raises(MarketingRequestInvalid, match="unknown lane"):
        await _claim_lane(svc, "bogus")


@pytest.mark.asyncio
async def test_the_main_claim_body_is_byte_for_byte_todays(svc, monkeypatch):
    """Whatever the spotlight switch says, the main lane's INSERT carries exactly the keys it always did."""
    inserted = []
    real = svc.fake.tables[mrs.RUNS].insert

    def spy(payload):
        inserted.append(dict(payload))
        return real(payload)

    monkeypatch.setattr(svc.fake.tables[mrs.RUNS], "insert", spy)
    for on in (False, True):
        _spot(monkeypatch, on=on)
        await svc.claim_run(_SPOT_DAY - timedelta(days=0 if on else 1), worker_version="t", dry_run=True, now=NOW,
                            claim_nonce=_n())
    assert [sorted(p) for p in inserted] == [sorted(["run_date", "status", "stage", "worker_version", "dry_run",
                                                     "attempts", "started_at", "updated_at", "metadata"])] * 2


@pytest.mark.parametrize("why", ["switch_off", "weekday", "no_news_class", "hours", "no_days", "main_lanes_series"])
@pytest.mark.asyncio
async def test_a_closed_spotlight_lane_is_not_scheduled_before_any_read_or_write(svc, monkeypatch, why):
    # "main_lanes_series" (C0, 2026-11-16): the 2a default switch — the Thursday's only spotlight series is the main
    # lane's Money Map, so the spotlight chain holds no series: the day is not scheduled, exactly like a closed lane
    _spot(monkeypatch, on=why != "switch_off", days={"weekday": "mon,wed", "no_days": ""}.get(why, "tue,thu,sat"),
          classes="A" if why == "no_news_class" else "A,C,F", hour=11 if why == "hours" else 10,
          series="ceo_buys,insider_buys,thirteen_f,money_map" if why == "main_lanes_series" else _SPOT_SERIES)
    # an abandoned run the sweep WOULD close, to prove the sweep never ran
    old = {"id": str(uuid.uuid4()), "run_date": "2026-09-10", "status": "in_progress", "stage": "voiced",
           "attempts": 2, "metadata": {}, "started_at": (NOW - timedelta(days=7)).isoformat(),
           "updated_at": (NOW - timedelta(days=7)).isoformat()}
    svc.fake.tables[mrs.RUNS].rows.append(dict(old))
    reads = _counting_reads(monkeypatch)
    for resume_only in (False, True):
        row, reason = await _claim_lane(svc, "spotlight", resume_only=resume_only)
        assert (row, reason) == (None, mrs.NOT_SCHEDULED)
    assert reads == []
    assert svc.fake.tables[mrs.RUNS].rows == [old]          # nothing inserted, nothing swept
    # the main lane is untouched by the spotlight's state
    _, reason = await _claim_lane(svc, "main")
    assert reason == CLAIMED


@pytest.mark.asyncio
async def test_yesterdays_spotlight_run_resumes_while_yesterday_is_still_a_spotlight_day(svc, monkeypatch):
    _spot(monkeypatch)
    wed, thu = date(2026, 9, 16), _SPOT_DAY
    # Thursday's run, killed: Friday's out-of-window tick resumes it (yesterday is a spotlight day)
    row, _ = await _claim_lane(svc, "spotlight", day=thu, now=NOW - timedelta(hours=5))
    await svc.update_run(row["id"], status="failed", last_error="killed", finished=True)
    re_, reason = await _claim_lane(svc, "spotlight", day=thu, resume_only=True)
    assert reason == CLAIMED and re_["id"] == row["id"] and re_["attempts"] == 2
    # Wednesday is not a spotlight day: its resume is not scheduled (nothing read)
    assert await _claim_lane(svc, "spotlight", day=wed, resume_only=True) == (None, mrs.NOT_SCHEDULED)
    # a resume with nothing there is NO_RUN, as on the main lane
    _spot(monkeypatch, days="tue,wed,thu,sat")
    assert await _claim_lane(svc, "spotlight", day=wed, resume_only=True) == (None, NO_RUN)
    assert len(svc.fake.tables[mrs.RUNS].rows) == 1


@pytest.mark.asyncio
async def test_the_claim_matrix_holds_per_lane(svc, monkeypatch):
    """Re-claim CAS, nonce recovery and the attempts cap act on the lane's own row; the other lane's row is
    never touched."""
    _spot(monkeypatch, attempts=3, run_hour=16)
    main, _ = await _claim_lane(svc, "main", nonce="a" * 32)
    spot, _ = await _claim_lane(svc, "spotlight", nonce="b" * 32, now=NOW - timedelta(hours=3))
    main_before = dict(_stored(svc, main["id"]))
    # nonce recovery: the spotlight's own lost response
    _spot(monkeypatch, attempts=3)
    got, reason = await _claim_lane(svc, "spotlight", nonce="b" * 32)
    assert reason == CLAIMED and got["id"] == spot["id"] and got["attempts"] == 1
    # stale → re-claimed with a CAS; then failed twice more → the cap
    got, reason = await _claim_lane(svc, "spotlight")
    assert reason == CLAIMED and got["attempts"] == 2
    for expect in (CLAIMED, ATTEMPTS_EXHAUSTED):
        await svc.update_run(spot["id"], status="failed", finished=True)
        got, reason = await _claim_lane(svc, "spotlight")
        assert reason == expect
    assert got["attempts"] == 3 and _stored(svc, spot["id"])["lane"] == "spotlight"
    assert _stored(svc, main["id"]) == main_before


@pytest.mark.asyncio
async def test_a_claim_never_hands_back_a_row_of_another_lane(svc, monkeypatch, caplog):
    """Defence in depth: a read that lost its lane filter (or a hand edit) must not hand the main worker the
    spotlight's day — a ledger error (503), logged at ERROR, never the row."""
    import logging

    _spot(monkeypatch)
    spot, _ = await _claim_lane(svc, "spotlight")

    async def unfiltered(run_date, lane="main"):
        return dict(_stored(svc, spot["id"]))

    monkeypatch.setattr(svc, "get_run_by_date", unfiltered)
    svc.fake.tables[mrs.RUNS].rows.append({"id": str(uuid.uuid4()), "run_date": "2026-09-17",
                                           "status": "in_progress", "attempts": 1, "metadata": {}})
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(mrs.MarketingRunError, match="is lane 'spotlight', not 'main'"):
            await _claim_lane(svc, "main")
    assert any("REFUSED" in r.getMessage() and spot["id"] in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_the_sweep_closes_an_abandoned_spotlight_run_and_names_its_lane(svc, monkeypatch):
    _spot(monkeypatch)
    stamp = (NOW - timedelta(days=5)).isoformat()
    for lane in ("main", "spotlight"):
        row = {"id": f"{lane}-run", "run_date": "2026-09-12", "status": "in_progress", "stage": "voiced",
               "attempts": 1, "metadata": {}, "started_at": stamp, "updated_at": stamp}
        if lane != "main":
            row["lane"] = lane
        svc.fake.tables[mrs.RUNS].rows.append(row)
    await _claim_lane(svc, "spotlight")
    main_row, spot_row = _stored(svc, "main-run"), _stored(svc, "spotlight-run")
    assert main_row["status"] == spot_row["status"] == "failed"
    # the main run's text is what it always was; the spotlight's names its lane
    assert main_row["last_error"].startswith("abandoned outside the claim window: run_date 2026-09-12 (today ")
    assert spot_row["last_error"].startswith("abandoned outside the claim window: run_date 2026-09-12 lane "
                                             "spotlight (today ")


# ── assets: the lane's folder, and no cross-run adoption ─────────────────────


@pytest.mark.asyncio
async def test_a_spotlight_run_registers_under_its_own_folder_and_identical_bytes_make_two_rows(svc, monkeypatch):
    _spot(monkeypatch)
    main, _ = await _claim_lane(svc, "main")
    spot, _ = await _claim_lane(svc, "spotlight")
    a_main, up_main = await svc.register_asset(main["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=12,
                                               claim=_holder(svc, main["id"]))
    a_spot, up_spot = await svc.register_asset(spot["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=12,
                                               claim=_holder(svc, spot["id"]))
    assert a_main["storage_path"] == "2026-09-17/manifest-aaaaaaaaaaaaaaaa.json"
    assert a_spot["storage_path"] == "2026-09-17/spotlight/manifest-aaaaaaaaaaaaaaaa.json"
    assert up_main["path"] == a_main["storage_path"] and up_spot["path"] == a_spot["storage_path"]
    assert a_main["id"] != a_spot["id"] and (a_main["run_id"], a_spot["run_id"]) == (main["id"], spot["id"])
    # the spotlight object verifies and completes like any other (the nested prefix lists fine)
    svc.fake.objects.add(a_spot["storage_path"])
    done = await svc.complete_asset(a_spot["id"], claim=_asset_holder(svc, a_spot["id"]))
    assert done["status"] == "ready"
    back = await svc.read_back(spot["id"], claim=_holder(svc, spot["id"]))
    assert back["lane"] == "spotlight" and [a["id"] for a in back["assets"]] == [a_spot["id"]]
    assert back["assets"][0]["public_url"].endswith("/marketing-media/2026-09-17/spotlight/manifest-aaaaaaaaaaaaaaaa.json")
    assert (await svc.read_back(main["id"], claim=_holder(svc, main["id"])))["lane"] == "main"
    # the same bytes again on the spotlight run: its own row, no re-upload
    again, upload = await svc.register_asset(spot["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=12,
                                             claim=_holder(svc, spot["id"]))
    assert again["id"] == a_spot["id"] and upload is None


@pytest.mark.asyncio
async def test_register_asset_never_adopts_another_runs_row(svc, monkeypatch, caplog):
    import logging

    _spot(monkeypatch)
    spot, _ = await _claim_lane(svc, "spotlight")
    path = storage_path_for(_SPOT_DAY, "manifest", SHA, "json", lane="spotlight")
    stranger = {"id": str(uuid.uuid4()), "run_id": str(uuid.uuid4()), "kind": "manifest", "storage_path": path,
                "content_type": "application/json", "bytes": 12, "sha256": SHA, "status": "ready", "metadata": {}}
    svc.fake.tables[mrs.ASSETS].rows.append(stranger)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(MarketingRequestInvalid, match="another run; not adopted"):
            await svc.register_asset(spot["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=12,
                                     claim=_holder(svc, spot["id"]))
    assert any("REFUSED" in r.getMessage() and stranger["run_id"] in r.getMessage() for r in caplog.records)
    assert svc.fake.tables[mrs.ASSETS].rows == [stranger]


@pytest.mark.asyncio
async def test_a_run_whose_lane_does_not_read_back_is_refused_not_guessed(svc, monkeypatch):
    row, _ = await svc.claim_run(_SPOT_DAY, worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    _stored(svc, row["id"])["lane"] = "morning"
    with pytest.raises(MarketingRequestInvalid, match="unknown lane 'morning'"):
        await svc.register_asset(row["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=12,
                                 claim=_holder(svc, row["id"]))
    with pytest.raises(MarketingRequestInvalid, match="unknown lane 'morning'"):
        await svc.read_back(row["id"], claim=_holder(svc, row["id"]))
    assert svc.fake.tables[mrs.ASSETS].rows == []


# ── posts: the lane's keys, its gates, and no cross-run adoption ─────────────


async def _spot_template_run(svc, monkeypatch, *, template="money_map", klass="F", lane="spotlight"):
    monkeypatch.setattr(mrs.news_templates, "revalidate", lambda *_a, **_k: [])
    row, _ = await _claim_lane(svc, lane)
    await svc.insert_script({"run_id": row["id"], "status": "accepted", "template_id": template,
                             "source_ref": f"news:{template}:COST:2025", "fact_sheet": {},
                             "output": {"posts": {p: _server_copy(p) for p in ("x", "bluesky")},
                                        "content_class": klass, "authorship": "template", "series": template}})
    return row


_TEXT_SPECS = [{"platform": "x", "format": "text"}, {"platform": "bluesky", "format": "text"}]


@pytest.mark.asyncio
async def test_a_spotlight_runs_posts_carry_the_lane_in_their_keys(svc, monkeypatch):
    _spot(monkeypatch)
    main = await _spot_template_run(svc, monkeypatch, lane="main")
    spot = await _spot_template_run(svc, monkeypatch)
    m_posts = await svc.create_posts(main["id"], _TEXT_SPECS, claim=_holder(svc, main["id"]))
    s_posts = await svc.create_posts(spot["id"], _TEXT_SPECS, claim=_holder(svc, spot["id"]))
    assert [p["idempotency_key"] for p in m_posts] == ["2026-09-17:x:text", "2026-09-17:bluesky:text"]
    assert [p["idempotency_key"] for p in s_posts] == ["2026-09-17:spotlight:x:text",
                                                       "2026-09-17:spotlight:bluesky:text"]
    assert all(mrs.post_lane(p) == "spotlight" and mrs.post_run_date(p) == _SPOT_DAY for p in s_posts)
    assert all(p["status"] == "pending_review" and p["run_id"] == spot["id"] for p in s_posts)
    # a retry adopts its OWN rows through the key
    again = await svc.create_posts(spot["id"], _TEXT_SPECS, claim=_holder(svc, spot["id"]))
    assert [p["id"] for p in again] == [p["id"] for p in s_posts] and len(svc.fake.tables[mrs.POSTS].rows) == 4


@pytest.mark.asyncio
async def test_create_posts_never_adopts_another_runs_post_on_its_key(svc, monkeypatch, caplog):
    import logging

    _spot(monkeypatch)
    spot = await _spot_template_run(svc, monkeypatch)
    _p5_post(svc, status="pending_review", key="2026-09-17:spotlight:x:text")     # another run's row on the key
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(MarketingRequestInvalid, match="already belongs to another run"):
            await svc.create_posts(spot["id"], _TEXT_SPECS[:1], claim=_holder(svc, spot["id"]))
    assert any("not adopted" in r.getMessage() for r in caplog.records)
    assert [p["run_id"] for p in svc.fake.tables[mrs.POSTS].rows if p["run_id"] == spot["id"]] == []


@pytest.mark.asyncio
async def test_a_spotlight_template_is_refused_once_the_lane_is_switched_off(svc, monkeypatch, caplog):
    import logging

    from app.api.error_response import ErrorCode, classify_exception

    _spot(monkeypatch)
    spot = await _spot_template_run(svc, monkeypatch)
    main = await _spot_template_run(svc, monkeypatch, lane="main")
    _spot(monkeypatch, on=False)
    real_list_assets = svc.list_assets

    async def no_asset_read(run_id):
        raise AssertionError("the lane refusal comes before any asset read")

    monkeypatch.setattr(svc, "list_assets", no_asset_read)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(mrs.MarketingTemplateRefused, match="MARKETING_SPOTLIGHT_ENABLED") as ei:
            await svc.create_posts(spot["id"], _TEXT_SPECS, claim=_holder(svc, spot["id"]))
    assert classify_exception(ei.value) == (ErrorCode.MARKETING_TEMPLATE_REFUSED, 409)
    assert any("TEMPLATE REFUSED" in r.getMessage() and spot["id"] in r.getMessage() for r in caplog.records)
    assert svc.fake.tables[mrs.POSTS].rows == []
    # the main lane's identical template that day is NOT gated by the spotlight's switch
    monkeypatch.setattr(svc, "list_assets", real_list_assets)
    posts = await svc.create_posts(main["id"], _TEXT_SPECS, claim=_holder(svc, main["id"]))
    assert [p["idempotency_key"] for p in posts] == ["2026-09-17:x:text", "2026-09-17:bluesky:text"]


@pytest.mark.parametrize("raw, ok", [("ceo_buys,insider_buys,thirteen_f,money_map", True),
                                     ("ceo_buys,insider_buys,thirteen_f", False), ("", False)])
@pytest.mark.asyncio
async def test_the_series_kill_switch_gates_the_spotlight_lane_too(svc, monkeypatch, raw, ok):
    """MARKETING_NEWS_SERIES ∩ the shipped series is the ONE per-series kill switch, for both lanes: a series pulled
    in an emergency is never posted by the spotlight run either."""
    _spot(monkeypatch)
    spot = await _spot_template_run(svc, monkeypatch)
    monkeypatch.setattr(mrs.settings, "MARKETING_NEWS_SERIES", raw)      # pulled after the claim (an emergency)
    if ok:
        assert len(await svc.create_posts(spot["id"], _TEXT_SPECS, claim=_holder(svc, spot["id"]))) == 2
    else:
        with pytest.raises(mrs.MarketingTemplateRefused, match="MARKETING_NEWS_SERIES"):
            await svc.create_posts(spot["id"], _TEXT_SPECS, claim=_holder(svc, spot["id"]))
        assert svc.fake.tables[mrs.POSTS].rows == []


@pytest.mark.asyncio
async def test_a_lesson_on_the_spotlight_lane_is_a_422_never_a_post(svc, monkeypatch):
    """The lane never writes a lesson (its chain ends in a skip): a class-A script on it is a contract breach,
    refused before the judge gate and any read of the run's media."""
    _spot(monkeypatch)
    spot, _ = await _claim_lane(svc, "spotlight")
    await _accept_script(svc, spot["id"], ["x"])
    with pytest.raises(MarketingRequestInvalid, match="spotlight lane"):
        await svc.create_posts(spot["id"], [{"platform": "x", "format": "text"}], claim=_holder(svc, spot["id"]))
    assert svc.fake.tables[mrs.POSTS].rows == []


@pytest.mark.asyncio
async def test_an_expiring_spotlight_post_names_its_lane_and_a_main_alert_is_unchanged(svc):
    t = _P5_TODAY
    day = t - timedelta(days=3)
    main = _p5_post(svc, status="approved", key=f"{day.isoformat()}:x:text", metadata={"dry_run": False})
    spot = _p5_post(svc, status="approved", key=f"{day.isoformat()}:spotlight:x:text", metadata={"dry_run": False})
    fresh = _p5_post(svc, status="approved", key=f"{t.isoformat()}:spotlight:x:text", metadata={"dry_run": False})
    assert await svc.expire_stale_posts(t) == 2
    m, s = _live_post(svc, main["id"])["metadata"], _live_post(svc, spot["id"])["metadata"]
    assert f"(run {day.isoformat()}) — it was approved but never went out" in m["alert_text"]
    assert f"(run {day.isoformat()} · spotlight) — it was approved but never went out" in s["alert_text"]
    assert _live_post(svc, fresh["id"])["status"] == "approved"          # a spotlight key's date decides


# ── the script rows and the readers keyed by run_date ────────────────────────


@pytest.mark.asyncio
async def test_insert_script_takes_its_lane_from_the_run_in_one_place(svc, monkeypatch):
    _spot(monkeypatch)
    main, _ = await _claim_lane(svc, "main")
    spot, _ = await _claim_lane(svc, "spotlight")
    inserted = []
    real = svc.fake.tables[mrs.SCRIPTS].insert

    def spy(payload):
        inserted.append(dict(payload))
        return real(payload)

    monkeypatch.setattr(svc.fake.tables[mrs.SCRIPTS], "insert", spy)
    reads = _counting_reads(monkeypatch)
    # with the run in hand: no extra read; without it: one read of the run
    await svc.insert_script({"run_id": main["id"], "run_date": "2026-09-17", "status": "rest_day"}, run=main)
    await svc.insert_script({"run_id": spot["id"], "run_date": "2026-09-17", "status": "rest_day"})
    assert reads == ["insert_script", "get_run", "insert_script"]
    assert "lane" not in inserted[0] and inserted[1]["lane"] == "spotlight"      # main body byte for byte
    # a row naming its own lane passes; naming the other lane, or the wrong run passed, is refused
    other, _ = await svc.claim_run(_SPOT_DAY - timedelta(days=1), worker_version="t", dry_run=True, now=NOW,
                                   claim_nonce=_n())
    with pytest.raises(mrs.MarketingRunError, match="the row says 'spotlight'"):
        await svc.insert_script({"run_id": other["id"], "status": "rest_day", "lane": "spotlight"})
    with pytest.raises(mrs.MarketingRunError, match="is not run"):
        await svc.insert_script({"run_id": other["id"], "status": "rest_day"}, run=spot)
    with pytest.raises(MarketingRunNotFound):
        await svc.insert_script({"run_id": str(uuid.uuid4()), "status": "rest_day"})
    created, ours = await svc.insert_script({"run_id": other["id"], "status": "rest_day", "lane": "main"})
    assert ours and "lane" not in inserted[-1]


@pytest.mark.asyncio
async def test_list_runs_between_reads_both_lanes_main_first_within_a_day(svc, monkeypatch):
    _spot(monkeypatch, days="mon,tue,wed,thu,fri,sat,sun")
    for d in (date(2026, 9, 17), date(2026, 9, 16)):
        await svc.claim_run(d, worker_version="t", dry_run=True, now=NOW, claim_nonce=_n(), lane="spotlight")
        await svc.claim_run(d, worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    reads = []
    real_limit = _Query.limit

    def spy(self, n):
        reads.append(n)
        return real_limit(self, n)

    monkeypatch.setattr(_Query, "limit", spy)
    got = await svc.list_runs_between(date(2026, 9, 16), date(2026, 9, 17))
    assert [(r["run_date"], mrs.run_lane(r)) for r in got] == [
        ("2026-09-16", "main"), ("2026-09-16", "spotlight"), ("2026-09-17", "main"), ("2026-09-17", "spotlight")]
    # the window's days × RUNS_PER_DAY_MAX (migration 215: a day's own run of each lane plus the owner's replacements;
    # was days × lanes — review L7(c), the looser bound accepted)
    assert reads == [2 * (schemas.RUNS_PER_DAY_MAX + len(schemas.STUDIO_LANES))]     # migration 222: the weekend stories
    assert [mrs.run_lane(r) for r in await svc.list_runs_between("2026-09-17", "2026-09-17")] == ["main", "spotlight"]


async def _script_on(svc, run, ref, *, created_at=None, status="selected"):
    row = {"run_id": run["id"], "run_date": run["run_date"], "status": status, "source_ref": ref}
    if created_at:
        row["created_at"] = created_at
    await svc.insert_script(row, run=run)


@pytest.mark.asyncio
async def test_recent_source_refs_sees_the_same_days_other_lane_and_never_its_own(svc, monkeypatch):
    _spot(monkeypatch, days="mon,tue,wed,thu,fri,sat,sun")
    d0, d1 = date(2026, 9, 16), _SPOT_DAY
    runs = {}
    for d in (d0, d1):
        for lane in ("main", "spotlight"):
            runs[(d, lane)], _ = await _claim_lane(svc, lane, day=d)
    # d0's spotlight row is INSERTED first but CREATED earlier: the store's order is the insertion order (the fake's
    # ORDER BY run_date is stable), so only the (run_date, created_at) sort puts the main lane's newer pick first —
    # the order the digest runway (`_rows_of_today`) relies on (lane review: the tie-break was unpinned).
    await _script_on(svc, runs[(d0, "spotlight")], "news:money_map:AAA:2025", created_at="2026-09-16T14:00:00+00:00")
    await _script_on(svc, runs[(d0, "main")], "lesson:a", created_at="2026-09-16T20:00:00+00:00")
    await _script_on(svc, runs[(d1, "spotlight")], "news:money_map:BBB:2025", created_at="2026-09-17T14:00:00+00:00")
    # without a lane: exactly what it always read — strictly before the day, a day's two picks newest first
    assert [r["source_ref"] for r in svc.fake.tables[mrs.SCRIPTS].rows][:2] == ["news:money_map:AAA:2025", "lesson:a"]
    assert await svc.recent_source_refs(d1, 10) == ["lesson:a", "news:money_map:AAA:2025"]
    # the MAIN lane at 16:00: the spotlight's 10:00 pick of the SAME day comes first
    assert await svc.recent_source_refs(d1, 10, lane="main") == [
        "news:money_map:BBB:2025", "lesson:a", "news:money_map:AAA:2025"]
    assert await svc.recent_source_refs(d1, 1, lane="main") == ["news:money_map:BBB:2025"]
    # the SPOTLIGHT lane never reads its own same-day row; it sees the main's once that exists
    assert await svc.recent_source_refs(d1, 10, lane="spotlight") == ["lesson:a", "news:money_map:AAA:2025"]
    await _script_on(svc, runs[(d1, "main")], "lesson:b")
    assert await svc.recent_source_refs(d1, 10, lane="spotlight") == ["lesson:b", "lesson:a", "news:money_map:AAA:2025"]
    assert await svc.recent_source_refs(d1, 0, lane="main") == []
    with pytest.raises(MarketingRequestInvalid):
        await svc.recent_source_refs(d1, 3, lane="noon")


@pytest.mark.asyncio
async def test_lane_scripts_between_reads_the_accepted_scripts_of_both_lanes_bounded(svc, monkeypatch):
    _spot(monkeypatch, days="mon,tue,wed,thu,fri,sat,sun")
    d0, d1 = date(2026, 9, 16), _SPOT_DAY
    m0, _ = await _claim_lane(svc, "main", day=d0)
    s1, _ = await _claim_lane(svc, "spotlight", day=d1)
    m1, _ = await _claim_lane(svc, "main", day=d1)
    await _script_on(svc, m0, "news:money_map:AAA:2025", status="accepted")
    await _script_on(svc, s1, "news:money_map:BBB:2025", status="accepted")
    await _script_on(svc, m1, "lesson:a", status="generating")              # not accepted: not read
    got = await svc.lane_scripts_between(d0, d1)
    assert [(r["run_date"], r["lane"], r["source_ref"]) for r in got] == [
        ("2026-09-16", "main", "news:money_map:AAA:2025"), ("2026-09-17", "spotlight", "news:money_map:BBB:2025")]
    # migration 215: each row also names its run's replacement number (0: a day's own run)
    assert set(got[0]) == {"run_id", "run_date", "lane", "replacement", "source_ref", "template_id", "output"}
    assert [r["replacement"] for r in got] == [0, 0]
    assert await svc.lane_scripts_between(d1, d0) == []
    # past the (days × RUNS_PER_DAY_MAX) bound: refused, never a partial window
    for _ in range(schemas.RUNS_PER_DAY_MAX):
        svc.fake.tables[mrs.SCRIPTS].rows.append({"run_id": str(uuid.uuid4()), "run_date": "2026-09-17",
                                                  "status": "accepted", "source_ref": "x"})
    with pytest.raises(mrs.MarketingRunError, match="lane_scripts_between"):
        await svc.lane_scripts_between(d1, d1)


# ── C0 (2026-11-16): the last Form 4 window an insider spotlight CHECKED (the next window's start) ─────────────────
# Replaces B2's "previous run of the lane": a 13F-led Saturday checks no Form 4 window, so the next window must start
# after the last one CHECKED (recorded on the series' trail entry), never at the previous run's date.


def _checked_script(svc, day: str, *, lane: Optional[str] = "spotlight", window=None, series="insider_spotlight",
                    status="accepted", extra_trail=(), **extra) -> None:
    """A script row of `lane` on `day` whose selection trail holds `series`' entry, with `window` (start, end) recorded
    when given (an entry without it when None), plus `extra_trail` entries."""
    entry: Dict[str, Any] = {"series": series, "outcome": "no_candidates"}
    if window is not None:
        entry[mrs.TRAIL_WINDOW_KEY] = window if isinstance(window, dict) else {"start": window[0], "end": window[1]}
    row = {"run_id": str(uuid.uuid4()), "run_date": day, "status": status,
           "fact_sheet": {"selection": {"trail": [*extra_trail, entry]}}, **extra}
    if lane is not None:
        row["lane"] = lane
    svc.fake.tables[mrs.SCRIPTS].rows.append(row)


@pytest.mark.asyncio
async def test_last_checked_window_is_the_newest_recorded_one_of_the_lane_inside_the_bound(svc):
    before = date(2026, 11, 24)
    assert await svc.last_checked_window("spotlight", "insider_spotlight", before=before, within_days=14) is None
    _checked_script(svc, "2026-11-12", window=("2026-11-05", "2026-11-11"))                   # older
    _checked_script(svc, "2026-11-19", window=("2026-11-16", "2026-11-18"), status="rejected")  # newest recorded
    # the 13F-led Saturday: no insider window recorded (its trail chose the 13F spotlight) — passed over
    _checked_script(svc, "2026-11-21", series="thirteen_f_spotlight")
    # a main-lane row, the run date itself and a later row: never read
    _checked_script(svc, "2026-11-20", lane=None, window=("2026-11-19", "2026-11-19"))
    _checked_script(svc, "2026-11-24", window=("2026-11-20", "2026-11-23"))
    _checked_script(svc, "2026-11-25", window=("2026-11-24", "2026-11-24"))
    got = await svc.last_checked_window("spotlight", "insider_spotlight", before=before, within_days=14)
    assert got == (date(2026, 11, 16), date(2026, 11, 18))
    # the bound: a window recorded only on a row before it is none
    assert await svc.last_checked_window("spotlight", "insider_spotlight", before=before, within_days=2) is None
    # the main lane's own read sees the main row
    assert await svc.last_checked_window("main", "insider_spotlight", before=before, within_days=14) == (
        date(2026, 11, 19), date(2026, 11, 19))


@pytest.mark.parametrize("window", [
    {"start": "2026-11-18", "end": "2026-11-16"},          # inverted
    {"start": "2026-11-16", "end": "2026-11-19"},          # ends on its own run date (not before it)
    {"start": "2026-11-01", "end": "2026-11-18"},          # longer than a week
    {"start": "2026-11-16"}, {"start": 1, "end": 2}, {"start": "soon", "end": "2026-11-18"}, "junk", None,
])
@pytest.mark.asyncio
async def test_a_recorded_window_that_does_not_read_back_is_passed_over_for_an_older_one(svc, caplog, window):
    """Never a guessed later start that could skip filings: a junk window on the newest row is passed over (WARNING
    naming the row) for the next older recorded one."""
    _checked_script(svc, "2026-11-12", window=("2026-11-05", "2026-11-11"))
    row_window = window if isinstance(window, dict) else {"bad": window}
    _checked_script(svc, "2026-11-19", window=row_window)
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        got = await svc.last_checked_window("spotlight", "insider_spotlight", before=date(2026, 11, 24),
                                            within_days=14)
    assert got == (date(2026, 11, 5), date(2026, 11, 11))
    assert any("does not read back" in r.getMessage() and "2026-11-19" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_last_checked_window_reads_once_and_bounded(svc, monkeypatch):
    _checked_script(svc, "2026-11-19", window=("2026-11-16", "2026-11-18"))
    seen: List[Any] = []
    real_select = svc.fake.tables[mrs.SCRIPTS].select

    def spy(*cols):
        q = real_select(*cols)
        real_limit = q.limit

        def limit(n):
            seen.append((cols, n))
            return real_limit(n)

        q.limit = limit
        return q

    monkeypatch.setattr(svc.fake.tables[mrs.SCRIPTS], "select", spy)
    assert await svc.last_checked_window("spotlight", "insider_spotlight", before=date(2026, 11, 24),
                                         within_days=14) == (date(2026, 11, 16), date(2026, 11, 18))
    assert seen == [(("run_id,run_date,fact_sheet",), 15)]
    # past the bound (one script per run, one run per (day, lane)): refused, never a partial answer
    for i in range(14):
        _checked_script(svc, f"2026-11-{10 + i % 9:02d}")
    with pytest.raises(mrs.MarketingRunError, match="last_checked_window"):
        await svc.last_checked_window("spotlight", "insider_spotlight", before=date(2026, 11, 24), within_days=14)


@pytest.mark.parametrize("kw, exc", [
    ({"lane": "side"}, mrs.MarketingRequestInvalid), ({"series": "lesson"}, ValueError), ({"series": None}, ValueError),
    ({"within_days": 0}, ValueError), ({"within_days": -1}, ValueError), ({"within_days": True}, ValueError),
    ({"within_days": 7.0}, ValueError), ({"before": datetime(2026, 11, 19, 10)}, ValueError),
    ({"before": "soon"}, ValueError),
])
@pytest.mark.asyncio
async def test_last_checked_window_refuses_a_bad_argument_before_any_read(svc, monkeypatch, kw, exc):
    async def no_read(*_a, **_k):
        raise AssertionError("no read before the arguments are checked")

    monkeypatch.setattr(mrs, "_exec", no_read)
    args = {"lane": "spotlight", "series": "insider_spotlight", "before": date(2026, 11, 19), "within_days": 7, **kw}
    lane, series = args.pop("lane"), args.pop("series")
    with pytest.raises(exc):
        await svc.last_checked_window(lane, series, **args)


@pytest.mark.parametrize("stored", [None, "junk", "2026-11-30", "2026-11-01"],
                         ids=["null", "not_a_day", "after_the_bound", "before_the_bound"])
@pytest.mark.asyncio
async def test_last_checked_window_never_guesses_a_day_that_does_not_read_back(svc, monkeypatch, stored):
    """A row whose run date is unreadable, or outside what the read asked for (a filter PostgREST did not apply),
    RAISES — a window built on a guessed date could skip filings."""
    class Answer:
        data = [{"run_id": "r", "run_date": stored, "fact_sheet": {}}]

    async def fake_exec(query, *, op, **ids):
        return Answer()

    monkeypatch.setattr(mrs, "_exec", fake_exec)
    with pytest.raises(mrs.MarketingRunError, match="last_checked_window"):
        await svc.last_checked_window("spotlight", "insider_spotlight", before=date(2026, 11, 19), within_days=7)


@pytest.mark.asyncio
async def test_last_checked_window_raises_on_a_failed_read(svc, monkeypatch):
    """A failed read is a MarketingRunError naming the operation, the lane and the day — never None (nothing checked)."""
    async def boom(_query):
        raise RuntimeError("520 from the edge")

    monkeypatch.setattr(mrs, "sb_exec", boom)
    with pytest.raises(mrs.MarketingRunError) as err:
        await svc.last_checked_window("spotlight", "insider_spotlight", before=date(2026, 11, 19), within_days=7)
    assert "last_checked_window failed" in str(err.value) and "lane=spotlight" in str(err.value)
    assert "before=2026-11-19" in str(err.value) and "520 from the edge" in str(err.value)


def test_the_trail_window_key_is_one_name_in_both_modules():
    from app.services.marketing import script_service as ss

    assert mrs.TRAIL_WINDOW_KEY == ss.TRAIL_WINDOW_KEY == "window"
    # and the run / post series_trail mirrors never carry it
    script = {"fact_sheet": {"selection": {"trail": [
        {"series": "insider_spotlight", "outcome": "no_candidates", "window": {"start": "2026-11-16",
                                                                               "end": "2026-11-18"}}]}}}
    assert mrs._series_trail(script) == [{"series": "insider_spotlight", "outcome": "no_candidates"}]


# ══ 2026-11-15: the `feature` picture (the spotlight series) — only a `layout_feature` holder registers one ══════

_FEATURE_SPEC = {"layout": "feature", "version": 1, "kicker": "FILED NOV 17–18 · FORM 4", "footer": _B2_FOOTER,
                 "header": {"logo": "GME", "name": "GameStop", "chip": "GME"}, "figure": "$2M",
                 "figure_label": "of stock, per the Form 4", "headline": "GameStop's CEO disclosed buying stock",
                 "facts": [{"label": "Shares", "value": "14K"},
                           {"label": "Cost per share, as filed", "value": "$142.10–$143.85"}]}
#: A drop-2b `pair` picture whose investee has no logo (only GME is in _B2_LOGOS): registered as before, whatever the
#: holder declared — the new check is the feature layout's alone.
_PAIR_SPEC = {"layout": "pair", "version": 1, "kicker": "COMPANY STAKES", "footer": _B2_FOOTER,
              "left": {"logo": "GME", "name": "GameStop"}, "right": {"name": "Nscale"}, "figure": "$777.4M",
              "label": "invested"}


async def _register_template_image(svc, rid: str, spec: Dict[str, Any]) -> Dict[str, Any]:
    meta = {"onscreen_text": template_onscreen.image_strings(spec, _B2_LOGOS), "image_role": schemas.IMAGE_ROLE_POST}
    asset, _ = await svc.register_asset(rid, kind="card", ext="jpg", sha256="f" * 64, size_bytes=1, metadata=meta,
                                        claim=_holder(svc, rid))
    return asset


def test_the_feature_and_pair_fixtures_validate():
    for spec in (_FEATURE_SPEC, _PAIR_SPEC):
        assert template_onscreen.validate_image_spec(spec, template_onscreen.logo_keys(_B2_LOGOS),
                                                     footer=_B2_FOOTER) is None


@pytest.mark.parametrize("caps, accepted", [
    (tuple(schemas.WORKER_CAPABILITIES), True),
    (("layout_feature",), True),
    (("post_image", "news_templates", "layouts_2b", "video_v2"), False),     # the Batch 2 worker: no feature
    ((), False),                                                              # an older image: declared nothing
])
@pytest.mark.asyncio
async def test_a_feature_picture_registers_only_from_a_holder_that_declared_layout_feature(svc, caplog, caps, accepted):
    """The server never freezes a feature picture's image posts for a holder without `layout_feature`
    (script_service), so one registered by such a holder is contract drift: 422 (never retried), logged at ERROR
    with the run and what the holder declared — never accepted on the worker's word. The capability is the one the
    run's CURRENT claim recorded (a re-claim by an older image during the day takes it away)."""
    import logging

    rid = await _b2_template_run(svc, [], capabilities=caps,
                                 tamper=lambda o: o.update(image_spec=copy.deepcopy(_FEATURE_SPEC)))
    if accepted:
        asset = await _register_template_image(svc, rid, _FEATURE_SPEC)
        assert asset["kind"] == "card" and asset["metadata"]["image_role"] == schemas.IMAGE_ROLE_POST
        return
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(MarketingRequestInvalid, match="layout_feature"):
            await _register_template_image(svc, rid, _FEATURE_SPEC)
    hits = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR and "'feature' picture" in r.getMessage()]
    assert len(hits) == 1 and rid in hits[0] and "layout_feature" in hits[0]
    assert not [a for a in svc.fake.tables[mrs.ASSETS].rows if a.get("run_id") == rid and a.get("kind") == "card"]


@pytest.mark.parametrize("caps", [(), ("post_image", "news_templates")])
@pytest.mark.asyncio
async def test_the_other_layouts_register_exactly_as_before_whatever_the_holder_declared(svc, caps):
    """No over-block: the new check is the `feature` layout's ALONE — a spotlight or a drop-2b `pair` picture
    registers from a holder that declared neither `layout_feature` nor `layouts_2b`, byte for byte as before."""
    for day, spec in ((date(2026, 9, 17), _B2_SPEC), (date(2026, 9, 18), _PAIR_SPEC)):
        rid = await _b2_template_run(svc, [], capabilities=caps, day=day,
                                     tamper=lambda o, spec=spec: o.update(image_spec=copy.deepcopy(spec)))
        asset = await _register_template_image(svc, rid, spec)
        assert asset["kind"] == "card"


@pytest.mark.asyncio
async def test_the_feature_check_is_a_default_closed_keyword():
    """`_check_template_image_text` called without the holder's capabilities (a future caller that forgets them)
    refuses a feature picture — fail closed — and checks every other layout as before."""
    output = {"image_footer": _B2_FOOTER, "image_spec": copy.deepcopy(_FEATURE_SPEC), "logos": copy.deepcopy(_B2_LOGOS)}
    drawn = template_onscreen.image_strings(_FEATURE_SPEC, _B2_LOGOS)
    with pytest.raises(MarketingRequestInvalid, match="layout_feature"):
        mrs.MarketingRunService._check_template_image_text("r1", output, drawn)
    mrs.MarketingRunService._check_template_image_text("r1", output, drawn, capabilities=frozenset({"layout_feature"}))
    plain = {**output, "image_spec": copy.deepcopy(_B2_SPEC)}
    mrs.MarketingRunService._check_template_image_text("r1", plain, template_onscreen.image_strings(_B2_SPEC, _B2_LOGOS))


def test_a_feature_picture_is_never_a_data_card_on_the_server():
    """Owner decision 5 (2026-11-15): the cost per share on a feature picture never reaches a video — so the
    server never offers it as the data card: `data_card_strings` (the freeze's, the read-back's and the on-screen
    check's ONE predicate) is None for it, while the same output with a spotlight picture has its strings."""
    output = {"authorship": "template", "image_footer": _B2_FOOTER, "image_spec": copy.deepcopy(_FEATURE_SPEC),
              "logos": copy.deepcopy(_B2_LOGOS), "post_formats": {"tiktok": "video"}}
    assert template_onscreen.validate_image_spec(output["image_spec"], template_onscreen.logo_keys(_B2_LOGOS),
                                                 footer=_B2_FOOTER) is None
    assert mrs.data_card_strings(output) is None
    assert mrs.data_card_strings({**output, "image_spec": copy.deepcopy(_B2_SPEC)})       # anti-vacuity


@pytest.mark.asyncio
async def test_a_feature_picture_frozen_with_a_data_card_allows_no_picture_strings_on_the_video(svc):
    """A hand-edited row that froze `data_card` on a feature template: the video may NOT draw the picture's
    strings (the cost per share among them) — 422 — while today's video (no picture strings) registers."""
    rid = await _b2_template_run(svc, ["data_card"], capabilities=tuple(schemas.WORKER_CAPABILITIES),
                                 tamper=lambda o: o.update(image_spec=copy.deepcopy(_FEATURE_SPEC)))
    with pytest.raises(MarketingRequestInvalid):
        await _register_video(svc, rid, _template_drawn("$142.10–$143.85"))
    rid2 = await _b2_template_run(svc, ["data_card"], capabilities=tuple(schemas.WORKER_CAPABILITIES),
                                  day=date(2026, 9, 18),
                                  tamper=lambda o: o.update(image_spec=copy.deepcopy(_FEATURE_SPEC)))
    await _register_video(svc, rid2, _template_drawn())


# ══ Post art (workstream C, slice C3, 2026-11-16): the ledger half of the per-post art ══════════════════════════════
#
# Owner decisions 2026-11-15 ("Google draws, Claude checks", "Picture and video cover", main lane "Video cover now,
# pictures later"): `store_art` keeps a PASSED picture content-addressed and immutable (the logos precedent, no asset
# row); `art_usage_between` / `art_spend_between` read the month's spend from `output.art.usage` (two runs a day, no
# migration); a drawn surface DECLARES the art it drew (the post image's `art_sha256`, the video's
# `opening_art_sha256`) and the server checks it against the accepted output's record; `art_note` is what every post
# notes. Art is never required: no declaration registers exactly as before.

import hashlib  # noqa: E402
import io  # noqa: E402
import logging  # noqa: E402

from app.services.marketing import post_art  # noqa: E402

_ART_SUPA = "https://sb.example"
_ART_SHA = hashlib.sha256(b"the accepted art").hexdigest()
_ART_OTHER_SHA = hashlib.sha256(b"another picture").hexdigest()
_ART_USAGE = {"images": 1, "images_uncertain": 0, "image_micros": 134_000, "image_model": "gemini-3-pro-image",
              "claude": {"claude-opus-5-5": {"input": 3000, "output": 2000, "cache_read": 0, "cache_write": 0}},
              "claude_uncertain": {}}


@pytest.fixture
def art_settings(monkeypatch):
    from test_marketing_post_art import keep_art_on_money_map

    for name, value in {"SUPABASE_URL": _ART_SUPA, "MARKETING_MEDIA_BUCKET": "marketing-media",
                        "MARKETING_ART_IMAGE_MICROS": 134_000, "CAYDEX_CLAUDE_MAX_TOKENS": 16000}.items():
        monkeypatch.setattr(mrs.settings, name, value)
    # owner decision 2026-11-20 ("use it nowhere for now"): no shipped series carries art — the kept declaration
    # checks are exercised on the Money Map, put back into the art set for the test only (the shipped sets' own
    # refusal: test_as_shipped_a_money_map_output_may_declare_art_on_neither_surface)
    keep_art_on_money_map(monkeypatch)


def _art_usage(**over) -> Dict[str, Any]:
    usage = {**copy.deepcopy(_ART_USAGE), **over}
    usage.setdefault("estimated_micros", post_art.estimated_micros(usage))
    return usage


def _art_record(sha: str = _ART_SHA, *, status: str = "ok", surfaces=("picture", "cover"), **over) -> Dict[str, Any]:
    """An art record as `post_art.make_post_art` writes it (ok: the stored picture's five keys too)."""
    rec: Dict[str, Any] = {
        "version": post_art.ART_VERSION, "status": status, "reason": None if status == "ok" else "check_failed",
        "company": {"symbol": "GME", "name": "GameStop"}, "surfaces": list(surfaces), "facts": {"company": "GameStop"},
        "subject": "a heavy steel bank vault door standing half open, blank and unmarked", "treatment": "duotone_press",
        "treatment_source": "brief", "palette": "blueprints", "prompt_sha1": "abc", "redraw_prompt_sha1": None,
        "briefs": 1, "attempts": 1, "checks": [{"pass": True, "flags": [], "notes": ""}],
        "models": {"brief": "claude-opus-5-5", "check": "claude-opus-5-5", "image": "gemini-3-pro-image"},
        "usage": _art_usage(), "seconds": 41.2,
    }
    if status == "ok":
        rec.update(url=post_art.expected_art_url(sha), sha256=sha, bytes=480_000, width=1376, height=774)
    rec.update(over)
    return rec


def _jpeg(width: int = 1376, height: int = 774) -> bytes:
    pytest.importorskip("PIL")
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (width, height), (40, 60, 90)).save(buf, "JPEG", quality=90)
    return buf.getvalue()


class _ArtStorage:
    """One bucket that UPLOADS (the run fake's `_Bucket` only lists): `objects` path → (bytes, content type);
    `upload` refuses an existing key (409, `x-upsert: false`); `race` lands another writer's object just before ours."""

    def __init__(self) -> None:
        self.objects: Dict[str, tuple] = {}
        self.uploads: List[tuple] = []
        self.removed: List[str] = []
        self.lists = 0
        self.fail_upload: Optional[BaseException] = None
        self.fail_list: Optional[BaseException] = None
        self.race: Optional[tuple] = None

    def from_(self, _bucket):
        return self

    def list(self, prefix, options=None):
        self.lists += 1
        if self.fail_list is not None:
            raise self.fail_list
        name = (options or {}).get("search")
        return [{"name": p.rsplit("/", 1)[-1], "metadata": {"size": len(d), "mimetype": t}}
                for p, (d, t) in self.objects.items()
                if p.rsplit("/", 1)[0] == prefix and (not name or p.endswith(name))]

    def upload(self, path, data, options=None):
        self.uploads.append((path, dict(options or {})))
        if self.fail_upload is not None:
            raise self.fail_upload
        if self.race is not None:
            self.objects[path], self.race = self.race, None
        if path in self.objects:
            exc = RuntimeError("{'statusCode': 409, 'error': Duplicate, 'message': The resource already exists}")
            exc.status, exc.code = 409, "Duplicate"  # type: ignore[attr-defined]
            raise exc
        self.objects[path] = (bytes(data), (options or {}).get("content-type"))
        return {"path": path}

    def remove(self, paths):
        self.removed.extend(paths)


@pytest.fixture
def art_store(svc, art_settings):
    storage = _ArtStorage()
    svc.fake.storage = storage
    return storage


# ── store_art: content-addressed, immutable, no asset row ─────────────────────


@pytest.mark.asyncio
async def test_store_art_retries_an_upload_that_lost_its_connection_once(svc, art_store, monkeypatch):
    """The art upload shares the logo's one retry on a dropped connection (2026-11-26/27, review: it had no test)."""
    import httpx

    monkeypatch.setattr(mrs, "STORAGE_TRANSPORT_RETRY_DELAY_SECONDS", 0)
    real = art_store.upload
    drops = [httpx.RemoteProtocolError("Server disconnected")]

    def flaky(path, data, options=None):
        if drops:
            art_store.uploads.append((path, dict(options or {})))
            raise drops.pop(0)
        return real(path, data, options)

    monkeypatch.setattr(art_store, "upload", flaky)
    data = _jpeg()
    entry = await svc.store_art(data, width=1376, height=774)
    assert entry is not None and entry["sha256"] == hashlib.sha256(data).hexdigest()
    assert len(art_store.uploads) == 2 and list(art_store.objects) == [entry["path"]]



@pytest.mark.asyncio
async def test_store_art_keeps_a_passed_picture_content_addressed_with_no_asset_row(svc, art_store):
    data = _jpeg()
    entry = await svc.store_art(data, width=1376, height=774)
    sha = hashlib.sha256(data).hexdigest()
    path = f"art/{sha[:32]}.jpg"
    assert entry == {"path": path, "url": f"{_ART_SUPA}/storage/v1/object/public/marketing-media/{path}",
                     "sha256": sha, "bytes": len(data), "width": 1376, "height": 774}
    assert entry["url"] == post_art.expected_art_url(sha) == svc.public_url(post_art.art_path(sha))
    (upload,) = art_store.uploads
    assert upload == (path, {"content-type": "image/jpeg", "cache-control": "31536000", "upsert": "false"})
    assert art_store.objects[path] == (data, "image/jpeg")                  # the bytes exactly as given
    assert svc.fake.tables[mrs.ASSETS].rows == [] and art_store.removed == []
    # what it answers is exactly what post_art's store step checks against, and drawable
    assert post_art.art_problem({**entry, "status": "ok", "version": post_art.ART_VERSION}) is None


@pytest.mark.asyncio
async def test_store_art_reuses_the_same_object_and_never_uploads_twice(svc, art_store, caplog):
    data = _jpeg()
    first = await svc.store_art(data, width=1376, height=774)
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        again = await svc.store_art(data, width=1376, height=774)
    assert again == first and len(art_store.uploads) == 1
    assert any("marketing art: reusing" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_store_art_adopts_a_concurrent_writers_equal_object(svc, art_store):
    data = _jpeg()
    art_store.race = (data, "image/jpeg")                     # another process stored the same bytes first
    entry = await svc.store_art(data, width=1376, height=774)
    assert entry is not None and entry["sha256"] == hashlib.sha256(data).hexdigest()
    assert len(art_store.uploads) == 1 and art_store.removed == []


@pytest.mark.parametrize("there", [(b"\xff\xd8\xff other", "image/jpeg"), (None, "image/png")])
@pytest.mark.asyncio
async def test_store_art_never_overwrites_or_deletes_another_object_at_its_key(svc, art_store, caplog, there):
    data = _jpeg()
    path = post_art.art_path(hashlib.sha256(data).hexdigest())
    other = (there[0] if there[0] is not None else data, there[1])     # another size, or the same size but a PNG
    art_store.objects[path] = other
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        assert await svc.store_art(data, width=1376, height=774) is None
    assert art_store.objects[path] == other and art_store.uploads == [] and art_store.removed == []
    assert any("already holds another object" in r.getMessage() and path in r.getMessage() for r in caplog.records)
    # the race variant: a different object lands between our stat and our upload — refused the same way
    art_store.objects.clear()
    art_store.race = other
    assert await svc.store_art(data, width=1376, height=774) is None
    assert art_store.objects[path] == other and art_store.removed == []


@pytest.mark.parametrize("data, width, height, why", [
    (b"", 1376, 774, "nothing storable"),
    ("not bytes", 1376, 774, "nothing storable"),
    (b"\x89PNG\r\n\x1a\n" + b"0" * 64, 1376, 774, "not a JPEG"),
    (b"\xff\xd8\xff" + b"0" * post_art.ART_MAX_BYTES, 1376, 774, "cap"),
    (None, 1376, 1376, "cannot be a drawable art entry"),               # square
    (None, 800, 450, "cannot be a drawable art entry"),                 # under the width floor
    (None, 1376.0, 774, "cannot be a drawable art entry"),              # a float size
    (None, True, 774, "cannot be a drawable art entry"),
])
@pytest.mark.asyncio
async def test_store_art_refuses_before_any_io(svc, art_store, caplog, data, width, height, why):
    if data is None:
        data = _jpeg()
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        assert await svc.store_art(data, width=width, height=height) is None
    assert art_store.lists == 0 and art_store.uploads == []
    assert any(why in r.getMessage() for r in caplog.records), [r.getMessage() for r in caplog.records]


@pytest.mark.asyncio
async def test_store_art_degrades_to_no_art_on_every_storage_failure(svc, art_store, caplog):
    data = _jpeg()
    art_store.fail_upload = RuntimeError("bucket 520")
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        assert await svc.store_art(data, width=1376, height=774) is None
    assert any("upload of art/" in r.getMessage() for r in caplog.records)
    art_store.fail_upload = None
    art_store.fail_list = RuntimeError("list 503")
    assert await svc.store_art(data, width=1376, height=774) is None
    assert art_store.objects == {} and art_store.removed == []


# ── the month's spend: every script, two a day, raw output.art ───────────────


def _art_script(svc, run_date: str, *, art: Any = None, lane: Optional[str] = None, status: str = "accepted",
                output: Any = "default") -> Dict[str, Any]:
    out = {"posts": {}, "series": "insider_spotlight"} if output == "default" else output
    if isinstance(out, dict) and art is not None:
        out = {**out, "art": art}
    row = {"run_id": str(uuid.uuid4()), "run_date": run_date, "status": status, "template_id": "insider_spotlight",
           "output": out, **({"lane": lane} if lane else {})}
    svc.fake.tables[mrs.SCRIPTS].rows.append(row)
    return row


@pytest.mark.asyncio
async def test_art_spend_between_sums_every_run_two_a_day_from_the_output(svc, art_settings, monkeypatch):
    usage = _art_usage()
    one = usage["estimated_micros"]
    assert one == 134_000 + post_art.estimated_micros({**usage, "images": 0})     # the image + the Claude tokens
    _art_script(svc, "2026-11-03", art=_art_record())                             # main
    _art_script(svc, "2026-11-03", art=_art_record(status="failed"), lane="spotlight")   # the same day's spotlight
    _art_script(svc, "2026-11-05", art=None)                                      # a day without art
    _art_script(svc, "2026-11-07", art=None, output=None)                         # a rest day (NULL output)
    _art_script(svc, "2026-11-09", status="rejected", art=_art_record(status="failed"))  # any status counts
    _art_script(svc, "2026-12-01", art=_art_record())                             # outside the window
    selects = _spy_selects(monkeypatch, svc, mrs.SCRIPTS)
    spent = await svc.art_spend_between(date(2026, 11, 1), date(2026, 11, 30))
    assert spent == {"micros": 3 * one, "images": 3, "images_uncertain": 0, "runs": 3}
    assert selects == [("run_date,lane,output",)]                  # no JSON-path alias: extracted in Python
    rows = await svc.art_usage_between(date(2026, 11, 3), date(2026, 11, 3))
    assert [r["lane"] for r in rows] == ["main", "spotlight"] and all(r["art"]["usage"] == usage for r in rows)
    assert await svc.art_usage_between(date(2026, 11, 30), date(2026, 11, 1)) == []   # inverted: nothing read


@pytest.mark.asyncio
async def test_art_spend_counts_uncertain_calls_and_the_larger_of_stored_and_repriced(svc, art_settings):
    shaky = _art_usage(images=0, images_uncertain=2, claude={}, claude_uncertain={"claude-opus-5-5": 1})
    worst_call = post_art.claude_call_worst_micros("claude-opus-5-5")
    assert shaky["estimated_micros"] == 2 * 134_000 + worst_call
    _art_script(svc, "2026-11-02", art=_art_record(status="failed", usage=shaky))
    low = _art_usage(estimated_micros=1)                     # a stored estimate below what the usage costs
    _art_script(svc, "2026-11-04", art=_art_record(usage=low))
    spent = await svc.art_spend_between(date(2026, 11, 1), date(2026, 11, 30))
    assert spent["micros"] == shaky["estimated_micros"] + _art_usage()["estimated_micros"]
    assert (spent["images"], spent["images_uncertain"], spent["runs"]) == (1, 2, 2)


@pytest.mark.parametrize("art", [
    "junk", 7,                                                               # a record that is not an object
    {"status": "failed"},                                                    # no usage
    {"status": "failed", "usage": {"images": 0, "images_uncertain": 0, "estimated_micros": None}},  # the minimal one
    {"status": "ok", "usage": {**_ART_USAGE, "estimated_micros": "134000"}},
    {"status": "ok", "usage": {**_ART_USAGE, "estimated_micros": -1}},
    {"status": "ok", "usage": {**_ART_USAGE, "images": True, "estimated_micros": 1}},
    {"status": "ok", "usage": {**_ART_USAGE, "claude": {"an-unpriced-model": {"input": 5}}, "estimated_micros": 1}},
])
@pytest.mark.asyncio
async def test_an_unreadable_art_spend_raises_never_a_guess(svc, art_settings, art):
    _art_script(svc, "2026-11-02", art=_art_record())
    _art_script(svc, "2026-11-03", art=art)
    with pytest.raises(mrs.MarketingRunError, match="art_spend_between"):
        await svc.art_spend_between(date(2026, 11, 1), date(2026, 11, 30))
    assert mrs.art_spend_of(await svc.art_usage_between(date(2026, 11, 1), date(2026, 11, 30))) is None


@pytest.mark.asyncio
async def test_an_output_that_is_not_an_object_is_unreadable_never_skipped(svc, art_settings):
    _art_script(svc, "2026-11-02", output="a string output")
    with pytest.raises(mrs.MarketingRunError):
        await svc.art_spend_between(date(2026, 11, 1), date(2026, 11, 30))


@pytest.mark.asyncio
async def test_the_art_spend_read_is_bounded_and_raises_past_the_bound(svc, art_settings, monkeypatch):
    # migration 215: the bound is days × RUNS_PER_DAY_MAX (a day's own run of each lane plus the owner's replacements,
    # review L7(c) — looser than the old days × lanes, accepted)
    for lane in ("main", "spotlight"):                         # a day's own run of each lane: 2 rows on 1 day — fine
        _art_script(svc, "2026-11-02", art=_art_record(), lane=lane)
    for _ in range(schemas.REPLACEMENTS_PER_DAY):              # plus the day's replacements: the full day — fine
        _art_script(svc, "2026-11-02", art=_art_record())
    assert (await svc.art_spend_between(date(2026, 11, 2), date(2026, 11, 2)))["runs"] == schemas.RUNS_PER_DAY_MAX
    _art_script(svc, "2026-11-02", art=_art_record())           # one row more on one day: past the bound
    with pytest.raises(mrs.MarketingRunError, match=f"art_usage_between: more than {schemas.RUNS_PER_DAY_MAX} scripts"):
        await svc.art_spend_between(date(2026, 11, 2), date(2026, 11, 2))
    # the read asks for exactly bound + 1 rows: a truncated answer can never pass as the whole window
    limits: List[Optional[int]] = []
    real = mrs._exec

    async def spy(query, *, op, **ids):
        if op == "art_usage_between":
            limits.append(query._limit)
        return await real(query, op=op, **ids)

    monkeypatch.setattr(mrs, "_exec", spy)
    assert (await svc.art_spend_between(date(2026, 11, 1), date(2026, 11, 30)))["runs"] == schemas.RUNS_PER_DAY_MAX + 1
    assert limits == [30 * schemas.RUNS_PER_DAY_MAX + 1]


@pytest.mark.asyncio
async def test_a_failed_spend_read_raises(svc, art_settings, monkeypatch):
    async def boom(query, *, op, **ids):
        raise mrs.MarketingRunError(f"{op}: PostgREST 503")

    monkeypatch.setattr(mrs, "_exec", boom)
    with pytest.raises(mrs.MarketingRunError, match="art_usage_between"):
        await svc.art_spend_between(date(2026, 11, 1), date(2026, 11, 30))


# ── what a drawn surface may declare ──────────────────────────────────────────


_FEATURE_LOGOS = [{"key": "GME", "name": "GameStop", "url": None, "sha256": None, "bytes": None, "width": None,
                   "height": None}]


@pytest.fixture
def picture_art_stand_in(monkeypatch):
    """Owner decisions 2026-11-20 ("Drop it from insider posts (Recommended)"): no series draws art on its PICTURE any
    more (`post_art.PICTURE_SERIES` is empty; the Money Map's art is its cover alone). The declaration checks a future
    picture series would need stay — proven here on the insider spotlight's `feature` output as a STAND-IN picture
    series, patched into the sets (the real sets refuse it: `test_no_insider_output_may_declare_art_on_either_surface`)."""
    from app.services.marketing import post_art as _pa

    monkeypatch.setattr(_pa, "PICTURE_SERIES", ("insider_spotlight",))
    monkeypatch.setattr(_pa, "ART_SERIES", frozenset(_pa.ART_SERIES | {"insider_spotlight"}))
    monkeypatch.setattr(_pa, "NEVER_ART_SERIES", frozenset(_pa.NEVER_ART_SERIES - {"insider_spotlight"}))


async def _art_run(svc, *, series: str = "insider_spotlight", art: Any = _MISSING, spec: Any = None,
                   day: date = date(2026, 9, 17), caps: Tuple[str, ...] = tuple(schemas.WORKER_CAPABILITIES)) -> str:
    """A held run whose accepted script is a TEMPLATE of `series` (an insider spotlight by default: its `feature`
    picture, its opening card) carrying `art` unless _MISSING. Seeded directly, like `_b2_template_run`: the
    registration checks read no fact sheet."""
    row, _ = await svc.claim_run(day, worker_version="art", dry_run=True, now=NOW, claim_nonce=_n(),
                                 capabilities=caps)
    rid = row["id"]
    output = {"posts": {p: _server_copy(p) for p in ("tiktok", "bluesky")}, "content_class": "C",
              "authorship": "template", "template_version": _TPL_VERSION, "series": series,
              "video_layout": "per_line",
              "hook": "One chief executive disclosed a purchase last week.", "cards": [dict(_B2_TPL_CARD)],
              "disclaimer_card": _B2_TPL_DISCLAIMER, "opening_card": copy.deepcopy(_B2_OPENING),
              "image_spec": copy.deepcopy(spec if spec is not None else _FEATURE_SPEC), "image_footer": _B2_FOOTER,
              "logos": copy.deepcopy(_FEATURE_LOGOS), "image_post": copy.deepcopy(_B2_ALT),
              "post_formats": {"tiktok": "video", "bluesky": "image"}, "store_state": "live"}
    if art is not _MISSING:
        output["art"] = art
    _, ours = await svc.insert_script({"run_id": rid, "status": "accepted", "source_ref": f"news:{series}:GME:x",
                                       "template_id": series, "generation_id": str(uuid.uuid4()), "output": output})
    assert ours
    return rid


def _picture_strings(spec: Any = None) -> List[str]:
    return template_onscreen.image_strings(spec if spec is not None else _FEATURE_SPEC, _FEATURE_LOGOS)


async def _register_picture(svc, rid: str, drawn: List[str], **art_meta: Any) -> Dict[str, Any]:
    meta = {"onscreen_text": list(drawn), "image_role": schemas.IMAGE_ROLE_POST, **art_meta}
    asset, _ = await svc.register_asset(rid, kind="card", ext="jpg", sha256="f" * 64, size_bytes=1, metadata=meta,
                                        claim=_holder(svc, rid))
    return asset


async def _register_art_video(svc, rid: str, drawn: List[str], **art_meta: Any) -> Dict[str, Any]:
    meta = {"onscreen_text": list(drawn), "voice_asset_id": _ready_voice(svc, rid)["id"], **art_meta}
    asset, _ = await svc.register_asset(rid, kind="video", ext="mp4", sha256=SHA, size_bytes=1, metadata=meta,
                                        claim=_holder(svc, rid))
    return asset


_LABEL = template_onscreen.ART_LABEL


#: The art records the declaration matrices name, built INSIDE each test (their url reads the settings the test set).
_ART_CASES = {
    "none": lambda: _MISSING,
    "ok": lambda: _art_record(),
    "failed": lambda: _art_record(status="failed"),
    "cover_only": lambda: _art_record(surfaces=["cover"]),
    "picture_only": lambda: _art_record(surfaces=["picture"]),
    "not_drawable": lambda: _art_record(url="https://elsewhere.example/a.jpg"),
}


@pytest.mark.parametrize("art, declared, label, problem", [
    ("none", None, False, None),                                      # a day before art: exactly as before
    ("ok", None, False, None),                                        # art never required (older worker, fallback)
    ("ok", _ART_SHA, True, None),                                     # the accepted art with its label
    ("ok", _ART_OTHER_SHA, True, "art_mismatch"),
    ("ok", _ART_SHA, False, "art_label_missing"),
    ("ok", None, True, "art_label_without_art"),
    ("ok", "F" * 64, True, "art_declaration_invalid"),                # never on the worker's word
    ("failed", _ART_SHA, True, "art_not_accepted"),
    ("none", _ART_SHA, True, "art_not_accepted"),
    ("cover_only", _ART_SHA, True, "art_surface_not_allowed"),        # a cover-only record: no picture art
    ("not_drawable", _ART_SHA, True, "art_not_accepted"),             # an ok record that does not validate
])
@pytest.mark.asyncio
async def test_what_a_post_image_may_declare_about_its_art(svc, art_settings, picture_art_stand_in, caplog, art,
                                                         declared, label, problem):
    rid = await _art_run(svc, art=_ART_CASES[art]())
    drawn = _picture_strings() + ([_LABEL] if label else [])
    kw = {} if declared is None else {"art_sha256": declared}
    if problem is None:
        asset = await _register_picture(svc, rid, drawn, **kw)
        assert asset["kind"] == "card" and asset["metadata"].get("art_sha256") == declared
        return
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(MarketingRequestInvalid, match=problem):
            await _register_picture(svc, rid, drawn, **kw)
    assert any(problem in r.getMessage() and rid in r.getMessage() for r in caplog.records)
    assert not [a for a in svc.fake.tables[mrs.ASSETS].rows if a.get("run_id") == rid and a.get("kind") == "card"]


@pytest.mark.asyncio
async def test_a_main_lane_picture_never_carries_art_while_its_cover_may(svc, art_settings):
    """Decision 4: "Video cover now, pictures later" — a cover-only record (the main lane's single-company Money Map:
    owner decisions 2026-11-20, the one art series left) lets its VIDEO declare the art, never its picture — even a
    hand-edited record that lists the picture (`art_surfaces` allows the picture only for `post_art.PICTURE_SERIES`).
    Mutation-checked by hand (2026-11-20): without that series check the second refusal turned green."""
    for surfaces in (["cover"], ["picture", "cover"]):
        rid = await _art_run(svc, series="money_map", art=_art_record(surfaces=surfaces), spec=_B2_SPEC,
                             caps=("post_image", "news_templates", "layouts_2b"),
                             day=date(2026, 9, 17) + timedelta(days=len(surfaces)))
        with pytest.raises(MarketingRequestInvalid, match="art_surface_not_allowed"):
            await _register_picture(svc, rid, _picture_strings(_B2_SPEC) + [_LABEL], art_sha256=_ART_SHA)
        await _register_picture(svc, rid, _picture_strings(_B2_SPEC))                 # today's picture registers
        await _register_art_video(svc, rid, _template_drawn(_LABEL), opening_art_sha256=_ART_SHA)


@pytest.mark.asyncio
async def test_as_shipped_a_money_map_output_may_declare_art_on_neither_surface(svc, art_settings, monkeypatch):
    """Owner decision 2026-11-20 ("Drop it from insider posts (Recommended) :: Keep the code but use it nowhere for
    now" — "Put it on Money Map covers" declined): with the SHIPPED art sets, a Money Map output carrying even an `ok`
    cover-art record (a hand edit, a stored output from a kept-art build) draws it nowhere — its video's and its
    picture's declarations are `art_not_accepted`; its plain picture and video still register. Mutation-checked by
    hand: `COVER_ONLY_SERIES = ("money_map",)` let the video declare the art."""
    from test_marketing_post_art import (SHIPPED_ART_SERIES, SHIPPED_COVER_ONLY_SERIES,
                                         SHIPPED_NEVER_ART_SERIES)

    for name, value in (("COVER_ONLY_SERIES", SHIPPED_COVER_ONLY_SERIES), ("ART_SERIES", SHIPPED_ART_SERIES),
                        ("NEVER_ART_SERIES", SHIPPED_NEVER_ART_SERIES)):
        monkeypatch.setattr(post_art, name, value)
    rid = await _art_run(svc, series="money_map", art=_art_record(surfaces=["cover"]), spec=_B2_SPEC,
                         caps=("post_image", "news_templates", "layouts_2b"), day=date(2026, 9, 24))
    with pytest.raises(MarketingRequestInvalid, match="art_not_accepted"):
        await _register_art_video(svc, rid, _template_drawn(_LABEL), opening_art_sha256=_ART_SHA)
    with pytest.raises(MarketingRequestInvalid, match="art_not_accepted"):
        await _register_picture(svc, rid, _picture_strings(_B2_SPEC) + [_LABEL], art_sha256=_ART_SHA)
    await _register_picture(svc, rid, _picture_strings(_B2_SPEC))
    await _register_art_video(svc, rid, _template_drawn())


@pytest.mark.asyncio
async def test_no_insider_output_may_declare_art_on_either_surface(svc, art_settings):
    """Owner decisions 2026-11-20 ("Drop it from insider posts (Recommended)"): an insider output carrying even an `ok`
    art record (a hand edit, a bug) draws it nowhere — its picture's and its video's declarations are `art_not_accepted`
    (`post_art.drawable_art`: an insider series is never an art series), its plain picture and video still register."""
    for i, series in enumerate(("insider_spotlight", "ceo_buys", "insider_buys")):
        rid = await _art_run(svc, series=series, art=_art_record(), day=date(2026, 9, 20) + timedelta(days=i))
        with pytest.raises(MarketingRequestInvalid, match="art_not_accepted"):
            await _register_picture(svc, rid, _picture_strings() + [_LABEL], art_sha256=_ART_SHA)
        with pytest.raises(MarketingRequestInvalid, match="art_not_accepted"):
            await _register_art_video(svc, rid, _template_drawn(_LABEL), opening_art_sha256=_ART_SHA)
        await _register_picture(svc, rid, _picture_strings())
        await _register_art_video(svc, rid, _template_drawn())


@pytest.mark.parametrize("art, declared, label, problem", [
    ("none", None, False, None),
    ("ok", None, False, None),                                        # never required
    ("ok", _ART_SHA, True, None),
    ("cover_only", _ART_SHA, True, None),                             # the main lane's cover
    ("ok", _ART_OTHER_SHA, True, "art_mismatch"),
    ("ok", _ART_SHA, False, "art_label_missing"),
    ("ok", None, True, "art_label_without_art"),
    ("ok", "not-a-sha", True, "art_declaration_invalid"),
    ("failed", _ART_SHA, True, "art_not_accepted"),
    ("none", _ART_SHA, True, "art_not_accepted"),
    ("picture_only", _ART_SHA, True, "art_surface_not_allowed"),
])
@pytest.mark.asyncio
async def test_what_a_template_video_may_declare_about_its_cover_art(svc, art_settings, picture_art_stand_in, caplog,
                                                                     art, declared, label, problem):
    rid = await _art_run(svc, art=_ART_CASES[art]())
    drawn = _template_drawn(*([_LABEL] if label else []))
    kw = {} if declared is None else {"opening_art_sha256": declared}
    if problem is None:
        asset = await _register_art_video(svc, rid, drawn, **kw)
        assert asset["kind"] == "video" and asset["metadata"].get("opening_art_sha256") == declared
        return
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(MarketingRequestInvalid, match=problem):
            await _register_art_video(svc, rid, drawn, **kw)
    assert any(problem in r.getMessage() and rid in r.getMessage() for r in caplog.records)
    assert not [a for a in svc.fake.tables[mrs.ASSETS].rows if a.get("run_id") == rid and a.get("kind") == "video"]


@pytest.mark.asyncio
async def test_a_lesson_never_draws_art_on_either_surface(svc, art_settings, caplog):
    """A lesson's picture or video that declares art — or draws the label alone — is refused BY NAME (422), even
    when a hand-edited lesson row carries an ok art record (drawable_art: never for a lesson)."""
    rid = await _image_run(svc)
    _script_output(svc, rid)["art"] = _art_record()
    with caplog.at_level(logging.ERROR):
        for kw, drawn in (({"art_sha256": _ART_SHA}, _drawn() + [_LABEL]), ({}, _drawn() + [_LABEL]),
                          ({"art_sha256": _ART_SHA}, _drawn())):
            with pytest.raises(MarketingRequestInvalid, match="a lesson's post image never draws art"):
                await svc.register_asset(rid, kind="card", ext="jpg", sha256="c" * 64, size_bytes=1,
                                         metadata=_image_meta(onscreen_text=drawn, **kw), claim=_holder(svc, rid))
    await _post_image(svc, rid)                                                       # today's picture registers
    rid2 = await _b2_lesson_run(svc, [], day=date(2026, 9, 18))
    _script_output(svc, rid2)["art"] = _art_record()
    for kw, drawn in (({"opening_art_sha256": _ART_SHA}, _lesson_drawn(_LABEL)), ({}, _lesson_drawn(_LABEL))):
        with pytest.raises(MarketingRequestInvalid, match="opening-card art is refused"):
            meta = _video_metadata(svc, rid2)
            meta.update(onscreen_text=drawn, **kw)
            await svc.register_asset(rid2, kind="video", ext="mp4", sha256=SHA, size_bytes=1, metadata=meta,
                                     claim=_holder(svc, rid2))
    await _register_video(svc, rid2, _lesson_drawn())


def test_the_declaration_check_is_a_default_closed_keyword(art_settings, picture_art_stand_in):
    """`_check_template_image_text` called WITHOUT the declaration (a caller that forgets it) allows no label — the
    keyword defaults to no art."""
    output = {"authorship": "template", "series": "insider_spotlight", "image_footer": _B2_FOOTER,
              "image_spec": copy.deepcopy(_FEATURE_SPEC), "logos": copy.deepcopy(_FEATURE_LOGOS), "art": _art_record()}
    caps = frozenset({"layout_feature"})
    with pytest.raises(MarketingRequestInvalid, match="art_label_without_art"):
        mrs.MarketingRunService._check_template_image_text("r1", output, _picture_strings() + [_LABEL],
                                                           capabilities=caps)
    mrs.MarketingRunService._check_template_image_text("r1", output, _picture_strings() + [_LABEL],
                                                       capabilities=caps, declared_art=_ART_SHA)
    mrs.MarketingRunService._check_template_image_text("r1", output, _picture_strings(), capabilities=caps)


# ── the note every post carries ───────────────────────────────────────────────


def test_art_note_says_what_the_record_says_and_what_was_drawn(art_settings, picture_art_stand_in):
    output = {"authorship": "template", "series": "insider_spotlight", "art": _art_record(
        attempts=2, checks=[{"pass": False, "flags": ["text_or_numbers", "bogus"], "notes": "x"},
                            {"pass": True, "flags": [], "notes": ""}],
        subject="  a heavy steel\nbank vault door  " + "x" * 400)}
    note = mrs.art_note(output, picture=True, cover=False)
    assert note == {"status": "ok", "reason": None, "subject": note["subject"], "treatment": "duotone_press",
                    "redrawn": True, "flags": ["text_or_numbers"], "surfaces": ["picture", "cover"],
                    "drawn": {"picture": True, "cover": False}}
    assert note["subject"].startswith("a heavy steel bank vault door ") and len(note["subject"]) == 300
    assert "\n" not in note["subject"]
    blob = json.dumps(note)
    for word in ("claude", "gemini", "url", "sha256", "usage", "micros", "http"):
        assert word not in blob.lower(), word                     # never a model, a url or the spend
    failed = mrs.art_note({**output, "art": _art_record(status="failed", reason="budget_cap", treatment="weird")},
                          picture=False, cover=False)
    assert (failed["status"], failed["reason"], failed["treatment"]) == ("failed", "budget_cap", None)
    assert mrs.art_note({"series": "x"}, picture=False, cover=False) is None           # no record: nothing stamped
    assert mrs.art_note({**output, "art": None}, picture=False, cover=False) is None


@pytest.mark.parametrize("art, status, reason", [
    ("junk", "unreadable", None),
    ({"status": "weird"}, "failed", "internal_error"),
    ({"status": "failed", "reason": "made_up"}, "failed", "internal_error"),
    ("not_drawable", "failed", "internal_error"),                     # an ok record that cannot be drawn
])
def test_an_art_note_of_a_broken_record_reads_failed_never_ok(art_settings, caplog, art, status, reason):
    art = _ART_CASES[art]() if isinstance(art, str) and art in _ART_CASES else art
    output = {"authorship": "template", "series": "insider_spotlight", "art": art}
    with caplog.at_level(logging.ERROR):
        note = mrs.art_note(output, picture=False, cover=False, run_id="r9")
    assert (note["status"], note["reason"]) == (status, reason)
    assert note["drawn"] == {"picture": False, "cover": False}


def test_art_surfaces_read_only_a_drawable_record(art_settings, picture_art_stand_in):
    output = {"authorship": "template", "series": "insider_spotlight", "art": _art_record(surfaces=["cover", "x"])}
    assert mrs.art_surfaces(output) == ("cover",)
    assert mrs.art_surfaces({**output, "art": _art_record(status="failed")}) == ()
    assert mrs.art_surfaces({**output, "authorship": "ai"}) == ()                      # a lesson: never
    assert mrs.art_surfaces({"series": "insider_spotlight"}) == ()


# ── create_posts: a LESSON output's art is ignored, loudly ────────────────────


@pytest.mark.asyncio
async def test_a_lesson_rows_art_record_never_reaches_its_posts(svc, art_settings, caplog):
    row, _ = await svc.claim_run(date(2026, 9, 17), worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    rid = row["id"]
    await _accept_script(svc, rid, ["x"])
    _script_output(svc, rid)["art"] = _art_record()
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        (post,) = await svc.create_posts(rid, [{"platform": "x", "format": "text"}], claim=_holder(svc, rid))
    assert "art" not in post["metadata"] and post["metadata"]["made_with_ai"] is True
    assert any("a LESSON output carries an art record" in r.getMessage() for r in caplog.records)


# ══ news-v23 (the restyle, owner-approved 2026-11-19): the short footer and the brand row ═════════════════════════
#
# RESTYLE_SPEC §1: every picture and every video card carries the brand row (the Caydex tile + the word "Caydex",
# BRAND_ROW_WORD) with its family's kicker pill on the right (a lesson: LESSON_KICKER; a template: its image_spec /
# opening_card `kicker`), and ONE short footer line (`post_copy.image_footer`). Owner: "add our LOGO and 'Caydex' some
# where on top of the image (or video)"; of the footer, "if we can't remove, then say it shortly". The server allows
# those strings EXACTLY (never a variant, never another family's kicker) and never requires the brand row (either
# deploy order registers); a picture must still draw its footer, and an output whose stored footer is the long one of
# news-v22 registers no picture.

_RESTYLE_BRAND = schemas.BRAND_ROW_WORD
_RESTYLE_LESSON_KICKER = schemas.LESSON_KICKER


def test_restyle_the_brand_row_strings_are_pinned_and_drawable():
    assert schemas.BRAND_ROW_WORD == "Caydex" == schemas.VIDEO_BRAND_TEXT[0]
    assert schemas.LESSON_KICKER == "INVESTING LESSON"
    assert schemas.PICTURE_BRAND_TEXT == ("Caydex",)
    assert schemas.LESSON_BRAND_TEXT == ("Caydex", "INVESTING LESSON")
    for text in (*schemas.LESSON_BRAND_TEXT, post_copy.IMAGE_FOOTER_HEAD):
        assert template_onscreen.drawable_problem(text) is None
        schemas.validate_onscreen_text([text])
    # the kicker says what the post is, nothing else: no claim, no hype, nothing a rule reads
    from app.services.marketing.compliance import clean, scan_text
    assert [(v.code, v.detail) for v in scan_text("k", clean(schemas.LESSON_KICKER))] == []
    assert [(v.code, v.detail) for v in scan_text("k", clean(schemas.BRAND_ROW_WORD))] == [("brand_mention", "caydex")]


@pytest.mark.asyncio
async def test_restyle_a_lesson_picture_may_draw_the_brand_row_and_its_kicker(svc):
    rid = await _image_run(svc)
    image = await _post_image(svc, rid, metadata=_image_meta(onscreen_text=[_RESTYLE_BRAND, _RESTYLE_LESSON_KICKER,
                                                                            *_drawn()]))
    assert image["status"] == "ready"
    # never required: the picture without the brand row (an older worker) registers too
    rid2 = (await svc.claim_run(date(2026, 9, 16), worker_version="t", dry_run=False, now=NOW,
                                claim_nonce=_n()))[0]["id"]
    await _accept_image_script(svc, rid2, {"x": "image"})
    await _post_image(svc, rid2, sha="d" * 64)


@pytest.mark.parametrize("bad", [
    "caydex", "CAYDEX", "Caydex ", " Caydex", "Caydex Inc.", "Caydex Research", "Caydex · INVESTING LESSON",
    "Investing lesson", "INVESTING LESSON ", "INVESTING LESSONS", "INSIDE A THEME", "13F SEASON", "MONEY MAP",
])
@pytest.mark.asyncio
async def test_restyle_a_lesson_picture_takes_the_brand_row_only_as_exact_strings(svc, bad):
    rid = await _image_run(svc)
    with pytest.raises(MarketingRequestInvalid, match="not the accepted image post"):
        await svc.register_asset(rid, kind="card", ext="jpg", sha256="c" * 64, size_bytes=1,
                                 metadata=_image_meta(onscreen_text=[*_drawn(), bad]), claim=_holder(svc, rid))
    assert not [a for a in svc.fake.tables[mrs.ASSETS].rows if a["kind"] == "card"]


_RESTYLE_OLD_LESSON_FOOTER = ("Educational only · not investment advice · Written with AI assistance · Sep 17, 2026 · "
                              "Caydex")


@pytest.mark.asyncio
async def test_restyle_a_lesson_picture_drawing_the_old_long_footer_is_refused(svc):
    """The accepted output carries today's short footer: the long footer of news-v22 is foreign text, and a picture
    that draws it instead of the short line is missing its footer too."""
    rid = await _image_run(svc)
    for drawn, match in (([*_drawn(), _RESTYLE_OLD_LESSON_FOOTER], "not the accepted image post"),
                         ([*_drawn()[:-1], _RESTYLE_OLD_LESSON_FOOTER], "not the accepted image post"),
                         (_drawn()[:-1] + [_RESTYLE_BRAND, _RESTYLE_LESSON_KICKER], "does not draw its footer")):
        with pytest.raises(MarketingRequestInvalid, match=match):
            await svc.register_asset(rid, kind="card", ext="jpg", sha256="c" * 64, size_bytes=1,
                                     metadata=_image_meta(onscreen_text=drawn), claim=_holder(svc, rid))
    assert not [a for a in svc.fake.tables[mrs.ASSETS].rows if a["kind"] == "card"]


@pytest.mark.parametrize("stored", [
    _RESTYLE_OLD_LESSON_FOOTER,                                         # accepted before the restyle
    "Not investment advice · Source: company filings",                  # a template's footer on a lesson
    "not investment advice", "Not investment advice ·", "x" * 500,
])
@pytest.mark.asyncio
async def test_restyle_a_lesson_whose_stored_footer_is_not_todays_registers_its_picture_with_todays(svc, caplog,
                                                                                                    stored):
    """news-v23 fix round: a lesson picture's footer is the CODE-OWNED constant (post_copy.IMAGE_FOOTER_HEAD), never the
    stored copy. A lesson accepted before the restyle (its stored footer the long one) that resumes after the deploy
    used to 422 on every retry — a whole day's media lost (a lesson has no TEMPLATE_VERSION to refuse it otherwise).
    The read-back sends the constant (`worker_script`), the picture draws it and registers; the stored copy is never
    allowed instead of it."""
    import logging

    from app.services.marketing import post_copy, script_service

    rid = await _image_run(svc)
    _script_output(svc, rid)["image_footer"] = stored
    old = [_IMAGE_POST["title"], *_IMAGE_POST["paragraphs"], stored]
    with pytest.raises(MarketingRequestInvalid, match="not the accepted image post|does not draw its footer"):
        await svc.register_asset(rid, kind="card", ext="jpg", sha256="c" * 64, size_bytes=1,
                                 metadata=_image_meta(onscreen_text=old), claim=_holder(svc, rid))
    drawn = [_IMAGE_POST["title"], *_IMAGE_POST["paragraphs"], post_copy.IMAGE_FOOTER_HEAD]
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        await svc.register_asset(rid, kind="card", ext="jpg", sha256="c" * 64, size_bytes=1,
                                 metadata=_image_meta(onscreen_text=drawn), claim=_holder(svc, rid))
    assert any("stores a footer from before" in r.getMessage() and rid in r.getMessage() for r in caplog.records)
    assert [a for a in svc.fake.tables[mrs.ASSETS].rows if a["kind"] == "card"]
    out = _script_output(svc, rid)
    assert script_service.worker_script(out)["image_footer"] == post_copy.IMAGE_FOOTER_HEAD


async def _restyle_template_image_run(svc, *, footer: str = _B2_FOOTER) -> str:
    """A template run (ceo_buys) whose x post is frozen as an image, its stored footer `footer` (on the spec too)."""
    def tamper(o):
        o["post_formats"] = {"tiktok": "video", "x": "image"}
        o["image_footer"] = footer
        o["image_spec"]["footer"] = footer
    return await _b2_template_run(svc, tamper=tamper)


def _restyle_template_picture(*extra: str, footer: str = _B2_FOOTER) -> List[str]:
    strings = [s for s in template_onscreen.image_strings({**_B2_SPEC, "footer": footer}, _B2_LOGOS)]
    return [*extra, *strings]


@pytest.mark.asyncio
async def test_restyle_a_template_picture_may_draw_the_brand_word_and_its_own_kicker(svc):
    rid = await _restyle_template_image_run(svc)
    drawn = _restyle_template_picture(_RESTYLE_BRAND)
    assert _B2_SPEC["kicker"] in drawn                     # the kicker pill is the spec's own kicker
    image = await _post_image(svc, rid, metadata=_image_meta(onscreen_text=drawn))
    assert image["status"] == "ready"


@pytest.mark.parametrize("bad", [
    _RESTYLE_LESSON_KICKER,                    # a lesson's kicker never rides a template picture
    "caydex", "Caydex ", "CAYDEX", "13F SEASON", "INSIDE A THEME",
    _B2_OPENING["kicker"],                     # the fixture's VIDEO kicker differs from its picture's: never swapped
])
@pytest.mark.asyncio
async def test_restyle_a_template_picture_takes_the_brand_row_only_as_exact_strings(svc, bad):
    rid = await _restyle_template_image_run(svc)
    with pytest.raises(MarketingRequestInvalid, match="not its image_spec's strings"):
        await svc.register_asset(rid, kind="card", ext="jpg", sha256="c" * 64, size_bytes=1,
                                 metadata=_image_meta(onscreen_text=_restyle_template_picture(bad)),
                                 claim=_holder(svc, rid))


_RESTYLE_OLD_TEMPLATE_FOOTER = ("Educational only · not investment advice · Source: SEC Form 4 filings · Filed "
                                "Nov 9–15, 2026 · Caydex · Not affiliated with anyone named")


@pytest.mark.parametrize("stored", [
    _RESTYLE_OLD_TEMPLATE_FOOTER,             # accepted before the restyle (news-v22)
    "Not investment advice",                  # a lesson's footer on a template
    "Not investment advice · Source: SEC Form 4 filings · filed Nov 9–15, 2026",       # the caption's source label
    "Not investment advice · Source: SEC Form 4",                                       # its date missing
])
@pytest.mark.asyncio
async def test_restyle_a_template_output_whose_stored_footer_is_not_a_short_one_registers_no_picture(svc, caplog,
                                                                                                   stored):
    import logging

    rid = await _restyle_template_image_run(svc, footer=stored)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(MarketingRequestInvalid, match="not its series' short footer"):
            await svc.register_asset(rid, kind="card", ext="jpg", sha256="c" * 64, size_bytes=1,
                                     metadata=_image_meta(onscreen_text=_restyle_template_picture(footer=stored)),
                                     claim=_holder(svc, rid))
    assert any("image_footer is not its series' short footer" in r.getMessage() for r in caplog.records)


def test_final_stale_template_problem_names_any_version_but_this_codes():
    assert mrs.stale_template_problem({"template_version": _TPL_VERSION}) is None
    # news-v24 (2026-11-27): the shipped news-v23 is now another version too; news-v25 (2026-11-28): so is news-v24;
    # news-v26 (2026-11-28): so is the shipped news-v25; news-v27 (2026-12-04): so is news-v26; news-v28 (2026-12-06):
    # so is news-v27; news-v29 (2026-12-08): so is news-v28; news-v30 (2026-12-10): so is news-v29; news-v31
    # (2026-12-11): so is news-v30, and "news-v32" stands for a later one
    for out in ({"template_version": "news-v21"}, {"template_version": "news-v23"}, {"template_version": "news-v24"},
                {"template_version": "news-v25"}, {"template_version": "news-v26"}, {"template_version": "news-v27"},
                {"template_version": "news-v28"}, {"template_version": "news-v29"}, {"template_version": "news-v30"},
                {"template_version": "news-v32"},
                {}, {"template_version": None},
                {"template_version": 26}, None, "news-v26"):
        problem = mrs.stale_template_problem(out)
        assert problem is not None and _TPL_VERSION in problem, out


@pytest.mark.parametrize("version", ["news-v21", "news-v22", "news-v23", "news-v24", "news-v25", "news-v26",
                                     "news-v27", None])   # each before v28
@pytest.mark.parametrize("kind", ["card", "video"])
@pytest.mark.asyncio
async def test_final_a_template_another_version_composed_registers_no_media_and_is_the_409_skip(svc, caplog, kind,
                                                                                                version):
    """Final review 2026-11-20: a Company Weekly day accepted under news-v21 (today's web) and resumed after the deploy
    reads back with `look: news-v23`, so the new worker draws its stored LONG footer on the picture and on every video
    card — and the on-screen checks refused both with a 422 (`not its series' short footer` / not allowed): a FAILED
    attempt, re-claimed and re-rendered up to MARKETING_MAX_RUN_ATTEMPTS (6) times, with failed-run alerts, for a day
    create_posts' `template_changed` 409 would skip anyway. The registration now asks the version FIRST: 409
    MARKETING_TEMPLATE_REFUSED (the worker skips the day `template_refused`), nothing registered, logged ERROR.
    Mutation-checked by hand (2026-11-20): with the version check removed, the picture case went back to the 422."""
    import logging

    from app.api.error_response import ErrorCode, classify_exception

    def tamper(o):
        o["post_formats"] = {"tiktok": "video", "x": "image"}
        o["image_footer"] = o["image_spec"]["footer"] = _RESTYLE_OLD_TEMPLATE_FOOTER    # what news-v21 stored
        if version is None:
            o.pop("template_version")
        else:
            o["template_version"] = version
    rid = await _b2_template_run(svc, tamper=tamper)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(mrs.MarketingTemplateRefused) as ei:
            if kind == "card":
                await svc.register_asset(
                    rid, kind="card", ext="jpg", sha256="c" * 64, size_bytes=1, claim=_holder(svc, rid),
                    metadata=_image_meta(onscreen_text=_restyle_template_picture(
                        footer=_RESTYLE_OLD_TEMPLATE_FOOTER)))
            else:
                await _register_video(svc, rid, _template_drawn(_RESTYLE_OLD_TEMPLATE_FOOTER))
    assert classify_exception(ei.value) == (ErrorCode.MARKETING_TEMPLATE_REFUSED, 409)
    assert _TPL_VERSION in str(ei.value) and repr(version)[:20] in str(ei.value)
    assert not [a for a in svc.fake.tables[mrs.ASSETS].rows if a["kind"] in ("card", "video")]   # none registered
    assert any("TEMPLATE REFUSED" in r.getMessage() and rid in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_final_the_version_check_leaves_this_codes_templates_alone(svc):
    """Anti-vacuity: the same picture and video of a template THIS code composed register."""
    rid = await _restyle_template_image_run(svc)
    image = await _post_image(svc, rid, metadata=_image_meta(onscreen_text=_restyle_template_picture()))
    assert image["status"] == "ready"
    assert (await _register_video(svc, rid, _template_drawn(_B2_FOOTER)))["kind"] == "video"


@pytest.mark.asyncio
async def test_final_the_version_check_leaves_every_lesson_alone(svc):
    """A lesson carries no template version: its picture registers (with today's footer, the restyle's lesson rule)."""
    lesson = await _image_run(svc)
    assert (await _post_image(svc, lesson))["status"] == "ready"


@pytest.mark.asyncio
async def test_restyle_a_template_picture_without_its_footer_is_refused(svc):
    rid = await _restyle_template_image_run(svc)
    drawn = [t for t in _restyle_template_picture(_RESTYLE_BRAND) if t != _B2_FOOTER]
    with pytest.raises(MarketingRequestInvalid, match="does not draw its footer"):
        await svc.register_asset(rid, kind="card", ext="jpg", sha256="c" * 64, size_bytes=1,
                                 metadata=_image_meta(onscreen_text=drawn), claim=_holder(svc, rid))


@pytest.mark.asyncio
async def test_restyle_a_lesson_video_may_draw_the_brand_row_its_kicker_and_the_short_footer(svc):
    rid = await _b2_lesson_run(svc)
    await _register_video(svc, rid, _lesson_drawn(_RESTYLE_BRAND, _RESTYLE_LESSON_KICKER,
                                                  post_copy.IMAGE_FOOTER_HEAD))
    rid2 = await _b2_lesson_run(svc, day=date(2026, 9, 18))
    await _register_video(svc, rid2, _lesson_drawn())                    # never required


@pytest.mark.parametrize("bad", ["INVESTING LESSON ", "Investing Lesson", "13F SEASON", _RESTYLE_OLD_LESSON_FOOTER,
                                 "Not investment advice · Source: company filings", "caydex"])
@pytest.mark.asyncio
async def test_restyle_a_lesson_video_takes_the_brand_row_only_as_exact_strings(svc, bad):
    rid = await _b2_lesson_run(svc)
    with pytest.raises(MarketingRequestInvalid, match="not the accepted script"):
        await _register_video(svc, rid, _lesson_drawn(bad))


@pytest.mark.parametrize("features", [_MISSING, [], ["data_card"]])
@pytest.mark.asyncio
async def test_restyle_a_template_video_may_draw_the_brand_word_and_its_short_footer_whatever_the_features(
        svc, features):
    """Every template video card may carry the brand row (its kicker is the opening card's, already allowed) and the
    picture's short footer — with or without a data card."""
    rid = await _b2_template_run(svc, features)
    await _register_video(svc, rid, _template_drawn(_RESTYLE_BRAND, _B2_FOOTER))
    await _register_video(svc, rid, _template_drawn())                   # never required


@pytest.mark.parametrize("bad", [_RESTYLE_LESSON_KICKER, _RESTYLE_OLD_TEMPLATE_FOOTER, post_copy.IMAGE_FOOTER_HEAD,
                                 "Not investment advice · Source: company filings"])
@pytest.mark.asyncio
async def test_restyle_a_template_video_never_takes_a_lesson_kicker_or_another_footer(svc, bad):
    rid = await _b2_template_run(svc)
    with pytest.raises(MarketingRequestInvalid, match="not the accepted script"):
        await _register_video(svc, rid, _template_drawn(bad))


@pytest.mark.asyncio
async def test_restyle_a_template_video_whose_stored_footer_is_the_long_one_may_not_draw_it(svc):
    def tamper(o):
        o["image_footer"] = o["image_spec"]["footer"] = _RESTYLE_OLD_TEMPLATE_FOOTER
    rid = await _b2_template_run(svc, tamper=tamper)
    with pytest.raises(MarketingRequestInvalid, match="not the accepted script"):
        await _register_video(svc, rid, _template_drawn(_RESTYLE_OLD_TEMPLATE_FOOTER))
    await _register_video(svc, rid, _template_drawn(_RESTYLE_BRAND))     # the rest of the video still registers


# ── news-v23 phase 3 (2026-11-20): the weekly theme post — its rotation read and its `ranked` picture's capability ──

from app.services.marketing import company_news_rules as R  # noqa: E402

def _theme_script(svc, run_date: str, source_ref: Optional[str], *, template_id: str = "theme_explainer",
                  status: str = "accepted", lane: Optional[str] = None) -> None:
    row = {"run_id": str(uuid.uuid4()), "run_date": run_date, "status": status, "template_id": template_id,
           "source_ref": source_ref, "output": {}, **({"lane": lane} if lane else {})}
    svc.fake.tables[mrs.SCRIPTS].rows.append(row)


@pytest.mark.asyncio
async def test_phase3_theme_scripts_between_reads_every_theme_key_of_the_whole_window_oldest_first(svc):
    """The rotation's OWN bounded read (`script_service._theme_source_kw` asks THEME_HISTORY_DAYS back): every theme
    script of the window — any status, old and new keys — oldest first, nothing outside it, no other series, no
    row without a key. Twelve weeks of weekly theme posts all come back however much else was posted (the general
    `recent` read is sized by rows, and a busy ledger would push a theme from ten weeks ago out of it)."""
    end = date(2026, 11, 25)
    start = end - timedelta(days=R.THEME_HISTORY_DAYS)
    weekly = [end - timedelta(days=7 * k) for k in range(12)]                     # twelve Wednesdays, 0..77 days back
    for i, d in enumerate(reversed(weekly)):
        ref = (f"news:theme_explainer:slug-{i}:make_money:{d}" if i % 2 else
               f"news:theme_explainer:slug-{i}:{d - timedelta(days=3)}")               # an old key on some
        _theme_script(svc, d.isoformat(), ref, status="rejected" if i == 3 else "accepted")
    for k in range(200):                                                          # a busy ledger of other series
        _theme_script(svc, (end - timedelta(days=k % 80)).isoformat(), f"news:money_map:X{k}:FY2025",
                      template_id="money_map")
    _theme_script(svc, (start - timedelta(days=1)).isoformat(), "news:theme_explainer:too-old:biggest:x")
    _theme_script(svc, (end + timedelta(days=1)).isoformat(), "news:theme_explainer:future:biggest:x")
    _theme_script(svc, end.isoformat(), None)                                      # no key: a crash before the pick
    rows = await svc.theme_scripts_between(start, end)
    got = [r["source_ref"] for r in rows]
    assert len(got) == 12 and all(r.startswith("news:theme_explainer:slug-") for r in got)
    # owner decision 2026-11-27 (the weekly backup cap): each row carries its day and its lane (none = main)
    assert [r["run_date"] for r in rows] == [d.isoformat() for d in reversed(weekly)]
    assert {r["lane"] for r in rows} == {"main"} and all(r["run_id"] for r in rows)
    assert [R.theme_ref_items(r)[0] for r in got] == [f"slug-{i}" for i in range(12)]          # oldest first
    assert all(R.theme_ref_items(r) is not None for r in got)
    assert await svc.theme_scripts_between(end, start) == []                       # inverted: nothing read
    # the window the script service asks for reaches ten weeks back with room to spare
    assert (end - start).days == R.THEME_HISTORY_DAYS >= 70


@pytest.mark.asyncio
async def test_phase3_the_theme_read_is_bounded_and_raises_past_the_bound(svc):
    for lane in ("main", "spotlight"):
        _theme_script(svc, "2026-11-25", f"news:theme_explainer:a-{lane}:make_money:2026-11-25", lane=lane)
    got = await svc.theme_scripts_between(date(2026, 11, 25), date(2026, 11, 25))
    assert sorted(r["lane"] for r in got) == ["main", "spotlight"]
    _theme_script(svc, "2026-11-25", "news:theme_explainer:b:make_money:2026-11-25")
    with pytest.raises(mrs.MarketingRunError, match="theme_scripts_between: more than 2 theme scripts"):
        await svc.theme_scripts_between(date(2026, 11, 25), date(2026, 11, 25))


_RANKED_FOOTER = "Not investment advice · Source: company filings and market data"
_RANKED_LOGOS = [{"key": k, "name": n, "url": None, "sha256": None, "bytes": None, "width": None, "height": None}
                 for k, n in (("GEV", "GE Vernova"), ("NEE", "NextEra Energy"), ("ETN", "Eaton"),
                              ("CEG", "Constellation Energy"))]
_RANKED_SPEC = {"layout": "ranked", "version": 1, "kicker": "INSIDE A THEME", "footer": _RANKED_FOOTER,
                "title": "Power the Machine", "subtitle": "4 companies · market value as of Nov 24, 2026",
                "rows": [{"rank": str(i + 1), "logo": e["key"], "chip": e["key"], "name": e["name"], "value": v,
                          "ratio": r} for i, (e, v, r) in enumerate(zip(_RANKED_LOGOS, ("$171B", "$152B", "$134B",
                                                                                         "$98B"),
                                                                       (1.0, 0.8889, 0.7836, 0.5731)))],
                "icon": "bolt"}


def test_phase3_the_ranked_fixture_validates():
    assert template_onscreen.validate_image_spec(_RANKED_SPEC, template_onscreen.logo_keys(_RANKED_LOGOS),
                                                 footer=_RANKED_FOOTER) is None


@pytest.mark.parametrize("caps, accepted", [
    (tuple(schemas.WORKER_CAPABILITIES), True),
    (("theme_angles",), True),
    (tuple(c for c in schemas.WORKER_CAPABILITIES if c != "theme_angles"), False),   # the look_v23 worker
    ((), False),
])
@pytest.mark.asyncio
async def test_phase3_a_ranked_picture_registers_only_from_a_holder_that_declared_theme_angles(svc, caplog, caps,
                                                                                              accepted):
    """The server freezes the market-value angle only for a holder with `theme_angles` (the adapter is offered
    "make_money" alone otherwise), so a `ranked` picture registered by another holder is contract drift: 422, logged
    at ERROR with the run and what the holder declared — never accepted on the worker's word."""
    import logging

    def tamper(o):
        o.update(image_spec=copy.deepcopy(_RANKED_SPEC), image_footer=_RANKED_FOOTER, logos=copy.deepcopy(_RANKED_LOGOS))

    rid = await _b2_template_run(svc, [], capabilities=caps, tamper=tamper)
    meta = {"onscreen_text": template_onscreen.image_strings(_RANKED_SPEC, _RANKED_LOGOS),
            "image_role": schemas.IMAGE_ROLE_POST}

    async def register():
        return (await svc.register_asset(rid, kind="card", ext="jpg", sha256="f" * 64, size_bytes=1, metadata=meta,
                                         claim=_holder(svc, rid)))[0]

    if accepted:
        assert (await register())["kind"] == "card"
        return
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(MarketingRequestInvalid, match="theme_angles"):
            await register()
    hits = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR and "'ranked' picture" in r.getMessage()]
    assert len(hits) == 1 and rid in hits[0] and "theme_angles" in hits[0]
    assert not [a for a in svc.fake.tables[mrs.ASSETS].rows if a.get("run_id") == rid and a.get("kind") == "card"]


def test_phase3_the_ranked_check_is_default_closed():
    output = {"image_footer": _RANKED_FOOTER, "image_spec": copy.deepcopy(_RANKED_SPEC),
              "logos": copy.deepcopy(_RANKED_LOGOS)}
    drawn = template_onscreen.image_strings(_RANKED_SPEC, _RANKED_LOGOS)
    with pytest.raises(MarketingRequestInvalid, match="theme_angles"):
        mrs.MarketingRunService._check_template_image_text("r1", output, drawn)
    mrs.MarketingRunService._check_template_image_text("r1", output, drawn, capabilities=frozenset({"theme_angles"}))


# ── news-v23 phase 3, the theme's last three angles (2026-11-20): their tables register only from a theme_angles holder ──

@pytest.mark.parametrize("angle", ["growth_profit", "insiders", "congress"])
def test_phase3_a_table_picture_is_default_closed_without_theme_angles(angle):
    """`figures`, `ledger` and `tally` are `WORKER_LAYOUTS_THEME` too: the registration check refuses one from a holder
    that did not declare `theme_angles` (422 — contract drift), and accepts it from one that did."""
    import test_marketing_news_templates as NT
    from app.services.marketing import news_templates

    rec = {"growth_profit": NT.silicon_growth, "insiders": NT.cyber_insiders, "congress": NT.battlefield_congress}[angle]()
    out = news_templates.compose(rec, run_date=NT.THEME_WED, store_state="live", allow_x_url=False)
    logos = [{"key": r["key"], "name": r["name"], "url": None, "sha256": None, "bytes": None, "width": None,
              "height": None} for r in out["logo_refs"]]
    output = {"image_footer": out["image_footer"], "image_spec": out["image_spec"], "logos": logos}
    drawn = template_onscreen.image_strings(out["image_spec"], logos)
    assert drawn and schemas.layout_capabilities(out["image_spec"]["layout"]) == ("theme_angles",)
    with pytest.raises(MarketingRequestInvalid, match="theme_angles"):
        mrs.MarketingRunService._check_template_image_text("r1", output, drawn)
    mrs.MarketingRunService._check_template_image_text("r1", output, drawn, capabilities=frozenset({"theme_angles"}))


# ══ Replacement runs (migration 215, owner decision 2026-11-27: "🔄 Next company") ═══════════════════════════════════
# The owner's tap asks for a NEW run of the same (day, lane) — replacement 1 or 2 — through ONE Postgres function
# (modelled statement by statement by tests/_replacement_rpc_fake.py over this fake's own rows); the worker's next tick
# claims it through the EXISTING claim. Every key, path, INSERT body and label of replacement 0 stays byte for byte.

import _replacement_rpc_fake as rpcfake  # noqa: E402

_R_DAY = _SPOT_DAY                                    # Thursday 2026-09-17 (EDT)
_R_REF = "news:money_map:COST:2025"
_BY = "telegram:4242"
_REP_SERIES = _SPOT_SERIES                            # money_map listed (and a spotlight series, for that lane's tests)


def _replace(monkeypatch, *, on=True, classes="A,C,F", series=_REP_SERIES) -> None:
    """MARKETING_REPLACE_ENABLED and the two switches a Money Map replacement needs (amendment A2), read NOW."""
    for name, value in (("MARKETING_REPLACE_ENABLED", on), ("MARKETING_CONTENT_CLASSES", classes),
                        ("MARKETING_NEWS_SERIES", series)):
        monkeypatch.setattr(mrs.settings, name, value)


def _money_map_script(run_id: str, *, ref: str = _R_REF, template: str = "money_map", klass: str = "F",
                      **extra) -> Dict[str, Any]:
    return {"run_id": run_id, "status": "accepted", "template_id": template, "source_ref": ref, "fact_sheet": {},
            "output": {"posts": {p: _server_copy(p) for p in ("x", "bluesky")}, "content_class": klass,
                       "authorship": "template", "series": template}, **extra}


async def _money_map_day(svc, monkeypatch, *, lane: str = "main", at: Optional[datetime] = None, ref: str = _R_REF,
                         manifest: bool = False) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """A Money Map run of (_R_DAY, lane), media_ready, with two pending text posts — what the review bot offers. With
    `manifest`, it registered the worker's preflight manifest (SHA) first, as every run does."""
    monkeypatch.setattr(mrs.news_templates, "revalidate", lambda *_a, **_k: [])
    at = at or (_et(_R_DAY, 16, 15) if lane == "main" else _et(_R_DAY, 10, 15))
    row, reason = await svc.claim_run(_R_DAY, worker_version="t", dry_run=True, now=at, claim_nonce=_n(), lane=lane)
    assert reason == CLAIMED, reason
    if manifest:
        await svc.register_asset(row["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=12,
                                 claim=_holder(svc, row["id"]))
    await svc.insert_script(_money_map_script(row["id"], ref=ref))
    posts = await svc.create_posts(row["id"], _TEXT_SPECS, claim=_holder(svc, row["id"]))
    await svc.update_run(row["id"], status="media_ready", stage="assets_ready")
    return _stored(svc, row["id"]), posts


async def _request(svc, run_id: str, *, at: datetime) -> mrs.ReplacementResult:
    svc.fake.rpc_clock = at
    return await svc.request_replacement(run_id, by=_BY, now=at)


async def _replacement_claimed(svc, monkeypatch, *, lane="main", request_at=None, claim_at=None):
    """Gen 0 media_ready → the owner's request → the next tick claims replacement 1. Returns (gen0, posts, r1 row)."""
    gen0, posts = await _money_map_day(svc, monkeypatch, lane=lane)
    request_at = request_at or (_et(_R_DAY, 18, 0) if lane == "main" else _et(_R_DAY, 14, 0))
    res = await _request(svc, gen0["id"], at=request_at)
    assert res.outcome == "requested", res
    claim_at = claim_at or (_et(_R_DAY, 18, 15) if lane == "main" else _et(_R_DAY, 14, 15))
    row, reason = await svc.claim_run(_R_DAY, worker_version="t", dry_run=True, now=claim_at, claim_nonce=_n(),
                                      lane=lane)
    assert reason == CLAIMED and row["id"] == res.run_id, (reason, row)
    return gen0, posts, row


# ── pure: keys, paths, parsers, labels — replacement 0 byte for byte ─────────────────────────────────────────────────


def test_replacement_0_keys_and_paths_are_byte_for_byte_every_kind_platform_and_format():
    d = date(2026, 11, 27)
    for lane in schemas.RUN_LANES:
        for platform in schemas.POST_PLATFORMS:
            for fmt in schemas.POST_FORMATS:
                assert idempotency_key_for(d, platform, fmt, lane=lane, replacement=0) == \
                    idempotency_key_for(d, platform, fmt, lane=lane)
        for kind, exts in schemas.ASSET_KIND_EXTENSIONS.items():
            for ext in exts:
                assert storage_path_for(d, kind, SHA, ext, lane=lane, replacement=0) == \
                    storage_path_for(d, kind, SHA, ext, lane=lane)
    # the literal shapes every reader was written against
    assert idempotency_key_for(d, "facebook", "video", replacement=0) == "2026-11-27:facebook:video"
    assert idempotency_key_for(d, "x", "text", lane="spotlight", replacement=0) == "2026-11-27:spotlight:x:text"
    assert storage_path_for(d, "manifest", SHA, "json", replacement=0) == "2026-11-27/manifest-aaaaaaaaaaaaaaaa.json"
    assert storage_path_for(d, "video", SHA, "mp4", lane="spotlight", replacement=0) == \
        "2026-11-27/spotlight/video-aaaaaaaaaaaaaaaa.mp4"


def test_a_replacement_carries_r_n_after_the_lane_in_its_keys_and_paths():
    d = date(2026, 11, 27)
    assert idempotency_key_for(d, "x", "text", replacement=1) == "2026-11-27:r1:x:text"
    assert idempotency_key_for(d, "facebook", "video", lane="spotlight", replacement=2) == \
        "2026-11-27:spotlight:r2:facebook:video"
    assert storage_path_for(d, "manifest", SHA, "json", replacement=1) == "2026-11-27/r1/manifest-aaaaaaaaaaaaaaaa.json"
    assert storage_path_for(d, "video", SHA, "mp4", lane="spotlight", replacement=2) == \
        "2026-11-27/spotlight/r2/video-aaaaaaaaaaaaaaaa.mp4"
    longest = idempotency_key_for(d, "facebook", "video", lane="spotlight", replacement=2)
    assert longest[:10] == "2026-11-27"                                   # key[:10] is still the run date
    assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:\-]{0,199}", f"{longest}:a3")     # Upload-Post's request id
    # every (lane, replacement) is its own folder: the worker's identical manifest never meets another run's row
    paths = {storage_path_for(d, "manifest", SHA, "json", lane=lane, replacement=n)
             for lane in schemas.RUN_LANES for n in range(schemas.RUN_REPLACEMENT_MAX + 1)}
    assert len(paths) == len(schemas.RUN_LANES) * (schemas.RUN_REPLACEMENT_MAX + 1)


@pytest.mark.parametrize("bad", [True, False, -1, 3, "1", 1.0, None, [1]])
def test_a_replacement_number_that_is_not_an_int_0_to_2_is_refused_by_keys_and_paths(bad):
    d = date(2026, 11, 27)
    with pytest.raises(ValueError, match="replacement"):
        idempotency_key_for(d, "x", "text", replacement=bad)
    with pytest.raises(ValueError, match="replacement"):
        storage_path_for(d, "video", SHA, "mp4", replacement=bad)


@pytest.mark.parametrize("key, lane, replacement", [
    ("2026-11-27:x:text", "main", 0), ("2026-11-27:spotlight:x:text", "spotlight", 0),
    ("2026-11-27:r1:x:text", "main", 1), ("2026-11-27:r2:facebook:video", "main", 2),
    ("2026-11-27:spotlight:r1:x:text", "spotlight", 1), ("2026-11-27:spotlight:r2:linkedin:video", "spotlight", 2),
    # refused: r0, a leading zero, the wrong case, past the cap, a `main` segment, extra parts, the segments swapped,
    # an unknown platform or format after the segment
    ("2026-11-27:r0:x:text", None, None), ("2026-11-27:r01:x:text", None, None), ("2026-11-27:R1:x:text", None, None),
    ("2026-11-27:r3:x:text", None, None), ("2026-11-27:r9:x:text", None, None),
    ("2026-11-27:main:r1:x:text", None, None), ("2026-11-27:spotlight:r1:x:text:extra", None, None),
    ("2026-11-27:r1:spotlight:x:text", None, None), ("2026-11-27:r1:myspace:text", None, None),
    ("2026-11-27:r1:x:hologram", None, None), ("2026-11-27:r1:x", None, None), ("2026-11-27:spotlight:r1:x", None, None),
    ("2026-11-27:r:x:text", None, None), ("2026-11-27:r1 :x:text", None, None), ("2026-11-27:r١:x:text", None, None),
])
def test_post_lane_and_post_replacement_read_the_four_key_shapes_and_nothing_else(key, lane, replacement):
    post = {"idempotency_key": key}
    assert mrs.post_lane(post) == lane
    assert mrs.post_replacement(post) == replacement
    if lane is not None:
        assert mrs.post_run_date(post) == date(2026, 11, 27) and mrs.is_fresh(post, date(2026, 11, 28))


@pytest.mark.parametrize("row, expected", [
    ({}, 0), ({"replacement": None}, 0), ({"replacement": 0}, 0), ({"replacement": 1}, 1), ({"replacement": 2}, 2),
    ({"replacement": 3}, ValueError), ({"replacement": True}, ValueError), ({"replacement": "1"}, ValueError),
    ({"replacement": -1}, ValueError), ({"replacement": 1.0}, ValueError), (None, ValueError), ("x", ValueError),
])
def test_run_replacement_reads_a_missing_value_as_0_and_never_guesses(row, expected):
    if expected is ValueError:
        with pytest.raises(ValueError):
            mrs.run_replacement(row)
    else:
        assert mrs.run_replacement(row) == expected


def test_labels_name_a_replacement_and_leave_a_days_own_run_as_it_was():
    assert mrs.lane_label("2026-11-27", "main", 0) == mrs.lane_label("2026-11-27", "main") == "2026-11-27"
    assert mrs.lane_label("2026-11-27", "spotlight", 0) == "2026-11-27 · spotlight"
    assert mrs.lane_label("2026-11-27", "main", 1) == "2026-11-27 · replacement 1"
    assert mrs.lane_label("2026-11-27", "spotlight", 2) == "2026-11-27 · spotlight · replacement 2"
    for junk in (None, True, 3, "1", -1):
        assert mrs.lane_label("2026-11-27", "main", junk) == "2026-11-27 · replacement ?"
    assert mrs.run_label({"run_date": "2026-11-27"}) == "2026-11-27"
    assert mrs.run_label({"run_date": "2026-11-27", "replacement": 0, "lane": "spotlight"}) == "2026-11-27 · spotlight"
    assert mrs.run_label({"run_date": "2026-11-27", "replacement": 1}) == "2026-11-27 · replacement 1"
    assert mrs.run_label({"run_date": "2026-11-27", "lane": "spotlight", "replacement": 2}) == \
        "2026-11-27 · spotlight · replacement 2"
    assert mrs.run_label({"run_date": "2026-11-27", "replacement": "x"}) == "2026-11-27 · replacement ?"
    assert mrs.run_label({"run_date": "2026-11-27", "lane": "bogus", "replacement": 1}) == "2026-11-27 · ?"
    assert mrs.run_label({}) == "?" and mrs.run_label(None) == "? · ?"
    assert mrs.post_run_label({"idempotency_key": "2026-11-27:x:text"}) == "2026-11-27"
    assert mrs.post_run_label({"idempotency_key": "2026-11-27:r1:x:text"}) == "2026-11-27 · replacement 1"
    assert mrs.post_run_label({"idempotency_key": "2026-11-27:spotlight:r2:x:text"}) == \
        "2026-11-27 · spotlight · replacement 2"
    # a malformed key still renders its first 10 characters, as every alert always did
    assert mrs.post_run_label({"idempotency_key": "2026-11-27:r3:x:text"}) == "2026-11-27"
    assert mrs.post_run_label({"idempotency_key": "not-a-key"}) == "not-a-key"


# ── pure: the tap cutoff, the start window, the worker's tick ────────────────────────────────────────────────────────


@pytest.mark.parametrize("day", [date(2026, 9, 17), date(2026, 12, 17), date(2026, 3, 8), date(2026, 11, 1)],
                         ids=["edt", "est", "spring_forward", "fall_back"])
def test_the_replacement_cutoff_is_22_10_main_and_an_hour_before_the_run_hour_minus_5_min_spotlight(monkeypatch, day):
    monkeypatch.setattr(mrs.settings, "MARKETING_RUN_HOUR_ET", 16)
    main = mrs.replacement_cutoff(day, "main")
    assert main == _et(day, 22, 10) and (main.hour, main.minute) == (22, 10) and main.tzinfo is not None
    assert mrs.replacement_cutoff(day, "spotlight") == _et(day, 15, 10)
    monkeypatch.setattr(mrs.settings, "MARKETING_RUN_HOUR_ET", 15)
    assert mrs.replacement_cutoff(day, "spotlight") == _et(day, 14, 10)
    assert mrs.replacement_cutoff(day, "main") == _et(day, 22, 10)                       # the main lane's is fixed
    # the start windows: the lane's last start tick + the grace
    assert mrs.replacement_start_closes(day, "main") == _et(day, 23, 15 + mrs.REPLACEMENT_START_GRACE_MINUTES)
    assert mrs.replacement_start_closes(day, "spotlight") == _et(day, 14, 15 + mrs.REPLACEMENT_START_GRACE_MINUTES)
    with pytest.raises(ValueError):
        mrs.replacement_cutoff(day, "noon")
    with pytest.raises(ValueError):
        mrs.replacement_start_closes(day, "noon")


@pytest.mark.parametrize("bad", [0, None, True, "16", -1, 24, 16.0])
def test_an_unreadable_run_hour_closes_the_spotlights_replacements(monkeypatch, caplog, bad):
    monkeypatch.setattr(mrs.settings, "MARKETING_RUN_HOUR_ET", bad)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        cutoff = mrs.replacement_cutoff(_R_DAY, "spotlight")
        closes = mrs.replacement_start_closes(_R_DAY, "spotlight")
    start_of_day = _et(_R_DAY, 0, 0)
    assert cutoff == closes == start_of_day                    # every tap and every start on that day is past it
    assert any("replacements are closed" in r.getMessage() for r in caplog.records)
    assert mrs.replacement_cutoff(_R_DAY, "main") == _et(_R_DAY, 22, 10)      # the main lane never reads the hour


def test_the_tick_minute_is_the_workers_cron_minute():
    import pathlib

    toml = (pathlib.Path(__file__).resolve().parents[1] / "marketing" / "railway.toml").read_text(encoding="utf-8")
    m = re.search(r'^cronSchedule\s*=\s*"(\d+) \* \* \* \*"', toml, re.MULTILINE)
    assert m and int(m.group(1)) == mrs.WORKER_TICK_MINUTE == 15


@pytest.mark.parametrize("now, expected", [
    (_et(_R_DAY, 18, 0), _et(_R_DAY, 18, 15)), (_et(_R_DAY, 18, 15), _et(_R_DAY, 19, 15)),
    (_et(_R_DAY, 23, 40), _et(_R_DAY + timedelta(days=1), 0, 15)),
    (datetime(2026, 11, 1, 5, 20, tzinfo=timezone.utc), datetime(2026, 11, 1, 6, 15, tzinfo=timezone.utc)),  # DST end
    (datetime(2026, 9, 17, 21, 30), datetime(2026, 9, 17, 22, 15, tzinfo=timezone.utc)),                     # naive: UTC
])
def test_the_next_worker_tick_is_the_next_quarter_past(now, expected):
    got = mrs.next_worker_tick(now)
    # compared as instants: an ET time in the fall-back fold never compares == across zones (PEP 495)
    assert got.timestamp() == expected.timestamp() and got.minute == 15 and got.tzinfo is not None
    assert got.timestamp() > (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).timestamp()


def test_a_replacement_is_held_to_its_own_attempts_cap(monkeypatch):
    for setting, gen0, rep in ((6, 6, 2), (2, 2, 2), (1, 1, 1), (0, 0, 2), (-3, -3, 2)):
        monkeypatch.setattr(mrs.settings, "MARKETING_MAX_RUN_ATTEMPTS", setting)
        assert mrs.run_attempts_cap({}) == mrs.run_attempts_cap({"replacement": 0}) == gen0
        assert mrs.run_attempts_cap({"replacement": 1}) == mrs.run_attempts_cap({"replacement": 2}) == rep
    with pytest.raises(ValueError):
        mrs.run_attempts_cap({"replacement": "1"})


def test_replacement_unstarted_is_planned_with_no_attempt():
    assert mrs.replacement_unstarted({"replacement": 1, "status": "planned", "attempts": 0})
    assert mrs.replacement_unstarted({"replacement": 2, "status": "planned"})                  # NULL attempts = 0
    for row in ({"replacement": 0, "status": "planned", "attempts": 0},
                {"replacement": 1, "status": "planned", "attempts": 1},
                {"replacement": 1, "status": "failed", "attempts": 0},
                {"replacement": 1, "status": "planned", "attempts": "0"},
                {"replacement": 1, "status": "planned", "attempts": True}):
        assert not mrs.replacement_unstarted(row), row


def _never_read():
    raise AssertionError("the switch is read only when it decides")


@pytest.mark.parametrize("row, kw, switch, expected", [
    # a replacement at assets_ready: its posts exist — never closed, any day inside the window (review L1)
    ({"status": "failed", "stage": "assets_ready", "attempts": 1}, {"run_date": _R_DAY - timedelta(days=1)},
     _never_read, None),
    # its day is over: started or not
    ({"status": "failed", "stage": "voiced", "attempts": 1}, {"run_date": _R_DAY - timedelta(days=1)}, _never_read,
     "day_over"),
    ({"status": "planned", "stage": "planned", "attempts": 0}, {"run_date": _R_DAY - timedelta(days=1)}, _never_read,
     "day_over"),
    # unstarted under a resume (the spotlight's start window): never started
    ({"status": "planned", "stage": "planned", "attempts": 0}, {"resume_only": True}, _never_read,
     "start_window_closed"),
    ({"status": "planned", "stage": "planned", "attempts": 0}, {}, lambda: False, "switched_off"),
    ({"status": "planned", "stage": "planned", "attempts": 0}, {}, lambda: True, None),
    # started, its own day: it may finish (resume or not, switch or not)
    ({"status": "failed", "stage": "voiced", "attempts": 1}, {"resume_only": True}, _never_read, None),
    ({"status": "in_progress", "stage": "scripted", "attempts": 1}, {}, _never_read, None),
])
def test_the_claim_gate_of_a_replacement(row, kw, switch, expected):
    args = {"run_date": _R_DAY, "today": _R_DAY, "resume_only": False, **kw}
    assert mrs.replacement_claim_problem({"replacement": 1, **row}, switch_on=switch, **args) == expected


_EXP_NOW = _et(_R_DAY, 18, 0)


def _exp_row(**kw) -> Dict[str, Any]:
    stamp = (_EXP_NOW - timedelta(hours=3)).isoformat()
    return {"id": str(uuid.uuid4()), "run_date": _R_DAY.isoformat(), "replacement": 1, "status": "planned",
            "stage": "planned", "attempts": 0, "started_at": None, "updated_at": stamp, "metadata": {}, **kw}


@pytest.mark.parametrize("label, row, now, switch, lane_problem, expected", [
    ("a day's own run", _exp_row(replacement=0), _EXP_NOW, _never_read, None, None),
    ("media_ready", _exp_row(status="media_ready", attempts=1), _EXP_NOW, _never_read, None, None),
    ("skipped", _exp_row(status="skipped"), _EXP_NOW, _never_read, None, None),
    ("assets_ready", _exp_row(status="in_progress", stage="assets_ready", attempts=1,
                              run_date=(_R_DAY - timedelta(days=1)).isoformat()), _EXP_NOW, _never_read, None, None),
    ("failed at its cap", _exp_row(status="failed", stage="voiced", attempts=2,
                                   run_date=(_R_DAY - timedelta(days=1)).isoformat()), _EXP_NOW, _never_read, None,
     None),
    ("unstarted, yesterday", _exp_row(run_date=(_R_DAY - timedelta(days=1)).isoformat()), _EXP_NOW, _never_read, None,
     "day_over"),
    ("unstarted spotlight, lane closed", _exp_row(lane="spotlight"), _et(_R_DAY, 11, 0), _never_read,
     "lane_closed", "lane_closed"),
    ("unstarted, switch off", _exp_row(), _EXP_NOW, lambda: False, None, "switched_off"),
    ("unstarted main, before 23:35", _exp_row(), _et(_R_DAY, 23, 34), lambda: True, None, None),
    ("unstarted main, at 23:35", _exp_row(), _et(_R_DAY, 23, 35), lambda: True, None, "start_window_closed"),
    ("unstarted spotlight, before 15:35", _exp_row(lane="spotlight"), _et(_R_DAY, 15, 34), lambda: True, None, None),
    ("unstarted spotlight, at 15:35", _exp_row(lane="spotlight"), _et(_R_DAY, 15, 35), lambda: True, None,
     "start_window_closed"),
    ("failed below cap, today, lane open", _exp_row(status="failed", stage="voiced", attempts=1), _EXP_NOW,
     _never_read, None, None),
    ("failed below cap, yesterday", _exp_row(status="failed", stage="voiced", attempts=1,
                                             run_date=(_R_DAY - timedelta(days=1)).isoformat()), _EXP_NOW,
     _never_read, None, "day_over"),
    ("failed below cap, spotlight lane closed", _exp_row(status="failed", stage="voiced", attempts=1, lane="spotlight"),
     _EXP_NOW, _never_read, "weekday_not_listed", "lane_closed"),
    ("fresh in_progress, yesterday", _exp_row(status="in_progress", stage="voiced", attempts=1,
                                              run_date=(_R_DAY - timedelta(days=1)).isoformat(),
                                              updated_at=(_EXP_NOW - timedelta(minutes=5)).isoformat()),
     _EXP_NOW, _never_read, None, None),
    ("stale in_progress, yesterday", _exp_row(status="in_progress", stage="voiced", attempts=1,
                                              run_date=(_R_DAY - timedelta(days=1)).isoformat()), _EXP_NOW,
     _never_read, None, "day_over"),
    ("stale in_progress, today", _exp_row(status="in_progress", stage="voiced", attempts=1), _EXP_NOW,
     _never_read, None, None),
])
def test_the_web_expiry_judgement(monkeypatch, label, row, now, switch, lane_problem, expected):
    monkeypatch.setattr(mrs.settings, "MARKETING_RUN_HOUR_ET", 16)
    monkeypatch.setattr(mrs.settings, "MARKETING_MAX_RUN_ATTEMPTS", 6)
    asked: List[date] = []

    def lane(day):
        asked.append(day)
        return lane_problem

    got = mrs.replacement_expiry_problem(row, now=now, switch_on=switch, lane_problem=lane, stale_seconds=3600)
    assert got == expected, label
    if mrs.run_lane(row) == "main":
        assert asked == [], label                                  # the spotlight predicate is never asked for main


@pytest.mark.parametrize("row", [_exp_row(replacement="x"), _exp_row(lane="morning"), _exp_row(run_date="soon"),
                                 _exp_row(attempts="1")])
def test_the_web_expiry_judgement_never_guesses_a_row_that_does_not_read_back(row):
    with pytest.raises(ValueError):
        mrs.replacement_expiry_problem(row, now=_EXP_NOW, switch_on=lambda: False, lane_problem=lambda d: None,
                                       stale_seconds=3600)


def test_close_summary_says_replaced_only_when_a_replacement_rejected_the_run():
    rid = str(uuid.uuid4())
    replaced = {"status": "rejected", "metadata": {"review": {"decision": "rejected", "replaced_by_run_id": rid}}}
    plain = {"status": "rejected", "metadata": {"review": {"decision": "rejected"}}}
    assert mrs.close_summary([replaced, dict(replaced)])["reason"] == "replaced"
    assert mrs.close_summary([replaced, plain])["reason"] == "replaced"                 # the tap rejected the rest
    assert mrs.close_summary([plain, plain])["reason"] == "all_rejected"               # a day with none: unchanged
    junk = {"status": "rejected", "metadata": {"review": {"decision": "rejected", "replaced_by_run_id": "nope"}}}
    assert mrs.close_summary([junk])["reason"] == "all_rejected"
    published = {"status": "published", "metadata": {}}
    assert mrs.close_summary([replaced, published])["reason"] == "posted"
    assert mrs.CLOSE_REASONS[-1] == "replaced" and mrs.CLOSE_REASONS[:-1] == (
        "posted", "all_rejected", "expired_unreviewed", "approved_unsent", "failed", "no_posts", "mixed")
    assert mrs.replaced_by_run_id(replaced) == rid
    for post in (plain, junk, {}, None, {"metadata": {"review": "x"}},
                 {"metadata": {"review": {"replaced_by_run_id": rid.upper()}}}):
        assert mrs.replaced_by_run_id(post) is None


# ── the newest run of a (day, lane), and the claim of a replacement ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_run_by_date_reads_the_newest_run_by_created_at_then_id(svc, monkeypatch):
    """Review L7(a): the newest run, ordered by created_at then id (no new column: the read works before AND after
    215); `replacement=n` reads that one. A day with no replacement answers the same row as ever."""
    orders: List[Any] = []
    real_order = _Query.order

    def spy(self, col, **kw):
        orders.append((col, kw.get("desc", False)))
        return real_order(self, col, **kw)

    monkeypatch.setattr(_Query, "order", spy)
    gen0, _ = await svc.claim_run(_R_DAY, worker_version="t", dry_run=True, now=_et(_R_DAY, 16, 15), claim_nonce=_n())
    orders.clear()
    assert (await svc.get_run_by_date(_R_DAY))["id"] == gen0["id"]
    assert orders == [("created_at", True), ("id", True)]
    # two later rows of the same (day, lane), stored OUT of order: the newest created_at wins, an equal one by id
    rows = svc.fake.tables[mrs.RUNS].rows
    r2 = {"id": "ffffffff-0000-4000-8000-000000000002", "run_date": _R_DAY.isoformat(), "replacement": 2,
          "status": "planned", "created_at": _et(_R_DAY, 19, 0).isoformat(), "metadata": {}}
    r1 = {"id": "00000000-0000-4000-8000-000000000001", "run_date": _R_DAY.isoformat(), "replacement": 1,
          "status": "skipped", "created_at": _et(_R_DAY, 18, 0).astimezone(timezone.utc).isoformat(), "metadata": {}}
    rows.extend([r2, r1])
    assert (await svc.get_run_by_date(_R_DAY))["id"] == r2["id"]
    assert (await svc.get_run_for_date(_R_DAY.isoformat()))["id"] == r2["id"]
    assert (await svc.get_run_by_date(_R_DAY, replacement=1))["id"] == r1["id"]
    assert (await svc.get_run_by_date(_R_DAY, replacement=0))["id"] == gen0["id"]
    assert (await svc.get_run_for_date(_R_DAY, replacement=2))["id"] == r2["id"]
    assert await svc.get_run_by_date(_R_DAY, "spotlight") is None
    r2["created_at"] = r1["created_at"]                                   # a tie: the larger id wins
    assert (await svc.get_run_by_date(_R_DAY))["id"] == r2["id"]
    reads = _counting_reads(monkeypatch)
    for bad in (3, -1, True, "1"):
        with pytest.raises(MarketingRequestInvalid, match="replacement"):
            await svc.get_run_by_date(_R_DAY, replacement=bad)
    assert reads == []


@pytest.mark.asyncio
async def test_the_next_tick_claims_a_planned_replacement_through_the_existing_claim(svc, monkeypatch):
    _replace(monkeypatch)
    inserted: List[Dict[str, Any]] = []
    real_insert = svc.fake.tables[mrs.RUNS].insert

    def spy(payload):
        inserted.append(dict(payload))
        return real_insert(payload)

    monkeypatch.setattr(svc.fake.tables[mrs.RUNS], "insert", spy)
    gen0, posts, r1 = await _replacement_claimed(svc, monkeypatch)
    # the claim's INSERT (gen 0's, refused 23505 the second time) never names `replacement`: byte for byte
    assert [sorted(p) for p in inserted] == [sorted(["run_date", "status", "stage", "worker_version", "dry_run",
                                                     "attempts", "started_at", "updated_at", "metadata"])] * 2
    assert (r1["replacement"], r1["replaces_run_id"], r1["status"], r1["attempts"]) == (1, gen0["id"], "in_progress", 1)
    assert r1["metadata"]["replacement_request"] == {"at": _et(_R_DAY, 18, 0).isoformat(), "from_run_id": gen0["id"],
                                                     "from_source_ref": _R_REF}
    assert r1["metadata"]["claim_nonce"] and _BY not in json.dumps(r1)          # the worker never sees who asked
    stored0 = _stored(svc, gen0["id"])
    assert stored0["status"] == "media_ready" and stored0["metadata"]["replaced_by"]["run_id"] == r1["id"]
    for p in posts:
        live = _live_post(svc, p["id"])
        assert live["status"] == "rejected" and mrs.replaced_by_run_id(live) == r1["id"]
    # the holder's second tick meets its own fresh run
    again, reason = await svc.claim_run(_R_DAY, worker_version="t", dry_run=True, now=_et(_R_DAY, 18, 20),
                                        claim_nonce=_n())
    assert reason == IN_PROGRESS and again["id"] == r1["id"]


@pytest.mark.asyncio
async def test_a_planned_spotlight_replacement_is_closed_unrun_once_its_start_window_shut(svc, monkeypatch, caplog):
    _spot(monkeypatch, real_start_window=True)
    _replace(monkeypatch)
    gen0, _ = await _money_map_day(svc, monkeypatch, lane="spotlight")
    res = await _request(svc, gen0["id"], at=_et(_R_DAY, 14, 50))
    assert res.outcome == "requested"
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        row, reason = await _claim_lane(svc, "spotlight", now=_et(_R_DAY, 17, 15))     # past 16:00: a resume only
    assert reason == ALREADY_DONE and row["id"] == res.run_id and row["status"] == "skipped"
    meta = _stored(svc, res.run_id)["metadata"]
    assert meta["skip_reason"] == schemas.REPLACEMENT_SKIP_REASON == "replacement_expired"
    assert meta["replacement_expired"] == {"why": "start_window_closed", "at": _et(_R_DAY, 17, 15).isoformat(),
                                           "was": "planned", "stage": "planned", "attempts": 0}
    assert _stored(svc, res.run_id)["last_error"].startswith("replacement not run: the worker did not start it")
    assert _stored(svc, res.run_id)["finished_at"]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]          # INFO: never "needs a human"
    assert any("CLOSED UNRUN" in r.getMessage() and res.run_id in r.getMessage() for r in caplog.records)
    assert _stored(svc, gen0["id"])["status"] == "media_ready"                       # the original is untouched


@pytest.mark.asyncio
async def test_a_failed_replacement_is_closed_on_the_next_days_resume(svc, monkeypatch):
    _replace(monkeypatch)
    _, _, r1 = await _replacement_claimed(svc, monkeypatch)
    await svc.update_run(r1["id"], status="failed", last_error="render: ffmpeg exited 1", worker=True,
                         claim=_holder(svc, r1["id"]))
    tomorrow = _R_DAY + timedelta(days=1)
    row, reason = await svc.claim_run(_R_DAY, worker_version="t", dry_run=True, now=_et(tomorrow, 0, 15),
                                      claim_nonce=_n(), resume_only=True)
    assert reason == ALREADY_DONE and row["id"] == r1["id"] and row["status"] == "skipped"
    stored = _stored(svc, r1["id"])
    assert stored["metadata"]["replacement_expired"]["why"] == "day_over"
    assert stored["metadata"]["replacement_expired"]["was"] == "failed"
    assert stored["last_error"] == ("replacement not finished: its day ended before the worker finished it — last "
                                    "error: render: ffmpeg exited 1")
    assert stored["attempts"] == 1                                                 # the cap is left as it was


@pytest.mark.asyncio
async def test_a_planned_replacement_is_closed_when_the_switch_went_off_and_a_days_claim_never_reads_it(
        svc, monkeypatch):
    _replace(monkeypatch)
    gen0, _ = await _money_map_day(svc, monkeypatch)
    res = await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))
    _replace(monkeypatch, on=False)
    row, reason = await svc.claim_run(_R_DAY, worker_version="t", dry_run=True, now=_et(_R_DAY, 18, 15),
                                      claim_nonce=_n())
    assert reason == ALREADY_DONE and row["status"] == "skipped"
    assert _stored(svc, res.run_id)["metadata"]["replacement_expired"]["why"] == "switched_off"

    # a day's own run never reads the switch: a claim of a fresh day, and of a media_ready one, with the read broken
    def broken():
        raise AssertionError("a day's own run reads no replacement switch")

    monkeypatch.setattr(mrs.selection, "replacement_on", broken)
    fresh, r_fresh = await svc.claim_run(_R_DAY + timedelta(days=1), worker_version="t", dry_run=True,
                                         now=_et(_R_DAY + timedelta(days=1), 16, 15), claim_nonce=_n())
    assert r_fresh == CLAIMED and "replacement" not in fresh
    await svc.update_run(fresh["id"], status="media_ready")
    _, r_ready = await svc.claim_run(_R_DAY + timedelta(days=1), worker_version="t", dry_run=True,
                                     now=_et(_R_DAY + timedelta(days=1), 17, 15), claim_nonce=_n())
    assert r_ready == MEDIA_READY


@pytest.mark.asyncio
async def test_a_started_spotlight_replacement_may_finish_after_the_start_window_within_its_own_cap(svc, monkeypatch):
    _spot(monkeypatch, real_start_window=True)          # MARKETING_MAX_RUN_ATTEMPTS 6: a day's own run gets 6
    _replace(monkeypatch)
    _, _, r1 = await _replacement_claimed(svc, monkeypatch, lane="spotlight", request_at=_et(_R_DAY, 14, 50),
                                          claim_at=_et(_R_DAY, 15, 15))
    await svc.update_run(r1["id"], status="failed", worker=True, claim=_holder(svc, r1["id"]))
    row, reason = await _claim_lane(svc, "spotlight", now=_et(_R_DAY, 17, 15))        # a resume, past 16:00
    assert reason == CLAIMED and row["id"] == r1["id"] and row["attempts"] == 2
    await svc.update_run(r1["id"], status="failed", worker=True, claim=_holder(svc, r1["id"]))
    row, reason = await _claim_lane(svc, "spotlight", now=_et(_R_DAY, 18, 15))
    assert reason == ATTEMPTS_EXHAUSTED and row["status"] == "failed" and row["attempts"] == 2   # 2, not 6
    # a day's own run at 2 failed attempts is still re-claimed (its cap is the setting)
    other = _seed_run(svc, _R_DAY, "failed", touched=NOW - timedelta(hours=2))
    assert decide_claim(other, now=NOW, stale_seconds=3600, max_attempts=mrs.run_attempts_cap(other)) == CLAIMED


@pytest.mark.asyncio
async def test_a_live_replacement_under_the_next_days_resume_is_left_to_its_holder(svc, monkeypatch):
    _replace(monkeypatch)
    _, _, r1 = await _replacement_claimed(svc, monkeypatch, request_at=_et(_R_DAY, 22, 0),
                                          claim_at=_et(_R_DAY, 23, 50))
    before = dict(_stored(svc, r1["id"]))
    tomorrow = _R_DAY + timedelta(days=1)
    row, reason = await svc.claim_run(_R_DAY, worker_version="t", dry_run=True, now=_et(tomorrow, 0, 15),
                                      claim_nonce=_n(), resume_only=True)
    assert reason == IN_PROGRESS and row["id"] == r1["id"]
    assert _stored(svc, r1["id"]) == before


@pytest.mark.parametrize("stage, status", [("assets_ready", "in_progress"), ("assets_ready", "failed")])
@pytest.mark.asyncio
async def test_a_replacement_whose_posts_exist_is_resumed_the_next_day_never_closed(svc, monkeypatch, stage, status):
    """Review L1: at `assets_ready` its posts exist (the bundles may be offered): the next day's resume only PATCHes
    media_ready — it is re-claimed, never closed unrun."""
    _replace(monkeypatch)
    _, _, r1 = await _replacement_claimed(svc, monkeypatch, request_at=_et(_R_DAY, 22, 0),
                                          claim_at=_et(_R_DAY, 22, 15))
    _stored(svc, r1["id"]).update(stage=stage, status=status, updated_at=_et(_R_DAY, 22, 40).isoformat())
    tomorrow = _R_DAY + timedelta(days=1)
    row, reason = await svc.claim_run(_R_DAY, worker_version="t", dry_run=True, now=_et(tomorrow, 0, 15),
                                      claim_nonce=_n(), resume_only=True)
    assert reason == CLAIMED and row["id"] == r1["id"] and row["attempts"] == 2 and row["status"] == "in_progress"
    assert "replacement_expired" not in row["metadata"]


@pytest.mark.parametrize("label, concurrent, expected", [
    ("another holder re-claimed it", lambda r: r.update(status="in_progress", attempts=1,
                                                        started_at=_et(_R_DAY, 18, 15).isoformat(),
                                                        updated_at=_et(_R_DAY, 18, 15).isoformat()), IN_PROGRESS),
    ("the web closed it first", lambda r: r.update(status="skipped", updated_at=_et(_R_DAY, 18, 14).isoformat()),
     ALREADY_DONE),
    ("a write that leaves it claimable", lambda r: r.update(updated_at=_et(_R_DAY, 18, 14).isoformat()), IN_PROGRESS),
])
@pytest.mark.asyncio
async def test_a_lost_close_is_judged_on_the_re_read_row(svc, monkeypatch, label, concurrent, expected):
    """Review L3: the close of a replacement lost its CAS — the re-read row decides: ALREADY_DONE only for a terminal
    row, IN_PROGRESS for a held one, and a row the matrix would still hand over is answered busy, never written."""
    _replace(monkeypatch)
    gen0, _ = await _money_map_day(svc, monkeypatch)
    res = await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))
    _replace(monkeypatch, on=False)                                    # the claim judges it `switched_off`
    real_exec = mrs._exec

    async def racing(query, *, op, **ids):
        if op == "claim_run.expire_replacement":
            concurrent(_stored(svc, res.run_id))                      # lands between the read and the close
        return await real_exec(query, op=op, **ids)

    monkeypatch.setattr(mrs, "_exec", racing)
    row, reason = await svc.claim_run(_R_DAY, worker_version="t", dry_run=True, now=_et(_R_DAY, 18, 15),
                                      claim_nonce=_n())
    assert reason == expected, label
    stored = _stored(svc, res.run_id)
    assert row["id"] == res.run_id and "replacement_expired" not in stored["metadata"], label
    if label == "a write that leaves it claimable":
        assert stored["status"] == "planned" and stored["attempts"] == 0          # nothing written


@pytest.mark.asyncio
async def test_a_replacement_number_that_does_not_read_back_fails_only_its_lanes_claim(svc, monkeypatch, caplog):
    """Review L9: the claim's 422 for such a row is per lane and deliberate (a key, a path and the gate depend on it)."""
    _spot(monkeypatch)
    main, _ = await _claim_lane(svc, "main")
    _stored(svc, main["id"])["replacement"] = "one"            # past the CHECK: a hand edit
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(MarketingRequestInvalid, match="unknown replacement 'one'"):
            await _claim_lane(svc, "main", resume_only=True)
    assert any("REFUSED" in r.getMessage() and main["id"] in r.getMessage() for r in caplog.records)
    _, reason = await _claim_lane(svc, "spotlight")
    assert reason == CLAIMED


# ── the sweep: a replacement past its day is closed unrun; a day's own run exactly as before ─────────────────────────


@pytest.mark.asyncio
async def test_the_sweep_closes_an_old_replacement_unrun_and_a_days_own_run_as_before(svc, caplog):
    long_ago = NOW - timedelta(hours=60)
    gen0 = _seed_run(svc, _TODAY - timedelta(days=2), "in_progress", touched=long_ago)
    unstarted = _seed_run(svc, _TODAY - timedelta(days=2), "planned", touched=long_ago, replacement=1, attempts=0,
                          stage="planned", replaces_run_id=gen0["id"])
    started = _seed_run(svc, _TODAY - timedelta(days=3), "in_progress", touched=long_ago, replacement=1,
                        attempts=1, stage="voiced", lane="spotlight")
    with_posts = _seed_run(svc, _TODAY - timedelta(days=4), "in_progress", touched=long_ago, replacement=2,
                           attempts=1, stage="assets_ready")
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        _, reason = await svc.claim_run(_TODAY, worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason == CLAIMED
    g = _stored(svc, gen0["id"])
    assert g["status"] == "failed" and "abandoned outside the claim window" in g["last_error"]   # byte for byte
    for row, words in ((unstarted, "replacement not run"), (started, "replacement not finished")):
        s = _stored(svc, row["id"])
        assert s["status"] == "skipped" and s["metadata"]["skip_reason"] == "replacement_expired", row
        assert s["metadata"]["replacement_expired"]["why"] == "day_over" and s["last_error"].startswith(words)
    w = _stored(svc, with_posts["id"])
    assert w["status"] == "failed" and "abandoned outside the claim window" in w["last_error"]     # review L1
    abandoned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
                 and "ABANDONED outside the claim window" in r.getMessage()]
    assert len(abandoned) == 2 and not any(unstarted["id"] in m or started["id"] in m for m in abandoned)


@pytest.mark.asyncio
async def test_a_row_whose_replacement_does_not_read_back_is_left_alone_and_the_sweep_goes_on(svc, caplog):
    long_ago = NOW - timedelta(hours=60)
    odd = _seed_run(svc, _TODAY - timedelta(days=3), "planned", touched=long_ago, replacement=True, attempts=0)
    dead = _seed_run(svc, _TODAY - timedelta(days=2), "in_progress", touched=long_ago)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        _, reason = await svc.claim_run(_TODAY, worker_version="t", dry_run=True, now=NOW, claim_nonce=_n())
    assert reason == CLAIMED
    assert _stored(svc, odd["id"])["status"] == "planned"
    assert _stored(svc, dead["id"])["status"] == "failed"
    assert any("sweep left run_id=" + odd["id"] in r.getMessage() for r in caplog.records)


# ── register_asset / create_posts / insert_script of a replacement ───────────────────────────────────────────────────


@pytest.mark.parametrize("lane", ["main", "spotlight"])
@pytest.mark.asyncio
async def test_a_replacement_registers_under_its_own_folder_and_identical_bytes_make_two_rows(svc, monkeypatch, lane):
    if lane == "spotlight":
        _spot(monkeypatch)
    _replace(monkeypatch)
    gen0, _ = await _money_map_day(svc, monkeypatch, lane=lane, manifest=True)
    res = await _request(svc, gen0["id"], at=_et(_R_DAY, 18 if lane == "main" else 14, 0))
    row, reason = await svc.claim_run(_R_DAY, worker_version="t", dry_run=True, claim_nonce=_n(), lane=lane,
                                      now=_et(_R_DAY, 18 if lane == "main" else 14, 15))
    assert reason == CLAIMED and row["id"] == res.run_id
    a1, up = await svc.register_asset(row["id"], kind="manifest", ext="json", sha256=SHA, size_bytes=12,
                                      claim=_holder(svc, row["id"]))
    folder = "2026-09-17" if lane == "main" else "2026-09-17/spotlight"
    assert a1["storage_path"] == f"{folder}/r1/manifest-aaaaaaaaaaaaaaaa.json" and up["path"] == a1["storage_path"]
    paths = sorted(a["storage_path"] for a in svc.fake.tables[mrs.ASSETS].rows)
    assert paths == [f"{folder}/manifest-aaaaaaaaaaaaaaaa.json", f"{folder}/r1/manifest-aaaaaaaaaaaaaaaa.json"]


@pytest.mark.parametrize("lane", ["main", "spotlight"])
@pytest.mark.asyncio
async def test_a_replacements_posts_carry_r_n_in_their_keys_and_gen_0s_are_unchanged(svc, monkeypatch, lane):
    if lane == "spotlight":
        _spot(monkeypatch)
    _replace(monkeypatch)
    gen0, gen0_posts, r1 = await _replacement_claimed(svc, monkeypatch, lane=lane)
    head = "2026-09-17" if lane == "main" else "2026-09-17:spotlight"
    assert [p["idempotency_key"] for p in gen0_posts] == [f"{head}:x:text", f"{head}:bluesky:text"]
    inserted: List[Dict[str, Any]] = []
    real_insert = svc.fake.tables[mrs.SCRIPTS].insert

    def spy(payload):
        inserted.append(dict(payload))
        return real_insert(payload)

    monkeypatch.setattr(svc.fake.tables[mrs.SCRIPTS], "insert", spy)
    await svc.insert_script(_money_map_script(r1["id"], ref="news:money_map:NVDA:2026"))
    assert inserted[-1]["replacement"] == 1                                      # copied from the run, sent
    posts = await svc.create_posts(r1["id"], _TEXT_SPECS, claim=_holder(svc, r1["id"]))
    assert [p["idempotency_key"] for p in posts] == [f"{head}:r1:x:text", f"{head}:r1:bluesky:text"]
    assert all(mrs.post_replacement(p) == 1 and mrs.post_lane(p) == lane and p["status"] == "pending_review"
               for p in posts)
    assert mrs.post_run_label(posts[0]) == ("2026-09-17 · replacement 1" if lane == "main"
                                            else "2026-09-17 · spotlight · replacement 1")
    # a retry adopts its own rows; gen 0's are untouched
    again = await svc.create_posts(r1["id"], _TEXT_SPECS, claim=_holder(svc, r1["id"]))
    assert [p["id"] for p in again] == [p["id"] for p in posts]
    assert [_live_post(svc, p["id"])["idempotency_key"] for p in gen0_posts] == [f"{head}:x:text",
                                                                                 f"{head}:bluesky:text"]


@pytest.mark.asyncio
async def test_a_replacement_records_no_post_once_replacing_is_switched_off(svc, monkeypatch, caplog):
    from app.api.error_response import ErrorCode, classify_exception

    _replace(monkeypatch)
    _, _, r1 = await _replacement_claimed(svc, monkeypatch)
    await svc.insert_script(_money_map_script(r1["id"], ref="news:money_map:NVDA:2026"))
    _replace(monkeypatch, on=False)

    async def no_asset_read(run_id):
        raise AssertionError("the switch refusal comes before any asset read")

    monkeypatch.setattr(svc, "list_assets", no_asset_read)
    before = len(svc.fake.tables[mrs.POSTS].rows)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(mrs.MarketingTemplateRefused, match="MARKETING_REPLACE_ENABLED") as exc:
            await svc.create_posts(r1["id"], _TEXT_SPECS, claim=_holder(svc, r1["id"]))
    assert classify_exception(exc.value) == (ErrorCode.MARKETING_TEMPLATE_REFUSED, 409)
    assert len(svc.fake.tables[mrs.POSTS].rows) == before
    assert any("TEMPLATE REFUSED" in r.getMessage() and r1["id"] in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("template, klass", [("ceo_buys", "C"), ("theme_explainer", "F")])
@pytest.mark.asyncio
async def test_a_replacement_posts_money_map_only(svc, monkeypatch, template, klass):
    _replace(monkeypatch)
    _, _, r1 = await _replacement_claimed(svc, monkeypatch)
    await svc.insert_script(_money_map_script(r1["id"], ref=f"news:{template}:X", template=template, klass=klass))
    before = len(svc.fake.tables[mrs.POSTS].rows)
    with pytest.raises(MarketingRequestInvalid, match="money_map only"):
        await svc.create_posts(r1["id"], _TEXT_SPECS, claim=_holder(svc, r1["id"]))
    assert len(svc.fake.tables[mrs.POSTS].rows) == before


@pytest.mark.asyncio
async def test_insert_script_copies_the_replacement_only_for_a_replacement_and_refuses_a_mismatch(svc, monkeypatch):
    inserted: List[Dict[str, Any]] = []
    real_insert = svc.fake.tables[mrs.SCRIPTS].insert

    def spy(payload):
        inserted.append(dict(payload))
        return real_insert(payload)

    monkeypatch.setattr(svc.fake.tables[mrs.SCRIPTS], "insert", spy)
    gen0 = _seed_run(svc, _R_DAY, "in_progress", touched=NOW)
    r1 = _seed_run(svc, _R_DAY, "in_progress", touched=NOW, replacement=1, replaces_run_id=gen0["id"])
    await svc.insert_script({"run_id": gen0["id"], "status": "selected", "replacement": 0})
    assert "replacement" not in inserted[-1] and "lane" not in inserted[-1]          # gen 0: byte for byte
    for bad in (0, True, "1", 2, None):
        with pytest.raises(mrs.MarketingRunError, match="replacement"):
            await svc.insert_script({"run_id": r1["id"], "status": "selected", "replacement": bad}, run=r1)
    created, ours = await svc.insert_script({"run_id": r1["id"], "status": "selected", "replacement": 1}, run=r1)
    assert ours and inserted[-1]["replacement"] == 1 and created["replacement"] == 1
    odd = _seed_run(svc, _R_DAY + timedelta(days=1), "in_progress", touched=NOW, replacement=7)
    with pytest.raises(MarketingRequestInvalid, match="unknown replacement"):
        await svc.insert_script({"run_id": odd["id"], "status": "selected"})


# ── the ledger reads: bounds widened to RUNS_PER_DAY_MAX, the own-lane rules unchanged ───────────────────────────────


def _script_at(svc, day: str, *, lane: str = "main", replacement: int = 0, **extra) -> Dict[str, Any]:
    row = {"run_id": str(uuid.uuid4()), "run_date": day, "status": "accepted", "source_ref": f"news:money_map:{day}",
           "tokens_used": 100, **extra}
    if lane != "main":
        row["lane"] = lane
    if replacement:
        row["replacement"] = replacement
    svc.fake.tables[mrs.SCRIPTS].rows.append(row)
    return row


@pytest.mark.asyncio
async def test_a_days_replacements_count_once_each_in_the_cost_and_cross_lane_reads(svc):
    for lane, n in (("main", 0), ("main", 1), ("spotlight", 0), ("main", 2)):
        _script_at(svc, "2026-10-02", lane=lane, replacement=n)
    got = await svc.script_tokens_between(date(2026, 10, 2), date(2026, 10, 2))
    assert [(r["lane"], r.get("replacement", 0)) for r in got] == [("main", 0), ("main", 1), ("main", 2),
                                                                   ("spotlight", 0)]
    assert "replacement" not in got[0] and got[1]["replacement"] == 1                 # gen 0's row: four keys
    lanes = await svc.lane_scripts_between(date(2026, 10, 2), date(2026, 10, 2))
    assert [(r["lane"], r["replacement"]) for r in lanes] == [("main", 0), ("main", 1), ("main", 2), ("spotlight", 0)]
    # two scripts of ONE (day, lane, replacement): a double count — refused
    _script_at(svc, "2026-10-02", lane="main", replacement=1)
    with pytest.raises(mrs.MarketingRunError, match="holds two of one replacement number"):
        await svc.script_tokens_between(date(2026, 10, 2), date(2026, 10, 2))
    with pytest.raises(mrs.MarketingRunError, match="lane_scripts_between"):           # 5 > RUNS_PER_DAY_MAX
        await svc.lane_scripts_between(date(2026, 10, 2), date(2026, 10, 2))
    # a replacement number that does not read back is never summed or listed
    svc.fake.tables[mrs.SCRIPTS].rows[-1]["replacement"] = "x"
    with pytest.raises(mrs.MarketingRunError, match="does not read back"):
        await svc.script_tokens_between(date(2026, 10, 2), date(2026, 10, 2))
    with pytest.raises(mrs.MarketingRunError, match="does not read back"):
        await svc.lane_scripts_between(date(2026, 10, 1), date(2026, 10, 3))


@pytest.mark.asyncio
async def test_list_runs_between_orders_a_days_replacements_after_its_own_run(svc, monkeypatch):
    for lane, n in (("spotlight", 1), ("main", 1), ("spotlight", 0), ("main", 0)):     # a full day: RUNS_PER_DAY_MAX
        row = {"id": str(uuid.uuid4()), "run_date": "2026-10-02", "status": "skipped", "metadata": {}}
        if lane != "main":
            row["lane"] = lane
        if n:
            row["replacement"] = n
        svc.fake.tables[mrs.RUNS].rows.append(row)
    got = await svc.list_runs_between(date(2026, 10, 2), date(2026, 10, 2))
    assert [(mrs.run_lane(r), mrs.run_replacement(r)) for r in got] == [
        ("main", 0), ("main", 1), ("spotlight", 0), ("spotlight", 1)]


@pytest.mark.asyncio
async def test_the_same_day_read_sees_the_other_lanes_replacements_and_never_its_own_lane(svc, monkeypatch):
    limits: List[int] = []
    real_limit = _Query.limit

    def spy(self, n):
        limits.append(n)
        return real_limit(self, n)

    monkeypatch.setattr(_Query, "limit", spy)
    day = date(2026, 10, 2)
    _script_at(svc, "2026-10-02", lane="spotlight", source_ref="news:money_map:AAA:2025",
               created_at="2026-10-02T14:00:00+00:00")
    _script_at(svc, "2026-10-02", lane="spotlight", replacement=1, source_ref="news:money_map:BBB:2025",
               created_at="2026-10-02T15:00:00+00:00")
    _script_at(svc, "2026-10-02", lane="main", source_ref="news:money_map:CCC:2025",
               created_at="2026-10-02T20:00:00+00:00")
    _script_at(svc, "2026-10-02", lane="main", replacement=1, source_ref="news:money_map:DDD:2025",
               created_at="2026-10-02T21:00:00+00:00")
    assert await svc.recent_source_refs(day, 10, lane="main") == ["news:money_map:BBB:2025", "news:money_map:AAA:2025"]
    assert await svc.recent_source_refs(day, 10, lane="spotlight") == ["news:money_map:DDD:2025",
                                                                      "news:money_map:CCC:2025"]
    assert limits.count(schemas.RUNS_PER_DAY_MAX) == 2


@pytest.mark.asyncio
async def test_the_checked_window_read_never_counts_a_replacement(svc):
    """A replacement builds Money Map alone and records no Form 4 window: the read takes the lane's own runs only, so
    its bound (one script per day) holds however many replacements the days held."""
    before = date(2026, 11, 24)
    _checked_script(svc, "2026-11-19", window=("2026-11-16", "2026-11-18"))
    _checked_script(svc, "2026-11-21", window=("2026-11-19", "2026-11-20"), replacement=1)   # never read
    for day in ("2026-11-22", "2026-11-23"):
        for n in (1, 2):
            _checked_script(svc, day, replacement=n)
    assert await svc.last_checked_window("spotlight", "insider_spotlight", before=before, within_days=5) == (
        date(2026, 11, 16), date(2026, 11, 18))


# ── request_replacement: the web's own refusals first, then ONE call of the function ─────────────────────────────────


def _no_rpc(svc) -> None:
    assert svc.fake.replacement_rpc.calls == [], svc.fake.replacement_rpc.calls


@pytest.mark.asyncio
async def test_a_request_is_recorded_in_one_call_with_the_lanes_cutoff(svc, monkeypatch, caplog):
    _replace(monkeypatch)
    gen0, posts = await _money_map_day(svc, monkeypatch)
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        res = await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))
    assert (res.outcome, res.replacement, res.replacements_today, res.replayed) == ("requested", 1, 1, False)
    assert sorted(res.rejected_post_ids) == sorted(p["id"] for p in posts)
    assert res.from_source_ref == _R_REF and res.cutoff == _et(_R_DAY, 22, 10) and res.run["id"] == gen0["id"]
    assert svc.fake.replacement_rpc.calls == [(rpcfake.REQUEST, {"p_run_id": gen0["id"], "p_by": _BY,
                                                                 "p_not_after": "2026-09-17T22:10:00-04:00"})]
    new = _stored(svc, res.run_id)
    assert (new["run_date"], new["lane"], new["replacement"], new["replaces_run_id"], new["status"], new["attempts"]) \
        == ("2026-09-17", "main", 1, gen0["id"], "planned", 0)
    assert _BY not in json.dumps(new)
    assert any("REQUESTED" in r.getMessage() and res.run_id in r.getMessage() for r in caplog.records)
    # a second tap — or a retry whose first answer was lost — is answered again from the ledger, never written twice
    again = await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 1))
    assert again.outcome == "requested" and again.replayed is True and again.run_id == res.run_id
    assert sorted(again.rejected_post_ids) == sorted(res.rejected_post_ids) and again.replacements_today == 1
    assert sum(1 for r in svc.fake.tables[mrs.RUNS].rows if mrs.run_replacement(r) >= 1) == 1


@pytest.mark.asyncio
async def test_a_lost_response_is_answered_from_the_ledger_on_the_retry(svc, monkeypatch, caplog):
    _replace(monkeypatch)
    gen0, posts = await _money_map_day(svc, monkeypatch)
    svc.fake.replacement_rpc.lose_response.add(rpcfake.REQUEST)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(mrs.MarketingRunError, match=rpcfake.REQUEST):
            await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))
    assert any("may have committed" in r.getMessage() for r in caplog.records)
    svc.fake.replacement_rpc.lose_response.clear()
    retry = await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 1))
    assert retry.outcome == "requested" and retry.replayed is True and retry.replacement == 1
    assert sorted(retry.rejected_post_ids) == sorted(p["id"] for p in posts)


@pytest.mark.parametrize("why", ["switch_off", "money_map_unlisted", "class_f_off", "lesson_only"])
@pytest.mark.asyncio
async def test_a_switch_refusal_reads_the_run_once_and_calls_nothing(svc, monkeypatch, why):
    """The run is read (one round trip) only to tell a request that already landed; a run never replaced is refused by
    the switch with nothing written and the function never called."""
    _replace(monkeypatch)
    gen0, _ = await _money_map_day(svc, monkeypatch)
    _replace(monkeypatch, on=why != "switch_off",
             series="ceo_buys,insider_buys" if why == "money_map_unlisted" else _REP_SERIES,
             classes={"class_f_off": "A,C", "lesson_only": "A"}.get(why, "A,C,F"))
    reads = _counting_reads(monkeypatch)
    res = await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))
    assert res.outcome == ("switched_off" if why == "switch_off" else "money_map_off")
    assert res.outcome in schemas.REPLACEMENT_REFUSALS_LOCAL and res.run is None
    assert len(reads) == 1
    _no_rpc(svc)
    # a junk id with the switch off is still the switch's answer, with nothing read
    reads.clear()
    assert (await svc.request_replacement("not-a-uuid", by=_BY, now=_et(_R_DAY, 18, 0))).outcome == res.outcome
    assert reads == []


# ── a request that already LANDED is answered from the ledger past every local refusal (review 2026-11-27) ──────────


async def _landed_with_a_lost_response(svc, monkeypatch, *, at: datetime) -> Tuple[Dict[str, Any], List[Dict]]:
    """Gen 0 offered, ✅ Yes at `at`: the function COMMITS and the response is lost (the bot showed R11)."""
    _replace(monkeypatch)
    gen0, posts = await _money_map_day(svc, monkeypatch)
    svc.fake.replacement_rpc.lose_response.add(rpcfake.REQUEST)
    with pytest.raises(mrs.MarketingRunError):
        await _request(svc, gen0["id"], at=at)
    svc.fake.replacement_rpc.lose_response.clear()
    assert mrs.replacement_request_landed(_stored(svc, gen0["id"]))
    return gen0, posts


@pytest.mark.parametrize("why", ["past_cutoff", "next_day", "switch_off", "money_map_off"])
@pytest.mark.asyncio
async def test_a_retry_of_a_request_that_landed_is_the_replay_past_every_local_refusal(svc, monkeypatch, why):
    """✅ Yes at 22:09:58 lands and its answer is lost; the retry comes after the 22:10 cutoff (or the next day, or after
    a switch went off). It is answered `requested` (replayed) — never "too late" / "switched off" for a request that
    rejected his posts and planned the 22:15 run. The function is called with the start of the run's day as its
    cutoff, so it can only read back, and nothing is written."""
    gen0, posts = await _landed_with_a_lost_response(svc, monkeypatch, at=_et(_R_DAY, 22, 9) + timedelta(seconds=58))
    at = _et(_R_DAY, 22, 10) + timedelta(seconds=3)
    if why == "next_day":
        at = _et(_R_DAY + timedelta(days=1), 9, 0)
    elif why == "switch_off":
        _replace(monkeypatch, on=False)
    elif why == "money_map_off":
        _replace(monkeypatch, classes="A,C")
    svc.fake.rpc_clock = at
    before = copy.deepcopy((svc.fake.tables[mrs.RUNS].rows, svc.fake.tables[mrs.POSTS].rows))
    res = await svc.request_replacement(gen0["id"], by=_BY, now=at)
    assert (res.outcome, res.replayed, res.replacement, res.status) == ("requested", True, 1, "planned")
    assert sorted(res.rejected_post_ids) == sorted(p["id"] for p in posts)
    assert svc.fake.replacement_rpc.calls[-1][1]["p_not_after"] == "2026-09-17T00:00:00-04:00"
    assert (svc.fake.tables[mrs.RUNS].rows, svc.fake.tables[mrs.POSTS].rows) == before


@pytest.mark.asyncio
async def test_a_local_refusal_never_lets_the_function_write_even_for_a_run_claiming_replaced_by(svc, monkeypatch,
                                                                                             caplog):
    """A run whose `replaced_by` names no replacement row (a hand edit) passes `replacement_request_landed`, so the
    function is asked — with the start of its day as the cutoff: it answers `too_late`, writes nothing, and the tap
    hears the LOCAL refusal."""
    _replace(monkeypatch)
    gen0, posts = await _money_map_day(svc, monkeypatch)
    _stored(svc, gen0["id"])["metadata"]["replaced_by"] = {"run_id": str(uuid.uuid4())}
    _replace(monkeypatch, on=False)
    before = copy.deepcopy((svc.fake.tables[mrs.RUNS].rows, svc.fake.tables[mrs.POSTS].rows))
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        res = await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))
    assert res.outcome == "switched_off" and res.replayed is False
    assert (svc.fake.tables[mrs.RUNS].rows, svc.fake.tables[mrs.POSTS].rows) == before
    assert any("the ledger answered too_late, nothing written" in r.getMessage() for r in caplog.records)
    # past the cutoff, the same
    _replace(monkeypatch)
    late = await _request(svc, gen0["id"], at=_et(_R_DAY, 22, 30))
    assert late.outcome == "too_late" and late.cutoff == _et(_R_DAY, 22, 10)
    assert (svc.fake.tables[mrs.RUNS].rows, svc.fake.tables[mrs.POSTS].rows) == before


@pytest.mark.asyncio
async def test_a_run_restored_after_its_request_is_not_landed_and_gets_the_local_refusal(svc, monkeypatch):
    _replace(monkeypatch)
    gen0, _ = await _money_map_day(svc, monkeypatch)
    _stored(svc, gen0["id"])["metadata"].update(replaced_by={"run_id": str(uuid.uuid4())},
                                                restored_from={"run_id": "x"})
    assert mrs.replacement_request_landed(_stored(svc, gen0["id"])) is False
    _replace(monkeypatch, on=False)
    assert (await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))).outcome == "switched_off"
    _no_rpc(svc)


@pytest.mark.parametrize("stamp", [None, {}, {"run_id": None}, {"run_id": 7}, {"run_id": "nope"},
                                   {"run_id": "6A1F0C0E-6F8B-4C8E-9C4E-6E0D4A8D2F10"}, "x", []])
def test_replacement_request_landed_needs_a_canonical_replaced_by_and_no_restore(stamp):
    run = {"metadata": {} if stamp is None else {"replaced_by": stamp}}
    assert mrs.replacement_request_landed(run) is False
    assert mrs.replacement_request_landed({"metadata": "x"}) is False and mrs.replacement_request_landed(None) is False
    good = {"metadata": {"replaced_by": {"run_id": str(uuid.uuid4())}}}
    assert mrs.replacement_request_landed(good) is True


@pytest.mark.asyncio
async def test_a_switch_refusal_whose_run_read_fails_is_still_the_switch_s_answer(svc, monkeypatch, caplog):
    _replace(monkeypatch)
    gen0, _ = await _money_map_day(svc, monkeypatch)
    _replace(monkeypatch, on=False)

    async def broken(*_a, **_k):
        raise mrs.MarketingRunError("get_run: connection reset")

    monkeypatch.setattr(svc, "get_run", broken)
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        assert (await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))).outcome == "switched_off"
    assert any(r.levelno == logging.WARNING and "could not be read" in r.getMessage() for r in caplog.records)
    _no_rpc(svc)
    # with the switch ON the same failure is the ledger error the bot answers with "tap again"
    _replace(monkeypatch)
    with pytest.raises(mrs.MarketingRunError):
        await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))


def test_restore_closes_at_the_end_of_the_run_s_own_et_day():
    """Never the lane's tap cutoff (22:10 / 15:10): a replacement asked for at 21:30 starts at 22:15 and ends after it.
    Across a DST change the close is still 00:00 ET of the next day."""
    assert mrs.restore_closes(date(2026, 9, 17)) == datetime(2026, 9, 18, tzinfo=mrs.ET)
    assert mrs.restore_closes(date(2026, 11, 1)) == datetime(2026, 11, 2, tzinfo=mrs.ET)          # the fall-back day
    assert mrs.restore_closes(date(2026, 12, 31)) == datetime(2027, 1, 1, tzinfo=mrs.ET)
    for lane in ("main", "spotlight"):
        assert mrs.restore_closes(date(2026, 9, 17)) > mrs.replacement_start_closes(date(2026, 9, 17), lane)


@pytest.mark.asyncio
async def test_a_request_for_no_run_or_a_closed_day_never_calls_the_function(svc, monkeypatch):
    _replace(monkeypatch)
    gen0, _ = await _money_map_day(svc, monkeypatch)
    reads = _counting_reads(monkeypatch)
    for junk in ("not-a-uuid", gen0["id"].upper(), "", None, 42):
        assert (await svc.request_replacement(junk, by=_BY, now=_et(_R_DAY, 18, 0))).outcome == "not_found"
    assert reads == []                                                             # not a run id: nothing read
    assert (await _request(svc, str(uuid.uuid4()), at=_et(_R_DAY, 18, 0))).outcome == "not_found"
    for late in (_et(_R_DAY, 22, 10), _et(_R_DAY, 23, 0), _et(_R_DAY + timedelta(days=1), 9, 0),
                 _et(_R_DAY - timedelta(days=1), 18, 0)):
        res = await _request(svc, gen0["id"], at=late)
        assert res.outcome == "too_late" and res.cutoff == _et(_R_DAY, 22, 10), late
    assert (await _request(svc, gen0["id"], at=_et(_R_DAY, 22, 9))).outcome == "requested"    # one minute before
    assert [c[0] for c in svc.fake.replacement_rpc.calls] == [rpcfake.REQUEST]


@pytest.mark.asyncio
async def test_a_spotlight_request_is_refused_once_its_lane_closed_for_the_date(svc, monkeypatch):
    _spot(monkeypatch)
    _replace(monkeypatch)
    gen0, _ = await _money_map_day(svc, monkeypatch, lane="spotlight")
    assert (await _request(svc, gen0["id"], at=_et(_R_DAY, 15, 10))).outcome == "too_late"     # 15:10 cutoff
    _spot(monkeypatch, on=False)
    _replace(monkeypatch)
    res = await _request(svc, gen0["id"], at=_et(_R_DAY, 14, 0))
    assert res.outcome == "lane_closed" and res.detail == "lane_closed" and res.cutoff == _et(_R_DAY, 15, 10)
    _no_rpc(svc)
    _spot(monkeypatch)
    _replace(monkeypatch)
    res = await _request(svc, gen0["id"], at=_et(_R_DAY, 14, 0))
    assert res.outcome == "requested" and _stored(svc, res.run_id)["lane"] == "spotlight"
    assert svc.fake.replacement_rpc.calls[-1][1]["p_not_after"] == "2026-09-17T15:10:00-04:00"


@pytest.mark.asyncio
async def test_every_refusal_of_the_function_reaches_the_caller(svc, monkeypatch):
    """Through the statement-by-statement model: not_ready, member_decided (each blocking status), nothing_pending,
    not_money_map, already_replaced, cap_reached (over both lanes) — each writes nothing."""
    _spot(monkeypatch, days="mon,tue,wed,thu,fri,sat,sun")
    _replace(monkeypatch)
    at = _et(_R_DAY, 14, 0)
    gen0, posts = await _money_map_day(svc, monkeypatch, lane="spotlight")
    svc.fake.tables[mrs.RUNS].rows[0]["status"] = "in_progress"
    res = await _request(svc, gen0["id"], at=at)
    assert (res.outcome, res.status) == ("not_ready", "in_progress")
    svc.fake.tables[mrs.RUNS].rows[0]["status"] = "media_ready"
    for status in schemas.REPLACEMENT_BLOCKING_POST_STATUSES:
        _live_post(svc, posts[0]["id"])["status"] = status
        res = await _request(svc, gen0["id"], at=at)
        assert (res.outcome, res.detail) == ("member_decided", status), status
    for p in posts:
        _live_post(svc, p["id"])["status"] = "rejected"
    assert (await _request(svc, gen0["id"], at=at)).outcome == "nothing_pending"
    for p in posts:
        _live_post(svc, p["id"])["status"] = "pending_review"
    script = next(s for s in svc.fake.tables[mrs.SCRIPTS].rows if s["run_id"] == gen0["id"])
    script["template_id"] = "ceo_buys"
    assert (await _request(svc, gen0["id"], at=at)).outcome == "not_money_map"
    script["template_id"] = "money_map"
    assert sum(1 for r in svc.fake.tables[mrs.RUNS].rows if mrs.run_replacement(r) >= 1) == 0     # nothing written
    # the day's cap is over BOTH lanes: two main replacements leave the spotlight none
    main0, _ = await _money_map_day(svc, monkeypatch, lane="main", at=_et(_R_DAY, 10, 20))
    first = await _request(svc, main0["id"], at=at)
    assert first.outcome == "requested"
    _stored(svc, first.run_id).update(status="media_ready")
    await svc.insert_script(_money_map_script(first.run_id, ref="news:money_map:NVDA:2026"))
    _p5_post(svc, status="pending_review", run_id=first.run_id, key="2026-09-17:r1:x:text")
    second = await _request(svc, first.run_id, at=at)
    assert (second.outcome, second.replacement, second.replacements_today) == ("requested", 2, 2)
    capped = await _request(svc, gen0["id"], at=at)
    assert (capped.outcome, capped.replacements_today) == ("cap_reached", 2)
    # the original of a lane already replaced twice over
    stale = await _request(svc, main0["id"], at=at)
    assert (stale.outcome, stale.run_id, stale.replacement, stale.status) == \
        ("already_replaced", second.run_id, 2, "planned")


@pytest.mark.parametrize("answer, match", [
    (None, "not an object"), ([], "not an object"), ({"outcome": "maybe"}, "unknown outcome"),
    ({"outcome": "requested", "run_id": "nope", "replacement": 1, "replacements_today": 1, "replayed": False},
     "canonical uuid"),
    ({"outcome": "requested", "run_id": "11111111-1111-4111-8111-111111111111", "replacement": 2,
      "replacements_today": 1, "replayed": False}, "is not 1"),
    ({"outcome": "requested", "run_id": "11111111-1111-4111-8111-111111111111", "replacement": True,
      "replacements_today": 1, "replayed": False}, "is not 1"),
    ({"outcome": "requested", "run_id": "11111111-1111-4111-8111-111111111111", "replacement": 1,
      "replacements_today": 3, "replayed": False}, "replacements_today"),
    ({"outcome": "requested", "run_id": "11111111-1111-4111-8111-111111111111", "replacement": 1,
      "replacements_today": True, "replayed": False}, "replacements_today"),
    ({"outcome": "requested", "run_id": "11111111-1111-4111-8111-111111111111", "replacement": 1,
      "replacements_today": 1}, "replayed"),
    ({"outcome": "requested", "run_id": "11111111-1111-4111-8111-111111111111", "replacement": 1,
      "replacements_today": 1, "replayed": False, "rejected_post_ids": "x"}, "not a list"),
])
@pytest.mark.asyncio
async def test_an_answer_that_does_not_read_back_is_a_ledger_error(svc, monkeypatch, caplog, answer, match):
    _replace(monkeypatch)
    gen0, _ = await _money_map_day(svc, monkeypatch)
    monkeypatch.setattr(svc.fake.replacement_rpc, "marketing_request_replacement", lambda **_k: answer)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(mrs.MarketingRunError, match="unreadable answer"):
            await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))
    assert any("does not read back" in r.getMessage() and match in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_only_whole_number_message_ids_and_uuid_post_ids_are_kept(svc, monkeypatch, caplog):
    """Amendment A6: the sibling decision messages are edited by numeric id only; junk is dropped (WARNING) and the
    request — already recorded — stands."""
    _replace(monkeypatch)
    gen0, _ = await _money_map_day(svc, monkeypatch)
    pid = str(uuid.uuid4())
    answer = {"outcome": "requested", "replayed": False, "run_id": str(uuid.uuid4()), "replacement": 1,
              "replacements_today": 1, "rejected_post_ids": [pid, "nope", 7, pid.upper()],
              "review_message_ids": [101, "102", True, 103.0, None, 104], "from_source_ref": _R_REF}
    monkeypatch.setattr(svc.fake.replacement_rpc, "marketing_request_replacement", lambda **_k: answer)
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        res = await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))
    assert res.outcome == "requested" and res.review_message_ids == (101, 104) and res.rejected_post_ids == (pid,)
    assert sum("dropped" in r.getMessage() for r in caplog.records) == 2
    for absent in ({"review_message_ids": None, "rejected_post_ids": None}, {}):
        answer = {k: v for k, v in answer.items() if k not in ("review_message_ids", "rejected_post_ids")}
        answer.update(absent)
        res = await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))
        assert res.review_message_ids == () and res.rejected_post_ids == ()


@pytest.mark.parametrize("canned, expected", [
    ({"outcome": "not_found"}, {}),
    ({"outcome": "too_late"}, {}),
    ({"outcome": "already_replaced", "run_id": "22222222-2222-4222-8222-222222222222", "replacement": 1,
      "status": "media_ready"}, {"run_id": "22222222-2222-4222-8222-222222222222", "replacement": 1,
                                 "status": "media_ready"}),
    ({"outcome": "already_replaced", "run_id": "junk", "replacement": 9, "status": "weird"},
     {"run_id": None, "replacement": None, "status": None}),
    ({"outcome": "not_ready", "status": "in_progress"}, {"status": "in_progress"}),
    ({"outcome": "not_money_map"}, {}),
    ({"outcome": "member_decided", "statuses": "approved,queued"}, {"detail": "approved,queued"}),
    ({"outcome": "nothing_pending"}, {}),
    ({"outcome": "cap_reached", "today": 2}, {"replacements_today": 2}),
    ({"outcome": "cap_reached", "today": "2"}, {"replacements_today": None}),
])
@pytest.mark.asyncio
async def test_every_outcome_of_the_function_maps_through(svc, monkeypatch, canned, expected):
    assert canned["outcome"] in schemas.REPLACEMENT_OUTCOMES
    _replace(monkeypatch)
    gen0, _ = await _money_map_day(svc, monkeypatch)
    monkeypatch.setattr(svc.fake.replacement_rpc, "marketing_request_replacement", lambda **_k: dict(canned))
    res = await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))
    assert res.outcome == canned["outcome"] and res.run["id"] == gen0["id"]
    for key, value in expected.items():
        assert getattr(res, key) == value, key


@pytest.mark.parametrize("knob, match", [
    ("missing:PGRST202", "apply migration 215"), ("missing:42883", "apply migration 215"),
    ("legacy_unique", "UNIQUE \\(run_date, lane\\) is back"), ("fail", "may have committed"),
])
@pytest.mark.asyncio
async def test_a_function_failure_is_a_ledger_error_naming_what_to_do(svc, monkeypatch, caplog, knob, match):
    _replace(monkeypatch)
    gen0, posts = await _money_map_day(svc, monkeypatch)
    fake = svc.fake.replacement_rpc
    if knob.startswith("missing"):
        fake.missing, fake.missing_code = True, knob.split(":")[1]
    elif knob == "legacy_unique":
        fake.legacy_unique = True                 # migration 210 re-run after 215: the INSERT raises 23505
    else:
        fake.fail.add(rpcfake.REQUEST)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(mrs.MarketingRunError):
            await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))
    assert any(re.search(match, r.getMessage()) and r.levelno == logging.ERROR for r in caplog.records), \
        [r.getMessage() for r in caplog.records]
    assert sum(1 for r in svc.fake.tables[mrs.RUNS].rows if mrs.run_replacement(r) >= 1) == 0
    assert all(_live_post(svc, p["id"])["status"] == "pending_review" for p in posts)


@pytest.mark.asyncio
async def test_a_request_names_who_asked_and_when(svc, monkeypatch):
    _replace(monkeypatch)
    gen0, _ = await _money_map_day(svc, monkeypatch)
    for by in ("", "   ", None, 7):
        with pytest.raises(MarketingRequestInvalid, match="`by`"):
            await svc.request_replacement(gen0["id"], by=by, now=_et(_R_DAY, 18, 0))
        with pytest.raises(MarketingRequestInvalid, match="`by`"):
            await svc.restore_replaced(gen0["id"], by=by, now=_et(_R_DAY, 18, 0))
    for now in (_R_DAY, "soon", None):
        with pytest.raises(ValueError):
            await svc.request_replacement(gen0["id"], by=_BY, now=now)
    svc.fake.rpc_clock = _et(_R_DAY, 18, 0)
    long_by = "telegram:" + "9" * 100
    res = await svc.request_replacement(gen0["id"], by=long_by, now=_et(_R_DAY, 18, 0))
    assert res.outcome == "requested" and svc.fake.replacement_rpc.calls[-1][1]["p_by"] == long_by[:64]
    recorded = _stored(svc, gen0["id"])["metadata"]["replaced_by"]
    assert recorded["by"] == long_by[:64] and recorded["not_after"] == _et(_R_DAY, 22, 10).isoformat()


# ── restore_replaced: "↩ Post {SYM} after all" ──────────────────────────────────────────────────────────────────────


async def _dead_replacement(svc, monkeypatch, *, status="skipped", attempts=1):
    _replace(monkeypatch)
    gen0, posts = await _money_map_day(svc, monkeypatch)
    res = await _request(svc, gen0["id"], at=_et(_R_DAY, 18, 0))
    _stored(svc, res.run_id).update(status=status, attempts=attempts)
    return gen0, posts, res


@pytest.mark.asyncio
async def test_a_restore_puts_back_exactly_the_posts_the_request_rejected_and_reads_no_switch(svc, monkeypatch,
                                                                                               caplog):
    gen0, posts, res = await _dead_replacement(svc, monkeypatch)
    _replace(monkeypatch, on=False)                    # restore works after replacing was switched off (A1)
    monkeypatch.setattr(mrs.selection, "replacement_on", _never_read)
    svc.fake.rpc_clock = _et(_R_DAY, 19, 0)
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        out = await svc.restore_replaced(gen0["id"], by=_BY, now=_et(_R_DAY, 19, 0))
    assert out.outcome == "restored" and out.replayed is False
    # the restore closes at the END of the run's ET day (never the 22:10 tap cutoff): midnight ET
    assert sorted(out.post_ids) == sorted(p["id"] for p in posts) and out.cutoff == datetime(2026, 9, 18, tzinfo=mrs.ET)
    assert svc.fake.replacement_rpc.calls[-1] == (rpcfake.RESTORE, {"p_run_id": gen0["id"], "p_by": _BY,
                                                                    "p_now": _et(_R_DAY, 19, 0).isoformat()})
    for p in posts:
        live = _live_post(svc, p["id"])
        assert live["status"] == "pending_review" and "review" not in live["metadata"]
        assert live["metadata"]["restored"]["by_run_id"] == res.run_id
    assert any("outcome=restored" in r.getMessage() for r in caplog.records)
    again = await svc.restore_replaced(gen0["id"], by=_BY, now=_et(_R_DAY, 19, 1))
    assert again.outcome == "restored" and again.replayed is True and sorted(again.post_ids) == sorted(out.post_ids)
    # a request after a restore never replays the old one: the lane is already replaced
    _replace(monkeypatch)
    monkeypatch.setattr(mrs.selection, "replacement_on", lambda: True)
    assert (await _request(svc, gen0["id"], at=_et(_R_DAY, 19, 2))).outcome == "already_replaced"


@pytest.mark.parametrize("status, attempts, expected", [
    ("planned", 0, "replacement_running"), ("in_progress", 1, "replacement_running"),
    ("failed", 1, "replacement_running"), ("failed", 2, "restored"), ("media_ready", 1, "restored"),
])
@pytest.mark.asyncio
async def test_a_restore_waits_for_a_replacement_that_may_still_post(svc, monkeypatch, status, attempts, expected):
    gen0, _, res = await _dead_replacement(svc, monkeypatch, status=status, attempts=attempts)
    svc.fake.rpc_clock = _et(_R_DAY, 19, 0)
    out = await svc.restore_replaced(gen0["id"], by=_BY, now=_et(_R_DAY, 19, 0))
    assert out.outcome == expected
    if expected == "replacement_running":
        assert (out.status, out.attempts) == (status, attempts) and out.post_ids == ()


@pytest.mark.asyncio
async def test_a_restore_refuses_a_replacement_that_made_posts_and_a_late_or_unknown_run(svc, monkeypatch):
    gen0, _, res = await _dead_replacement(svc, monkeypatch, status="media_ready")
    _p5_post(svc, status="rejected", run_id=res.run_id, key="2026-09-17:r1:x:text")
    svc.fake.rpc_clock = _et(_R_DAY, 19, 0)
    assert (await svc.restore_replaced(gen0["id"], by=_BY, now=_et(_R_DAY, 19, 0))).outcome == "replacement_has_posts"
    svc.fake.tables[mrs.POSTS].rows[:] = [p for p in svc.fake.tables[mrs.POSTS].rows if p["run_id"] != res.run_id]
    svc.fake.rpc_clock = _et(_R_DAY + timedelta(days=1), 0, 0)
    late = await svc.restore_replaced(gen0["id"], by=_BY, now=_et(_R_DAY + timedelta(days=1), 0, 0))
    assert late.outcome == "too_late" and late.cutoff == datetime(2026, 9, 18, tzinfo=mrs.ET)
    calls = len(svc.fake.replacement_rpc.calls)
    for junk in ("x", gen0["id"].upper(), None):
        assert (await svc.restore_replaced(junk, by=_BY, now=_et(_R_DAY, 19, 0))).outcome == "not_found"
    assert (await svc.restore_replaced(str(uuid.uuid4()), by=_BY, now=_et(_R_DAY, 19, 0))).outcome == "not_found"
    assert len(svc.fake.replacement_rpc.calls) == calls                       # none of those called the function


@pytest.mark.parametrize("answer", [None, {"outcome": "undone"}, {"outcome": "restored", "post_ids": []},
                                    {"outcome": "restored", "replayed": "no", "post_ids": []},
                                    {"outcome": "restored", "replayed": False, "post_ids": "x"}])
@pytest.mark.asyncio
async def test_a_restore_answer_that_does_not_read_back_is_a_ledger_error(svc, monkeypatch, caplog, answer):
    gen0, _, _ = await _dead_replacement(svc, monkeypatch)
    monkeypatch.setattr(svc.fake.replacement_rpc, "marketing_restore_replaced", lambda **_k: answer)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(mrs.MarketingRunError, match="unreadable answer"):
            await svc.restore_replaced(gen0["id"], by=_BY, now=_et(_R_DAY, 19, 0))
    assert any("does not read back" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("knob", ["missing", "fail"])
@pytest.mark.asyncio
async def test_a_restore_failure_is_a_ledger_error(svc, monkeypatch, caplog, knob):
    gen0, posts, _ = await _dead_replacement(svc, monkeypatch)
    if knob == "missing":
        svc.fake.replacement_rpc.missing = True
    else:
        svc.fake.replacement_rpc.fail.add(rpcfake.RESTORE)
    with caplog.at_level(logging.ERROR, logger=mrs.logger.name):
        with pytest.raises(mrs.MarketingRunError):
            await svc.restore_replaced(gen0["id"], by=_BY, now=_et(_R_DAY, 19, 0))
    assert any(r.levelno == logging.ERROR and "marketing_restore_replaced" in r.getMessage() for r in caplog.records)
    assert all(_live_post(svc, p["id"])["status"] == "rejected" for p in posts)


# ── the readers: replaced_scripts, count_replacements, replacement_runs_between ──────────────────────────────────────


@pytest.mark.asyncio
async def test_replaced_scripts_returns_every_earlier_record_of_the_lane_or_raises(svc, monkeypatch):
    for lane, n, ref in (("main", 0, "news:money_map:COST:2025"), ("main", 1, "news:money_map:NVDA:2026"),
                         ("spotlight", 0, "news:money_map:AAPL:2025"), ("main", 2, "news:money_map:MSFT:2026")):
        _script_at(svc, "2026-09-17", lane=lane, replacement=n, source_ref=ref, output={"n": n})
    got = await svc.replaced_scripts(_R_DAY, "main", below=2)
    assert [(r["replacement"], r["source_ref"], r["output"]) for r in got] == [
        (0, "news:money_map:COST:2025", {"n": 0}), (1, "news:money_map:NVDA:2026", {"n": 1})]
    assert set(got[0]) == {"run_id", "replacement", "source_ref", "output"}
    assert [r["source_ref"] for r in await svc.replaced_scripts("2026-09-17", "main", below=1)] == [
        "news:money_map:COST:2025"]
    assert [r["source_ref"] for r in await svc.replaced_scripts(_R_DAY, "spotlight", below=1)] == [
        "news:money_map:AAPL:2025"]
    # never built on a guess: a missing generation, an extra row, an empty ref, a number that does not read back
    with pytest.raises(mrs.MarketingRunError, match=r"holds scripts of \[0\]"):
        await svc.replaced_scripts(_R_DAY, "spotlight", below=2)
    with pytest.raises(mrs.MarketingRunError, match="replaced_scripts"):
        await svc.replaced_scripts(date(2026, 9, 18), "main", below=1)
    dup = _script_at(svc, "2026-09-17", lane="main", replacement=1, source_ref="news:money_map:AMD:2026")
    with pytest.raises(mrs.MarketingRunError, match=r"holds scripts of \[0, 1, 1\]"):
        await svc.replaced_scripts(_R_DAY, "main", below=2)
    svc.fake.tables[mrs.SCRIPTS].rows.remove(dup)
    svc.fake.tables[mrs.SCRIPTS].rows[1]["source_ref"] = " "
    with pytest.raises(mrs.MarketingRunError, match="records no source_ref"):
        await svc.replaced_scripts(_R_DAY, "main", below=2)
    svc.fake.tables[mrs.SCRIPTS].rows[1]["source_ref"] = None
    with pytest.raises(mrs.MarketingRunError, match="records no source_ref"):
        await svc.replaced_scripts(_R_DAY, "main", below=2)
    # (1.5: past the SMALLINT a real row could never hold — the fake still lets it through the `< below` filter)
    svc.fake.tables[mrs.SCRIPTS].rows[1].update(source_ref="news:money_map:NVDA:2026", replacement=1.5)
    with pytest.raises(mrs.MarketingRunError, match="does not read back"):
        await svc.replaced_scripts(_R_DAY, "main", below=2)
    reads = _counting_reads(monkeypatch)
    for below in (0, 3, True, "1", None):
        with pytest.raises(ValueError, match="below"):
            await svc.replaced_scripts(_R_DAY, "main", below=below)
    with pytest.raises(MarketingRequestInvalid):
        await svc.replaced_scripts(_R_DAY, "noon", below=1)
    assert reads == []

    async def down(query):
        raise RuntimeError("503 from PostgREST")

    monkeypatch.setattr(mrs, "sb_exec", down)
    with pytest.raises(mrs.MarketingRunError, match="replaced_scripts"):
        await svc.replaced_scripts(_R_DAY, "main", below=1)


def _rep_run(svc, day: str, n: int, *, lane: str = "main", status: str = "planned", **meta) -> Dict[str, Any]:
    row = {"id": str(uuid.uuid4()), "run_date": day, "replacement": n, "status": status, "stage": "planned",
           "attempts": 0, "metadata": dict(meta), "updated_at": _et(_R_DAY, 18, 0).isoformat()}
    if lane != "main":
        row["lane"] = lane
    svc.fake.tables[mrs.RUNS].rows.append(row)
    return row


@pytest.mark.asyncio
async def test_count_replacements_counts_both_lanes_of_one_day(svc, monkeypatch):
    assert await svc.count_replacements(_R_DAY) == 0
    _seed_run(svc, _R_DAY, "media_ready", touched=NOW)                          # a day's own run never counts
    _rep_run(svc, "2026-09-17", 1)
    _rep_run(svc, "2026-09-17", 1, lane="spotlight")
    _rep_run(svc, "2026-09-16", 1)
    assert await svc.count_replacements("2026-09-17") == 2
    with pytest.raises(ValueError):
        await svc.count_replacements(datetime(2026, 9, 17, 12))

    async def down(query):
        raise RuntimeError("503")

    monkeypatch.setattr(mrs, "sb_exec", down)
    with pytest.raises(mrs.MarketingRunError, match="count_replacements"):
        await svc.count_replacements(_R_DAY)


@pytest.mark.asyncio
async def test_replacement_runs_between_reads_by_state_bounded(svc, monkeypatch):
    _seed_run(svc, _R_DAY, "skipped", touched=NOW)                              # a day's own run: never read
    a = _rep_run(svc, "2026-09-17", 1, lane="spotlight", status="skipped")
    b = _rep_run(svc, "2026-09-17", 1, status="failed")
    c = _rep_run(svc, "2026-09-16", 2, status="skipped", replacement_reported={"at": "x", "notice": "N1"})
    d = _rep_run(svc, "2026-09-16", 1, status="media_ready")
    got = await svc.replacement_runs_between(date(2026, 9, 16), _R_DAY)
    assert [r["id"] for r in got] == [d["id"], c["id"], b["id"], a["id"]]          # day, main first, by number
    got = await svc.replacement_runs_between(date(2026, 9, 16), _R_DAY, statuses=("skipped", "failed"),
                                             unreported=True)
    assert [r["id"] for r in got] == [b["id"], a["id"]]
    assert await svc.replacement_runs_between(_R_DAY, date(2026, 9, 16)) == []
    reads = _counting_reads(monkeypatch)
    assert await svc.replacement_runs_between(date(2026, 9, 16), _R_DAY, statuses=()) == []
    for bad in ("skipped", ("skipped", "gone"), (None,)):
        with pytest.raises(ValueError, match="statuses"):
            await svc.replacement_runs_between(date(2026, 9, 16), _R_DAY, statuses=bad)
    assert reads == []
    # past the per-day cap over the window: a hand edit — refused, never a partial list
    _rep_run(svc, "2026-09-17", 2, status="planned")
    with pytest.raises(mrs.MarketingRunError, match="replacement_runs_between: more than 2"):
        await svc.replacement_runs_between(_R_DAY, _R_DAY)


# ── the web's expiry step (amendment A10): closes what no claim will ever run, never what may still post ─────────────


@pytest.mark.asyncio
async def test_the_web_expiry_step_closes_what_no_claim_will_run(svc, monkeypatch, caplog):
    _spot(monkeypatch, days="mon,tue,wed,thu,fri,sat,sun", real_start_window=True)
    _replace(monkeypatch)
    now = _et(_R_DAY, 23, 40)                                     # past the main lane's start window too
    unstarted_main = _rep_run(svc, "2026-09-17", 1)
    unstarted_spot = _rep_run(svc, "2026-09-17", 1, lane="spotlight")
    yesterday_failed = _rep_run(svc, "2026-09-16", 1, status="failed", lane="spotlight")
    yesterday_failed.update(attempts=1, stage="voiced")
    at_cap = _rep_run(svc, "2026-09-16", 2, status="failed")
    at_cap.update(attempts=2, stage="voiced")
    with_posts = _rep_run(svc, "2026-09-15", 1, status="in_progress")
    with_posts.update(attempts=1, stage="assets_ready")
    live = _rep_run(svc, "2026-09-15", 2, status="in_progress")
    live.update(attempts=1, stage="voiced", updated_at=(now - timedelta(minutes=10)).isoformat())
    ready = _rep_run(svc, "2026-09-14", 1, status="media_ready")
    too_old = _rep_run(svc, "2026-09-13", 1)                       # past the lookback: the claim's sweep's
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        closed = await svc.expire_unclaimable_replacements(now=now)
    assert sorted(r["id"] for r in closed) == sorted([unstarted_main["id"], unstarted_spot["id"],
                                                      yesterday_failed["id"]])
    whys = {r["id"]: r["metadata"]["replacement_expired"]["why"] for r in closed}
    assert whys == {unstarted_main["id"]: "start_window_closed", unstarted_spot["id"]: "start_window_closed",
                    yesterday_failed["id"]: "day_over"}
    for row in (at_cap, with_posts, live, ready, too_old):
        assert "replacement_expired" not in _stored(svc, row["id"])["metadata"], row["id"]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert await svc.expire_unclaimable_replacements(now=now) == []                 # nothing left: idempotent


@pytest.mark.asyncio
async def test_the_web_expiry_step_closes_an_unstarted_replacement_when_the_switch_or_the_lane_closed(
        svc, monkeypatch):
    _spot(monkeypatch, days="mon,tue,wed,thu,fri,sat,sun")
    _replace(monkeypatch)
    now = _et(_R_DAY, 12, 0)
    spot = _rep_run(svc, "2026-09-17", 1, lane="spotlight")
    main = _rep_run(svc, "2026-09-17", 1)
    assert await svc.expire_unclaimable_replacements(now=now) == []                 # both may still start
    _spot(monkeypatch, days="mon,tue,wed,fri,sat,sun")                              # Thursday leaves the spotlight days
    _replace(monkeypatch)
    closed = await svc.expire_unclaimable_replacements(now=now)
    assert [(r["id"], r["metadata"]["replacement_expired"]["why"]) for r in closed] == [(spot["id"], "lane_closed")]
    _replace(monkeypatch, on=False)
    closed = await svc.expire_unclaimable_replacements(now=now)
    assert [(r["id"], r["metadata"]["replacement_expired"]["why"]) for r in closed] == [(main["id"], "switched_off")]


@pytest.mark.asyncio
async def test_the_web_expiry_step_reads_the_switch_and_the_lane_only_when_a_row_needs_them(svc, monkeypatch):
    monkeypatch.setattr(mrs.settings, "MARKETING_RUN_HOUR_ET", 16)
    asked: List[str] = []
    monkeypatch.setattr(mrs.selection, "replacement_on", lambda: asked.append("switch") or True)
    monkeypatch.setattr(mrs.selection, "spotlight_day_problem", lambda d: asked.append(f"lane {d}") or None)
    assert await svc.expire_unclaimable_replacements(now=_et(_R_DAY, 12, 0)) == []
    assert asked == []                                                              # no row: nothing read
    for n in (1, 2):
        _rep_run(svc, "2026-09-17", n, lane="spotlight")
    _rep_run(svc, "2026-09-16", 1, status="failed").update(attempts=1, stage="voiced")      # day_over: needs neither
    _rep_run(svc, "2026-09-17", 1)
    assert await svc.expire_unclaimable_replacements(now=_et(_R_DAY, 12, 0)) != []
    assert sorted(asked) == ["lane 2026-09-17", "switch"]                           # once each per call


@pytest.mark.asyncio
async def test_the_web_expiry_step_leaves_an_unreadable_row_and_a_lost_close_alone(svc, monkeypatch, caplog):
    _replace(monkeypatch, on=False)
    odd = _rep_run(svc, "2026-09-17", 1, lane="morning")
    raced = _rep_run(svc, "2026-09-17", 2)
    real_exec = mrs._exec

    async def racing(query, *, op, **ids):
        if op == "expire_unclaimable_replacements.close":
            _stored(svc, raced["id"]).update(status="in_progress", attempts=1)     # a claim got there first
        return await real_exec(query, op=op, **ids)

    monkeypatch.setattr(mrs, "_exec", racing)
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        assert await svc.expire_unclaimable_replacements(now=_et(_R_DAY, 18, 0)) == []
    assert _stored(svc, raced["id"])["status"] == "in_progress"
    assert any(r.levelno == logging.ERROR and odd["id"] in r.getMessage() for r in caplog.records)
    assert any("lost to a concurrent write" in r.getMessage() and raced["id"] in r.getMessage()
               for r in caplog.records)

    async def down(query, *, op, **ids):
        if op == "expire_unclaimable_replacements.close":
            raise mrs.MarketingRunError("520")
        return await real_exec(query, op=op, **ids)

    _stored(svc, raced["id"]).update(status="planned", attempts=0)
    monkeypatch.setattr(mrs, "_exec", down)
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        assert await svc.expire_unclaimable_replacements(now=_et(_R_DAY, 18, 0)) == []
    assert any("next review cycle retries" in r.getMessage() for r in caplog.records)

    async def unreadable(query, *, op, **ids):
        raise mrs.MarketingRunError(f"{op} failed: 503")

    monkeypatch.setattr(mrs, "_exec", unreadable)
    with pytest.raises(mrs.MarketingRunError, match="replacement_runs_between"):
        await svc.expire_unclaimable_replacements(now=_et(_R_DAY, 18, 0))


def test_the_expiry_reasons_have_words_and_nothing_else():
    assert set(mrs._REPLACEMENT_EXPIRED_WORDS) == set(schemas.REPLACEMENT_EXPIRED_WHY)
    assert "swept" not in schemas.REPLACEMENT_EXPIRED_WHY                         # amendment A10: unreachable, dropped


# ══ news-v26 (owner decisions 2026-11-28): what a 13F BUILD-UP video and a SHORT-END video may say and draw ══════
#
# The narration: today's (hook + lines) or the frozen build-up block's, each with or without the frozen store line
# LAST (`narration_variants`). The video: the short end card's note and date allowed beside a frozen short_end, either
# end satisfying the disclaimer requirement; its declared timeline (`metadata.build_up`, `metadata.end_line`) fenced
# against the narration it names (DESIGN_REVIEW_1 R1-3).

_V26_DAY = date(2026, 9, 17)
_V26_CAPS = ("post_image", "news_templates", "video_v2", "look_v23", "video_v3")


def _v26_record():
    def mv(sym, name, kind, shares, prev, value):
        return R.ThirteenFMove(
            company=R.CompanyRef(symbol=sym, name=name), move=kind, shares=shares, prev_shares=prev,
            value_usd=value if kind != "no_longer_reported" else None,
            prev_value_usd=value if kind == "no_longer_reported" else None, listed_on=None)
    moves = (mv("QCOM", "Qualcomm", "newly_reported", 3_000_000.0, 0.0, 480e6),
             mv("ETHO", "Ethos Technologies", "decreased", 572_000.0, 3_672_000.0, 30e6),
             mv("GTLB", "GitLab", "no_longer_reported", 0.0, 2_700_000.0, 120e6),
             mv("NTRN", "Neutron Holdings", "newly_reported", 1_900_000.0, 0.0, 20e6))
    ordered = tuple(sorted(moves, key=R.thirteen_f_spotlight_order))
    return R.ThirteenFSpotlight(
        series="thirteen_f_spotlight", filer_name="Alphabet", filer_cik="0001652044", filer_symbol="GOOGL",
        period="2026-Q2", period_end=date(2026, 6, 30), filed_on=date(2026, 8, 13), amended_on=None, moves=ordered,
        eligible_moves=len(ordered), filing_moves=len(ordered), filer_in_trillion_club=True)


def _v26_output(features, store_state="live"):
    out = news_templates.compose(_v26_record(), run_date=_V26_DAY, store_state=store_state, allow_x_url=False)
    out["logos"] = [{"key": r["key"], "name": r["name"], "url": None, "sha256": None, "bytes": None, "width": None,
                     "height": None} for r in news_templates.logo_refs(out)]
    out["post_formats"] = {"tiktok": "video", "x": "text"}
    out["judge"] = {"mode": "enforce"}
    if features:
        out[schemas.VIDEO_FEATURES_KEY] = sorted(features)
    if "short_end" in features:
        out[schemas.END_CARD_KEY] = post_copy.end_card(_V26_DAY, store_state)
    return out


async def _v26_run(svc, features=("build_up", "short_end"), *, store_state="live", lesson=False, tamper=None,
                   template_id=None):
    row, _ = await svc.claim_run(_V26_DAY, worker_version="v3", dry_run=True, now=NOW, claim_nonce=_n(),
                                 capabilities=_V26_CAPS)
    rid = row["id"]
    if lesson:
        out = {"posts": {"tiktok": _server_copy("tiktok")}, "judge": {"mode": "enforce"}, "cards": [dict(_CARD)],
               "disclaimer_card": _DISCLAIMER_CARD, "hook": "A calm plan.", "video_script": ["Saving adds up slowly."],
               "store_state": store_state, "run_date": _V26_DAY.isoformat()}
        if features:
            out[schemas.VIDEO_FEATURES_KEY] = sorted(features)
        if "short_end" in features:
            out[schemas.END_CARD_KEY] = post_copy.end_card(_V26_DAY, store_state)
        template_id = template_id or "checklist"
    else:
        out = _v26_output(features, store_state)
        template_id = template_id or "thirteen_f_spotlight"
    if tamper is not None:
        tamper(out)
    _, ours = await svc.insert_script({"run_id": rid, "status": "accepted", "source_ref": out.get("source_ref", "x"),
                                       "template_id": template_id, "generation_id": str(uuid.uuid4()),
                                       "output": out})
    assert ours
    return rid


def _timed(words):
    return [{"w": w, "s": i * 0.4, "e": i * 0.4 + 0.3} for i, w in enumerate(words)]


def _say(*texts):
    return [w for t in texts for w in t.split()]


async def _register_voice(svc, rid, words):
    asset, _ = await svc.register_asset(rid, kind="audio", ext="m4a", sha256="a" * 64, size_bytes=10,
                                        duration_seconds=len(words) * 0.4 + 1, metadata={"words": _timed(words)},
                                        claim=_holder(svc, rid))
    row = next(a for a in svc.fake.tables[mrs.ASSETS].rows if a.get("id") == asset["id"])
    row["status"] = "ready"             # the bytes landed and were verified (its own path is tested elsewhere)
    return row


_VOICE_LIVE = "Download Caydex on the App Store."


@pytest.mark.parametrize("features, narration, ok", [
    (("build_up", "short_end"), "base", True),
    (("build_up", "short_end"), "base+end", True),
    (("build_up", "short_end"), "build_up", True),
    (("build_up", "short_end"), "build_up+end", True),
    ((), "build_up", False),                       # not frozen: today's narration only
    ((), "base+end", False),
    (("build_up",), "build_up+end", False),        # no short_end: no store line
    (("short_end",), "build_up", False),           # no build_up: never its narration
    (("build_up", "short_end"), "end+base", False),    # the store line LAST, never first
    (("build_up", "short_end"), "build_up+end+end", False),
])
@pytest.mark.asyncio
async def test_news_v26_the_timed_words_may_be_any_allowed_narration(svc, features, narration, ok):
    rid = await _v26_run(svc, features)
    out = _script_output(svc, rid)
    base = _say(out["hook"], *out["video_script"])
    block = out[schemas.BUILD_UP_KEY]
    bu = _say(block["hook"], *block["video_script"])
    words = {"base": base, "base+end": base + _say(_VOICE_LIVE), "build_up": bu,
             "build_up+end": bu + _say(_VOICE_LIVE), "end+base": _say(_VOICE_LIVE) + base,
             "build_up+end+end": bu + _say(_VOICE_LIVE, _VOICE_LIVE)}[narration]
    if ok:
        await _register_voice(svc, rid, words)
    else:
        with pytest.raises(mrs.MarketingRequestInvalid, match="closest narration"):
            await _register_voice(svc, rid, words)


@pytest.mark.parametrize("state, voice", [("preorder", "Pre-order Caydex on the App Store."), ("prelaunch", None)])
@pytest.mark.asyncio
async def test_news_v26_the_store_line_follows_the_frozen_store_state(svc, state, voice):
    rid = await _v26_run(svc, ("short_end",), store_state=state)
    out = _script_output(svc, rid)
    base = _say(out["hook"], *out["video_script"])
    if voice is None:
        with pytest.raises(mrs.MarketingRequestInvalid):
            await _register_voice(svc, rid, base + _say(_VOICE_LIVE))      # prelaunch speaks no line at all
    else:
        with pytest.raises(mrs.MarketingRequestInvalid):
            await _register_voice(svc, rid, base + _say(_VOICE_LIVE))      # never the live line in pre-order
        await _register_voice(svc, rid, base + _say(voice))
    await _register_voice(svc, rid, base)


@pytest.mark.asyncio
async def test_news_v26_a_refusal_names_the_closest_narration(svc):
    """DESIGN_REVIEW_2 L11: the 422 names the first difference against the narration the worker most likely meant."""
    rid = await _v26_run(svc)
    block = _script_output(svc, rid)[schemas.BUILD_UP_KEY]
    words = _say(block["hook"], *block["video_script"]) + ["Download", "Caydex", "now."]
    with pytest.raises(mrs.MarketingRequestInvalid) as ei:
        await _register_voice(svc, rid, words)
    msg = str(ei.value)
    assert "build_up + store line" in msg and f"word {len(words) - 1}" in msg


def _v26_drawn(out, *, end="short", text_cards=False, cta=schemas.VIDEO_DOWNLOAD_CTA):
    """What a video_v3 worker draws for a v26 template run — by default on a LIVE day, whose read-back names the
    Download CTA (owner 2026-12-03)."""
    drawn = list(template_onscreen.opening_strings(out["opening_card"], out["logos"]))
    if text_cards:
        drawn += [c[k] for c in out["cards"] for k in ("title", "body")]
    if end == "short":
        drawn += [post_copy.END_CARD_NOTE, post_copy.end_card_date(_V26_DAY), cta]
    else:
        drawn += [out["disclaimer_card"], cta]
    return list(dict.fromkeys(drawn))


@pytest.mark.parametrize("lesson", [True, False], ids=["lesson", "template"])
@pytest.mark.parametrize("end", ["short", "disclaimer"])
@pytest.mark.parametrize("cta", [schemas.VIDEO_DOWNLOAD_CTA, schemas.VIDEO_END_CARD_CTA, schemas.VIDEO_LEGACY_CTA])
@pytest.mark.asyncio
async def test_news_v26_every_cta_registers_on_either_last_screen_and_nothing_new_is_allowed(svc, caplog, lesson, end,
                                                                                            cta):
    """Owner 2026-12-03 ("for the last screen. change "Search" to "Download". change for all"): a live day's last
    screen — the short end card or the disclaimer card — registers with the Download CTA a video_v3 worker draws, AND
    with the Search CTA (the web live before news-v26 names it) and the legacy one (an older worker): no deploy order
    422s it, and nothing is logged on a live day. Anything else in its place is still refused (the list grew by
    exactly one string)."""
    import logging

    rid = await _v26_run(svc, ("short_end",), lesson=lesson)
    out = _script_output(svc, rid)
    voice = await _register_voice(svc, rid, _say(out["hook"], *out["video_script"]))
    if lesson:
        tail = ([post_copy.END_CARD_NOTE, post_copy.end_card_date(_V26_DAY)] if end == "short"
                else [_DISCLAIMER_CARD])
        drawn = [_CARD["title"], _CARD["body"], *tail, cta]
    else:
        drawn = _v26_drawn(out, end=end, text_cards=True, cta=cta)
    with caplog.at_level(logging.WARNING, logger=mrs.logger.name):
        assert (await _register_v26_video(svc, rid, voice, drawn))["kind"] == "video"
    assert not [r for r in caplog.records if r.name == mrs.logger.name and "end_card_cta" in r.getMessage()]
    for near in ("Download Caydex now", "Download Caydex on the App Store.", "download Caydex on the App Store",
                 "Pre-order Caydex on the App Store", "Get Caydex on the App Store"):
        with pytest.raises(mrs.MarketingRequestInvalid, match=_ALLOW_LIST_422):
            await _register_v26_video(svc, rid, voice, [t if t != cta else near for t in drawn])


async def _register_v26_video(svc, rid, voice, drawn, **declared):
    meta = {"onscreen_text": drawn, "voice_asset_id": voice["id"], **declared}
    asset, _ = await svc.register_asset(rid, kind="video", ext="mp4", sha256=SHA, size_bytes=1, metadata=meta,
                                        claim=_holder(svc, rid))
    return asset


@pytest.mark.parametrize("narration, declared, end, ok", [
    ("build_up+end", {"build_up": True, "end_line": True}, "short", True),
    ("build_up+end", {"build_up": True, "end_line": True}, "disclaimer", True),   # R1-3: either end card
    ("build_up", {"build_up": True}, "short", True),                               # the store line cut for budget
    ("base", {}, "disclaimer", True),                                              # an older worker, today's video
    ("base+end", {"end_line": True}, "short", True),
    ("build_up+end", {"end_line": True}, "short", False),       # today's text cards over a build-up narration
    ("base", {"build_up": True}, "short", False),               # frames over today's narration
    ("build_up+end", {"build_up": True}, "short", False),       # the store line spoken, not declared
    ("build_up", {"build_up": True, "end_line": True}, "short", False),
    ("build_up", {"build_up": True, "build_up_fallback": "no_fit"}, "short", True),
])
@pytest.mark.asyncio
async def test_news_v26_a_video_declares_its_timeline_and_the_server_fences_it(svc, narration, declared, end, ok):
    rid = await _v26_run(svc)
    out = _script_output(svc, rid)
    block = out[schemas.BUILD_UP_KEY]
    base = _say(out["hook"], *out["video_script"])
    bu = _say(block["hook"], *block["video_script"])
    words = {"base": base, "base+end": base + _say(_VOICE_LIVE), "build_up": bu,
             "build_up+end": bu + _say(_VOICE_LIVE)}[narration]
    voice = await _register_voice(svc, rid, words)
    drawn = _v26_drawn(out, end=end, text_cards=not declared.get("build_up"))
    if ok:
        assert (await _register_v26_video(svc, rid, voice, drawn, **declared))["kind"] == "video"
    else:
        with pytest.raises(mrs.MarketingRequestInvalid, match="declares"):
            await _register_v26_video(svc, rid, voice, drawn, **declared)


@pytest.mark.asyncio
async def test_news_v26_a_build_up_video_draws_no_text_card(svc):
    rid = await _v26_run(svc)
    out = _script_output(svc, rid)
    block = out[schemas.BUILD_UP_KEY]
    voice = await _register_voice(svc, rid, _say(block["hook"], *block["video_script"]))
    with pytest.raises(mrs.MarketingRequestInvalid, match="never the script's text cards"):
        await _register_v26_video(svc, rid, voice, _v26_drawn(out, text_cards=True), build_up=True)


#: The two 422s of `_check_onscreen_text` an end-card test must tell apart: a string outside the allow-list, and a video
#: that draws no end at all (neither the disclaimer card nor the short end card's note AND date). A refusal test names
#: the one it means — a bare `pytest.raises` passes on either, so a widened allow-list hid behind the requirement
#: (fix round 2026-12-03).
_ALLOW_LIST_422 = "not the accepted script's cards"
_REQUIREMENT_422 = "does not draw the disclaimer card"


@pytest.mark.parametrize("features, drawn_end, why", [
    (("short_end",), "short", None),
    (("short_end",), "disclaimer", None),
    # not frozen: the note and the date are refused like any other string — beside the disclaimer card too, so the
    # requirement holds and only the ALLOW-LIST can refuse them
    ((), "short+disclaimer", _ALLOW_LIST_422),
    ((), "short", _ALLOW_LIST_422),
    # the requirement: the disclaimer card, or the note AND the date — never one half alone (each half pinned)
    (("short_end",), "note_only", _REQUIREMENT_422),
    (("short_end",), "date_only", _REQUIREMENT_422),
])
@pytest.mark.asyncio
async def test_news_v26_the_short_end_card_is_allowed_and_satisfies_the_requirement(svc, features, drawn_end, why):
    rid = await _v26_run(svc, features, lesson=True)
    out = _script_output(svc, rid)
    voice = await _register_voice(svc, rid, _say(out["hook"], *out["video_script"]))
    note, day = post_copy.END_CARD_NOTE, post_copy.end_card_date(_V26_DAY)
    drawn = [_CARD["title"], _CARD["body"], schemas.VIDEO_END_CARD_CTA]
    drawn += {"short": [note, day], "disclaimer": [_DISCLAIMER_CARD], "short+disclaimer": [note, day, _DISCLAIMER_CARD],
              "note_only": [note], "date_only": [day]}[drawn_end]
    if why is None:
        assert (await _register_v26_video(svc, rid, voice, drawn))["kind"] == "video"
    else:
        with pytest.raises(mrs.MarketingRequestInvalid, match=why):
            await _register_v26_video(svc, rid, voice, drawn)


# ══ 2026-12-05 the SERIES BADGE (owner: "series names and badges: yes, do what you need to do") ═══════════════════
# A frozen series_badge allows the names of the video's OWN series on screen (SERIES_BADGES[id], every entry) — never
# another series' badge, never without the feature, and for a lesson only while the stored template id is the row's.

@pytest.mark.parametrize("features, badge, out_tid, row_tid, why", [
    (("short_end", "series_badge"), "Myth vs Fact", "myth_vs_fact", "myth_vs_fact", None),
    (("short_end", "series_badge"), None, "myth_vs_fact", "myth_vs_fact", None),          # allowed, never required
    (("short_end", "series_badge"), "Quarter Shuffle", "myth_vs_fact", "myth_vs_fact", _ALLOW_LIST_422),  # another's
    (("short_end",), "Myth vs Fact", "myth_vs_fact", "myth_vs_fact", _ALLOW_LIST_422),    # not frozen
    (("short_end", "series_badge"), "Myth vs Fact", "myth_vs_fact", "checklist", _ALLOW_LIST_422),  # row ≠ output
    (("short_end", "series_badge"), "Myth vs Fact", "checklist", "checklist", _ALLOW_LIST_422),     # no name
])
@pytest.mark.asyncio
async def test_a_lessons_series_badge_is_allowed_only_for_its_own_template(svc, features, badge, out_tid, row_tid,
                                                                          why):
    rid = await _v26_run(svc, features, lesson=True, template_id=row_tid,
                         tamper=lambda o: o.update(template_id=out_tid))
    out = _script_output(svc, rid)
    voice = await _register_voice(svc, rid, _say(out["hook"], *out["video_script"]))
    drawn = [_CARD["title"], _CARD["body"], post_copy.END_CARD_NOTE, post_copy.end_card_date(_V26_DAY),
             schemas.VIDEO_DOWNLOAD_CTA] + ([badge] if badge else [])
    if why is None:
        assert (await _register_v26_video(svc, rid, voice, drawn))["kind"] == "video"
    else:
        with pytest.raises(mrs.MarketingRequestInvalid, match=why):
            await _register_v26_video(svc, rid, voice, drawn)
        # anti-vacuity: the same video without the badge registers (only the badge was wrong)
        assert (await _register_v26_video(svc, rid, voice, drawn[:-1]))["kind"] == "video"


@pytest.mark.parametrize("badge, ok", [("Quarter Shuffle", True), ("Insider Week", False), ("Out of Every $100", False),
                                       ("Quarter shuffle", False)])
@pytest.mark.asyncio
async def test_a_templates_series_badge_is_its_own_series_name_exactly(svc, badge, ok):
    rid = await _v26_run(svc, ("short_end", "series_badge"))
    out = _script_output(svc, rid)
    voice = await _register_voice(svc, rid, _say(out["hook"], *out["video_script"]))
    drawn = _v26_drawn(out, text_cards=True) + [badge]
    if ok:
        assert (await _register_v26_video(svc, rid, voice, drawn))["kind"] == "video"
    else:
        with pytest.raises(mrs.MarketingRequestInvalid, match=_ALLOW_LIST_422):
            await _register_v26_video(svc, rid, voice, drawn)


@pytest.mark.parametrize("drawn, expected", [
    (["Quarter Shuffle", post_copy.END_CARD_NOTE], ["series_badge", "short_end"]),
    ([post_copy.END_CARD_NOTE], ["short_end"]),                 # its cards could not all fit it: none drawn
    (["Insider Week", post_copy.END_CARD_NOTE], ["short_end"]),  # never another series' name
])
def test_the_video_features_note_names_the_series_badge_only_when_the_video_drew_it(drawn, expected):
    out = {"authorship": "template", "series": "thirteen_f", schemas.VIDEO_FEATURES_KEY: ["series_badge", "short_end"]}
    asset = {"metadata": {"onscreen_text": drawn, "end_line": True}}
    assert mrs.video_features_note(out, template=True, run_id="r", video_asset=asset) == expected


@pytest.mark.parametrize("tamper", [
    lambda o: o[schemas.END_CARD_KEY].update(date="Sep 18, 2026"),                     # another day's
    lambda o: o[schemas.END_CARD_KEY].update(note="Educational information only."),   # an edited note
    lambda o: o.pop(schemas.END_CARD_KEY),
    lambda o: o.update(store_state="preorder"),                                        # the store state moved
])
@pytest.mark.asyncio
async def test_news_v26_an_end_card_that_is_not_the_code_owned_one_allows_nothing(svc, tamper):
    rid = await _v26_run(svc, ("short_end",), lesson=True, tamper=tamper)
    out = _script_output(svc, rid)
    voice = await _register_voice(svc, rid, _say(out["hook"], *out["video_script"]))
    # The disclaimer card is drawn, so the requirement holds: only the end card's own strings are wrong — the STORED
    # block's (what a worker handed this row would draw) and the code-owned ones — and the ALLOW-LIST refuses each.
    base = [_CARD["title"], _CARD["body"], schemas.VIDEO_END_CARD_CTA, _DISCLAIMER_CARD]
    stored = out.get(schemas.END_CARD_KEY)
    owned = [post_copy.END_CARD_NOTE, post_copy.end_card_date(_V26_DAY)]
    for strings in ([stored["note"], stored["date"]] if stored else owned, owned):
        with pytest.raises(mrs.MarketingRequestInvalid, match=_ALLOW_LIST_422):
            await _register_v26_video(svc, rid, voice, list(dict.fromkeys(base + strings)))
    # ... and the store line is not one of its narrations either
    with pytest.raises(mrs.MarketingRequestInvalid, match="closest narration"):
        await _register_voice(svc, rid, _say(out["hook"], *out["video_script"], _VOICE_LIVE))
    # anti-vacuity: the same video without the end card's strings registers (only they were wrong)
    assert (await _register_v26_video(svc, rid, voice, base))["kind"] == "video"


@pytest.mark.parametrize("lesson", [True, False], ids=["lesson", "template"])
def test_news_v26_the_end_card_block_predicate_needs_short_end_frozen(lesson):
    """`end_card_block` is the ONE predicate of the read-back, the on-screen allow-list and the narration variants: a
    stored code-owned end card counts only while `short_end` is frozen for the output's kind (`frozen_video_features`)
    — never on its own presence (a hand-edited row, or a list that does not read: today's video). Fix round
    2026-12-03: the freeze gate was unpinned (every "not frozen" fixture also lacked the block)."""
    block = post_copy.end_card(_V26_DAY, "live")
    if lesson:
        out = {"hook": "A calm plan.", "video_script": ["Saving adds up slowly."], "store_state": "live",
               "run_date": _V26_DAY.isoformat(), schemas.VIDEO_FEATURES_KEY: ["short_end"],
               schemas.END_CARD_KEY: dict(block)}
        other_kind = "data_card"                           # a template's feature: the lesson's list does not read
    else:
        out = _v26_output(("short_end",))
        other_kind = "hook_card"                           # a lesson's feature: the template's list does not read
    assert mrs.end_card_block(out, _V26_DAY) == block      # anti-vacuity: frozen, the stored block reads
    assert any(spoke for _, spoke, _ in mrs.narration_variants(out, _V26_DAY))     # ... and its store line is spoken
    for features in (None, [], ["push_in"], ["short_end", "bogus"], ["short_end", "short_end"],
                     [other_kind, "short_end"], "short_end", [["short_end"]]):
        row = {k: v for k, v in out.items() if k != schemas.VIDEO_FEATURES_KEY}
        if features is not None:
            row[schemas.VIDEO_FEATURES_KEY] = features
        assert row[schemas.END_CARD_KEY] == block
        assert mrs.end_card_block(row, _V26_DAY) is None, features
        assert not any(spoke for _, spoke, _ in mrs.narration_variants(row, _V26_DAY)), features


@pytest.mark.parametrize("lesson", [True, False], ids=["lesson", "template"])
@pytest.mark.parametrize("features", [(), ("push_in",)])
@pytest.mark.asyncio
async def test_news_v26_a_stored_end_card_without_short_end_frozen_allows_nothing(svc, lesson, features):
    """A run frozen WITHOUT short_end whose accepted output nevertheless carries the code-owned end card (a hand-edited
    row): its store line is no narration and its note and date are no on-screen strings — the freeze, never the
    block's presence, decides (fix round 2026-12-03)."""
    def add_end(o):
        o[schemas.END_CARD_KEY] = post_copy.end_card(_V26_DAY, "live")

    rid = await _v26_run(svc, features, lesson=lesson, tamper=add_end)
    out = _script_output(svc, rid)
    # anti-vacuity: the stored block is the code-owned one — only the freeze is missing
    assert mrs.end_card_block({**out, schemas.VIDEO_FEATURES_KEY: sorted({*features, "short_end"})},
                              _V26_DAY) is not None
    base = _say(out["hook"], *out["video_script"])
    with pytest.raises(mrs.MarketingRequestInvalid, match="closest narration"):
        await _register_voice(svc, rid, base + _say(_VOICE_LIVE))
    voice = await _register_voice(svc, rid, base)
    if lesson:
        drawn = [_CARD["title"], _CARD["body"], schemas.VIDEO_END_CARD_CTA, _DISCLAIMER_CARD]
    else:
        drawn = _v26_drawn(out, end="disclaimer", text_cards=True)
    with pytest.raises(mrs.MarketingRequestInvalid, match=_ALLOW_LIST_422):
        await _register_v26_video(svc, rid, voice, drawn + [post_copy.END_CARD_NOTE,
                                                            post_copy.end_card_date(_V26_DAY)])
    assert (await _register_v26_video(svc, rid, voice, drawn))["kind"] == "video"      # only the end card was wrong


@pytest.mark.parametrize("metadata, why", [
    ({"build_up": "yes"}, "bool"),
    ({"end_line": 1}, "bool"),
    ({"build_up_fallback": "too_wide"}, "one of"),
    ({"build_up_fallback": "no_fit"}, "build-up video only"),
])
def test_news_v26_the_video_timeline_metadata_is_typed(metadata, why):
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match=why):
        schemas.AssetRegisterRequest.model_validate(
            {"kind": "video", "ext": "mp4", "sha256": SHA, "bytes": 1,
             "metadata": {"onscreen_text": ["Caydex"], **metadata}})
    with pytest.raises(ValidationError, match="only a video"):
        schemas.AssetRegisterRequest.model_validate(
            {"kind": "audio", "ext": "m4a", "sha256": SHA, "bytes": 1,
             "metadata": {"build_up": True}})


@pytest.mark.parametrize("meta, expected", [
    ({"build_up": True, "build_up_fallback": None, "end_line": True,
      "onscreen_text": [post_copy.END_CARD_NOTE]}, ["build_up", "short_end"]),
    ({"build_up": True, "build_up_fallback": "missing_glyphs", "onscreen_text": [post_copy.END_CARD_NOTE]},
     ["short_end"]),                                      # plain frames are not a build-up (DESIGN_REVIEW_2 L8)
    ({"onscreen_text": ["Educational, impersonal information — not investment advice. Sep 17, 2026"]}, None),
    (None, ["build_up", "short_end"]),                    # no verified video: the frozen list, as before
])
def test_news_v26_the_video_features_note_names_what_the_verified_video_showed(meta, expected):
    out = {schemas.VIDEO_FEATURES_KEY: ["build_up", "short_end"]}
    asset = {"metadata": meta} if meta is not None else None
    assert mrs.video_features_note(out, template=True, run_id="r", video_asset=asset) == expected


@pytest.mark.parametrize("meta, expected", [
    ({"entrance_frames": 15, "sfx_events": 4}, ["entrance", "push_in", "sfx"]),
    ({"entrance_frames": 0, "sfx_events": 4}, ["push_in", "sfx"]),          # nothing of card 0 could move
    ({"entrance_frames": 15, "sfx_events": 0}, ["entrance", "push_in"]),     # no effect fitted
    ({"entrance_frames": 15, "sfx_events": 4, "effects_fallback": "push_in,entrance,sfx",
      "push_in": False, "push_in_fallback": "RenderFailed: x"}, None),      # the second render left all three out
    ({"entrance_frames": 15, "sfx_events": 4, "effects_fallback": "push_in,entrance,sfx"}, None),  # fallback alone
    ({"entrance_frames": 15, "sfx_events": 4, "push_in": False}, ["entrance", "sfx"]),  # the video never pushed in
    ({"entrance_frames": 15, "sfx_events": 4, "push_in": True}, ["entrance", "push_in", "sfx"]),
    ({"entrance_frames": 15, "sfx_events": 4, "effects_fallback": "sfx"}, ["entrance", "push_in"]),
    ({"entrance_frames": True, "sfx_events": "4"}, ["push_in"]),             # not counts: never named
    ({}, ["push_in"]),
    (None, ["entrance", "push_in", "sfx"]),                                  # no verified video: the frozen list
])
def test_the_video_features_note_names_an_entrance_and_sfx_only_when_the_video_drew_them(meta, expected):
    """Review 2026-12-05: the note explains a video to the measure step — an entrance or SFX that never reached the
    render (or that a fallback left out) is not credited with the video's views."""
    out = {schemas.VIDEO_FEATURES_KEY: ["entrance", "push_in", "sfx"]}
    asset = {"metadata": meta} if meta is not None else None
    assert mrs.video_features_note(out, template=True, run_id="r", video_asset=asset) == expected


def test_news_v26_the_build_up_block_predicate_is_the_one_every_reader_uses():
    out = _v26_output(("build_up",))
    assert mrs.build_up_block(out) == out[schemas.BUILD_UP_KEY]
    stripped = {k: v for k, v in out["opening_card"].items() if k != "list"}
    assert mrs.build_up_block(out, stripped) is None                      # a card that cannot show it
    assert mrs.build_up_block({**out, "series": "money_map"}) is None     # a series that never builds up
    assert mrs.build_up_block({**out, "authorship": "ai"}) is None
    assert mrs.build_up_block(None) is None and mrs.build_up_block({}) is None


# ══ news-v27 money map build-up (owner 2026-12-04: "revenue break down car, then show the revenue/gross profit/..., and
# then every $100 of revenue... so, 3 steps here"; "make the loss years as the new idea for profit year too") ═════════
# The ONE predicate (`build_up_block`) dispatches per series; a Money Map build-up video may draw its picture's three
# panels (`build_up_frame_strings`, never the footer) — only while it DECLARES its build-up, which the timeline fence
# holds to the narration it names.

_V27_CAPS = (*_V26_CAPS, "build_up_bars")


def _v27_output(make, features=("build_up", "short_end")):
    import test_marketing_news_templates as NT
    out = news_templates.compose(getattr(NT, make)(), run_date=_V26_DAY, store_state="live", allow_x_url=False)
    out["logos"] = [{"key": r["key"], "name": r["name"], "url": None, "sha256": None, "bytes": None, "width": None,
                     "height": None} for r in news_templates.logo_refs(out)]
    out["post_formats"] = {"tiktok": "video", "x": "text"}
    out["judge"] = {"mode": "enforce"}
    if features:
        out[schemas.VIDEO_FEATURES_KEY] = sorted(features)
    if "short_end" in features:
        out[schemas.END_CARD_KEY] = post_copy.end_card(_V26_DAY, "live")
    return out


async def _v27_run(svc, make="costco", features=("build_up", "short_end")):
    row, _ = await svc.claim_run(_V26_DAY, worker_version="v4", dry_run=True, now=NOW, claim_nonce=_n(),
                                 capabilities=_V27_CAPS)
    rid = row["id"]
    out = _v27_output(make, features)
    _, ours = await svc.insert_script({"run_id": rid, "status": "accepted", "source_ref": out["source_ref"],
                                       "template_id": "money_map", "generation_id": str(uuid.uuid4()),
                                       "output": out})
    assert ours
    return rid


@pytest.mark.parametrize("make", ["costco", "rivian"])
def test_news_v27_build_up_block_and_frames_for_a_money_map(make):
    out = _v27_output(make)
    block = out[schemas.BUILD_UP_KEY]
    assert mrs.build_up_block(out) == block
    assert mrs.build_up_block(out, image_spec=out["image_spec"]) == block
    frames = mrs.build_up_frame_strings(out)
    assert frames == template_onscreen.money_map_frame_strings(out["image_spec"], out["logos"], 3)
    assert frames and out["image_spec"]["footer"] not in frames
    # a picture the block cannot be drawn over: no block, no frames
    if make == "rivian":
        stripped = template_onscreen.pre_v23_image_spec(out["image_spec"])
        assert mrs.build_up_block(out, image_spec=stripped) is None
    bad = copy.deepcopy(out)
    bad[schemas.BUILD_UP_KEY]["rows"] = [1, 2]
    assert mrs.build_up_block(bad) is None and mrs.build_up_frame_strings(bad) is None
    assert mrs.build_up_frame_strings({**out, "logos": []}) is None              # the header logo unknown
    assert mrs.build_up_frame_strings({**out, "authorship": "llm"}) is None
    assert mrs.build_up_block({**out, "series": "earnings"}) is None
    for junk in (None, 7, "x", [], {}):
        assert mrs.build_up_block(junk) is None and mrs.build_up_frame_strings(junk) is None


def test_news_v27_a_13f_has_no_frame_strings_and_its_block_is_news_v26s():
    out = _v26_output(("build_up", "short_end"))
    assert mrs.build_up_block(out) == out[schemas.BUILD_UP_KEY]
    assert mrs.build_up_block(out, out["opening_card"], {"layout": "rows"}) == out[schemas.BUILD_UP_KEY]
    assert mrs.build_up_frame_strings(out) is None


def _v27_frames_drawn(out, *, extra=()):
    drawn = [*template_onscreen.opening_strings(out["opening_card"], out["logos"]),
             *mrs.build_up_frame_strings(out), *extra,
             post_copy.END_CARD_NOTE, post_copy.end_card_date(_V26_DAY), schemas.VIDEO_DOWNLOAD_CTA]
    return list(dict.fromkeys(drawn))


@pytest.mark.parametrize("make", ["costco", "rivian"])
@pytest.mark.asyncio
async def test_news_v27_a_money_map_build_up_video_registers_its_panels(svc, make):
    rid = await _v27_run(svc, make)
    out = _script_output(svc, rid)
    block = out[schemas.BUILD_UP_KEY]
    voice = await _register_voice(svc, rid, _say(block["hook"], *block["video_script"], _VOICE_LIVE))
    # what the worker's frames really draw: the panels AND the run's short footer (every frame draws it, like every
    # template video card — allowed for every template video, never granted by the frame strings themselves)
    assert out["image_footer"] == out["image_spec"]["footer"] not in mrs.build_up_frame_strings(out)
    drawn = _v27_frames_drawn(out, extra=(out["image_footer"],))
    # a card title that equals a panel label ("Revenue", "Net income" / "Net loss") is the frame's, never a text card
    titles = {c["title"] for c in out["cards"]}
    assert titles & set(mrs.build_up_frame_strings(out))
    asset = await _register_v26_video(svc, rid, voice, drawn, build_up=True, end_line=True)
    assert asset["kind"] == "video"


@pytest.mark.asyncio
async def test_news_v27_panel_strings_are_allowed_only_on_a_declared_build_up_video(svc):
    """A Money Map video that does NOT declare its build-up (today's narration, today's cards) drawing a panel string
    its cover and cards never hold: refused like any foreign string (422)."""
    rid = await _v27_run(svc, "costco")
    out = _script_output(svc, rid)
    voice = await _register_voice(svc, rid, _say(out["hook"], *out["video_script"], _VOICE_LIVE))
    cards = {c[k] for c in out["cards"] for k in ("title", "body")}
    opening = set(template_onscreen.opening_strings(out["opening_card"], out["logos"]))
    panel_only = [s for s in mrs.build_up_frame_strings(out) if s not in cards and s not in opening]
    assert panel_only                                    # e.g. a segment's own label and value
    today = list(dict.fromkeys([*opening, *[c[k] for c in out["cards"] for k in ("title", "body")],
                                post_copy.END_CARD_NOTE, post_copy.end_card_date(_V26_DAY),
                                schemas.VIDEO_DOWNLOAD_CTA]))
    assert (await _register_v26_video(svc, rid, voice, today, end_line=True))["kind"] == "video"
    with pytest.raises(mrs.MarketingRequestInvalid, match=_ALLOW_LIST_422):
        await _register_v26_video(svc, rid, voice, [*today, panel_only[0]], end_line=True)


@pytest.mark.asyncio
async def test_news_v27_without_the_frozen_feature_no_panel_string_is_allowed(svc):
    rid = await _v27_run(svc, "costco", features=("short_end",))
    out = _script_output(svc, rid)
    assert mrs.build_up_frame_strings(out) is not None        # the block is there; the feature is not frozen
    voice = await _register_voice(svc, rid, _say(out["hook"], *out["video_script"], _VOICE_LIVE))
    with pytest.raises(mrs.MarketingRequestInvalid):
        await _register_v26_video(svc, rid, voice, _v27_frames_drawn(out), build_up=True, end_line=True)


@pytest.mark.asyncio
async def test_news_v27_a_money_map_build_up_video_draws_no_text_card_and_declares_its_timeline(svc):
    rid = await _v27_run(svc, "rivian")
    out = _script_output(svc, rid)
    block = out[schemas.BUILD_UP_KEY]
    voice = await _register_voice(svc, rid, _say(block["hook"], *block["video_script"], _VOICE_LIVE))
    frames = set(mrs.build_up_frame_strings(out))
    body = next(c["body"] for c in out["cards"] if c["body"] not in frames)
    with pytest.raises(mrs.MarketingRequestInvalid, match="never the script's text cards"):
        await _register_v26_video(svc, rid, voice, _v27_frames_drawn(out, extra=[body]), build_up=True,
                                  end_line=True)
    # frames over a build-up narration that does not declare it: refused (its timeline would not follow its voice)
    with pytest.raises(mrs.MarketingRequestInvalid):
        await _register_v26_video(svc, rid, voice, _v27_frames_drawn(out), end_line=True)


# ══ 2026-12-06 — the ANIMATED Money Map (`mm_animated`, owner: "Yes, as recommended"; DESIGN §2.6, CONTRACT §4) ═════
# The ONE block predicate (`mm_anim_block`: a template Money Map, a LIVE store state, a block that re-checks); the two
# animated narrations (store line always last); the app scene's strings granted only on a video that DECLARES the
# animation drew; the `mm_anim*` declarations tied to the NARRATION, never to the stored feature alone (a v5 holder
# re-claiming a run a v6 worker froze renders today's video and declares nothing — it registers); the note credits
# only what was drawn; the teaching-line history read; the attempt markers on the claimed row.

from app.services.marketing import money_map_anim  # noqa: E402

_MM6_FEATURES = ("build_up", "mm_animated", "short_end")


def _mm6_output(make="costco", features=_MM6_FEATURES, *, teach=True, store_state="live"):
    import test_marketing_news_templates as NT
    out = news_templates.compose(getattr(NT, make)(), run_date=_V26_DAY, store_state=store_state, allow_x_url=False,
                                 mm_anim={"teach": teach, "avoid": []})
    out["logos"] = [{"key": r["key"], "name": r["name"], "url": None, "sha256": None, "bytes": None, "width": None,
                     "height": None} for r in news_templates.logo_refs(out)]
    out["post_formats"] = {"tiktok": "video", "x": "text"}
    out["judge"] = {"mode": "enforce"}
    if features:
        out[schemas.VIDEO_FEATURES_KEY] = sorted(features)
    if "short_end" in features:
        out[schemas.END_CARD_KEY] = post_copy.end_card(_V26_DAY, store_state)
    return out


async def _mm6_run(svc, make="costco", features=_MM6_FEATURES, **kw):
    row, _ = await svc.claim_run(_V26_DAY, worker_version="v6", dry_run=True, now=NOW, claim_nonce=_n(),
                                 capabilities=tuple(schemas.WORKER_CAPABILITIES))
    rid = row["id"]
    out = _mm6_output(make, features, **kw)
    _, ours = await svc.insert_script({"run_id": rid, "status": "accepted", "source_ref": out["source_ref"],
                                       "template_id": "money_map", "generation_id": str(uuid.uuid4()),
                                       "output": out})
    assert ours
    return rid


def _mm6_words(out, narration):
    """The spoken words of a narration: "teach" / "plain" (the animated variants, store line last), "build_up+end",
    "base+end"."""
    block = out[schemas.MM_ANIM_KEY]
    if narration in ("teach", "plain"):
        v = block["variants"][0 if narration == "teach" else -1]
        assert (v["teach"] is not None) is (narration == "teach")
        return _say(v["hook"], *v["video_script"], _VOICE_LIVE)
    if narration == "build_up+end":
        b = out[schemas.BUILD_UP_KEY]
        return _say(b["hook"], *b["video_script"], _VOICE_LIVE)
    return _say(out["hook"], *out["video_script"], _VOICE_LIVE)


def _mm6_drawn(out, kind):
    """What a video draws: "anim" — the frames, the footer and the app scene; "static" — the build-up frames only;
    "today" — today's opening and text cards."""
    if kind == "today":
        return list(dict.fromkeys([*template_onscreen.opening_strings(out["opening_card"], out["logos"]),
                                   *[c[k] for c in out["cards"] for k in ("title", "body")],
                                   post_copy.END_CARD_NOTE, post_copy.end_card_date(_V26_DAY),
                                   schemas.VIDEO_DOWNLOAD_CTA]))
    extra = [out["image_footer"]]
    if kind.startswith("anim"):
        extra += sorted(mrs.mm_anim_frame_strings(out))
    if kind == "anim+foreign":
        extra.append("$6.1B")                     # a sample-looking figure OUTSIDE APP_SAMPLE_VALUES
    return _v27_frames_drawn(out, extra=extra)


def test_mm_anim_block_is_the_one_predicate():
    out = _mm6_output()
    assert mrs.mm_anim_block(out) == out[schemas.MM_ANIM_KEY]
    assert mrs.mm_anim_variant(out, mrs.NARRATION_MM_ANIM_TEACH)["teach"] == "mm.teach.cos"
    assert mrs.mm_anim_variant(out, mrs.NARRATION_MM_ANIM)["teach"] is None
    assert mrs.mm_anim_variant(out, mrs.NARRATION_BUILD_UP) is None
    # a store state other than LIVE (the app line is an availability claim), another series, an LLM output, a
    # hand-edited block, no block: none
    for state in ("preorder", "prelaunch", None, "LIVE"):
        assert mrs.mm_anim_block({**out, "store_state": state}) is None
    assert mrs.mm_anim_block({**out, "series": "earnings"}) is None
    assert mrs.mm_anim_block({**out, "authorship": "ai"}) is None
    bad = copy.deepcopy(out)
    bad[schemas.MM_ANIM_KEY]["variants"][0]["teach"] = "mm.teach.op"
    assert mrs.mm_anim_block(bad) is None and mrs.mm_anim_frame_strings(bad) == frozenset()
    assert mrs.mm_anim_block({k: v for k, v in out.items() if k != schemas.MM_ANIM_KEY}) is None
    for junk in (None, 7, "x", [], {}):
        assert mrs.mm_anim_block(junk) is None and mrs.mm_anim_frame_strings(junk) == frozenset()
    # a plain-only block (Rivian: no teaching line fits) has no teaching variant
    rivian = _mm6_output("rivian")
    assert [v["teach"] for v in rivian[schemas.MM_ANIM_KEY]["variants"]] == [None]
    assert mrs.mm_anim_variant(rivian, mrs.NARRATION_MM_ANIM_TEACH) is None


def test_mm_anim_frame_strings_are_the_app_scene_badge_footer_and_year_line():
    out = _mm6_output()
    got = mrs.mm_anim_frame_strings(out)
    assert got == frozenset({*money_map_anim.APP_BEAT_TEXT, *money_map_anim.APP_SAMPLE_VALUES, "Not investment advice",
                             "Out of Every $100", out["image_spec"]["subtitle"]})
    assert out["image_spec"]["subtitle"] == "Fiscal 2025 · annual results"
    assert post_copy.IMAGE_FOOTER_HEAD == "Not investment advice"
    assert len(money_map_anim.APP_BEAT_TEXT) == 10 and len(money_map_anim.APP_SAMPLE_VALUES) == 6
    # never another series' badge
    others = {n for k, v in schemas.SERIES_BADGES.items() if k != "money_map" for n in v}
    assert not got & others
    # nothing of it is a money string of the record: the six sample figures are the only figures granted
    assert {s for s in got if s.startswith("$")} == set(money_map_anim.APP_SAMPLE_VALUES)


@pytest.mark.parametrize("make, features, state, expected", [
    ("costco", _MM6_FEATURES, "live", ["mm_anim_teach", "mm_anim"]),
    ("rivian", _MM6_FEATURES, "live", ["mm_anim"]),                      # no teaching line fits: the plain one only
    ("costco", ("build_up", "short_end"), "live", []),                  # not frozen: today's two only
    ("costco", ("mm_animated", "short_end"), "live", []),               # no build-up frozen: never animated
    ("costco", ("build_up", "mm_animated"), "live", []),                # no end card: no store line to lead into
    ("costco", _MM6_FEATURES, "preorder", []),                          # the app line only on a LIVE day
])
def test_the_animated_narrations_are_allowed_only_beside_their_conditions(make, features, state, expected):
    out = _mm6_output(make, features, store_state=state)
    got = mrs.narration_variants(out, _V26_DAY)
    anim = [(n, e) for n, e, _w in got if n in mrs.NARRATION_MM_ANIM_VARIANTS]
    assert [n for n, _e in anim] == expected
    assert all(e is True for _n, e in anim)                            # the store line always LAST, never without it
    for n, _e, words in got:
        if n in mrs.NARRATION_MM_ANIM_VARIANTS:
            v = mrs.mm_anim_variant(out, n)
            assert words == mrs.spoken_words(v["hook"]) + [w for line in v["video_script"]
                                                           for w in mrs.spoken_words(line)] + mrs.spoken_words(
                _VOICE_LIVE)
    # today's narrations stay allowed beside them (the worker's voice fallback)
    names = [n for n, _e, _w in got]
    assert names.count("base") == (2 if "short_end" in features and state != "prelaunch" else 1)
    if "build_up" in features and "short_end" in features:
        assert names.count("build_up") == 2


@pytest.mark.parametrize("narration, declared, drawn, ok", [
    ("teach", {"mm_anim": True, "mm_anim_teach": "mm.teach.cos"}, "anim", True),
    ("plain", {"mm_anim": True, "mm_anim_teach": None}, "anim", True),
    ("plain", {"mm_anim": True}, "anim", True),                                  # absent teach = null
    ("teach", {"mm_anim": True, "mm_anim_teach": "mm.teach.cos", "mm_anim_stats": {"frames": 990, "lufs": -14.0}},
     "anim", True),
    ("teach", {"mm_anim": True, "mm_anim_teach": None}, "anim", False),          # the teach it spoke, not declared
    ("plain", {"mm_anim": True, "mm_anim_teach": "mm.teach.cos"}, "anim", False),
    ("teach", {"mm_anim": True, "mm_anim_teach": "mm.teach.top"}, "anim", False),
    ("teach", {}, "static", False),                                               # an animated narration, silent
    ("build_up+end", {"mm_anim": True, "mm_anim_teach": None}, "anim", False),   # True over the static narration
    ("build_up+end", {"mm_anim": False, "mm_anim_fallback": "voice"}, "static", True),
    ("teach", {"mm_anim": False, "mm_anim_fallback": "render_failed"}, "static", True),   # static frames, anim voice
    ("plain", {"mm_anim": False, "mm_anim_fallback": "interrupted"}, "static", True),
    ("teach", {"mm_anim": False, "mm_anim_fallback": "timeout"}, "anim", False),  # the app scene on a fallback
    ("build_up+end", {}, "static", True),                                          # a v5 holder: today's build-up
    ("teach", {"mm_anim": True, "mm_anim_teach": "mm.teach.cos"}, "anim+foreign", False),   # "$6.1B": not a sample
])
@pytest.mark.asyncio
async def test_mm_anim_declarations_follow_the_narration(svc, narration, declared, drawn, ok):
    rid = await _mm6_run(svc)
    out = _script_output(svc, rid)
    voice = await _register_voice(svc, rid, _mm6_words(out, narration))
    meta = {"build_up": True, "end_line": True, **declared}
    if ok:
        asset = await _register_v26_video(svc, rid, voice, _mm6_drawn(out, drawn), **meta)
        assert asset["kind"] == "video"
    else:
        with pytest.raises(mrs.MarketingRequestInvalid):
            await _register_v26_video(svc, rid, voice, _mm6_drawn(out, drawn), **meta)


@pytest.mark.parametrize("narration", ["teach", "plain"])
@pytest.mark.asyncio
async def test_an_animated_narration_is_a_build_up_narration(svc, narration):
    """Its frames (animated or the static fallback) follow its lines: `build_up` must be declared over it."""
    rid = await _mm6_run(svc)
    out = _script_output(svc, rid)
    voice = await _register_voice(svc, rid, _mm6_words(out, narration))
    teach = out[schemas.MM_ANIM_KEY]["variants"][0 if narration == "teach" else -1]["teach"]
    with pytest.raises(mrs.MarketingRequestInvalid, match="declares build_up=False"):
        await _register_v26_video(svc, rid, voice, _mm6_drawn(out, "today"), end_line=True, mm_anim=True,
                                  mm_anim_teach=teach)


@pytest.mark.parametrize("drawn", ["anim_only_strings", "sample_value", "sample_label"])
@pytest.mark.asyncio
async def test_mm_anim_strings_allowed_only_on_a_declared_animation(svc, drawn):
    """Must-reject twins of the grant: the app scene's strings ("Sample data", a sample figure, the badge, the footer)
    on a video that does not declare `mm_anim` True — a static fallback, a v5 holder's video — are refused (422)."""
    rid = await _mm6_run(svc)
    out = _script_output(svc, rid)
    voice = await _register_voice(svc, rid, _mm6_words(out, "build_up+end"))
    static = _mm6_drawn(out, "static")
    extra = {"anim_only_strings": "Out of Every $100", "sample_value": "$6.0B", "sample_label": "Sample data"}[drawn]
    assert extra in mrs.mm_anim_frame_strings(out) and extra not in static
    assert (await _register_v26_video(svc, rid, voice, static, build_up=True, end_line=True))["kind"] == "video"
    for declared in ({}, {"mm_anim": False, "mm_anim_fallback": "voice"}):
        with pytest.raises(mrs.MarketingRequestInvalid, match=_ALLOW_LIST_422):
            await _register_v26_video(svc, rid, voice, [*static, extra], build_up=True, end_line=True, **declared)


@pytest.mark.parametrize("drop", ["label", "label_and_samples"])
@pytest.mark.asyncio
async def test_mm_anim_sample_figures_need_their_sample_data_label(svc, drop):
    """Fix pass 2026-12-06: the six sample figures are granted only BESIDE "Sample data" (licence §1: a screenshot's
    figures are SAMPLE values, labelled). A declaration with a sample figure and without the label is a 422 — also for
    "$1.2B", a sample literal that can equal a record figure; one that draws neither registers (the figures are not
    required, the pairing is)."""
    rid = await _mm6_run(svc)
    out = _script_output(svc, rid)
    voice = await _register_voice(svc, rid, _mm6_words(out, "teach"))
    anim = _mm6_drawn(out, "anim")
    assert money_map_anim.APP_SAMPLE_LABEL == "Sample data" and "Sample data" in anim
    if drop == "label":
        for kept in (anim, [s for s in anim if s not in money_map_anim.APP_SAMPLE_VALUES or s == "$1.2B"]):
            drawn = [s for s in kept if s != "Sample data"]
            assert any(s in money_map_anim.APP_SAMPLE_VALUES for s in drawn)
            with pytest.raises(mrs.MarketingRequestInvalid, match="without their 'Sample data' label"):
                await _register_v26_video(svc, rid, voice, drawn, build_up=True, end_line=True, mm_anim=True,
                                          mm_anim_teach="mm.teach.cos")
    else:
        drawn = [s for s in anim if s != "Sample data" and s not in money_map_anim.APP_SAMPLE_VALUES]
        asset = await _register_v26_video(svc, rid, voice, drawn, build_up=True, end_line=True, mm_anim=True,
                                          mm_anim_teach="mm.teach.cos")
        assert asset["kind"] == "video"


@pytest.mark.asyncio
async def test_mm_anim_keys_without_the_frozen_feature_are_refused(svc):
    """The block is stored but mm_animated is NOT frozen (a v5 holder at write time): no animated narration registers,
    and ANY `mm_anim*` declaration is a 422 — as is the app scene; today's build-up registers."""
    rid = await _mm6_run(svc, features=("build_up", "short_end"))
    out = _script_output(svc, rid)
    with pytest.raises(mrs.MarketingRequestInvalid):
        await _register_voice(svc, rid, _mm6_words(out, "teach"))
    voice = await _register_voice(svc, rid, _mm6_words(out, "build_up+end"))
    for declared in ({"mm_anim": False, "mm_anim_fallback": "voice"}, {"mm_anim": True}):
        with pytest.raises(mrs.MarketingRequestInvalid, match="mm_animated is not frozen"):
            await _register_v26_video(svc, rid, voice, _mm6_drawn(out, "static"), build_up=True, end_line=True,
                                      **declared)
    with pytest.raises(mrs.MarketingRequestInvalid):
        await _register_v26_video(svc, rid, voice, _mm6_drawn(out, "anim"), build_up=True, end_line=True,
                                  mm_anim=True)
    assert (await _register_v26_video(svc, rid, voice, _mm6_drawn(out, "static"), build_up=True,
                                      end_line=True))["kind"] == "video"


@pytest.mark.asyncio
async def test_mm_anim_keys_on_another_series_are_refused(svc):
    rid = await _v26_run(svc, ("build_up", "short_end"))
    out = _script_output(svc, rid)
    block = out[schemas.BUILD_UP_KEY]
    voice = await _register_voice(svc, rid, _say(block["hook"], *block["video_script"], _VOICE_LIVE))
    drawn = list(dict.fromkeys([*template_onscreen.opening_strings(out["opening_card"], out["logos"]),
                                post_copy.END_CARD_NOTE, post_copy.end_card_date(_V26_DAY),
                                schemas.VIDEO_DOWNLOAD_CTA]))
    with pytest.raises(mrs.MarketingRequestInvalid, match="mm_animated is not frozen"):
        await _register_v26_video(svc, rid, voice, drawn, build_up=True, end_line=True, mm_anim=True)
    with pytest.raises(mrs.MarketingRequestInvalid, match=_ALLOW_LIST_422):
        await _register_v26_video(svc, rid, voice, [*drawn, "Sample data"], build_up=True, end_line=True)


@pytest.mark.asyncio
async def test_a_v5_holder_reclaiming_an_mm_animated_run_registers_todays_video(svc):
    """CONTRACT finding C1: the stored set holds mm_animated, the read-back was stripped for a video_v5 holder, which
    voices today's build-up and declares no `mm_anim*` key — 201, never a 422 on the stored feature alone."""
    rid = await _mm6_run(svc)
    out = _script_output(svc, rid)
    assert "mm_animated" in mrs.frozen_video_features(out, template=True)
    voice = await _register_voice(svc, rid, _mm6_words(out, "build_up+end"))
    asset = await _register_v26_video(svc, rid, voice, _mm6_drawn(out, "static"), build_up=True, end_line=True)
    assert asset["kind"] == "video" and "mm_anim" not in asset["metadata"]


@pytest.mark.asyncio
async def test_a_readback_error_drop_registers_todays_video(svc):
    """A Money Map read-back that sent no image_spec dropped build_up and mm_animated (ERROR): the worker renders today's
    video over today's narration, declaring nothing of either — 201."""
    rid = await _mm6_run(svc)
    out = _script_output(svc, rid)
    voice = await _register_voice(svc, rid, _mm6_words(out, "base+end"))
    asset = await _register_v26_video(svc, rid, voice, _mm6_drawn(out, "today"), end_line=True)
    assert asset["kind"] == "video"


@pytest.mark.asyncio
async def test_an_animated_narration_with_no_declaration_is_refused(svc):
    rid = await _mm6_run(svc)
    out = _script_output(svc, rid)
    voice = await _register_voice(svc, rid, _mm6_words(out, "plain"))
    with pytest.raises(mrs.MarketingRequestInvalid, match="declares no metadata.mm_anim"):
        await _register_v26_video(svc, rid, voice, _mm6_drawn(out, "static"), build_up=True, end_line=True)


@pytest.mark.parametrize("meta, named", [
    ({"mm_anim": True, "build_up": True}, True),
    ({"mm_anim": False, "mm_anim_fallback": "render_failed", "build_up": True}, False),
    ({"mm_anim": False, "mm_anim_fallback": "voice", "build_up": True}, False),
    ({"build_up": True}, False),                                # a v5 holder's video: no key, never credited
    ({"mm_anim": "yes", "build_up": True}, False),
    (None, False),                                              # no verified video: never claimed
])
def test_video_features_note_names_mm_animated_only_when_drawn(meta, named, caplog):
    import logging

    out = {schemas.VIDEO_FEATURES_KEY: ["build_up", "mm_animated"]}
    asset = {"metadata": meta} if meta is not None else None
    with caplog.at_level(logging.INFO, logger=mrs.logger.name):
        got = mrs.video_features_note(out, template=True, run_id="r-note", video_asset=asset)
    assert ("mm_animated" in (got or [])) is named
    if meta is not None:
        assert "build_up" in got
    if not named:
        assert any("mm_animated was frozen" in r.getMessage() and "r-note" in r.getMessage() for r in caplog.records)


# ── the teaching-line history (`mm_anim_spoken_teach`) ──────────────────────────────────────────────────────────────

_HIST_DAY = date(2026, 12, 10)


def _hist(svc, back: int, teach, *, lane="main", replacement=0, ready=True, named=True, kind="video",
          other_run=False, template="money_map", status="accepted", with_meta=True) -> str:
    day = (_HIST_DAY - timedelta(days=back)).isoformat()
    rid, aid = str(uuid.uuid4()), str(uuid.uuid4())
    script = {"run_id": rid, "run_date": day, "status": status, "template_id": template,
              "source_ref": f"news:{template}:{rid[:6]}:2025", "lane": lane, "replacement": replacement}
    run = {"id": rid, "run_date": day, "lane": lane, "replacement": replacement, "status": "done",
           "metadata": {"video_asset_id": aid} if named else {}}
    meta = ({"mm_anim": True, "mm_anim_teach": teach} if teach is not None else {"build_up": True}) if with_meta else {}
    asset = {"id": aid, "run_id": str(uuid.uuid4()) if other_run else rid, "kind": kind,
             "status": "ready" if ready else "pending_upload", "storage_path": f"x/{aid}", "metadata": meta}
    svc.fake.tables[mrs.SCRIPTS].rows.append(script)
    svc.fake.tables[mrs.RUNS].rows.append(run)
    svc.fake.tables[mrs.ASSETS].rows.append(asset)
    return rid


@pytest.mark.asyncio
async def test_mm_anim_history_reads_last_three_ready_videos(svc):
    _hist(svc, 1, "mm.teach.top", lane="spotlight")              # the morning post of day −1
    _hist(svc, 1, "mm.teach.op", lane="main")                    # the main lane's, later that day: newest
    _hist(svc, 1, "mm.teach.cos", lane="main", replacement=1)    # its replacement, later still: NEWEST
    assert await svc.mm_anim_spoken_teach(_HIST_DAY) == ["mm.teach.cos", "mm.teach.op", "mm.teach.top"]


@pytest.mark.asyncio
async def test_mm_anim_history_skips_what_is_not_a_named_ready_video_of_that_run(svc):
    _hist(svc, 0, "mm.teach.net")                                # today, but the run being built: excluded
    cur = svc.fake.tables[mrs.SCRIPTS].rows[-1]["run_id"]
    _hist(svc, 1, "mm.teach.cos", ready=False)                   # its upload never finished: not a post
    _hist(svc, 2, "mm.teach.cos", named=False)                   # no `rendered` checkpoint: not a post
    _hist(svc, 3, "mm.teach.cos", other_run=True)                # a pointer at another run's video
    _hist(svc, 4, "mm.teach.cos", kind="audio")                  # a pointer at an audio asset
    _hist(svc, 5, "mm.teach.cos", template="earnings")           # another series
    _hist(svc, 6, "mm.teach.cos", status="rejected")             # not an accepted script
    _hist(svc, 7, None)                                          # a static video: COUNTED, speaks nothing
    _hist(svc, 8, "mm.teach.parts")
    _hist(svc, 9, "not.a.teach.id")                              # a malformed declaration: counted, speaks nothing
    _hist(svc, 10, "mm.teach.fy")                                # the fourth post: never read
    _hist(svc, 46, "mm.teach.top")                               # outside the 45-day window
    assert await svc.mm_anim_spoken_teach(_HIST_DAY, exclude_run_id=cur) == ["mm.teach.parts"]


@pytest.mark.asyncio
async def test_mm_anim_history_walks_past_a_chunk_without_videos(svc):
    for back in range(1, 1 + mrs.MarketingRunService._MM_TEACH_CHUNK + 2):
        _hist(svc, back, "mm.teach.cos", named=False)            # 14 runs that rendered nothing
    _hist(svc, 20, "mm.teach.top")
    _hist(svc, 30, "mm.teach.op")
    _hist(svc, 45, "mm.teach.net")                               # the window's first day is IN
    assert await svc.mm_anim_spoken_teach(_HIST_DAY) == ["mm.teach.top", "mm.teach.op", "mm.teach.net"]
    assert await svc.mm_anim_spoken_teach(_HIST_DAY - timedelta(days=60)) == []


async def _mm6_history_video(svc, narration, declared, drawn):
    """A Money Map run of _V26_DAY with a REGISTERED video (through the server's own fences) over the given narration,
    named by the run's `rendered` checkpoint and ready — what `mm_anim_spoken_teach` reads the day after."""
    rid = await _mm6_run(svc)
    out = _script_output(svc, rid)
    voice = await _register_voice(svc, rid, _mm6_words(out, narration))
    asset = await _register_v26_video(svc, rid, voice, _mm6_drawn(out, drawn), build_up=True, end_line=True,
                                      **declared)
    next(r for r in svc.fake.tables[mrs.RUNS].rows if str(r["id"]) == str(rid)).setdefault(
        "metadata", {})["video_asset_id"] = asset["id"]
    next(a for a in svc.fake.tables[mrs.ASSETS].rows if a["id"] == asset["id"])["status"] = "ready"
    # the fake's insert_script stores no run_date (the real table's is the run's, via the claim)
    next(r for r in svc.fake.tables[mrs.SCRIPTS].rows if r["run_id"] == rid)["run_date"] = _V26_DAY.isoformat()
    return rid, out, voice


@pytest.mark.parametrize("narration, declared, drawn, expected", [
    ("teach", {"mm_anim": True, "mm_anim_teach": "mm.teach.cos"}, "anim", ["mm.teach.cos"]),     # the control
    ("teach", {"mm_anim": False, "mm_anim_fallback": "render_failed"}, "static", ["mm.teach.cos"]),
    ("teach", {"mm_anim": False, "mm_anim_fallback": "timeout"}, "static", ["mm.teach.cos"]),
    ("teach", {"mm_anim": False, "mm_anim_fallback": "interrupted"}, "static", ["mm.teach.cos"]),
    ("plain", {"mm_anim": False, "mm_anim_fallback": "render_failed"}, "static", []),
    ("plain", {"mm_anim": True, "mm_anim_teach": None}, "anim", []),
    ("build_up+end", {"mm_anim": False, "mm_anim_fallback": "voice"}, "static", []),
])
@pytest.mark.asyncio
async def test_mm_anim_history_counts_what_a_fallback_video_spoke(svc, narration, declared, drawn, expected):
    """Fix pass 2026-12-06 (SPEC §8: a teaching line SPOKEN in the last three posts is skipped): a render fallback
    draws the static frames over the animated narration — teaching line included — and cannot declare
    `mm_anim_teach`; the history reads what its narration spoke, never what was drawn."""
    await _mm6_history_video(svc, narration, declared, drawn)
    assert await svc.mm_anim_spoken_teach(_V26_DAY + timedelta(days=1)) == expected


@pytest.mark.parametrize("breakage", ["no_voice_id", "voice_not_ready", "voice_of_another_run", "no_script_output",
                                      "foreign_words"])
@pytest.mark.asyncio
async def test_mm_anim_history_raises_when_a_fallback_narration_does_not_resolve(svc, breakage):
    """A fallback video whose narration cannot be read back RAISES (the builder then speaks no teaching line today),
    never "spoke none" — that would allow a repeat."""
    rid, _out, voice = await _mm6_history_video(svc, "teach", {"mm_anim": False, "mm_anim_fallback": "refused"},
                                                "static")
    video = next(a for a in svc.fake.tables[mrs.ASSETS].rows if a.get("kind") == "video" and a["run_id"] == rid)
    vrow = next(a for a in svc.fake.tables[mrs.ASSETS].rows if a["id"] == voice["id"])
    if breakage == "no_voice_id":
        video["metadata"].pop("voice_asset_id")
    elif breakage == "voice_not_ready":
        vrow["status"] = "pending_upload"
    elif breakage == "voice_of_another_run":
        vrow["run_id"] = str(uuid.uuid4())
    elif breakage == "no_script_output":
        next(r for r in svc.fake.tables[mrs.SCRIPTS].rows if r["run_id"] == rid)["output"] = None
    else:
        vrow["metadata"] = {"words": _timed(_say("Something", "else", "entirely."))}
    with pytest.raises(mrs.MarketingRunError, match="mm_anim_spoken_teach"):
        await svc.mm_anim_spoken_teach(_V26_DAY + timedelta(days=1))


@pytest.mark.asyncio
async def test_mm_anim_history_never_resolves_a_fallback_past_the_third_post(svc):
    """Review of the fix pass (2026-12-06): only the videos the walk COUNTS are resolved — an older fallback in the
    same chunk whose narration cannot be read (here: no voice id) is past the third post and never costs today's
    teaching line."""
    _hist(svc, 1, "mm.teach.top")
    _hist(svc, 2, "mm.teach.op")
    _hist(svc, 3, "mm.teach.net")
    old = _hist(svc, 4, None)
    video = next(a for a in svc.fake.tables[mrs.ASSETS].rows if a["run_id"] == old)
    video["metadata"] = {"mm_anim": False, "mm_anim_fallback": "refused", "build_up": True}   # unresolvable
    assert await svc.mm_anim_spoken_teach(_HIST_DAY) == ["mm.teach.top", "mm.teach.op", "mm.teach.net"]
    # the control: the same fallback INSIDE the three still raises (never "spoke none")
    with pytest.raises(mrs.MarketingRunError, match="names no voice asset"):
        await svc.mm_anim_spoken_teach(_HIST_DAY - timedelta(days=2))


@pytest.mark.asyncio
async def test_mm_anim_history_raises_on_a_failed_or_truncated_read(svc, monkeypatch):
    _hist(svc, 1, "mm.teach.cos")
    bound = (money_map_anim.TEACH_HISTORY_DAYS + 1) * schemas.RUNS_PER_DAY_MAX
    for i in range(bound + 1):
        svc.fake.tables[mrs.SCRIPTS].rows.append({"run_id": str(uuid.uuid4()), "run_date": "2026-12-01",
                                                  "status": "accepted", "template_id": "money_map"})
    with pytest.raises(mrs.MarketingRunError, match="more than"):
        await svc.mm_anim_spoken_teach(_HIST_DAY)

    async def boom(*_a, **_k):
        raise RuntimeError("socket closed")

    monkeypatch.setattr(mrs, "sb_exec", boom)
    with pytest.raises(mrs.MarketingRunError, match="mm_anim_spoken_teach.scripts failed"):
        await svc.mm_anim_spoken_teach(_HIST_DAY)


@pytest.mark.asyncio
async def test_mm_anim_history_refuses_a_script_without_a_run_id(svc):
    svc.fake.tables[mrs.SCRIPTS].rows.append({"run_id": None, "run_date": "2026-12-08", "status": "accepted",
                                              "template_id": "money_map"})
    with pytest.raises(mrs.MarketingRunError, match="no run_id"):
        await svc.mm_anim_spoken_teach(_HIST_DAY)


@pytest.mark.asyncio
async def test_the_listing_carries_the_attempt_markers(svc):
    """The worker's two attempt markers (`mm_anim_voice_try` / `mm_anim_render_try`, PATCHed before the animated voice
    ladder / the animation) are NOT server-owned: a worker PATCH writes them, and a RE-CLAIM hands them back on the
    claimed row's metadata (RunClaimResponse.run.metadata) — where the next attempt reads them and goes straight to
    today's path."""
    assert schemas.RUN_META_MM_ANIM_VOICE_TRY not in schemas.SERVER_OWNED_RUN_METADATA
    assert schemas.RUN_META_MM_ANIM_RENDER_TRY not in schemas.SERVER_OWNED_RUN_METADATA
    day = date(2026, 9, 17)
    row, _ = await svc.claim_run(day, worker_version="v6", dry_run=True, now=NOW, claim_nonce=_n(),
                                 capabilities=tuple(schemas.WORKER_CAPABILITIES))
    rid = row["id"]
    await svc.update_run(rid, metadata={schemas.RUN_META_MM_ANIM_VOICE_TRY: 1}, worker=True, claim=_holder(svc, rid))
    await svc.update_run(rid, metadata={schemas.RUN_META_MM_ANIM_RENDER_TRY: 1}, worker=True, claim=_holder(svc, rid))
    await svc.update_run(rid, status="failed", last_error="killed", finished=True)
    re, reason = await svc.claim_run(day, worker_version="v6", dry_run=True, now=NOW, claim_nonce=_n(),
                                     capabilities=tuple(schemas.WORKER_CAPABILITIES))
    assert reason == CLAIMED and re["attempts"] == 2
    assert re["metadata"][schemas.RUN_META_MM_ANIM_VOICE_TRY] == 1
    assert re["metadata"][schemas.RUN_META_MM_ANIM_RENDER_TRY] == 1
    claimed = schemas.RunClaimResponse.model_validate({"claimed": True, "reason": reason, "run": re})
    assert claimed.run.metadata[schemas.RUN_META_MM_ANIM_VOICE_TRY] == 1
