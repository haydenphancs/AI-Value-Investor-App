"""The AI report's Congress block below Pro (owner 2026-12-21, "Gate it like Holders").

Owner decision: "Free accounts get the report's Congress block withheld, with a 'Pro' lock note
in the report and in report chat. Paid plans unchanged." A report's Hidden Market Signals card
carried every congressional disclosure (member name, role, date, STOCK Act range) to every plan,
free on a cache hit. `report_congress_gate.gate_report_congress` now runs on the way OUT of
every exit that hands a stored report to a user, per request, on the caller's current plan,
after every cache:

  * `GET /stocks/{ticker}/report` — the legacy hit, the close-aligned cache hit, both joins of
    the per-user single-flight and the leader's fresh generation (`ticker_report._for_caller`);
  * `GET /stocks/{ticker}/report/cached` — the same two free hits, through the same gate;
  * `GET /research/reports/{id}/ticker-report`;
  * `GET /research/reports/{id}/pdf` — a locked plan gets a PDF rendered on request from the
    gated report: never the stored file (rendered once, from the full report), never stored;
  * the report chat's grounding (`chat_context_resolver`), on the tier `chat_service` passes.

Pinned here: the wire contract (locked → `congress` / `congress_unavailable` None, the lock pair,
`insight` "" when the stored block had rows); copy-on-read (no input, cache entry, future or row
is ever changed: a Free read never strips the next Pro read); every exit for a locked and a paid
plan; an AST guard over every return; and in-memory mutants (a gate that returns its input, an
exit that skips it, a gate that mutates) that each fail a check here. Nothing on disk is broken.

Also pinned (owner 2026-12-21):
  * OLD APPS, "Hide card on old versions (Recommended)": both report doors gate with
    `for_app=True`, so a plan without Congress on an app before
    `REPORT_CONGRESS_LOCK_MIN_APP_VERSION` (1.06) gets `hidden_market_signals: null`, which every
    shipped version (1.0 to 1.05) decodes as nil and hides, instead of a lock it would print as
    "No congressional trades". Paid plans, 1.06 and later, and a missing or unreadable
    `X-App-Version` are unchanged; the PDF and the report chat never read a version.
  * The CACHED READ (`GET /stocks/{ticker}/report/cached`, the app's re-read after a plan
    change): the two free cache paths alone (`ticker_report._free_report`, shared with the report
    door), gated and shaped like every other return, else 404 REPORT_NOT_FOUND; never a charge, a
    generation, a join or a write. A PATH, not a flag on the billable route: a server that
    predates it answers 404, where an unknown query parameter would be ignored and bill.
  * A gate error is never billable: both routes gate a free hit OUTSIDE any `try`, so it is a
    loud 500 — never "a cache check failed" falling through to the next path and the charge.
  * The PDF of a plan without Congress needs a COMPLETED report, never the stored file: its
    plan check runs before `pdf_status` / `pdf_path` are read; its failures carry the PDF's own
    `research._PDF_UNAVAILABLE_MESSAGE`.

Inline fakes only: no network, Supabase, FMP, Gemini or WeasyPrint.
Run: cd backend && ./venv/bin/python -m pytest tests/test_report_congress_gate.py -q
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import copy
import inspect
import json
import logging
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest
from fastapi.responses import JSONResponse, Response
from fastapi.testclient import TestClient

import app.api.v1.endpoints.research as research_ep
import app.api.v1.endpoints.ticker_report as tr
import app.core.client_app_version as cav
import app.services.chat_context_resolver as ccr
import app.services.pdf_report_service as pdf
import app.services.report_congress_gate as gate_mod
import app.services.ticker_report_cache as trc
from app.api.error_response import ErrorCode, make_error_response
from app.config import settings
from app.core.client_app_version import (
    REPORT_CONGRESS_LOCK_MIN_APP_VERSION,
    capture_client_app_version,
    client_is_older_than,
    parse_app_version,
)
from app.core.security import rate_limiter
from app.database import get_supabase
from app.dependencies import (
    ReportRateLimit,
    get_current_user,
    get_current_user_id,
    get_current_user_or_guest,
)
from app.main import app
from app.schemas.ticker_report import HiddenMarketSignalsResponse
from app.services.chat_service import ChatService
from app.services.report_congress_gate import (
    CONGRESS_LOCKED_LINE,
    HMS_KEY,
    LOCK_KEYS,
    congress_had_rows,
    gate_report_congress,
    is_congress_locked,
)

_BACKEND = Path(__file__).resolve().parents[1]
_IOS_REPORT_DTOS = _BACKEND.parent / "frontend" / "ios" / "ios" / "Models" / "TickerReportResponse.swift"
_TICKER_REPORT_SRC = _BACKEND / "app" / "api" / "v1" / "endpoints" / "ticker_report.py"
_RESEARCH_SRC = _BACKEND / "app" / "api" / "v1" / "endpoints" / "research.py"
_RESOLVER_SRC = _BACKEND / "app" / "services" / "chat_context_resolver.py"
_CHAT_SERVICE_SRC = _BACKEND / "app" / "services" / "chat_service.py"
_CHAT_EP_SRC = _BACKEND / "app" / "api" / "v1" / "endpoints" / "chat.py"
_PDF_TEMPLATE = _BACKEND / "app" / "templates" / "pdf" / "report.html"

# The same plan table as the Tracking and Holders gates (tests/test_tracking_congress_gate.py).
_LOCKED_TIERS = ["free", "FREE", None, "", "   ", "gold", "max", "pro_plus", 1]
_PAID_TIERS = ["pro", "premium", " PRO ", "Premium"]

# Distinctive, so "absent from the body" cannot pass on a substring of something else.
_MEMBERS = ("Quill Featherstone", "Orla Brightwater")
_ROLES = ("Representative (ZZ-99)", "Senator (QQ)")
_RANGE = "$250,001 - $500,000"
_CONGRESS_INSIGHT = "SIGNALMARK members of Congress were net buyers while short sellers sat still."
_SHORT_INSIGHT = "SHORTMARK short sellers hold a low share of the float."
_LEAK_MARKERS = (*_MEMBERS, *_ROLES, _RANGE, "SIGNALMARK")

_TICKER, _PERSONA = "ZQX", "warren_buffett"
_UID = "u-gate-1"


def _congress(rows: bool = True) -> Dict[str, Any]:
    if not rows:
        return {"num_buyers": 0, "num_sellers": 0, "total_buys_in_millions": 0.0,
                "total_sells_in_millions": 0.0, "net_direction": "balanced",
                "period": "Last 12 Months", "trades": []}
    return {
        "num_buyers": 1, "num_sellers": 1,
        "total_buys_in_millions": 0.375, "total_sells_in_millions": 0.008,
        "net_direction": "buy", "period": "Last 12 Months",
        "trades": [
            {"name": _MEMBERS[0], "role": _ROLES[0], "date": "2026-11-02",
             "change_in_millions": 0.375, "amount_range": _RANGE,
             "amount_range_max_millions": 0.5, "owner": "Spouse",
             "transaction_type": "Purchase", "price_at_transaction": 0.0,
             "disclosure_date": "2026-11-20"},
            {"name": _MEMBERS[1], "role": _ROLES[1], "date": "2026-10-15",
             "change_in_millions": -0.008, "amount_range": "$1,001 - $15,000",
             "amount_range_max_millions": 0.015, "owner": "Self",
             "transaction_type": "Sale", "price_at_transaction": 0.0,
             "disclosure_date": None},
        ],
    }


def _short() -> Dict[str, Any]:
    return {"percent_of_float": 2.1, "days_to_cover": 1.4, "shares_short": 1_200_000.0,
            "change_3m": -3.0, "settlement_date": "2026-11-28", "history": []}


def _hms(rows: bool = True, *, unavailable: Optional[bool] = None,
         insight: Optional[str] = None) -> Dict[str, Any]:
    return {
        "congress": _congress(rows),
        "short_interest": _short(),
        "insight": insight if insight is not None else (
            _CONGRESS_INSIGHT if rows else _SHORT_INSIGHT),
        "congress_unavailable": unavailable,
    }


def _report(hms: Any = "default", **extra) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "symbol": _TICKER, "company_name": "Zeta Quux Corp", "agent": "buffett",
        "quality_score": 71.0, "executive_summary_text": "Steady compounder.",
        "macro_data": {"headline": "Rates matter", "risk_factors": []},
    }
    if hms != "absent":
        out[HMS_KEY] = _hms() if hms == "default" else hms
    out.update(extra)
    return out


def _locked_hms(insight: str = "") -> Dict[str, Any]:
    return {"short_interest": _short(), "insight": insight, "congress": None,
            "congress_unavailable": None, "congress_locked": True,
            "congress_tier_required": "pro"}


def _assert_locked(body: Any, *, insight: str = "") -> None:
    """A locked caller's report: the contract, and no Congress figure or name anywhere."""
    assert isinstance(body, dict), type(body)
    assert body[HMS_KEY] == _locked_hms(insight), body[HMS_KEY]
    text = json.dumps(body)
    for marker in _LEAK_MARKERS:
        assert marker not in text, marker


def _assert_full(body: Any) -> None:
    """A paid caller's report: the stored block, untouched."""
    assert isinstance(body, dict), type(body)
    hms = body.get(HMS_KEY)
    assert isinstance(hms, dict), hms
    congress = hms.get("congress")
    assert isinstance(congress, dict) and congress.get("trades"), hms
    assert congress["trades"][0]["name"] == _MEMBERS[0]
    assert hms["insight"] == _CONGRESS_INSIGHT
    assert not any(k in hms for k in LOCK_KEYS), hms


# ── the gate ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("tier", _PAID_TIERS)
def test_a_paid_plan_gets_the_report_object_itself(tier):
    report = _report()
    before = copy.deepcopy(report)
    assert gate_report_congress(report, tier, user_id=_UID) is report
    assert report == before


def _check_locked_contract(gate: Callable[..., Any], tier: Any) -> None:
    report = _report(_hms(unavailable=True))
    out = gate(report, tier, user_id=_UID)
    assert out is not report and out[HMS_KEY] is not report[HMS_KEY]
    _assert_locked(out)
    # A SHALLOW copy: every other section is the stored object, untouched.
    assert set(out) == set(report)
    for key in report:
        if key != HMS_KEY:
            assert out[key] is report[key], key


@pytest.mark.parametrize("tier", _LOCKED_TIERS)
def test_a_locked_plan_gets_the_contract(tier):
    _check_locked_contract(gate_report_congress, tier)


def _check_input_unchanged(gate: Callable[..., Any], tier: Any) -> None:
    report = _report(_hms(unavailable=True), extra_section={"nested": {"deep": [1, {"x": 2}]}})
    before = copy.deepcopy(report)
    ids = (id(report[HMS_KEY]), id(report[HMS_KEY]["congress"]),
           id(report[HMS_KEY]["congress"]["trades"]), id(report[HMS_KEY]["short_interest"]))
    gate(report, tier, user_id=_UID)
    assert report == before
    assert ids == (id(report[HMS_KEY]), id(report[HMS_KEY]["congress"]),
                   id(report[HMS_KEY]["congress"]["trades"]),
                   id(report[HMS_KEY]["short_interest"]))


@pytest.mark.parametrize("tier", [*_LOCKED_TIERS, *_PAID_TIERS])
def test_the_input_is_never_changed(tier):
    _check_input_unchanged(gate_report_congress, tier)


@pytest.mark.parametrize("congress, cleared", [
    (_congress(True), True),                       # buyers, sellers and trades
    ({"num_buyers": 2}, True),                     # a count alone fed the insight
    ({"num_sellers": 1, "trades": []}, True),
    ({"trades": [{"name": "x"}]}, True),           # trades without counts: fail closed
    ({"num_buyers": "0"}, True),                   # unreadable counts: fail closed
    ({"num_sellers": float("nan")}, True),
    (["not", "a", "dict"], True),                  # a truthy non-dict: fail closed
    ("junk", True),
    (_congress(False), False),                     # zero counts, no trades: no rows
    ({}, False),
    (None, False),
    ([], False),
    ("", False),
])
def test_the_insight_is_withheld_only_when_the_block_had_rows(congress, cleared):
    hms = {"congress": congress, "short_interest": _short(), "insight": _SHORT_INSIGHT}
    out = gate_report_congress(_report(hms), "free", user_id=_UID)
    assert out[HMS_KEY]["insight"] == ("" if cleared else _SHORT_INSIGHT)
    assert congress_had_rows(congress) is cleared
    assert out[HMS_KEY]["congress"] is None and out[HMS_KEY]["congress_locked"] is True


def test_a_block_without_rows_keeps_its_short_selling_insight():
    out = gate_report_congress(_report(_hms(rows=False)), "free", user_id=_UID)
    _assert_locked(out, insight=_SHORT_INSIGHT)


def test_a_block_with_no_insight_key_gets_one_only_when_it_had_rows():
    rows = {"congress": _congress(True), "short_interest": _short()}
    quiet = {"congress": None, "short_interest": _short()}
    assert gate_report_congress(_report(rows), None)[HMS_KEY]["insight"] == ""
    assert "insight" not in gate_report_congress(_report(quiet), None)[HMS_KEY]


@pytest.mark.parametrize("rows", [True, False])
def test_a_failed_feed_flag_is_cleared_for_a_locked_plan(rows):
    """A lock is not a read failure: the card must not say "couldn't be loaded"."""
    out = gate_report_congress(_report(_hms(rows, unavailable=True)), "free")
    assert out[HMS_KEY]["congress_unavailable"] is None
    assert out[HMS_KEY]["congress_locked"] is True


@pytest.mark.parametrize("tier", [*_LOCKED_TIERS, *_PAID_TIERS])
def test_no_signals_card_passes_as_is(tier):
    for report in (_report("absent"), _report(None)):
        before = copy.deepcopy(report)
        assert gate_report_congress(report, tier) is report
        assert report == before


@pytest.mark.parametrize("bad", [["x"], "junk", 5, True, False, 0, ""])
def test_a_malformed_signals_card_is_withheld_whole_for_a_locked_plan(bad, caplog):
    report = _report(bad)
    before = copy.deepcopy(report)
    with caplog.at_level(logging.WARNING, logger=gate_mod.__name__):
        out = gate_report_congress(report, "free", user_id=_UID)
    assert out is not report and out[HMS_KEY] is None
    assert report == before
    warned = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 1 and _UID in warned[0].getMessage()
    assert type(bad).__name__ in warned[0].getMessage()
    # A paid plan gets its stored report byte for byte, malformed or not.
    assert gate_report_congress(report, "pro", user_id=_UID) is report


@pytest.mark.parametrize("tier", [*_LOCKED_TIERS, *_PAID_TIERS])
@pytest.mark.parametrize("bad", [None, [], "report", 5, HiddenMarketSignalsResponse()])
def test_a_report_that_is_not_a_dict_raises_on_every_plan(bad, tier):
    with pytest.raises(TypeError) as raised:
        gate_report_congress(bad, tier, user_id=_UID)
    # Greppable from the log alone: what arrived, for whom, on which plan.
    assert type(bad).__name__ in str(raised.value) and f"user={_UID}" in str(raised.value)


def test_unknown_signal_keys_are_withheld_from_a_locked_plan():
    """The kept keys are an ALLOW-list: a key added to the stored card later is dropped
    until it is classified."""
    hms = {**_hms(), "congress_summary": {"top_member": _MEMBERS[0]}, "future_key": 1}
    out = gate_report_congress(_report(hms), "free")
    _assert_locked(out)


def test_every_schema_field_is_classified():
    """A field added to `HiddenMarketSignalsResponse` must be placed in the gate's kept,
    withheld or lock keys, or this fails (fail closed: unplaced keys are withheld)."""
    placed = (set(gate_mod._KEPT_FOR_LOCKED) | set(gate_mod._WITHHELD_KEYS) | set(LOCK_KEYS))
    assert set(HiddenMarketSignalsResponse.model_fields) == placed
    assert set(gate_mod._KEPT_FOR_LOCKED) == {"short_interest", "insight"}
    assert set(gate_mod._WITHHELD_KEYS) == {"congress", "congress_unavailable"}


@pytest.mark.parametrize("hms, locked", [
    ({"congress_locked": True}, True),
    ({"congress_locked": 1}, False), ({"congress_locked": "true"}, False),
    ({"congress_locked": False}, False), ({"congress_locked": None}, False),
    ({}, False), (None, False), ([True], False), ("congress_locked", False),
])
def test_only_an_exact_true_is_a_lock(hms, locked):
    assert is_congress_locked(hms) is locked


def test_the_lock_line_names_both_plans():
    assert CONGRESS_LOCKED_LINE == "Congressional trades are included with Pro and Max."


# ── GET /stocks/{ticker}/report: every return path ───────────────────────────

_FREE = {"id": _UID, "tier": "free"}
_PRO = {"id": _UID, "tier": "pro"}
_NO_TIER = {"id": _UID}


@pytest.fixture(autouse=True)
def _clean_single_flight():
    tr._USER_GENERATIONS.clear()
    tr._INFLIGHT_REPORTS = 0
    yield
    tr._USER_GENERATIONS.clear()
    tr._INFLIGHT_REPORTS = 0


class _Route:
    """The route's collaborators as plain fakes. `_validate_report` hands back the SAME object
    (the production one re-dumps): the harshest case for cache poisoning, since a gate that
    wrote into its input would change the cache entry itself."""

    def __init__(self, monkeypatch, *, legacy=None, cached=None, generated=None,
                 on_delisted_check: Optional[Callable[[], None]] = None):
        self.legacy, self.cached, self.generated = legacy, cached, generated
        self.generations = 0

        async def _legacy(ticker, persona):
            return self.legacy

        async def _cached(ticker, persona):
            return self.cached

        async def _ws_live(payload, ticker):
            return payload

        async def _delisted(ticker, persona, user):
            if on_delisted_check is not None:
                on_delisted_check()
            return None

        async def _generate(ticker, persona, user):
            self.generations += 1
            return self.generated

        monkeypatch.setattr(tr, "_check_legacy_report_cache", _legacy)
        monkeypatch.setattr(tr, "get_cached_report", _cached)
        monkeypatch.setattr(tr, "patch_wall_street_consensus_live", _ws_live)
        monkeypatch.setattr(tr, "patch_legacy_price_action", lambda p: p)
        monkeypatch.setattr(tr, "_validate_report", lambda r, t, p: (r, None))
        monkeypatch.setattr(tr, "_refuse_if_delisted", _delisted)
        monkeypatch.setattr(tr, "_billable_generation", _generate)


def _settled_future(value: Any) -> "asyncio.Future[Any]":
    fut = asyncio.get_running_loop().create_future()
    fut.set_result(value)
    return fut


def _register_leader(value: Any) -> None:
    tr._USER_GENERATIONS[(_UID, _TICKER, _PERSONA)] = _settled_future(value)


async def _serve(path: str, user: dict, monkeypatch, stored: Dict[str, Any]) -> Any:
    """One request down ONE return path of `get_ticker_report`, serving `stored`."""
    if path == "legacy":
        _Route(monkeypatch, legacy=stored)
    elif path == "cache":
        _Route(monkeypatch, cached=stored)
    elif path == "fresh":
        _Route(monkeypatch, generated=stored)
    elif path == "join_first":
        _Route(monkeypatch)
        _register_leader(stored)
    elif path == "join_second":
        _Route(monkeypatch, on_delisted_check=lambda: _register_leader(stored))
    else:  # pragma: no cover - a typo in a parametrize list
        raise AssertionError(path)
    return await tr.get_ticker_report(_TICKER, _PERSONA, user=user)


_PATHS = ["legacy", "cache", "fresh", "join_first", "join_second"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("user", [_FREE, _NO_TIER, {"id": _UID, "tier": "gold"}])
async def test_every_report_return_is_gated_for_a_locked_plan(path, user, monkeypatch):
    stored = _report(_hms(unavailable=True))
    before = copy.deepcopy(stored)
    _assert_locked(await _serve(path, user, monkeypatch, stored))
    assert stored == before


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("tier", ["pro", "premium"])
async def test_every_report_return_is_whole_for_a_paid_plan(path, tier, monkeypatch):
    stored = _report()
    before = copy.deepcopy(stored)
    resp = await _serve(path, {"id": _UID, "tier": tier}, monkeypatch, stored)
    _assert_full(resp)
    assert resp == before and stored == before
    if path in ("legacy", "cache", "fresh"):
        assert resp is stored          # nothing copied or rebuilt for a paid plan


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["legacy", "cache"])
async def test_a_free_read_never_strips_the_next_pro_read(path, monkeypatch):
    """The cache entry is ONE object served to every caller: a Free read must leave it whole."""
    stored = _report()
    before = copy.deepcopy(stored)
    route = _Route(monkeypatch, **{"legacy" if path == "legacy" else "cached": stored})
    _assert_locked(await tr.get_ticker_report(_TICKER, _PERSONA, user=_FREE))
    _assert_full(await tr.get_ticker_report(_TICKER, _PERSONA, user=_PRO))
    _assert_locked(await tr.get_ticker_report(_TICKER, _PERSONA, user=_FREE))
    assert stored == before
    assert route.generations == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("leader_user, joiner_user", [(_FREE, _PRO), (_PRO, _FREE)])
async def test_the_leader_and_its_joiner_are_each_gated_on_their_own_plan(
        leader_user, joiner_user, monkeypatch):
    """A plan change while a generation runs (an upgrade, then a re-send): the single-flight
    future settles on the FULL report, and each caller is gated on the way out."""
    stored = _report()
    before = copy.deepcopy(stored)
    release = asyncio.Event()
    _Route(monkeypatch)

    async def _slow_generation(ticker, persona, user):
        await release.wait()
        return stored

    monkeypatch.setattr(tr, "_billable_generation", _slow_generation)
    leader = asyncio.create_task(tr.get_ticker_report(_TICKER, _PERSONA, user=leader_user))
    await asyncio.sleep(0)
    fut = tr._USER_GENERATIONS[(_UID, _TICKER, _PERSONA)]
    joiner = asyncio.create_task(tr.get_ticker_report(_TICKER, _PERSONA, user=joiner_user))
    await asyncio.sleep(0)
    release.set()
    led, joined = await asyncio.gather(leader, joiner)

    for body, user in ((led, leader_user), (joined, joiner_user)):
        if user is _FREE:
            _assert_locked(body)
        else:
            _assert_full(body)
    assert fut.result() is stored and stored == before


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [_FREE, _PRO])
async def test_an_error_answer_passes_the_gate_as_is(user, monkeypatch):
    """Every Response (a dead leader's 409, the generation's own error) carries no report and
    passes through `_for_caller` untouched; it never raises."""
    _Route(monkeypatch)
    _register_leader(tr._LEADER_DIED)
    resp = await tr.get_ticker_report(_TICKER, _PERSONA, user=user)
    assert isinstance(resp, Response) and resp.status_code == 409
    tr._USER_GENERATIONS.clear()

    err = make_error_response(ErrorCode.INSUFFICIENT_CREDITS, message="test")
    _Route(monkeypatch, generated=err)
    assert await tr.get_ticker_report(_TICKER, _PERSONA, user=user) is err


@pytest.mark.parametrize("answer", [None, ["x"], "report"])
def test_for_caller_refuses_an_unknown_shape(answer):
    """Fail closed: anything that is neither a Response nor a report dict never reaches the
    wire ungated."""
    with pytest.raises(TypeError):
        tr._for_caller(answer, _FREE)


# ── over the wire ────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    rate_limiter.clear()
    logging.disable(logging.CRITICAL)
    try:
        yield TestClient(app)   # no context manager: the lifespan reaches Supabase
    finally:
        logging.disable(logging.NOTSET)
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_current_user_or_guest, None)
        rate_limiter.clear()


@pytest.mark.parametrize("tier, unlocked", [
    ("free", False), (None, False), ("", False), ("gold", False),
    ("pro", True), ("premium", True),
])
def test_the_wire_body_follows_the_callers_plan(client, monkeypatch, tier, unlocked):
    stored = _report()
    _Route(monkeypatch, cached=stored)
    user = {"id": _UID, "tier": tier}
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_current_user_or_guest] = lambda: user

    r = client.get(f"/api/v1/stocks/{_TICKER}/report", params={"persona": _PERSONA})

    assert r.status_code == 200, r.text
    for marker in _LEAK_MARKERS:
        assert (marker in r.text) is unlocked, marker
    hms = r.json()[HMS_KEY]
    if unlocked:
        assert hms == stored[HMS_KEY]
    else:
        assert hms == _locked_hms()


# ── GET /research/reports/{id}/ticker-report ─────────────────────────────────

class _Query:
    """`table().select(cols).eq().eq().maybe_single().execute()` over ONE row, returning only
    the selected columns (like PostgREST)."""

    def __init__(self, row, seen):
        self.row, self.seen = row, seen

    def select(self, columns):
        self.seen.append(columns)
        return self

    def eq(self, *_a):
        return self

    def maybe_single(self):
        return self

    def execute(self):
        wanted = {c.strip() for c in self.seen[-1].split(",")}
        data = {k: v for k, v in self.row.items() if k in wanted} if self.row else None
        return type("R", (), {"data": data})()


class _Supabase:
    def __init__(self, row):
        self.row, self.selects, self.downloads = row, [], []
        self.storage = self

    def table(self, _name):
        return _Query(self.row, self.selects)

    def from_(self, _bucket):
        return self

    def download(self, path):
        self.downloads.append(path)
        return b"%PDF-stored-full"


def _research_row(report: Any, **over) -> Dict[str, Any]:
    # The stored file at the CURRENT render version (`stored_pdf_path`). An older key — the
    # unversioned v1 `reports/<uid>/r-1.pdf` included — is stale, and a paid plan's GET then
    # re-renders it through the real WeasyPrint render (2026-12-21, render versions). That
    # render, run late in one long pytest process, segfaulted the full suite (cffi dlopen of
    # pango in the render pool), so this file never reaches it: the stale path is covered by
    # the PDF lifecycle tests, and `_Renders` fails any real render loudly.
    return {"id": "r-1", "status": "completed", "ticker": _TICKER, "ticker_report_data": report,
            "fair_value_estimate": 123.4, "pdf_status": "ready",
            "pdf_path": pdf.stored_pdf_path(_UID, "r-1"), **over}


@pytest.fixture
def research_fakes(monkeypatch):
    async def _ws_live(payload, ticker):
        return payload

    monkeypatch.setattr(research_ep, "patch_wall_street_consensus_live", _ws_live)
    monkeypatch.setattr(research_ep, "patch_legacy_price_action", lambda p: p)
    monkeypatch.setattr(research_ep, "_validation_probe", lambda *a, **k: None)


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [_FREE, _NO_TIER, {"id": _UID, "tier": ""}])
async def test_a_stored_report_is_gated_for_a_locked_plan(user, research_fakes):
    stored = _report(_hms(unavailable=True))
    row = _research_row(stored)
    before = copy.deepcopy(row)
    resp = await research_ep.get_research_ticker_report("r-1", user=user, supabase=_Supabase(row))
    _assert_locked(resp)
    assert row == before


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["pro", "premium"])
async def test_a_stored_report_is_whole_for_a_paid_plan(tier, research_fakes):
    stored = _report()
    row = _research_row(stored)
    resp = await research_ep.get_research_ticker_report(
        "r-1", user={"id": _UID, "tier": tier}, supabase=_Supabase(row))
    assert resp is stored
    _assert_full(resp)


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [_FREE, _PRO])
@pytest.mark.parametrize("bad", [["x"], "a string", 7])
async def test_a_stored_report_that_is_not_an_object_is_data_incomplete(user, bad, research_fakes):
    resp = await research_ep.get_research_ticker_report(
        "r-1", user=user, supabase=_Supabase(_research_row(bad)))
    assert isinstance(resp, Response) and b"DATA_INCOMPLETE" in resp.body


# ── GET /research/reports/{id}/pdf ───────────────────────────────────────────

class _Renders:
    def __init__(self, monkeypatch, *, fails: bool = False):
        self.calls: List[tuple] = []

        async def _render(report, fair_value):
            self.calls.append((copy.deepcopy(report), fair_value))
            if fails:
                raise RuntimeError("weasyprint is not installed here")
            return b"%PDF-rendered-locked"

        # `_locked_report_pdf` imports it inside the function: patch the SOURCE module.
        monkeypatch.setattr(pdf, "render_report_pdf", _render)

        # The stored render's bytes step (a stale re-render, a regenerate) must never run here:
        # a real WeasyPrint render is not hermetic, and late in a long run it crashed the
        # process. Recorded AND raised, so a test that reaches it can assert it did not.
        self.real: List[int] = []

        def _real_render(html: str) -> bytes:
            self.real.append(len(html))
            raise AssertionError("a real WeasyPrint render ran in test_report_congress_gate")

        monkeypatch.setattr(pdf, "render_pdf_bytes", _real_render)
        # A failed stale re-render backs off per (report, user) in a module-global dict: start
        # each test clean, so one test's failure never hides the next one's re-render.
        monkeypatch.setattr(research_ep, "_STALE_RERENDER_FAILED", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["pro", "premium"])
async def test_a_paid_plan_downloads_the_stored_pdf(tier, monkeypatch):
    renders = _Renders(monkeypatch)
    sb = _Supabase(_research_row(_report()))
    resp = await research_ep.get_research_report_pdf(
        "r-1", user={"id": _UID, "tier": tier}, supabase=sb)
    assert resp.status_code == 200 and resp.body == b"%PDF-stored-full"
    assert sb.downloads == [pdf.stored_pdf_path(_UID, "r-1")]
    assert renders.calls == [] and renders.real == []


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [_FREE, _NO_TIER, {"id": _UID, "tier": "gold"}])
async def test_a_locked_plan_gets_a_pdf_rendered_from_the_gated_report(user, monkeypatch):
    renders = _Renders(monkeypatch)
    row = _research_row(_report(_hms(unavailable=True)))
    before = copy.deepcopy(row)
    sb = _Supabase(row)
    resp = await research_ep.get_research_report_pdf("r-1", user=user, supabase=sb)

    assert resp.status_code == 200 and resp.body == b"%PDF-rendered-locked"
    assert resp.media_type == "application/pdf"
    assert resp.headers["content-disposition"] == 'inline; filename="caydex_r-1.pdf"'
    assert sb.downloads == [], "the stored (full) PDF never reaches a locked plan"
    [(rendered, fair_value)] = renders.calls
    _assert_locked(rendered)
    assert fair_value == 123.4
    assert row == before


_PDF_COPY = "We couldn't prepare the PDF of this report right now. Please try again in a moment."


def _error_body(resp: Any) -> Dict[str, Any]:
    assert isinstance(resp, JSONResponse), resp
    body = json.loads(resp.body)
    assert set(body) == {"error_code", "message", "user_message", "action", "details"}, body
    return body


def test_the_pdf_failure_copy_is_the_agreed_sentence():
    """Another session reuses the constant by NAME: its name and its words are the contract."""
    assert research_ep._PDF_UNAVAILABLE_MESSAGE == _PDF_COPY


@pytest.mark.asyncio
async def test_a_locked_pdf_that_cannot_render_is_data_incomplete(monkeypatch):
    _Renders(monkeypatch, fails=True)
    sb = _Supabase(_research_row(_report()))
    resp = await research_ep.get_research_report_pdf("r-1", user=_FREE, supabase=sb)
    body = _error_body(resp)
    assert body["error_code"] == "DATA_INCOMPLETE" and sb.downloads == []
    # The PDF's own sentence, never DATA_INCOMPLETE's registered one about the REPORT.
    assert body["user_message"] == _PDF_COPY
    assert body["details"] == {"report_id": "r-1", "step": "locked_pdf"}


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [None, {}, ["x"], "junk"])
async def test_a_locked_pdf_without_a_report_body_is_data_incomplete(bad, monkeypatch):
    renders = _Renders(monkeypatch)
    sb = _Supabase(_research_row(bad))
    resp = await research_ep.get_research_report_pdf("r-1", user=_FREE, supabase=sb)
    body = _error_body(resp)
    assert body["error_code"] == "DATA_INCOMPLETE" and body["user_message"] == _PDF_COPY
    assert body["details"] == {"report_id": "r-1", "step": "locked_pdf"}
    assert sb.downloads == [] and renders.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [_FREE, _PRO])
async def test_a_deleted_reports_pdf_is_gone_on_every_plan(user, monkeypatch):
    renders = _Renders(monkeypatch)
    sb = _Supabase(_research_row(_report(), status="deleted", pdf_status="pending"))
    resp = await research_ep.get_research_report_pdf("r-1", user=user, supabase=sb)
    assert _error_body(resp)["error_code"] == "REPORT_NOT_FOUND"
    assert sb.downloads == [] and renders.calls == []


# The stored file's state, each of which used to stop a locked plan at REPORT_NOT_READY (and the
# app then POSTed /pdf/regenerate, rendering and storing the FULL PDF for a plan that never gets
# it). `_ABSENT` drops the key from the row altogether.
_ABSENT = object()
_STORED_PDF_STATES = [
    {"pdf_status": "pending"}, {"pdf_status": "failed"}, {"pdf_status": None},
    {"pdf_status": "generating"}, {"pdf_path": None}, {"pdf_path": ""},
    {"pdf_status": "pending", "pdf_path": None}, {"pdf_status": "failed", "pdf_path": ""},
    {"pdf_status": _ABSENT, "pdf_path": _ABSENT},
]


def _row_with(report: Any, **over) -> Dict[str, Any]:
    row = _research_row(report, **over)
    return {k: v for k, v in row.items() if v is not _ABSENT}


@pytest.mark.asyncio
@pytest.mark.parametrize("over", _STORED_PDF_STATES)
@pytest.mark.parametrize("user", [_FREE, _NO_TIER, {"id": _UID, "tier": "gold"}])
async def test_a_locked_plan_needs_no_stored_pdf(over, user, monkeypatch):
    renders = _Renders(monkeypatch)
    sb = _Supabase(_row_with(_report(), **over))
    resp = await research_ep.get_research_report_pdf("r-1", user=user, supabase=sb)
    assert resp.status_code == 200 and resp.body == b"%PDF-rendered-locked", resp.body
    assert sb.downloads == []
    [(rendered, _fair_value)] = renders.calls
    _assert_locked(rendered)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending", "processing", "failed", None, "", "COMPLETED",
                                    "completed "])
@pytest.mark.parametrize("pdf_state", [{}, {"pdf_status": "pending", "pdf_path": None}])
async def test_a_locked_plan_on_an_unfinished_report_is_report_not_ready(status, pdf_state,
                                                                       monkeypatch):
    renders = _Renders(monkeypatch)
    sb = _Supabase(_research_row(_report(), status=status, **pdf_state))
    resp = await research_ep.get_research_report_pdf("r-1", user=_FREE, supabase=sb)
    body = _error_body(resp)
    # The answer and details of the report's own status check (`get_research_ticker_report`).
    assert resp.status_code == 409 and body["error_code"] == "REPORT_NOT_READY"
    assert body["message"] == f"Report status={status!r}"
    assert body["details"] == {"report_id": "r-1", "status": status}
    # The route's one row read, then nothing: no render, no report body read, no download.
    assert sb.selects == ["id, status, pdf_path, pdf_status"]
    assert sb.downloads == [] and renders.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("over", _STORED_PDF_STATES)
@pytest.mark.parametrize("tier", ["pro", "premium"])
async def test_a_paid_plans_pdf_still_waits_for_the_stored_file(over, tier, monkeypatch):
    renders = _Renders(monkeypatch)
    row = _row_with(_report(), **over)
    sb = _Supabase(row)
    resp = await research_ep.get_research_report_pdf(
        "r-1", user={"id": _UID, "tier": tier}, supabase=sb)
    body = _error_body(resp)
    assert body["error_code"] == "REPORT_NOT_READY"
    assert body["details"] == {"report_id": "r-1", "pdf_status": row.get("pdf_status")}
    assert sb.downloads == [] and renders.calls == []


# ── POST /research/reports/{id}/pdf/regenerate ───────────────────────────────────────────────
# The app POSTs it once when GET /pdf answers DATA_INCOMPLETE (ReportPDFViewModel.isRecoverable),
# which is what a locked plan's failed on-request render answers. It renders and uploads the FULL
# PDF: for a plan without Congress that spent a render slot on a file the plan is never served,
# and a failure there showed the REPORT's DATA_INCOMPLETE sentence, not the PDF's.

class _Regenerations:
    """`_generate_report_pdf` (the FULL render + upload), counted; the row then reads ready."""

    def __init__(self, monkeypatch, row):
        self.calls: List[tuple] = []

        async def _generate(report_id, user_id):
            self.calls.append((report_id, user_id))
            row["pdf_status"] = "ready"

        monkeypatch.setattr(research_ep, "_generate_report_pdf", _generate)


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [{}, {"pdf_status": "failed"},
                                  {"pdf_status": "pending", "pdf_path": None}])
@pytest.mark.parametrize("user", [_FREE, _NO_TIER, {"id": _UID, "tier": "gold"}])
async def test_a_locked_plan_never_regenerates_the_full_pdf(user, over, monkeypatch):
    row = _research_row(_report(), **over)
    regen, renders = _Regenerations(monkeypatch, row), _Renders(monkeypatch)
    sb = _Supabase(row)
    resp = await research_ep.regenerate_research_report_pdf("r-1", user=user, supabase=sb)
    body = _error_body(resp)
    assert resp.status_code == 502 and body["error_code"] == "DATA_INCOMPLETE"
    assert body["user_message"] == _PDF_COPY
    assert body["details"] == {"report_id": "r-1", "step": "locked_pdf"}
    # One row read (id, status): no report body, no render, no upload, no download.
    assert sb.selects == ["id, status"]
    assert regen.calls == [] and renders.calls == [] and sb.downloads == []


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["pro", "premium", "PRO", " premium "])
async def test_a_paid_plan_still_regenerates_its_pdf(tier, monkeypatch):
    row = _research_row(_report(), pdf_status="failed")
    regen = _Regenerations(monkeypatch, row)
    resp = await research_ep.regenerate_research_report_pdf(
        "r-1", user={"id": _UID, "tier": tier}, supabase=_Supabase(row))
    assert resp == {"report_id": "r-1", "pdf_status": "ready"}
    assert regen.calls == [("r-1", _UID)]


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [_FREE, _NO_TIER, _PRO])
@pytest.mark.parametrize("row, code", [
    (None, "REPORT_NOT_FOUND"),
    (_research_row(_report(), status="deleted"), "REPORT_NOT_FOUND"),
    (_research_row(_report(), status="processing"), "REPORT_NOT_READY"),
    (_research_row(_report(), status="failed"), "REPORT_NOT_READY"),
], ids=["missing", "deleted", "processing", "failed"])
async def test_regenerate_answers_the_reports_own_state_first_on_every_plan(user, row, code,
                                                                            monkeypatch):
    row = copy.deepcopy(row)
    regen = _Regenerations(monkeypatch, row or {})
    resp = await research_ep.regenerate_research_report_pdf("r-1", user=user,
                                                            supabase=_Supabase(row))
    assert _error_body(resp)["error_code"] == code and regen.calls == []


@pytest.mark.asyncio
async def test_the_pdf_row_read_runs_off_the_event_loop(monkeypatch):
    """The Supabase SDK is sync: the route's row read goes through `sb_exec` (a worker thread)."""
    import threading

    renders = _Renders(monkeypatch)
    threads: List[str] = []

    class _Watched(_Supabase):
        def table(self, name):
            query = super().table(name)
            execute = query.execute

            def _execute():
                threads.append(threading.current_thread().name)
                return execute()

            query.execute = _execute
            return query

    loop_thread = threading.current_thread().name
    for user in (_FREE, _PRO):
        threads.clear()
        resp = await research_ep.get_research_report_pdf(
            "r-1", user=user, supabase=_Watched(_research_row(_report())))
        assert resp.status_code == 200
        assert threads and loop_thread not in threads, threads
    assert len(renders.calls) == 1 and renders.real == []


def _hidden_ctx(report: Dict[str, Any]) -> Dict[str, Any]:
    return pdf.build_context(report, None)["hidden"]


def test_the_pdf_context_withholds_congress_for_a_locked_report():
    hidden = _hidden_ctx(gate_report_congress(_report(_hms(unavailable=True)), "free"))
    assert hidden["congress"] is None and hidden["congress_unavailable"] is False
    assert hidden["congress_locked"] is True
    assert hidden["congress_lock_line"] == CONGRESS_LOCKED_LINE
    assert hidden["insight"] == ""
    assert hidden["short_interest"] == _short()


def test_the_pdf_context_is_unchanged_for_a_paid_report():
    hidden = _hidden_ctx(gate_report_congress(_report(_hms(unavailable=True)), "pro"))
    assert hidden["congress"]["trades"][0]["name"] == _MEMBERS[0]
    assert hidden["congress_unavailable"] is True
    assert hidden["congress_locked"] is False and hidden["congress_lock_line"] == ""
    assert hidden["insight"] == _CONGRESS_INSIGHT


def _locked_html(with_short: bool = True, unavailable: Optional[bool] = None) -> str:
    hms = _hms(unavailable=unavailable)
    if not with_short:
        hms["short_interest"] = None
    return pdf.render_html(pdf.build_context(gate_report_congress(_report(hms), "free"), None))


def _paid_html(hms: Dict[str, Any]) -> str:
    return pdf.render_html(pdf.build_context(_report(hms), None))


def _pdf_bands() -> tuple:
    """What the PDF prints for the fixture's Congress amounts: the signed band
    ("(+) $250K - $500K"), never the raw `amount_range` that `_RANGE` holds."""
    from app.services.pdf_signals_format import congress_range_label

    return tuple(congress_range_label(t)[0] for t in _congress()["trades"])


# The section's three other Congress sentences: no trades, a failed read with no rows, a failed
# read with rows. A locked PDF prints none of them (withheld is neither absent nor a failure).
# `test_the_other_congress_sentences_are_what_a_paid_pdf_prints` pins each to what the template
# really prints in its state, so a reworded template fails there instead of leaving these
# checks unable to fail (they once forbade sentences the template no longer had).
_PDF_NO_TRADES = "No congressional trades in the last 12 months."
_PDF_NOT_LOADED = "Congressional trading data couldn't be loaded for this report."
_PDF_INCOMPLETE = "Congressional data may be incomplete."
_PDF_OTHER_CONGRESS_SENTENCES = (_PDF_NO_TRADES, _PDF_NOT_LOADED, _PDF_INCOMPLETE)


def test_the_other_congress_sentences_are_what_a_paid_pdf_prints():
    states = {
        _PDF_NO_TRADES: _hms(rows=False),
        _PDF_NOT_LOADED: _hms(rows=False, unavailable=True),
        _PDF_INCOMPLETE: _hms(rows=True, unavailable=True),
    }
    for sentence, hms in states.items():
        assert _paid_html(hms).count(sentence) == 1, sentence
    # Each is that state's own: the full block prints none of them.
    full = _paid_html(_hms())
    for sentence in _PDF_OTHER_CONGRESS_SENTENCES:
        assert sentence not in full, sentence


@pytest.mark.parametrize("with_short", [True, False])
def test_a_locked_pdf_never_prints_a_member_or_a_congress_figure(with_short):
    html = _locked_html(with_short)
    for marker in (*_LEAK_MARKERS, *_pdf_bands()):
        assert marker not in html, marker
    paid = _paid_html(_hms())
    assert _MEMBERS[0] in paid and "SIGNALMARK" in paid      # the check is not vacuous
    for band in _pdf_bands():
        assert band in paid, band


@pytest.mark.parametrize("unavailable", [None, True])
@pytest.mark.parametrize("with_short", [True, False])
def test_the_locked_pdf_prints_the_lock_line(with_short, unavailable):
    html = _locked_html(with_short, unavailable)
    assert html.count(CONGRESS_LOCKED_LINE) == 1
    for sentence in _PDF_OTHER_CONGRESS_SENTENCES:
        assert sentence not in html, sentence


# The template's lock change (2026-12-21), REVERSED in memory: a paid PDF must render exactly as
# it did before the change, and the template must hold the change exactly once.
_TEMPLATE_CHANGE = (
    ("{% if hidden.congress or hidden.short_interest or hidden.congress_unavailable %}",
     "{% if hidden.congress or hidden.short_interest or hidden.congress_unavailable "
     "or hidden.congress_locked %}"),
    ("      {% if hidden.congress %}{% set c = hidden.congress %}",
     "      {% if hidden.congress_locked %}<div class=\"no-data\">{{ hidden.congress_lock_line }}"
     "</div>\n      {% elif hidden.congress %}{% set c = hidden.congress %}"),
)


def _html_before_the_lock(report: Dict[str, Any]) -> str:
    source = _PDF_TEMPLATE.read_text(encoding="utf-8")
    for old, new in _TEMPLATE_CHANGE:
        assert source.count(new) == 1, new
        source = source.replace(new, old)
    return pdf._env().from_string(source).render(**pdf.build_context(report, None))


@pytest.mark.parametrize("with_short", [True, False])
def test_the_lock_line_changes_only_the_locked_pdf(with_short):
    hms = _hms()
    if not with_short:
        hms["short_interest"] = None
    locked = pdf.render_html(pdf.build_context(gate_report_congress(_report(hms), "free"), None))
    assert locked.count(CONGRESS_LOCKED_LINE) == 1
    for sentence in _PDF_OTHER_CONGRESS_SENTENCES:
        assert sentence not in locked, sentence
    for marker in (*_LEAK_MARKERS, *_pdf_bands()):
        assert marker not in locked, marker
    # Without the change the locked PDF claimed there was no activity (the bug it fixes).
    assert CONGRESS_LOCKED_LINE not in _html_before_the_lock(gate_report_congress(_report(hms), "free"))
    # A paid report renders exactly as the template did before the change.
    paid = _report(hms)
    assert _html_before_the_lock(paid) == pdf.render_html(pdf.build_context(paid, None))


@pytest.mark.asyncio
async def test_render_report_pdf_renders_what_it_is_given_and_stores_nothing(monkeypatch):
    import threading

    import app.database as database

    seen: List[str] = []
    threads: List[str] = []

    def _bytes(html: str) -> bytes:
        seen.append(html)
        threads.append(threading.current_thread().name)
        return b"%PDF-x"

    def _no_storage():
        raise AssertionError("a PDF rendered on request must never be stored")

    monkeypatch.setattr(pdf, "render_pdf_bytes", _bytes)
    monkeypatch.setattr(database, "get_supabase", _no_storage)
    out = await pdf.render_report_pdf(gate_report_congress(_report(), "free"), None)
    assert out == b"%PDF-x" and len(seen) == 1
    for marker in _LEAK_MARKERS:
        assert marker not in seen[0], marker
    # THE one bounded render pool (every render, stored or on request — 2026-12-21, finding
    # #48), never the default executor every sync Supabase call shares.
    assert threads[0].startswith("pdf-render"), threads
    assert pdf._render_executor._max_workers == 2


@pytest.mark.asyncio
async def test_on_request_renders_never_run_more_than_two_at_once(monkeypatch):
    import threading
    import time

    running, peak = [0], [0]
    lock = threading.Lock()

    def _slow(html: str) -> bytes:
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return b"%PDF-x"

    monkeypatch.setattr(pdf, "render_pdf_bytes", _slow)
    gated = gate_report_congress(_report(), "free")
    names: List[str] = []
    real_sync = pdf._render_report_pdf_sync

    def _named(*a):
        names.append(threading.current_thread().name)
        return real_sync(*a)

    monkeypatch.setattr(pdf, "_render_report_pdf_sync", _named)
    outs = await asyncio.gather(*(pdf.render_report_pdf(gated, None) for _ in range(6)))
    assert outs == [b"%PDF-x"] * 6 and peak[0] <= 2
    # The locked renders share THE one pool with the stored renders: two threads, never more.
    assert names and all(n.startswith("pdf-render") for n in names), names
    assert len(set(names)) <= 2 and pdf._render_executor._max_workers == 2


# ── the locked render's in-flight bound (2026-12-22) ─────────────────────────
# It began as the Congress lock's stopgap, which counted OPENS; the PDF session's second half
# made it count RENDERS (an open stops waiting after `_LOCKED_RENDER_WAIT_SECONDS` while its render
# goes on, one slot per report and plan) and added a per-account bound. Opens of the same report on
# the same plan share one render and one slot, so these tests open DIFFERENT reports to start
# different renders.

_REPORT_READ = "ticker_report_data, fair_value_estimate"


class _OwnColumnsQuery(_Query):
    """`_Query` answering ITS OWN select: concurrent opens interleave on one fake, and
    `_Query.execute` reads whichever select came last. `raises_on` makes that column list's
    read fail, as a dropped connection would."""

    def __init__(self, row, seen, raises_on: Optional[str] = None):
        super().__init__(row, seen)
        self.raises_on = raises_on

    def select(self, columns):
        self.columns = columns
        return super().select(columns)

    def execute(self):
        if self.columns == self.raises_on:
            raise ConnectionError("the report read dropped")
        wanted = {c.strip() for c in self.columns.split(",")}
        data = {k: v for k, v in self.row.items() if k in wanted} if self.row else None
        return type("R", (), {"data": data})()


class _ConcurrentSupabase(_Supabase):
    def __init__(self, row, raises_on: Optional[str] = None):
        super().__init__(row)
        self.raises_on = raises_on

    def table(self, _name):
        return _OwnColumnsQuery(self.row, self.selects, self.raises_on)

    def report_reads(self) -> int:
        return self.selects.count(_REPORT_READ)


class _HeldRenders:
    """Locked renders that stay in flight until `release` is set."""

    def __init__(self, monkeypatch, *, fails: bool = False):
        self.started = 0
        self.release = asyncio.Event()

        async def _render(report, fair_value):
            self.started += 1
            await self.release.wait()
            if fails:
                raise RuntimeError("weasyprint failed mid-render")
            return b"%PDF-rendered-locked"

        monkeypatch.setattr(pdf, "render_report_pdf", _render)

    async def until_started(self, n: int) -> None:
        for _ in range(2000):
            if self.started >= n:
                return
            await asyncio.sleep(0.001)
        raise AssertionError(f"{self.started} of {n} renders started")


def _open(sb: Any, user: Dict[str, Any] = _FREE, report_id: str = "r-1") -> Any:
    return research_ep.get_research_report_pdf(report_id, user=user, supabase=sb)


def _slots() -> tuple:
    """(slot key → owner, slot key → opens still running)."""
    return dict(research_ep._LOCKED_PDF_SLOTS), dict(research_ep._LOCKED_PDF_SLOT_OPENS)


def _key(report_id: str = "r-1", tier: str = "free") -> tuple:
    return (report_id, f"locked:{tier}")


async def _until_slots(want: tuple) -> None:
    """The slot is freed by the render's done-callback: wait a few loop turns for it."""
    for _ in range(2000):
        if _slots() == want:
            return
        await asyncio.sleep(0.001)
    raise AssertionError(f"slots {_slots()} never became {want}")


@pytest.fixture(autouse=True)
def _no_locked_slot_leaks():
    assert _slots() == ({}, {}), "a locked render slot leaked into this test"
    yield
    left = _slots()
    research_ep._LOCKED_PDF_SLOTS.clear()
    research_ep._LOCKED_PDF_SLOT_OPENS.clear()
    assert left == ({}, {}), f"a locked render slot outlived its test: {left}"


def test_the_locked_pdf_bounds_are_six_two_per_account_and_start_empty():
    assert research_ep._LOCKED_PDF_MAX_IN_FLIGHT == 6
    assert research_ep._LOCKED_PDF_MAX_IN_FLIGHT_PER_USER == 2
    assert _slots() == ({}, {})


def _busy(resp: Any) -> None:
    assert resp.status_code == 409
    body = _error_body(resp)
    assert body["error_code"] == "SYSTEM_BUSY" and body["action"] == "retry_later"
    assert body["user_message"] == _PDF_COPY
    assert set(body["details"]) == {"report_id", "step"} and body["details"]["step"] == "locked_pdf"


@pytest.mark.asyncio
async def test_renders_past_the_process_bound_answer_system_busy_before_any_read(monkeypatch, caplog):
    cap = research_ep._LOCKED_PDF_MAX_IN_FLIGHT
    renders = _HeldRenders(monkeypatch)
    sb = _ConcurrentSupabase(_research_row(_report()))
    # One render per account, each on its own report: only the PROCESS bound can refuse.
    held = [asyncio.create_task(_open(sb, {"id": f"h-{i}", "tier": "free"}, f"r-{i}"))
            for i in range(cap)]
    try:
        await renders.until_started(cap)
        assert len(_slots()[0]) == cap
        with caplog.at_level(logging.WARNING, logger=research_ep.__name__):
            # Bounded: an open the bound wrongly admits waits on `release` and fails here.
            refused = [await asyncio.wait_for(
                _open(sb, {"id": f"u-{i}", "tier": "free"}, f"n-{i}"), 5) for i in range(3)]
        for i, resp in enumerate(refused):
            _busy(resp)
            assert _error_body(resp)["details"]["report_id"] == f"n-{i}"
        # Refused before its report was read: only the held opens read one.
        assert sb.report_reads() == cap and renders.started == cap
        warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
                  and "Locked PDF refused" in r.getMessage()]
        assert len(warned) == 3
        assert all(f"cap {cap})" in w for w in warned)
        assert [f"report_id=n-{i} user=u-{i}" in w for i, w in enumerate(warned)] == [True] * 3
    finally:
        renders.release.set()
        done = await asyncio.gather(*held)
    assert [r.body for r in done] == [b"%PDF-rendered-locked"] * cap
    await _until_slots(({}, {}))
    resp = await _open(sb, {"id": "u-0", "tier": "free"}, "n-0")     # a freed slot takes it
    assert resp.status_code == 200 and resp.body == b"%PDF-rendered-locked"
    await _until_slots(({}, {}))


@pytest.mark.asyncio
async def test_one_account_holds_at_most_its_own_bound(monkeypatch, caplog):
    per = research_ep._LOCKED_PDF_MAX_IN_FLIGHT_PER_USER
    renders = _HeldRenders(monkeypatch)
    sb = _ConcurrentSupabase(_research_row(_report()))
    held = [asyncio.create_task(_open(sb, _FREE, f"r-{i}")) for i in range(per)]
    try:
        await renders.until_started(per)
        with caplog.at_level(logging.WARNING, logger=research_ep.__name__):
            mine = await asyncio.wait_for(_open(sb, _FREE, "r-extra"), 5)
        _busy(mine)
        assert sb.report_reads() == per, "refused before its report was read"
        warned = [r.getMessage() for r in caplog.records if "Locked PDF refused" in r.getMessage()]
        assert len(warned) == 1 and f"{per} of them this account's (cap {per})" in warned[0]
        assert f"user={_FREE['id']}" in warned[0]
        # Another account still gets a slot: the process bound is not full.
        other = asyncio.create_task(_open(sb, {"id": "someone-else", "tier": "free"}, "r-other"))
        await renders.until_started(per + 1)
        owners = list(_slots()[0].values())
        assert sorted(owners) == sorted([str(_FREE["id"])] * per + ["someone-else"])
    finally:
        renders.release.set()
        done = await asyncio.gather(*held, other)
    assert [r.status_code for r in done] == [200] * (per + 1)
    await _until_slots(({}, {}))


@pytest.mark.asyncio
async def test_an_open_that_joins_a_render_in_flight_is_never_refused(monkeypatch):
    """A full bound refuses only an open that would START a render: the same report on the same
    plan joins the one in flight (single-flight) and takes no slot."""
    per = research_ep._LOCKED_PDF_MAX_IN_FLIGHT_PER_USER
    renders = _HeldRenders(monkeypatch)
    sb = _ConcurrentSupabase(_research_row(_report()))
    held = [asyncio.create_task(_open(sb, _FREE, f"r-{i}")) for i in range(per)]
    try:
        await renders.until_started(per)
        joiners = [asyncio.create_task(_open(sb, _FREE, "r-0")) for _ in range(3)]
        await asyncio.sleep(0.05)
        assert renders.started == per and len(_slots()[0]) == per
        assert _slots()[1][_key("r-0")] == 4, "the leader's open and three joiners share r-0's slot"
    finally:
        renders.release.set()
        done = await asyncio.gather(*held, *joiners)
    assert [r.status_code for r in done] == [200] * (per + 3)
    assert renders.started == per
    await _until_slots(({}, {}))


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["pro", "premium"])
async def test_a_full_locked_bound_never_touches_a_paid_plan(tier, monkeypatch):
    renders = _Renders(monkeypatch)
    cap = research_ep._LOCKED_PDF_MAX_IN_FLIGHT
    full = {(f"x-{i}", "locked:free"): f"o-{i}" for i in range(cap)}
    monkeypatch.setattr(research_ep, "_LOCKED_PDF_SLOTS", dict(full))
    sb = _Supabase(_research_row(_report()))
    resp = await _open(sb, {"id": _UID, "tier": tier})
    assert resp.status_code == 200 and resp.body == b"%PDF-stored-full"
    assert research_ep._LOCKED_PDF_SLOTS == full
    free = await _open(_Supabase(_research_row(_report())))
    assert _error_body(free)["error_code"] == "SYSTEM_BUSY" and renders.calls == []
    assert research_ep._LOCKED_PDF_SLOTS == full


@pytest.mark.asyncio
@pytest.mark.parametrize("cap", [0, 1])
async def test_the_bound_is_read_at_call_time_and_counts_from_zero(cap, monkeypatch):
    _Renders(monkeypatch)
    monkeypatch.setattr(research_ep, "_LOCKED_PDF_MAX_IN_FLIGHT", cap)
    resp = await _open(_Supabase(_research_row(_report())))
    assert resp.status_code == (200 if cap else 409)
    await _until_slots(({}, {}))


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["rendered", "render_raises", "no_report_body", "read_raises"])
async def test_every_ending_frees_its_slot(ending, monkeypatch):
    _Renders(monkeypatch, fails=ending == "render_raises")
    row = _research_row(None if ending == "no_report_body" else _report())
    sb = _ConcurrentSupabase(row, raises_on=_REPORT_READ if ending == "read_raises" else None)
    for i in range(research_ep._LOCKED_PDF_MAX_IN_FLIGHT + 2):     # more than the bound, in turn
        resp = await _open(sb, _FREE, f"r-{i}")
        if ending == "rendered":
            assert resp.status_code == 200
        else:
            assert _error_body(resp)["error_code"] == "DATA_INCOMPLETE"
        await _until_slots(({}, {}))


@pytest.mark.asyncio
async def test_a_cancelled_open_keeps_the_slot_until_its_render_ends(monkeypatch):
    """The render goes on after its open is cancelled (the leader is shielded), so it still
    holds its report and its slot: freed when the render ends, not when the open does."""
    renders = _HeldRenders(monkeypatch)
    sb = _ConcurrentSupabase(_research_row(_report()))
    task = asyncio.create_task(_open(sb))
    await renders.until_started(1)
    assert _slots() == ({_key(): _FREE["id"]}, {_key(): 1})
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _slots() == ({_key(): _FREE["id"]}, {}), "the render goes on, holding its slot"
    renders.release.set()
    await _until_slots(({}, {}))
    assert research_ep._PDF_RENDERS == {}


@pytest.mark.asyncio
async def test_an_open_cancelled_during_its_report_read_frees_its_slot_at_once(monkeypatch):
    renders = _HeldRenders(monkeypatch)
    reading = asyncio.Event()
    real_sb_exec = research_ep.sb_exec

    async def _slow_read(query, *a, **k):
        if getattr(query, "columns", None) == _REPORT_READ:
            reading.set()
            await asyncio.Event().wait()            # never answers: the open is cancelled here
        return await real_sb_exec(query, *a, **k)

    monkeypatch.setattr(research_ep, "sb_exec", _slow_read)
    task = asyncio.create_task(_open(_ConcurrentSupabase(_research_row(_report()))))
    await asyncio.wait_for(reading.wait(), 5)
    assert _slots() == ({_key(): _FREE["id"]}, {_key(): 1})
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _slots() == ({}, {}) and renders.started == 0


@pytest.mark.asyncio
async def test_a_render_that_outlives_its_open_wait_holds_the_slot_until_it_ends(monkeypatch):
    renders = _HeldRenders(monkeypatch)
    monkeypatch.setattr(research_ep, "_LOCKED_RENDER_WAIT_SECONDS", 0.05)
    sb = _ConcurrentSupabase(_research_row(_report()))
    resp = await _open(sb)
    assert _error_body(resp)["details"]["step"] == "locked_render_wait"
    assert _slots() == ({_key(): _FREE["id"]}, {}), "the render goes on, holding its slot"
    renders.release.set()
    await _until_slots(({}, {}))
    research_ep._LOCKED_PDF_KEPT.clear()


@pytest.mark.asyncio
async def test_renders_that_fail_together_free_every_slot(monkeypatch):
    cap = research_ep._LOCKED_PDF_MAX_IN_FLIGHT
    renders = _HeldRenders(monkeypatch, fails=True)
    sb = _ConcurrentSupabase(_research_row(_report()))
    held = [asyncio.create_task(_open(sb, {"id": f"h-{i}", "tier": "free"}, f"r-{i}"))
            for i in range(cap)]
    await renders.until_started(cap)
    renders.release.set()
    out = await asyncio.gather(*held)
    assert [_error_body(r)["error_code"] for r in out] == ["DATA_INCOMPLETE"] * cap
    await _until_slots(({}, {}))


def test_leaving_a_slot_no_open_held_is_an_error_and_changes_nothing(caplog):
    with caplog.at_level(logging.ERROR, logger=research_ep.__name__):
        research_ep._leave_locked_slot(_key("r-nobody"))
    assert _slots() == ({}, {})
    assert any("left a slot no open held" in r.getMessage() and "r-nobody" in r.getMessage()
               for r in caplog.records)


@pytest.mark.asyncio
async def test_opens_of_one_report_that_arrive_together_share_one_slot(monkeypatch):
    """Opens that arrive before the first one's render has started (each still reading its
    report) take ONE slot, never one each: the account bound must not refuse the same report's
    second, third... open (a double tap, Share right after View)."""
    renders = _HeldRenders(monkeypatch)
    sb = _ConcurrentSupabase(_research_row(_report()))
    opens = [asyncio.create_task(_open(sb)) for _ in range(5)]
    try:
        await renders.until_started(1)
        await asyncio.sleep(0.05)
        assert renders.started == 1
        assert _slots() == ({_key(): _FREE["id"]}, {_key(): 5})
    finally:
        renders.release.set()
        done = await asyncio.gather(*opens)
    assert [r.status_code for r in done] == [200] * 5
    await _until_slots(({}, {}))


@pytest.mark.asyncio
async def test_a_render_that_ends_while_an_open_reads_keeps_the_slot_for_its_restart(monkeypatch):
    """An open that found its report's render in flight shares its slot; when that render ends
    while the open still reads, the slot stays (the open holds it) and the open's own render
    runs in it — never a second slot, never a render outside the bound."""
    renders = _HeldRenders(monkeypatch)
    sb = _ConcurrentSupabase(_research_row(_report()))
    first = asyncio.create_task(_open(sb))
    await renders.until_started(1)
    reading, go = asyncio.Event(), asyncio.Event()
    real_sb_exec = research_ep.sb_exec

    async def _slow_read(query, *a, **k):
        if getattr(query, "columns", None) == _REPORT_READ:
            reading.set()
            await go.wait()
        return await real_sb_exec(query, *a, **k)

    monkeypatch.setattr(research_ep, "sb_exec", _slow_read)
    second = asyncio.create_task(_open(sb))
    await asyncio.wait_for(reading.wait(), 5)
    renders.release.set()
    assert (await first).status_code == 200
    await asyncio.sleep(0.01)
    assert _slots() == ({_key(): _FREE["id"]}, {_key(): 1}), "the reading open keeps the slot"
    go.set()
    assert (await second).status_code == 200 and renders.started == 2
    await _until_slots(({}, {}))


# ── the report chat's grounding ──────────────────────────────────────────────

async def _chat_block(monkeypatch, stored: Dict[str, Any], *, ref: str = f"{_TICKER}|{_PERSONA}",
                      user_id: Optional[str] = None, **kw) -> str:
    async def _cached(_ticker, _persona):
        return stored

    async def _own_row(self, report_id, uid):
        return stored if (report_id, uid) == ("r-1", _UID) else None

    monkeypatch.setattr(trc, "get_cached_report", _cached)
    monkeypatch.setattr(ccr.ChatContextResolver, "_stored_report_for_user", _own_row)
    return await ccr.ChatContextResolver().resolve(
        "TICKER_REPORT", ref, None, user_id=user_id, **kw)


def _assert_chat_locked(block: str) -> None:
    """The lock note where the block was (the ownership tool's mechanism), and nothing of the
    block: no member, figure, flag or read-failure note (a lock is not a failed feed)."""
    assert f"hidden_market_signals.congress_note: {ccr._CONGRESS_LOCKED_NOTE}" in block
    for marker in (*_LEAK_MARKERS, "num_buyers", "num_sellers", "congress.", "congress_locked",
                   "congress_tier_required", "couldn't be loaded", "may be incomplete"):
        assert marker not in block, marker
    assert "hidden_market_signals.short_interest.percent_of_float: 2.1" in block


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", _LOCKED_TIERS)
async def test_report_chat_gets_the_lock_note_on_a_locked_plan(tier, monkeypatch):
    stored = _report(_hms(unavailable=True))
    before = copy.deepcopy(stored)
    _assert_chat_locked(await _chat_block(monkeypatch, stored, user_tier=tier))
    assert stored == before


@pytest.mark.asyncio
async def test_report_chat_without_a_tier_stays_locked(monkeypatch):
    _assert_chat_locked(await _chat_block(monkeypatch, _report()))


@pytest.mark.asyncio
async def test_report_chat_gates_the_users_own_stored_row_too(monkeypatch):
    stored = _report()
    block = await _chat_block(monkeypatch, stored, ref=f"{_TICKER}|{_PERSONA}|r-1",
                              user_id=_UID, user_tier="free")
    _assert_chat_locked(block)
    block = await _chat_block(monkeypatch, stored, ref=f"{_TICKER}|{_PERSONA}|r-1",
                              user_id=_UID, user_tier="pro")
    assert _MEMBERS[0] in block


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["pro", "premium", " PRO "])
async def test_report_chat_keeps_the_whole_block_on_a_paid_plan(tier, monkeypatch):
    stored = _report()
    block = await _chat_block(monkeypatch, stored, user_tier=tier)
    assert _MEMBERS[0] in block and _MEMBERS[1] in block and "SIGNALMARK" in block
    assert CONGRESS_LOCKED_LINE not in block
    # A Free read in between never strips the next paid read (the cache entry is one object).
    _assert_chat_locked(await _chat_block(monkeypatch, stored, user_tier="free"))
    assert _MEMBERS[0] in await _chat_block(monkeypatch, stored, user_tier=tier)


@pytest.mark.asyncio
async def test_report_chat_keeps_a_short_selling_only_insight_when_locked(monkeypatch):
    block = await _chat_block(monkeypatch, _report(_hms(rows=False)), user_tier="free")
    assert "SHORTMARK" in block
    _assert_chat_locked(block)


def test_a_lock_pair_that_does_not_lock_never_reaches_the_model():
    """A stored or legacy card with a non-True lock value: no bare flag in the dump, and the
    existing read-failure notes still work."""
    out = ccr._with_unread_data_said(_report({
        **_hms(rows=False, unavailable=True), "congress_locked": False,
        "congress_tier_required": None}))
    node = out[HMS_KEY]
    assert not any(k in node for k in ("congress_unavailable", *LOCK_KEYS))
    assert node["congress_note"] == ccr._CONGRESS_UNAVAILABLE_NOTE


# ── chat_service hands the caller's plan to the resolver ─────────────────────

class _Captured(Exception):
    pass


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["pro", "free", None])
async def test_resolve_grounding_passes_the_plan_to_the_resolver(tier, monkeypatch):
    seen: Dict[str, Any] = {}

    class _Resolver:
        async def resolve(self, context_type, reference_id, client_context=None,
                          user_id=None, meta=None, user_tier="unset"):
            seen["user_tier"] = user_tier
            return "BLOCK"

    monkeypatch.setattr(ccr, "get_chat_context_resolver", lambda: _Resolver())
    svc = ChatService.__new__(ChatService)
    await svc._resolve_grounding("TICKER_REPORT", "ZQX|warren_buffett", None, _UID, False,
                                 user_tier=tier)
    assert seen == {"user_tier": tier}
    seen.clear()
    await svc._resolve_grounding("TICKER_REPORT", "ZQX|warren_buffett", None, _UID, False)
    assert seen == {"user_tier": None}, "the default must stay LOCKED, never 'unset'"


@pytest.mark.asyncio
@pytest.mark.parametrize("door", ["generate_response", "prepare_stream_generation"])
async def test_both_chat_doors_forward_the_plan(door, monkeypatch):
    seen: Dict[str, Any] = {}

    async def _grounding(self, *args, user_tier=None, **kwargs):
        seen["user_tier"] = user_tier
        raise _Captured

    monkeypatch.setattr(ChatService, "_resolve_grounding", _grounding)
    svc = ChatService.__new__(ChatService)
    with pytest.raises(_Captured):
        await getattr(svc, door)(
            session_id="s-1", user_message="Who in Congress traded it?", session_type="REPORT",
            context_type="TICKER_REPORT", reference_id="ZQX|warren_buffett", user_id=_UID,
            user_tier="premium")
    assert seen == {"user_tier": "premium"}


# ── AST guards: every exit returns through the gate ──────────────────────────

def _fn(tree: ast.AST, name: str) -> ast.AST:
    found = [n for n in ast.walk(tree)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    assert len(found) == 1, f"{name}: {len(found)} definitions"
    return found[0]


def _call_name(node: Any) -> Optional[str]:
    if isinstance(node, ast.Await):
        node = node.value
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)


def _is_user_tier(node: Any) -> bool:
    """`user.get("tier")`, exactly."""
    return (isinstance(node, ast.Call) and _call_name(node) == "get"
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "user"
            and len(node.args) == 1 and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "tier")


def _for_app_kw(call: Any) -> Optional[ast.AST]:
    """The value of a gate call's `for_app=` keyword, or None when it has none."""
    return next((k.value for k in getattr(call, "keywords", []) if k.arg == "for_app"), None)


def _shapes_for_app(call: Any) -> bool:
    """`for_app=True`, exactly: a door the app DRAWS shapes its answer for the app's version."""
    value = _for_app_kw(call)
    return isinstance(value, ast.Constant) and value.value is True


def _never_shapes(call: Any) -> bool:
    """No `for_app`, or `for_app=False`: a server-rendered surface never reads a version."""
    value = _for_app_kw(call)
    return value is None or (isinstance(value, ast.Constant) and value.value is False)


def _captures_app_version(route: Any) -> bool:
    """A parameter defaults to `Depends(capture_client_app_version)`, so the request's
    `X-App-Version` is recorded before the handler (and its gate) runs. Without it the version
    reads as absent and every old app gets the lock it prints as "No congressional trades"."""
    defaults = [*route.args.defaults, *(d for d in route.args.kw_defaults if d is not None)]
    return any(_call_name(d) == "Depends" and d.args and isinstance(d.args[0], ast.Name)
               and d.args[0].id == "capture_client_app_version" for d in defaults)


# What the cached read must never reach, and what the report door must not name before its free
# read: the single-flight map, a join, the delisted check and the billable half (admission,
# pre-charge, charge, generation, refund).
_JOIN_OR_BILL = frozenset({"_USER_GENERATIONS", "_join_logged", "_join_user_generation",
                           "_refuse_if_delisted", "_billable_generation", "_INFLIGHT_REPORTS",
                           "get_delisted_for_symbols", "CreditService", "TickerReportService",
                           "charge_off_loop", "settle_off_loop", "settle_detached",
                           "refund_did_not_happen", "direct_report_charge_ref"})
_CACHED_PATH = "/{ticker}/report/cached"
_GATES = ("_for_caller", "gate_report_congress")


def _is_report_not_found(node: Any) -> bool:
    return (_call_name(node) == "make_error_response" and bool(node.args)
            and isinstance(node.args[0], ast.Attribute)
            and node.args[0].attr == "REPORT_NOT_FOUND")


def _ident(node: Any) -> Optional[str]:
    return getattr(node, "id", None) or getattr(node, "attr", None)


def _names(node: Any, before: Optional[int] = None) -> set:
    """Every Name / Attribute identifier under ``node`` (only those above line ``before``)."""
    return {_ident(n) for n in ast.walk(node) if isinstance(n, (ast.Name, ast.Attribute))
            and (before is None or n.lineno < before)}


def _route_paths(fn: Any) -> List[str]:
    """The paths of a function's `@<router>.<verb>("...")` decorators."""
    return [d.args[0].value for d in fn.decorator_list
            if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
            and d.func.attr in ("get", "post", "put", "patch", "delete")
            and d.args and isinstance(d.args[0], ast.Constant)]


def _routes(tree: ast.AST) -> List[Any]:
    return [fn for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
            and _route_paths(fn)]


def _is_gated_hit(value: Any) -> bool:
    """`_for_caller(hit, user)`, exactly."""
    return (_call_name(value) == "_for_caller" and len(value.args) == 2
            and isinstance(value.args[0], ast.Name) and value.args[0].id == "hit"
            and isinstance(value.args[1], ast.Name) and value.args[1].id == "user")


def _gates_in_a_try(node: Any) -> List[int]:
    """Lines of a gate call in the BODY of a `try` that has an `except`. There a gate error is
    "handled" and the code goes on — on a report door, to the next free path and the charge —
    where it must be a loud 500."""
    return sorted(n.lineno for t in ast.walk(node) if isinstance(t, ast.Try) and t.handlers
                  for stmt in t.body for n in ast.walk(stmt)
                  if isinstance(n, ast.Call) and _call_name(n) in _GATES)


def _route_front_problems(route: Any, where: str) -> List[str]:
    """The front both report routes share: `bad = _refuse_bad_request(...)` (returned as is),
    then `hit = await _free_report(ticker, persona)` answered by `return _for_caller(hit, user)`
    — the free read, gated at the top level of the route, never inside a `try`."""
    problems = []
    bads = [n for n in ast.walk(route) if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "bad" for t in n.targets)]
    if len(bads) != 1 or _call_name(bads[0].value) != "_refuse_bad_request":
        problems.append(f"{where}: `bad` is not the route's one input check")
    hits = [n for n in route.body if isinstance(n, ast.Assign) and len(n.targets) == 1
            and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "hit"
            and isinstance(n.value, ast.Await) and _call_name(n.value) == "_free_report"]
    if len(hits) != 1 or sum(_call_name(n) == "_free_report" for n in ast.walk(route)
                             if isinstance(n, ast.Call)) != 1:
        return problems + [f"{where}: no single top-level `hit = await _free_report(...)`"]
    at = route.body.index(hits[0])
    answer = route.body[at + 1] if at + 1 < len(route.body) else None
    if not (isinstance(answer, ast.If) and not answer.orelse and len(answer.body) == 1
            and isinstance(answer.body[0], ast.Return) and _is_gated_hit(answer.body[0].value)
            and ast.unparse(answer.test) == "hit is not None"):
        problems.append(f"{where}: a free hit is not answered by `return _for_caller(hit, user)`")
    return problems


def _billable_route_problems(route: Any) -> List[str]:
    """`get_ticker_report`: every exit gated (the free hit, both joins, the leader) or an error
    Response; the free read before anything that joins or bills; and NO cached read of its own —
    no flag, no 404 on a miss: one door for that read."""
    problems = _route_front_problems(route, "report door")
    gated = 0
    for ret in (n for n in ast.walk(route) if isinstance(n, ast.Return)):
        value = ret.value
        if isinstance(value, ast.Name) and value.id in ("bad", "refusal"):
            continue
        if _call_name(value) == "_for_caller" and len(value.args) == 2 \
                and isinstance(value.args[1], ast.Name) and value.args[1].id == "user":
            gated += 1
            continue
        problems.append(f"report door: line {ret.lineno} returns "
                        f"{ast.unparse(value) if value else None} ungated")
    if gated != 4:   # the free hit, join (first read), join (second read), leader
        problems.append(f"report door: {gated} gated returns, expected 4")
    hit_line = next((n.lineno for n in route.body if isinstance(n, ast.Assign)
                     and _call_name(n.value) == "_free_report"), None)
    early = sorted(_names(route, hit_line) & _JOIN_OR_BILL) if hit_line else []
    if early:
        problems.append(f"report door: {early} come before the free read")
    flags = [a.arg for a in [*route.args.args, *route.args.kwonlyargs] if "cache" in a.arg]
    if flags or "cache_only" in _names(route):
        problems.append(f"report door: a cache-only flag {flags} on the billable route")
    if any(_is_report_not_found(n) for n in ast.walk(route)):
        problems.append("report door: answers a miss with REPORT_NOT_FOUND (a second cached read)")
    if not _captures_app_version(route):
        problems.append("get_ticker_report does not capture X-App-Version")
    return problems


def _cached_route_problems(route: Any) -> List[str]:
    """`get_cached_ticker_report`: every exit is the input check, the gated free hit or the
    404 that ends it; it awaits the free read alone and names nothing that joins or bills."""
    problems = _route_front_problems(route, "cached read")
    if _route_paths(route) != [_CACHED_PATH]:
        problems.append(f"cached read: mounted at {_route_paths(route)}, expected {_CACHED_PATH}")
    rets = [n for n in ast.walk(route) if isinstance(n, ast.Return)]
    gated = [r for r in rets if _is_gated_hit(r.value)]
    misses = [r for r in rets if _is_report_not_found(r.value)]
    for r in rets:
        if r in gated or r in misses or (isinstance(r.value, ast.Name) and r.value.id == "bad"):
            continue
        problems.append(f"cached read: line {r.lineno} returns "
                        f"{ast.unparse(r.value) if r.value else None}")
    if len(gated) != 1:
        problems.append(f"cached read: {len(gated)} gated returns, expected 1 (the free hit)")
    if len(misses) != 1 or route.body[-1] is not misses[0]:
        problems.append("cached read: a miss does not end in its one 404 REPORT_NOT_FOUND")
    awaited = [_call_name(n) for n in ast.walk(route) if isinstance(n, ast.Await)]
    if awaited != ["_free_report"]:
        problems.append(f"cached read: awaits {awaited}, expected only the free read")
    reached = sorted(_names(route) & _JOIN_OR_BILL)
    if reached:
        problems.append(f"cached read: reaches {reached}")
    defaults = [*route.args.defaults, *(d for d in route.args.kw_defaults if d is not None)]
    if not any(_call_name(d) == "Depends" and d.args and isinstance(d.args[0], ast.Name)
               and d.args[0].id == "get_current_user" for d in defaults):
        problems.append("cached read: not account-only (Depends(get_current_user))")
    if not any(isinstance(d, ast.Name) and d.id == "ReportRateLimit" for d in defaults):
        problems.append("cached read: not on the report rate limit (ReportRateLimit)")
    if not _captures_app_version(route):
        problems.append("cached read does not capture X-App-Version")
    return problems


def _free_report_problems(tree: ast.AST) -> List[str]:
    """`_free_report`: both free caches, a VALIDATED hit or None, never a gate (the routes gate,
    outside any `try`), never a join or a charge — and only the two report routes call it."""
    helper = _fn(tree, "_free_report")
    problems = []
    gates = [n.lineno for n in ast.walk(helper) if isinstance(n, ast.Call)
             and _call_name(n) in _GATES]
    if gates:
        problems.append(f"_free_report gates (line {gates}): only the routes gate, outside a try")
    reached = sorted(_names(helper) & _JOIN_OR_BILL)
    if reached:
        problems.append(f"_free_report reaches {reached}")
    readers = {_call_name(n) for n in ast.walk(helper) if isinstance(n, ast.Await)}
    if not {"_check_legacy_report_cache", "get_cached_report"} <= readers:
        problems.append("_free_report no longer reads both free caches")
    rets = [n for n in ast.walk(helper) if isinstance(n, ast.Return)]
    hits = [r for r in rets if isinstance(r.value, ast.Name) and r.value.id == "result"]
    nones = [r for r in rets if isinstance(r.value, ast.Constant) and r.value.value is None]
    validated = [n for n in ast.walk(helper) if isinstance(n, ast.Assign)
                 and _call_name(n.value) == "_validate_report"
                 and ast.unparse(n.targets[0]) == "(result, err)"]
    if len(hits) != 2 or len(validated) != 2 or len(hits) + len(nones) != len(rets) \
            or helper.body[-1] not in nones:
        problems.append("_free_report returns something other than a validated hit or None")
    callers = sorted(fn.name for fn in ast.walk(tree)
                     if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and any(isinstance(n, ast.Call) and _call_name(n) == "_free_report"
                             for n in ast.walk(fn)))
    if callers != ["get_cached_ticker_report", "get_ticker_report"]:
        problems.append(f"_free_report is called by {callers}, expected the two report routes")
    return problems


def _ticker_report_problems(source: str) -> List[str]:
    tree = ast.parse(source)
    problems: List[str] = []
    problems += _billable_route_problems(_fn(tree, "get_ticker_report"))
    problems += _cached_route_problems(_fn(tree, "get_cached_ticker_report"))
    problems += _free_report_problems(tree)
    helper = _fn(tree, "_for_caller")
    final = [n for n in ast.walk(helper) if isinstance(n, ast.Return)]
    gate_calls = [r.value for r in final if _call_name(r.value) == "gate_report_congress"]
    if len(gate_calls) != 1 or not _is_user_tier(gate_calls[0].args[1]):
        problems.append("_for_caller does not gate on user.get('tier')")
    elif not _shapes_for_app(gate_calls[0]):
        problems.append("_for_caller does not shape the answer for the app (for_app=True)")
    passes = [r for r in final if _call_name(r.value) != "gate_report_congress"]
    if any(not (isinstance(r.value, ast.Name) and r.value.id == "answer") for r in passes) \
            or len(passes) != 1:
        problems.append("_for_caller returns something other than the gate or a Response")
    # ONE route answers a cache miss with a 404 instead of generating: the cached read.
    misses = sorted(fn.name for fn in _routes(tree)
                    if any(_is_report_not_found(n) for n in ast.walk(fn)))
    if misses != ["get_cached_ticker_report"]:
        problems.append(f"a cache miss answers 404 in {misses}, expected only the cached read")
    in_try = _gates_in_a_try(tree)
    if in_try:
        problems.append(f"a gate inside a try/except at line(s) {in_try}: a gate error must be "
                        "a loud 500, never a fall-through")
    return problems


_STORED_PDF_FIELDS = ("pdf_status", "pdf_path")


def _pdf_route_problems(pdf_route: Any) -> List[str]:
    """`get_research_report_pdf`: its row read off the event loop; the not-found and deleted
    checks; then the plan check, BEFORE the stored file's `pdf_status` / `pdf_path` are read or
    it is downloaded. Its body: `if row.get("status") != "completed": return <REPORT_NOT_READY>`,
    then `return await _locked_report_pdf(...)` — a locked plan needs a completed report, never
    a stored PDF (asking for one sent the app to /pdf/regenerate, which renders and stores the
    FULL PDF)."""
    problems: List[str] = []
    executes = [n.lineno for n in ast.walk(pdf_route) if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute) and n.func.attr == "execute"]
    if executes or not any(_call_name(n) == "sb_exec" for n in ast.walk(pdf_route)):
        problems.append(f"pdf: the row read is a sync `.execute()` on the event loop {executes}")
    checks = [n for n in ast.walk(pdf_route) if isinstance(n, ast.If)
              and isinstance(n.test, ast.UnaryOp) and isinstance(n.test.op, ast.Not)
              and _call_name(n.test.operand) == "congress_holders_unlocked"
              and _is_user_tier(n.test.operand.args[0])]
    if len(checks) != 1 or checks[0] not in pdf_route.body:
        return problems + ["pdf: no single top-level plan check"]
    check = checks[0]
    stored = [n.lineno for n in ast.walk(pdf_route) if isinstance(n, ast.Constant)
              and n.value in _STORED_PDF_FIELDS]
    downloads = [n.lineno for n in ast.walk(pdf_route)
                 if isinstance(n, ast.Attribute) and n.attr == "download"]
    inside = [n.lineno for n in ast.walk(check) if isinstance(n, ast.Constant)
              and n.value in _STORED_PDF_FIELDS]
    if inside or not stored or not downloads or check.lineno > min(stored + downloads):
        problems.append("pdf: the plan check does not come before the stored file is read")
    deleted = [n.lineno for n in ast.walk(pdf_route) if isinstance(n, ast.Compare)
               and any(isinstance(c, ast.Constant) and c.value == "deleted"
                       for c in n.comparators)]
    if not deleted or min(deleted) > check.lineno:
        problems.append("pdf: the plan check runs before the deleted check")
    body = check.body
    first = body[0] if body else None
    if not (len(body) == 2 and isinstance(first, ast.If) and not first.orelse
            and ast.unparse(first.test) == "row.get('status') != 'completed'"
            and len(first.body) == 1 and isinstance(first.body[0], ast.Return)
            and _call_name(first.body[0].value) == "make_error_response"
            and isinstance(first.body[0].value.args[0], ast.Attribute)
            and first.body[0].value.args[0].attr == "REPORT_NOT_READY"):
        problems.append("pdf: a locked plan is not refused REPORT_NOT_READY on an unfinished report")
    if not (body and isinstance(body[-1], ast.Return)
            and _call_name(body[-1].value) == "_locked_report_pdf"):
        problems.append("pdf: a locked plan is not answered by _locked_report_pdf")
    return problems


def _research_problems(source: str) -> List[str]:
    tree = ast.parse(source)
    problems: List[str] = []
    route = _fn(tree, "get_research_ticker_report")
    names = []
    for ret in (n for n in ast.walk(route) if isinstance(n, ast.Return)):
        name = _call_name(ret.value)
        names.append(name)
        if name == "gate_report_congress":
            if not _is_user_tier(ret.value.args[1]):
                problems.append("ticker-report gate not on user.get('tier')")
            if not _shapes_for_app(ret.value):
                problems.append("ticker-report gate does not shape for the app (for_app=True)")
        elif name != "make_error_response":
            problems.append(f"line {ret.lineno}: ticker-report returns {name} ungated")
    if names.count("gate_report_congress") != 1:
        problems.append("ticker-report: no single gated return")
    if not _captures_app_version(route):
        problems.append("ticker-report does not capture X-App-Version")

    # The research door's one gate is never inside a try/except (a gate error is a loud 500).
    # `_locked_report_pdf`'s IS, on purpose: its except answers DATA_INCOMPLETE — no report body,
    # no stored file and no charge can follow it.
    if _gates_in_a_try(route):
        problems.append(f"ticker-report: a gate inside a try/except at {_gates_in_a_try(route)}")

    pdf_route = _fn(tree, "get_research_report_pdf")
    problems += _pdf_route_problems(pdf_route)

    helper = _fn(tree, "_locked_report_pdf")
    gate_assigns = [n for n in ast.walk(helper) if isinstance(n, ast.Assign)
                    and _call_name(n.value) == "gate_report_congress"
                    and _is_user_tier(n.value.args[1])]
    renders = [n for n in ast.walk(helper) if _call_name(n) == "render_report_pdf"
               and isinstance(n, ast.Call)]
    if len(gate_assigns) != 1 or len(renders) != 1:
        problems.append("locked pdf: no single gate + render")
    else:
        target = gate_assigns[0].targets[0]
        first = renders[0].args[0]
        if not (isinstance(target, ast.Name) and isinstance(first, ast.Name)
                and first.id == target.id):
            problems.append("locked pdf: renders something other than the gated report")
        if not _never_shapes(gate_assigns[0].value):
            problems.append("locked pdf: shaped for an app version (the server renders it)")
    if any(isinstance(n, ast.Attribute) and n.attr in ("upload", "download")
           for n in ast.walk(helper)):
        problems.append("locked pdf: touches Storage")
    incomplete = [n for n in ast.walk(helper) if isinstance(n, ast.Call)
                  and _call_name(n) == "make_error_response" and n.args
                  and isinstance(n.args[0], ast.Attribute) and n.args[0].attr == "DATA_INCOMPLETE"]
    if len(incomplete) != 2 or not all(
            any(k.arg == "user_message" and isinstance(k.value, ast.Name)
                and k.value.id == "_PDF_UNAVAILABLE_MESSAGE" for k in call.keywords)
            for call in incomplete):
        problems.append("locked pdf: a DATA_INCOMPLETE answer without the PDF's own user_message")
    return problems


def _resolver_problems(source: str) -> List[str]:
    tree = ast.parse(source)
    problems: List[str] = []
    fn = _fn(tree, "_resolve_ticker_report")
    assigns = [n for n in ast.walk(fn) if isinstance(n, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == "report" for t in n.targets)]
    gates = [a for a in assigns if _call_name(a.value) == "gate_report_congress"]
    if len(gates) != 1:
        return ["resolver: no single `report = gate_report_congress(...)`"]
    gate_line = gates[0].lineno
    call = gates[0].value
    if not (isinstance(call.args[1], ast.Name) and call.args[1].id == "user_tier"):
        problems.append("resolver: the gate does not read user_tier")
    if not _never_shapes(call):
        problems.append("resolver: shaped for an app version (the server renders the grounding)")
    if max(a.lineno for a in assigns) != gate_line:
        problems.append("resolver: `report` is reassigned after the gate")
    readers = {"_flatten_for_grounding", "_report_figures_lead", "_thesis_lead",
               "_competitor_lead", "_report_date", "_with_unread_data_said"}
    for node in ast.walk(fn):
        if _call_name(node) in readers and node.lineno < gate_line:
            problems.append(f"resolver: {_call_name(node)} reads the report before the gate")
    resolve = _fn(tree, "resolve")
    if not any(_call_name(n) == "_resolve_ticker_report" and any(
            k.arg == "user_tier" and isinstance(k.value, ast.Name) and k.value.id == "user_tier"
            for k in n.keywords) for n in ast.walk(resolve) if isinstance(n, ast.Call)):
        problems.append("resolver: resolve() does not forward user_tier")
    return problems


def _forwards(fn: ast.AST, callee: str) -> bool:
    return any(isinstance(n, ast.Call) and _call_name(n) == callee and any(
        k.arg == "user_tier" and isinstance(k.value, ast.Name) and k.value.id == "user_tier"
        for k in n.keywords) for n in ast.walk(fn))


def _chat_service_problems(source: str) -> List[str]:
    tree = ast.parse(source)
    problems = []
    if not _forwards(_fn(tree, "_resolve_grounding"), "resolve"):
        problems.append("_resolve_grounding does not forward user_tier to resolve()")
    for door in ("generate_response", "prepare_stream_generation"):
        if not _forwards(_fn(tree, door), "_resolve_grounding"):
            problems.append(f"{door} does not forward user_tier to _resolve_grounding")
    return problems


_GUARDS = {
    "ticker_report": (_TICKER_REPORT_SRC, _ticker_report_problems),
    "research": (_RESEARCH_SRC, _research_problems),
    "resolver": (_RESOLVER_SRC, _resolver_problems),
    "chat_service": (_CHAT_SERVICE_SRC, _chat_service_problems),
}


@pytest.mark.parametrize("name", sorted(_GUARDS))
def test_every_exit_returns_through_the_gate(name):
    path, check = _GUARDS[name]
    assert check(path.read_text(encoding="utf-8")) == []


# Each mutant breaks ONE exit, in memory only (never on disk: other agents import these files).
_MUTANTS = [
    ("ticker_report", "    if isinstance(answer, Response):\n        return answer\n"
                      "    answer = hide_unknown_yield_capital_allocation(answer)\n"
                      "    return gate_report_congress(answer, user.get(\"tier\"), "
                      "user_id=user.get(\"id\"), for_app=True)",
     "    return answer"),
    # Old apps (2026-12-21): the door stops shaping for the app version, or never records it.
    ("ticker_report", 'user_id=user.get("id"), for_app=True)', 'user_id=user.get("id"))'),
    ("ticker_report", 'user_id=user.get("id"), for_app=True)',
     'user_id=user.get("id"), for_app=False)'),
    ("ticker_report", "    # Market Signals card (`_for_caller`, `REPORT_CONGRESS_LOCK_MIN_APP_VERSION`).\n"
                      "    _app_version: None = Depends(capture_client_app_version),\n",
     "    # Market Signals card (`_for_caller`, `REPORT_CONGRESS_LOCK_MIN_APP_VERSION`).\n"),
    # The cached read (2026-12-21): its own path, account-only, the report rate limit, the
    # app's version; it awaits the free read alone and a miss ends in its one 404.
    ("ticker_report", "    # Records X-App-Version, so a hit is shaped for the caller's app like the "
                      "report door's.\n    _app_version: None = Depends(capture_client_app_version),\n",
     ""),
    ("ticker_report", "    # The SAME instance as the report door: one `report:` window per caller for "
                      "both routes.\n    _rate: None = ReportRateLimit,\n", ""),
    ("ticker_report", "    user: dict = Depends(get_current_user),  # account-only, exactly like the "
                      "report door\n", "    user: dict = None,\n"),
    ("ticker_report", '@router.get("/{ticker}/report/cached")', '@router.get("/{ticker}/report/peek")'),
    ("ticker_report", "    return make_error_response(\n        ErrorCode.REPORT_NOT_FOUND,\n",
     "    make_error_response(\n        ErrorCode.REPORT_NOT_FOUND,\n"),
    ("ticker_report", "        ErrorCode.REPORT_NOT_FOUND,\n        message=f\"no cached report",
     "        ErrorCode.SYSTEM_BUSY,\n        message=f\"no cached report"),
    ("ticker_report", "    logger.info(\n        \"Report %s/%s cached read",
     "    leader = _USER_GENERATIONS.get((str(user[\"id\"]), ticker, persona))\n"
     "    if leader is not None:\n"
     "        return _for_caller(await _join_logged(leader, ticker, persona, user), user)\n"
     "    logger.info(\n        \"Report %s/%s cached read"),
    ("ticker_report", "    logger.info(\n        \"Report %s/%s cached read",
     "    return _for_caller(await _billable_generation(ticker, persona, user), user)\n"
     "    logger.info(\n        \"Report %s/%s cached read"),
    ("ticker_report", "    logger.info(\n        \"Report %s/%s cached read",
     "    await charge_off_loop(CreditService(), user[\"id\"])\n"
     "    logger.info(\n        \"Report %s/%s cached read"),
    ("ticker_report", "    hit = await _free_report(ticker, persona)\n    if hit is not None:\n"
                      "        return _for_caller(hit, user)\n\n    logger.info(",
     "    refusal = await _refuse_if_delisted(ticker, persona, user)\n"
     "    if refusal is not None:\n        return refusal\n"
     "    hit = await _free_report(ticker, persona)\n    if hit is not None:\n"
     "        return _for_caller(hit, user)\n\n    logger.info("),
    ("ticker_report", "        return _for_caller(hit, user)\n\n    logger.info(",
     "        return hit\n\n    logger.info("),
    ("ticker_report", "        return _for_caller(hit, user)\n\n    logger.info(",
     "        try:\n            return _for_caller(hit, user)\n        except Exception:\n"
     "            logger.warning(\"gate failed\")\n\n    logger.info("),
    # The billable route: no cached read of its own (no flag, no 404 on a miss), its free hit
    # gated at the top level, never inside a try/except (item 2's fall-through into billing).
    ("ticker_report", "    _rate: None = ReportRateLimit,\n    # Records X-App-Version: a plan",
     "    _rate: None = ReportRateLimit,\n    cache_only: bool = False,\n"
     "    # Records X-App-Version: a plan"),
    ("ticker_report", "        return _for_caller(hit, user)\n\n    # ── PER-USER SINGLE-FLIGHT",
     "        return _for_caller(hit, user)\n    if persona.endswith(\"_cached\"):\n"
     "        return make_error_response(ErrorCode.REPORT_NOT_FOUND, message=\"x\")\n\n"
     "    # ── PER-USER SINGLE-FLIGHT"),
    ("ticker_report", "        return _for_caller(hit, user)\n\n    # ── PER-USER SINGLE-FLIGHT",
     "        return hit\n\n    # ── PER-USER SINGLE-FLIGHT"),
    ("ticker_report", "    hit = await _free_report(ticker, persona)\n    if hit is not None:\n"
                      "        return _for_caller(hit, user)\n\n    # ── PER-USER SINGLE-FLIGHT",
     "    hit = await _free_report(ticker, persona)\n    if hit is not None:\n"
     "        try:\n            return _for_caller(hit, user)\n        except Exception as e:\n"
     "            logger.warning(\"Legacy cache check failed: %s\", e)\n\n"
     "    # ── PER-USER SINGLE-FLIGHT"),
    # The shared free read: never gates (its FREE PATH 1 sits in a try/except), never serves an
    # unvalidated row, and only the two report routes call it.
    ("ticker_report", "            if err is None:\n                return result\n",
     "            if err is None:\n                return _for_caller(result, {\"tier\": None})\n"),
    ("ticker_report", "        if err is None:\n            return result\n        # A MISS",
     "        if err is None:\n            return cached\n        # A MISS"),
    ("ticker_report", "\n\nasync def _refuse_if_delisted(",
     "\n\n@router.get(\"/{ticker}/report/peek\")\n"
     "async def peek(ticker: str, persona: str, user: dict = Depends(get_current_user)):\n"
     "    hit = await _free_report(ticker, persona)\n    return _for_caller(hit, user)\n"
     "\n\nasync def _refuse_if_delisted("),
    ("ticker_report", "        return _for_caller(result, user)\n    finally:",
     "        return result\n    finally:"),
    ("ticker_report", "    leader = _USER_GENERATIONS.get(key)\n    if leader is not None:\n"
                      "        return _for_caller(await _join_logged(leader, ticker, persona, user), user)\n\n"
                      "    # ── DELISTED",
     "    leader = _USER_GENERATIONS.get(key)\n    if leader is not None:\n"
     "        return await _join_logged(leader, ticker, persona, user)\n\n    # ── DELISTED"),
    ("ticker_report", "    if leader is not None:\n        return _for_caller(await _join_logged("
                      "leader, ticker, persona, user), user)\n    fut",
     "    if leader is not None:\n        return await _join_logged(leader, ticker, persona, user)"
     "\n    fut"),
    ("research", 'user_id=user["id"], for_app=True)', 'user_id=user["id"])'),
    ("research", "    _app_version: None = Depends(capture_client_app_version),\n", ""),
    # …and a server-rendered surface starts reading the app version.
    ("research", '        gated = gate_report_congress(report, user.get("tier"), user_id=user["id"])',
     '        gated = gate_report_congress(report, user.get("tier"), user_id=user["id"], '
     'for_app=True)'),
    ("resolver", "        report = gate_report_congress(report, user_tier, user_id=user_id)\n",
     "        report = gate_report_congress(report, user_tier, user_id=user_id, for_app=True)\n"),
    ("research", "    return gate_report_congress(payload, user.get(\"tier\"), user_id=user[\"id\"], "
                 "for_app=True)",
     "    return payload"),
    ("research", "    return gate_report_congress(payload, user.get(\"tier\"), user_id=user[\"id\"], "
                 "for_app=True)",
     "    try:\n        return gate_report_congress(payload, user.get(\"tier\"), "
     "user_id=user[\"id\"], for_app=True)\n    except Exception:\n"
     "        logger.warning(\"gate failed\")"),
    # The GET /pdf route's plan check (the regenerate route has its own, pinned by behaviour:
    # test_a_locked_plan_never_regenerates_the_full_pdf).
    ("research", "    if not congress_holders_unlocked(user.get(\"tier\")):\n        # The stored PDF",
     "    if False:\n        # The stored PDF"),
    ("research", "        pdf_bytes = await render_report_pdf(gated, ",
     "        pdf_bytes = await render_report_pdf(report, "),
    # The locked PDF (2026-12-21): a completed report, never the stored file's state; its row read
    # off the loop; its failures in the PDF's own words.
    ("research", "        if row.get(\"status\") != \"completed\":\n", "        if False:\n"),
    ("research", "        if row.get(\"status\") != \"completed\":\n",
     "        if row.get(\"status\") != \"completed\" or row.get(\"pdf_status\") != \"ready\":\n"),
    ("research", "                ErrorCode.REPORT_NOT_READY,\n"
                 "                message=f\"Report status={row.get('status')!r}\",\n",
     "                ErrorCode.DATA_INCOMPLETE,\n"
     "                message=f\"Report status={row.get('status')!r}\",\n"),
    ("research", "    result = await sb_exec(\n        supabase.table(\"research_reports\").select(\n"
                 "            \"id, status, pdf_path, pdf_status\"\n"
                 "        ).eq(\"id\", report_id).eq(\"user_id\", user[\"id\"]).maybe_single()\n    )\n",
     "    result = supabase.table(\"research_reports\").select(\n"
     "        \"id, status, pdf_path, pdf_status\"\n"
     "    ).eq(\"id\", report_id).eq(\"user_id\", user[\"id\"]).maybe_single().execute()\n"),
    ("research", "                    message=\"ticker_report_data missing for the locked PDF\",\n"
                 "                    user_message=_PDF_UNAVAILABLE_MESSAGE,\n",
     "                    message=\"ticker_report_data missing for the locked PDF\",\n"),
    ("research", "                message=\"The PDF could not be rendered\",\n"
                 "                user_message=_PDF_UNAVAILABLE_MESSAGE,\n",
     "                message=\"The PDF could not be rendered\",\n"),
    ("resolver", "        report = gate_report_congress(report, user_tier, user_id=user_id)\n",
     ""),
    ("resolver", "                user_tier=user_tier,\n", ""),
    ("chat_service", "            meta=meta, user_tier=user_tier,", "            meta=meta,"),
    ("chat_service", "            meta_out=grounding_meta, user_tier=user_tier,\n        )\n"
                     "        # The report chat's mode voice (None outside a REPORT session) — "
                     "logged once per turn.\n        voice_key = self._log_report_voice("
                     "session_id, session_type, report_persona_key, reference_id)\n\n"
                     "        # Off the loop",
     "            meta_out=grounding_meta,\n        )\n"
     "        # The report chat's mode voice (None outside a REPORT session) — "
     "logged once per turn.\n        voice_key = self._log_report_voice("
     "session_id, session_type, report_persona_key, reference_id)\n\n"
     "        # Off the loop"),
]


@pytest.mark.parametrize("name, old, new", _MUTANTS)
def test_each_source_mutant_is_caught(name, old, new):
    path, check = _GUARDS[name]
    source = path.read_text(encoding="utf-8")
    assert source.count(old) == 1, f"mutant anchor not unique in {path.name}: {old!r}"
    assert check(source.replace(old, new)) != [], f"{name} guard missed: {old!r}"


def _move_block(source: str, start: str, end: str, before: str) -> str:
    """The text from ``start`` up to ``end``, cut out and pasted in front of ``before``
    (in memory)."""
    assert source.count(start) == 1 and source.count(end) == 1, (start, end)
    a = source.index(start)
    b = source.index(end, a)
    block, rest = source[a:b], source[:a] + source[b:]
    assert rest.count(before) == 1, before
    at = rest.index(before)
    return rest[:at] + block + rest[at:]


@pytest.mark.parametrize("before", [
    "    # Re-read after the await above",              # after the first join and the delisted check
    "    refusal = await _refuse_if_delisted(",          # after the first single-flight read
    "    fut: \"asyncio.Future[Any]\" = ",              # after both joins: right before the leader
])
def test_a_free_read_moved_after_a_join_or_the_charge_is_caught(before):
    """The report door's free read must come before anything that joins, checks a delisting or
    bills: a hit served after them is a free report that was refused, joined or charged."""
    source = _TICKER_REPORT_SRC.read_text(encoding="utf-8")
    moved = _move_block(source, "    # ── FREE PATHS (`_free_report`)",
                        "    # ── PER-USER SINGLE-FLIGHT", before)
    assert _ticker_report_problems(moved) != []


def test_a_cached_read_answering_before_its_free_read_is_caught():
    """The cached read's 404 moved above its free read: every read is a miss."""
    source = _TICKER_REPORT_SRC.read_text(encoding="utf-8")
    moved = _move_block(source, "    logger.info(\n        \"Report %s/%s cached read",
                        "\n\nasync def _refuse_if_delisted(",
                        "    hit = await _free_report(ticker, persona)\n    if hit is not None:\n"
                        "        return _for_caller(hit, user)\n\n\n\nasync def _refuse_if_delisted(")
    ast.parse(moved)
    assert _ticker_report_problems(moved) != []


@pytest.mark.parametrize("before", [
    "    try:\n        pdf_bytes = await asyncio.to_thread(",   # behind the stored file's checks
    "    if row.get(\"status\") == \"deleted\":",              # in front of the deleted check
])
def test_a_pdf_plan_check_moved_out_of_place_is_caught(before):
    source = _RESEARCH_SRC.read_text(encoding="utf-8")
    moved = _move_block(
        source, "    if not congress_holders_unlocked(user.get(\"tier\")):\n        # The stored PDF",
        "    if row.get(\"pdf_status\") != \"ready\" or not row.get(\"pdf_path\"):", before)
    assert _research_problems(moved) != []


# `_free_report` holds both free cache reads (shared by the two report routes since 2026-12-21).
# The last three return the stored FULL PDF's bytes (with Congress names) to their caller
# (2026-12-22, the PDF's second half): a route reaching one must be gated like the rest.
_REPORT_READERS = {"get_cached_report", "_check_legacy_report_cache", "_free_report",
                   "_billable_generation", "generate_fresh_report", "_locked_report_pdf",
                   "_generate_report_pdf", "_store_report_pdf", "_rerender_stale_pdf",
                   "_pdf_single_flight"}
_GATED_ROUTES = {
    "app/api/v1/endpoints/ticker_report.py::get_ticker_report",
    "app/api/v1/endpoints/ticker_report.py::get_cached_ticker_report",
    "app/api/v1/endpoints/research.py::get_research_ticker_report",
    "app/api/v1/endpoints/research.py::get_research_report_pdf",
}
_NO_CONTENT_ROUTES = {
    # Re-renders the STORED (full) PDF and answers only {pdf_status}; a plan without Congress
    # is refused before any render (test_a_locked_plan_never_regenerates_the_full_pdf).
    "app/api/v1/endpoints/research.py::regenerate_research_report_pdf",
}


def _report_reading_routes(sources: Dict[str, str]) -> set:
    """Every route handler (a `@<router>.get/post/...` function) that reaches report content:
    the JSONB column by name, a report cache, or a generation."""
    found = set()
    for rel, source in sources.items():
        for fn in ast.walk(ast.parse(source)):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                       and d.func.attr in ("get", "post", "put", "patch", "delete")
                       for d in fn.decorator_list):
                continue
            if any(_call_name(n) in _REPORT_READERS for n in ast.walk(fn)) or any(
                    isinstance(n, ast.Constant) and isinstance(n.value, str)
                    and "ticker_report_data" in n.value for n in ast.walk(fn)):
                found.add(f"{rel}::{fn.name}")
    return found


def _api_sources() -> Dict[str, str]:
    return {str(p.relative_to(_BACKEND)): p.read_text(encoding="utf-8")
            for p in sorted((_BACKEND / "app" / "api").rglob("*.py"))}


def test_every_api_route_that_reads_a_stored_report_is_known():
    """A route that reaches report content must be gated (above) and listed here; one that
    returns none of it is listed with its reason."""
    assert _report_reading_routes(_api_sources()) == _GATED_ROUTES | _NO_CONTENT_ROUTES


@pytest.mark.parametrize("body", [
    "    return await get_cached_report(ticker, 'warren_buffett')",
    "    return await _free_report(ticker, 'warren_buffett')",
    "    return supabase.table('research_reports').select('ticker_report_data').execute().data",
    "    return await _rerender_stale_pdf(ticker, 'u', 'reports/u/x.pdf', supabase)",
    "    return await _store_report_pdf(ticker, 'u', supabase)",
    "    return await _pdf_single_flight((ticker, 'stored:u'), lambda: None)",
])
def test_a_new_route_reading_a_report_is_caught(body):
    sources = _api_sources()
    sources["app/api/v1/endpoints/zz_new.py"] = (
        "@router.get('/x/{ticker}')\nasync def leaky(ticker, supabase=None):\n" + body + "\n")
    assert "app/api/v1/endpoints/zz_new.py::leaky" in _report_reading_routes(sources)


def _stream_door_problems(source: str) -> List[str]:
    tree = ast.parse(source)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and _call_name(n) == "prepare_stream_generation"]
    if not calls:
        return ["the stream door no longer calls prepare_stream_generation"]
    return [f"line {call.lineno}: no user_tier=user.get('tier')" for call in calls
            if not any(k.arg == "user_tier" and _is_user_tier(k.value) for k in call.keywords)]


def test_the_stream_door_passes_the_callers_plan():
    assert _stream_door_problems(_CHAT_EP_SRC.read_text(encoding="utf-8")) == []


def test_the_stream_door_guard_catches_a_dropped_plan():
    """Mutation check: without its `user_tier` keyword the stream door grounds every plan,
    Pro and Max included, on the LOCKED copy, and the guard above must say so."""
    source = _CHAT_EP_SRC.read_text(encoding="utf-8")
    line = '                user_tier=user.get("tier"),\n'
    stream_call = source.index("chat_service.prepare_stream_generation(")
    at = source.index(line, stream_call)
    mutant = source[:at] + source[at + len(line):]
    assert _stream_door_problems(mutant), "the guard missed a stream door with no user_tier"


# ── in-memory behaviour mutants: each must fail a check above ───────────────

def _gate_returns_input(report, tier, *, user_id=None, for_app=False):
    if not isinstance(report, dict):
        raise TypeError("x")
    return report


_REAL_GATE = gate_report_congress


def _gate_mutates(report, tier, *, user_id=None, for_app=False):
    out = _REAL_GATE(report, tier, user_id=user_id, for_app=for_app)
    if out is not report:
        report[HMS_KEY] = out[HMS_KEY]       # writes the gated card INTO the stored report
        return report
    return out


@pytest.mark.parametrize("tier", _LOCKED_TIERS)
def test_mutant_a_gate_that_returns_its_input_fails_the_contract(tier):
    with pytest.raises(AssertionError):
        _check_locked_contract(_gate_returns_input, tier)


def _gate_that_forgets_the_insight(report, tier, *, user_id=None):
    out = _REAL_GATE(report, tier, user_id=user_id)
    if out is not report and isinstance(out.get(HMS_KEY), dict):
        out[HMS_KEY]["insight"] = report[HMS_KEY].get("insight", "")
    return out


def _gate_that_keeps_the_failed_feed_flag(report, tier, *, user_id=None):
    out = _REAL_GATE(report, tier, user_id=user_id)
    if out is not report and isinstance(out.get(HMS_KEY), dict):
        out[HMS_KEY]["congress_unavailable"] = report[HMS_KEY].get("congress_unavailable")
    return out


@pytest.mark.parametrize("mutant", [_gate_that_forgets_the_insight,
                                    _gate_that_keeps_the_failed_feed_flag])
def test_mutant_a_partial_gate_fails_the_contract(mutant):
    with pytest.raises(AssertionError):
        _check_locked_contract(mutant, "free")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
async def test_mutant_a_gate_that_returns_its_input_is_caught_on_every_path(path, monkeypatch):
    monkeypatch.setattr(tr, "gate_report_congress", _gate_returns_input)
    with pytest.raises(AssertionError):
        _assert_locked(await _serve(path, _FREE, monkeypatch, _report()))


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
async def test_mutant_an_exit_that_skips_the_gate_is_caught(path, monkeypatch):
    monkeypatch.setattr(tr, "_for_caller", lambda answer, user: answer)
    with pytest.raises(AssertionError):
        _assert_locked(await _serve(path, _FREE, monkeypatch, _report()))


@pytest.mark.asyncio
async def test_mutant_a_gate_that_mutates_poisons_the_cache_and_is_caught(monkeypatch):
    monkeypatch.setattr(tr, "gate_report_congress", _gate_mutates)
    stored = _report()
    _Route(monkeypatch, cached=stored)
    _assert_locked(await tr.get_ticker_report(_TICKER, _PERSONA, user=_FREE))
    with pytest.raises(AssertionError):      # the next Pro read lost the trades
        _assert_full(await tr.get_ticker_report(_TICKER, _PERSONA, user=_PRO))


@pytest.mark.parametrize("tier", ["free", None])
def test_mutant_a_gate_that_mutates_is_caught_by_the_copy_check(tier):
    with pytest.raises(AssertionError):
        _check_input_unchanged(_gate_mutates, tier)


def _gate_mutates_nested(report, tier, *, user_id=None):
    """Subtler: returns a proper copy but empties the stored trades list on the way."""
    out = _REAL_GATE(report, tier, user_id=user_id)
    hms = report.get(HMS_KEY)
    if out is not report and isinstance(hms, dict) and isinstance(hms.get("congress"), dict):
        hms["congress"]["trades"].clear()
    return out


def test_mutant_a_gate_that_empties_the_stored_trades_is_caught():
    with pytest.raises(AssertionError):
        _check_input_unchanged(_gate_mutates_nested, "free")


@pytest.mark.asyncio
async def test_mutant_ungated_research_and_chat_exits_are_caught(monkeypatch, research_fakes):
    monkeypatch.setattr(research_ep, "gate_report_congress", _gate_returns_input)
    resp = await research_ep.get_research_ticker_report(
        "r-1", user=_FREE, supabase=_Supabase(_research_row(_report())))
    with pytest.raises(AssertionError):
        _assert_locked(resp)

    monkeypatch.setattr(ccr, "gate_report_congress", _gate_returns_input)
    block = await _chat_block(monkeypatch, _report(), user_tier="free")
    with pytest.raises(AssertionError):
        _assert_chat_locked(block)


@pytest.mark.asyncio
async def test_mutant_an_ungated_locked_pdf_is_caught(monkeypatch):
    renders = _Renders(monkeypatch)
    monkeypatch.setattr(research_ep, "gate_report_congress", _gate_returns_input)
    await research_ep.get_research_report_pdf(
        "r-1", user=_FREE, supabase=_Supabase(_research_row(_report())))
    with pytest.raises(AssertionError):
        _assert_locked(renders.calls[0][0])


# ── OLD APPS: no Hidden Market Signals card before the lock card (owner 2026-12-21) ─────────
#
# "Hide card on old versions (Recommended)". Every shipped version (1.0 to 1.05) ignores
# `congress_locked` and prints "No congressional trades in the last 12 months." over a withheld
# block — false whenever there were trades. Both report doors gate with `for_app=True`: a plan
# without Congress on an app below 1.06 gets `hidden_market_signals: null`, which every shipped
# DTO decodes as nil and hides. Paid plans, 1.06+ and an unread header are unchanged.

@contextlib.contextmanager
def _app_version(header: Optional[str]):
    """This request's `X-App-Version`, recorded through the production setter (the one
    `capture_client_app_version` calls) and restored afterwards."""
    token = cav._client_app_version.set(None)
    try:
        cav.set_client_app_version(header)
        yield
    finally:
        cav._client_app_version.reset(token)


# Every shipped marketing version, and other spellings the parser reads as below 1.06.
_OLD_APPS = ["1.0", "1.01", "1.02", "1.03", "1.04", "1.05", "1.5", "1.0.9", "1.05.9",
             " 1.05 ", "0.9"]
_NEW_APPS = ["1.06", "1.6", "1.6.0", "1.06.1", "1.07", "1.10", "2.0"]
# No header, or one `client_is_older_than` cannot read: the lock card (it fails open).
_UNREAD_APPS = [None, "", "   ", "garbage", "1.05 (19)", "v1.05", "1.05.0.1", "1.05-beta",
                "1.05" + " " * 29]   # 33 characters: dropped as absent, never parsed as 1.05


def _assert_no_card(body: Any, stored: Dict[str, Any]) -> None:
    """An old app's report on a plan without Congress: the stored report with a null card
    (the module every shipped version hides), and nothing of the block anywhere."""
    assert isinstance(body, dict), type(body)
    assert HMS_KEY in body and body[HMS_KEY] is None, body.get(HMS_KEY)
    assert {k: v for k, v in body.items() if k != HMS_KEY} == \
        {k: v for k, v in stored.items() if k != HMS_KEY}
    text = json.dumps(body)
    for marker in (*_LEAK_MARKERS, "congress_locked", "percent_of_float"):
        assert marker not in text, marker


def test_the_lock_card_ships_in_1_06():
    assert REPORT_CONGRESS_LOCK_MIN_APP_VERSION == (1, 6, 0) == parse_app_version("1.06")
    # A tuple: `client_is_older_than` compares tuples, and a string raises on every request.
    assert type(REPORT_CONGRESS_LOCK_MIN_APP_VERSION) is tuple
    with _app_version("1.05"):                 # the live version on 2026-12-21
        assert client_is_older_than(REPORT_CONGRESS_LOCK_MIN_APP_VERSION)
    with _app_version("1.06"):
        assert not client_is_older_than(REPORT_CONGRESS_LOCK_MIN_APP_VERSION)


@pytest.mark.parametrize("header", _OLD_APPS)
@pytest.mark.parametrize("tier", ["free", None, "", "gold"])
def test_an_old_app_on_a_plan_without_congress_gets_no_card(header, tier):
    stored = _report(_hms(unavailable=True))
    before = copy.deepcopy(stored)
    with _app_version(header):
        out = gate_report_congress(stored, tier, user_id=_UID, for_app=True)
    assert out is not stored, "a copy: the stored report keeps its card"
    _assert_no_card(out, before)
    assert stored == before


@pytest.mark.parametrize("header", [*_NEW_APPS, *_UNREAD_APPS])
def test_a_new_or_unread_app_gets_the_lock_card(header):
    stored = _report(_hms(unavailable=True))
    before = copy.deepcopy(stored)
    with _app_version(header):
        _assert_locked(gate_report_congress(stored, "free", user_id=_UID, for_app=True))
    assert stored == before


@pytest.mark.parametrize("header", [*_OLD_APPS, *_NEW_APPS, None])
@pytest.mark.parametrize("tier", _PAID_TIERS)
def test_a_paid_plan_keeps_the_whole_card_on_every_app(header, tier):
    stored = _report()
    with _app_version(header):
        assert gate_report_congress(stored, tier, user_id=_UID, for_app=True) is stored


@pytest.mark.parametrize("header", ["1.0", "1.05"])
@pytest.mark.parametrize("kwargs", [{}, {"for_app": False}])
def test_a_server_rendered_surface_never_reads_the_app_version(header, kwargs):
    """The PDF and the report chat are drawn by the server (the default): an old app still
    reads the lock line there, never a missing section."""
    with _app_version(header):
        _assert_locked(gate_report_congress(_report(), "free", user_id=_UID, **kwargs))


@pytest.mark.parametrize("rows", [True, False])
def test_an_old_app_never_learns_whether_the_block_had_rows(rows):
    """Hidden either way: a card shown only for an empty block would tell an old app there were
    trades whenever it is missing."""
    with _app_version("1.05"):
        out = gate_report_congress(_report(_hms(rows)), "free", for_app=True)
    assert out[HMS_KEY] is None


@pytest.mark.parametrize("hms", ["absent", None])
def test_an_old_app_report_without_a_card_is_the_report_itself(hms):
    stored = _report(hms)
    with _app_version("1.05"):
        assert gate_report_congress(stored, "free", for_app=True) is stored


@pytest.mark.parametrize("bad", [["x"], "junk", 7, True])
def test_an_old_app_report_with_a_malformed_card_gets_no_card(bad):
    with _app_version("1.05"):
        assert gate_report_congress(_report(bad), "free", for_app=True)[HMS_KEY] is None


def test_an_old_app_card_drop_is_logged_with_its_identifiers(caplog):
    with caplog.at_level(logging.INFO, logger=gate_mod.logger.name), _app_version("1.05"):
        gate_report_congress(_report(), "free", user_id=_UID, for_app=True)
    [line] = [r.getMessage() for r in caplog.records if "before the lock card" in r.getMessage()]
    assert _UID in line and _TICKER in line and "(1, 5, 0)" in line and "'free'" in line


@pytest.mark.parametrize("route", [tr.get_ticker_report, tr.get_cached_ticker_report,
                                   research_ep.get_research_ticker_report])
def test_both_report_doors_record_the_app_version(route):
    """Without the dependency nothing records `X-App-Version`, every old app reads as unknown
    and gets the lock card it prints as "No congressional trades"."""
    param = inspect.signature(route).parameters["_app_version"]
    assert param.default.dependency is capture_client_app_version


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("header", ["1.0", "1.05"])
async def test_every_report_return_hides_the_card_from_an_old_app(path, header, monkeypatch):
    stored = _report(_hms(unavailable=True))
    before = copy.deepcopy(stored)
    with _app_version(header):
        body = await _serve(path, _FREE, monkeypatch, stored)
    _assert_no_card(body, before)
    assert stored == before


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("header", ["1.06", None, "1.05 (19)"])
async def test_every_report_return_locks_for_a_new_or_unread_app(path, header, monkeypatch):
    with _app_version(header):
        _assert_locked(await _serve(path, _FREE, monkeypatch, _report()))


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("header", ["1.05", "1.06"])
async def test_every_report_return_is_whole_for_a_paid_plan_on_any_app(path, header, monkeypatch):
    stored = _report()
    before = copy.deepcopy(stored)
    with _app_version(header):
        _assert_full(await _serve(path, _PRO, monkeypatch, stored))
    assert stored == before


@pytest.mark.asyncio
@pytest.mark.parametrize("leader_app, joiner_app", [("1.05", "1.06"), ("1.06", "1.05")])
async def test_a_leader_and_its_joiner_are_each_shaped_for_their_own_app(
        leader_app, joiner_app, monkeypatch):
    """One Free account, two installs (1.05 and 1.06), one generation: each answer is shaped
    on the way out of ITS request; the single-flight future keeps the full report."""
    stored = _report()
    before = copy.deepcopy(stored)
    release = asyncio.Event()
    _Route(monkeypatch)

    async def _slow_generation(ticker, persona, user):
        await release.wait()
        return stored

    monkeypatch.setattr(tr, "_billable_generation", _slow_generation)
    with _app_version(leader_app):          # a task copies the context it is created in
        leader = asyncio.create_task(tr.get_ticker_report(_TICKER, _PERSONA, user=_FREE))
    await asyncio.sleep(0)
    fut = tr._USER_GENERATIONS[(_UID, _TICKER, _PERSONA)]
    with _app_version(joiner_app):
        joiner = asyncio.create_task(tr.get_ticker_report(_TICKER, _PERSONA, user=_FREE))
    await asyncio.sleep(0)
    release.set()
    led, joined = await asyncio.gather(leader, joiner)

    for body, version in ((led, leader_app), (joined, joiner_app)):
        if version == "1.05":
            _assert_no_card(body, before)
        else:
            _assert_locked(body)
    assert fut.result() is stored and stored == before


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["1.0", "1.05"])
@pytest.mark.parametrize("user", [_FREE, _NO_TIER])
async def test_the_research_door_hides_the_card_from_an_old_app(header, user, research_fakes):
    stored = _report(_hms(unavailable=True))
    row = _research_row(stored)
    before = copy.deepcopy(row)
    with _app_version(header):
        resp = await research_ep.get_research_ticker_report(
            "r-1", user=user, supabase=_Supabase(row))
    _assert_no_card(resp, before["ticker_report_data"])
    assert row == before


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["1.06", None, "junk"])
async def test_the_research_door_locks_for_a_new_or_unread_app(header, research_fakes):
    with _app_version(header):
        resp = await research_ep.get_research_ticker_report(
            "r-1", user=_FREE, supabase=_Supabase(_research_row(_report())))
    _assert_locked(resp)


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["1.05", "1.06"])
async def test_the_research_door_is_whole_for_a_paid_plan_on_any_app(header, research_fakes):
    stored = _report()
    with _app_version(header):
        resp = await research_ep.get_research_ticker_report(
            "r-1", user=_PRO, supabase=_Supabase(_research_row(stored)))
    assert resp is stored


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["1.0", "1.05"])
async def test_the_locked_pdf_prints_the_lock_for_an_old_app_too(header, monkeypatch):
    renders = _Renders(monkeypatch)
    with _app_version(header):
        resp = await research_ep.get_research_report_pdf(
            "r-1", user=_FREE, supabase=_Supabase(_research_row(_report())))
    assert resp.status_code == 200
    [(rendered, _fair_value)] = renders.calls
    _assert_locked(rendered)


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["1.0", "1.05"])
async def test_report_chat_gets_the_lock_note_for_an_old_app_too(header, monkeypatch):
    with _app_version(header):
        block = await _chat_block(monkeypatch, _report(), user_tier="free")
    _assert_chat_locked(block)


# ── the app's DTO reads a null card as no card ───────────────────────────────

def _swift_code(src: str) -> str:
    code = re.sub(r"/\*[\s\S]*?\*/", "", src)
    return re.sub(r"//[^\n]*", "", code)


def _swift_body(code: str, header: str) -> str:
    match = re.search(header, code)
    assert match, header
    start = code.index("{", match.start())
    depth = 0
    for i in range(start, len(code)):
        depth += code[i] == "{"
        depth -= code[i] == "}"
        if depth == 0:
            return code[start:i + 1]
    raise AssertionError(f"unbalanced braces after {header}")


def _report_dto_decodes_a_null_card(src: str) -> bool:
    """`TickerReportAPIResponse` decodes `hidden_market_signals` OPTIONALLY with the
    synthesized decoder (no `init(from:)` in the type or an extension of it): a null card is
    nil, the module the report view leaves out. Comments stripped, the type brace-bound."""
    code = _swift_code(src)
    body = _swift_body(
        code, r"struct\s+TickerReportAPIResponse\s*:\s*(?:nonisolated\s+)?Codable\s*\{")
    optional = re.search(r"\blet\s+hiddenMarketSignals\s*:\s*HiddenMarketSignalsDTO\s*\?", body)
    keyed = re.search(r'\bcase\s+hiddenMarketSignals\s*=\s*"hidden_market_signals"', body)
    extensions = [_swift_body(code[m.start():], r"extension\s+TickerReportAPIResponse\b[^{]*\{")
                  for m in re.finditer(r"\bextension\s+TickerReportAPIResponse\b", code)]
    return bool(optional and keyed) and not any("init(from" in b for b in (body, *extensions))


def test_the_app_decodes_a_null_signals_card_as_no_card():
    src = _IOS_REPORT_DTOS.read_text(encoding="utf-8")
    assert _report_dto_decodes_a_null_card(src)
    # Non-vacuous, in memory: a REQUIRED card fails the whole report's decode on a null…
    field = "let hiddenMarketSignals: HiddenMarketSignalsDTO?"
    key = 'case hiddenMarketSignals = "hidden_market_signals"'
    header = "struct TickerReportAPIResponse: nonisolated Codable {"
    for anchor in (field, key, header):
        assert src.count(anchor) == 1, anchor
    assert not _report_dto_decodes_a_null_card(src.replace(field, field[:-1]))
    # …a wrong wire key reads nil for every plan…
    assert not _report_dto_decodes_a_null_card(
        src.replace(key, 'case hiddenMarketSignals = "hiddenMarketSignals"'))
    # …a hand-written decoder, in the type or an extension, could refuse the null…
    decoder = "\n    init(from decoder: Decoder) throws { fatalError() }\n"
    assert not _report_dto_decodes_a_null_card(src.replace(header, header + decoder))
    assert not _report_dto_decodes_a_null_card(
        src + "\nextension TickerReportAPIResponse {" + decoder + "}\n")
    # …while a comment that names one changes nothing.
    assert _report_dto_decodes_a_null_card(
        src.replace(header, header + "\n    // init(from decoder:) once\n"))


# ── the cached read (owner 2026-12-21): a stored report or 404, never a charge ──────────────
#
# `GET /stocks/{ticker}/report/cached` is the app's re-read after a plan change. It answers
# ONLY from the two free cache paths (`_free_report`, shared with the report door), gated and
# shaped like every other return, else 404 REPORT_NOT_FOUND. It never charges, generates, joins
# a running generation or writes. A PATH of its own: a server that predates it answers 404,
# where it would ignore an unknown QUERY parameter on the billable route and generate.

# Everything past the two free paths: the delisted check, the single-flight join, admission and
# the billable half (pre-charge, charge, generation, refund).
_MONEY_AND_JOIN = ("_billable_generation", "_refuse_if_delisted", "_join_logged",
                   "_join_user_generation", "get_delisted_for_symbols", "CreditService",
                   "TickerReportService", "charge_off_loop", "settle_off_loop",
                   "settle_detached", "refund_did_not_happen", "direct_report_charge_ref")


class _Tripwire:
    """Stands in for what a cached read must never reach. A call or a public attribute read is
    RECORDED (a swallowed raise cannot hide it) and raises."""

    def __init__(self, name: str, reached: List[str]):
        self._name, self._reached = name, reached

    def __call__(self, *args, **kwargs):
        self._reached.append(self._name)
        raise AssertionError(f"a cached read reached {self._name}")

    def __getattr__(self, attr: str):
        if attr.startswith("_"):
            raise AttributeError(attr)
        self._reached.append(f"{self._name}.{attr}")
        raise AssertionError(f"a cached read reached {self._name}.{attr}")


def _trip_everything(monkeypatch) -> List[str]:
    reached: List[str] = []
    for name in _MONEY_AND_JOIN:
        monkeypatch.setattr(tr, name, _Tripwire(name, reached))   # raises if renamed: good
    return reached


async def _cached_read(user: dict) -> Any:
    """A cached read, bounded: a join would wait on its leader, so a hang fails here."""
    return await asyncio.wait_for(tr.get_cached_ticker_report(_TICKER, _PERSONA, user=user),
                                  timeout=2)


def _assert_cached_miss(resp: Any) -> None:
    assert isinstance(resp, JSONResponse) and resp.status_code == 404, resp
    body = json.loads(resp.body)
    assert set(body) == {"error_code", "message", "user_message", "action", "details"}, body
    assert body["error_code"] == "REPORT_NOT_FOUND"
    assert body["details"] == {"ticker": _TICKER, "persona": _PERSONA, "step": "cache_only"}
    assert body["user_message"] and "credit" not in body["user_message"].lower()


def _nothing_started() -> bool:
    return tr._USER_GENERATIONS == {} and tr._INFLIGHT_REPORTS == 0


def test_the_cached_read_is_a_route_and_the_report_door_reads_no_flag():
    """One door for the read: its own route, with the report door's dependencies and nothing
    else; the billable route takes no cache-only parameter at all."""
    assert "cache_only" not in inspect.signature(tr.get_ticker_report).parameters
    assert list(inspect.signature(tr.get_cached_ticker_report).parameters) == [
        "ticker", "persona", "user", "_rate", "_app_version"]
    params = inspect.signature(tr.get_cached_ticker_report).parameters
    assert params["user"].default.dependency is get_current_user
    assert params["_rate"].default is ReportRateLimit             # the SAME instance: one window
    assert params["_app_version"].default.dependency is capture_client_app_version


def test_the_app_mounts_exactly_one_cached_read():
    """The REAL app: one GET at the cached path (the cached read), the report door at its own
    path with no cache-only query parameter, and nothing else under either."""
    report = "/api/v1/stocks/{ticker}/report"
    mounted = [(sorted(r.methods), r.path, r.endpoint) for r in app.routes
               if getattr(r, "path", "") in (report, report + "/cached")]
    assert mounted == [(["GET"], report, tr.get_ticker_report),
                       (["GET"], report + "/cached", tr.get_cached_ticker_report)]
    door = next(r for r in app.routes if getattr(r, "path", "") == report)
    assert [q.name for q in door.dependant.query_params] == ["persona"]
    cached = next(r for r in app.routes if getattr(r, "path", "") == report + "/cached")
    assert [q.name for q in cached.dependant.query_params] == ["persona"]


def test_the_cached_path_reaches_the_cached_read_first():
    """Starlette tries routes in include order and the stocks router comes first: none of its
    patterns may capture the cached path (or the report door's)."""
    from starlette.routing import Match

    def first(path: str):
        scope = {"type": "http", "path": path, "method": "GET", "root_path": "",
                 "query_string": b"", "headers": []}
        return next(r.endpoint for r in app.router.routes
                    if r.matches(scope)[0] == Match.FULL)

    for ticker in (_TICKER, "BRK.B", "report", "cached"):
        assert first(f"/api/v1/stocks/{ticker}/report/cached") is tr.get_cached_ticker_report
        assert first(f"/api/v1/stocks/{ticker}/report") is tr.get_ticker_report


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["legacy", "cache"])
@pytest.mark.parametrize("user, header, shape", [
    (_FREE, None, "lock"), (_FREE, "1.06", "lock"), (_FREE, "1.05", "none"),
    (_NO_TIER, "1.0", "none"), (_PRO, None, "full"), (_PRO, "1.05", "full"),
])
async def test_the_cached_read_serves_a_stored_report_shaped_like_every_return(
        path, user, header, shape, monkeypatch):
    stored = _report()
    before = copy.deepcopy(stored)
    _Route(monkeypatch, **{"legacy" if path == "legacy" else "cached": stored})
    reached = _trip_everything(monkeypatch)
    with _app_version(header):
        body = await _cached_read(user)
    if shape == "none":
        _assert_no_card(body, before)
    elif shape == "lock":
        _assert_locked(body)
    else:
        _assert_full(body)
        assert body is stored
    assert reached == [] and _nothing_started() and stored == before


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [_FREE, _PRO, _NO_TIER])
async def test_a_cached_read_miss_is_404_and_charges_nothing(user, monkeypatch, caplog):
    _Route(monkeypatch)
    reached = _trip_everything(monkeypatch)
    with caplog.at_level(logging.INFO, logger=tr.logger.name):
        resp = await _cached_read(user)
    _assert_cached_miss(resp)
    assert reached == [] and _nothing_started()
    assert any("cached read" in r.getMessage() and _UID in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize("settled", [False, True])
async def test_the_cached_read_never_joins_a_running_generation(settled, monkeypatch):
    _Route(monkeypatch)
    reached = _trip_everything(monkeypatch)
    leader = asyncio.get_running_loop().create_future()
    if settled:
        leader.set_result(_report())
    tr._USER_GENERATIONS[(_UID, _TICKER, _PERSONA)] = leader
    _assert_cached_miss(await _cached_read(_FREE))
    assert reached == []
    assert tr._USER_GENERATIONS == {(_UID, _TICKER, _PERSONA): leader}
    assert leader.done() is settled and not leader.cancelled()


@pytest.mark.asyncio
async def test_the_cached_read_answers_from_the_cache_while_a_generation_runs(monkeypatch):
    _Route(monkeypatch, cached=_report())
    reached = _trip_everything(monkeypatch)
    leader = asyncio.get_running_loop().create_future()
    tr._USER_GENERATIONS[(_UID, _TICKER, _PERSONA)] = leader
    _assert_locked(await _cached_read(_FREE))
    assert reached == [] and not leader.done()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["legacy", "cache"])
async def test_the_cached_read_treats_an_undecodable_stored_report_as_a_miss(path, monkeypatch):
    _Route(monkeypatch, **{"legacy" if path == "legacy" else "cached": _report()})
    monkeypatch.setattr(tr, "_validate_report", lambda r, t, p: (
        None, make_error_response(ErrorCode.DATA_INCOMPLETE, message="drift")))
    reached = _trip_everything(monkeypatch)
    _assert_cached_miss(await _cached_read(_FREE))
    assert reached == [] and _nothing_started()


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [True, False])
async def test_the_cached_read_survives_a_failing_legacy_read(cached, monkeypatch):
    _Route(monkeypatch, cached=_report() if cached else None)

    async def _boom(ticker, persona):
        raise RuntimeError("research_reports read failed")

    monkeypatch.setattr(tr, "_check_legacy_report_cache", _boom)
    reached = _trip_everything(monkeypatch)
    resp = await _cached_read(_FREE)
    if cached:
        _assert_locked(resp)
    else:
        _assert_cached_miss(resp)
    assert reached == [] and _nothing_started()


@pytest.mark.asyncio
@pytest.mark.parametrize("ticker, persona, code", [
    ("", _PERSONA, "INVALID_INPUT"), ("   ", _PERSONA, "INVALID_INPUT"),
    ("ABCDEFGHIJK", _PERSONA, "INVALID_INPUT"), (_TICKER, "not_a_persona", "INVALID_PERSONA"),
    (_TICKER, "", "INVALID_PERSONA"), (_TICKER, "WARREN_BUFFETT", "INVALID_PERSONA"),
])
async def test_the_cached_read_keeps_the_report_doors_input_checks(ticker, persona, code,
                                                                   monkeypatch):
    reads: List[str] = []

    async def _read(t, p):
        reads.append(t)
        return _report()

    _Route(monkeypatch)
    monkeypatch.setattr(tr, "_check_legacy_report_cache", _read)
    monkeypatch.setattr(tr, "get_cached_report", _read)
    reached = _trip_everything(monkeypatch)
    cached = await tr.get_cached_ticker_report(ticker, persona, user=_FREE)
    door = await tr.get_ticker_report(ticker, persona, user=_FREE)
    assert (cached.status_code, cached.body) == (door.status_code, door.body)
    assert cached.status_code == 400 and json.loads(cached.body)["error_code"] == code
    assert reads == [] and reached == []


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["legacy", "cache"])
async def test_both_routes_serve_the_same_free_hit(path, monkeypatch):
    """One implementation of the free paths: the same stored report, through the same gate."""
    stored = _report()
    _Route(monkeypatch, **{"legacy" if path == "legacy" else "cached": stored})
    reached = _trip_everything(monkeypatch)
    for user in (_FREE, _PRO):
        assert await _cached_read(user) == await tr.get_ticker_report(_TICKER, _PERSONA, user=user)
    assert reached == [] and _nothing_started()


@pytest.mark.asyncio
async def test_the_report_door_still_generates_on_a_miss(monkeypatch):
    stored = _report()
    route = _Route(monkeypatch, generated=stored)
    _assert_full(await tr.get_ticker_report(_TICKER, _PERSONA, user=_PRO))
    assert route.generations == 1


class _RecordingSupabase:
    """Records every query-builder call; every read finds no row."""

    def __init__(self):
        self.calls: List[tuple] = []

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def _call(*args, **kwargs):
            self.calls.append((name, args))
            return type("R", (), {"data": []})() if name == "execute" else self

        return _call


@pytest.mark.asyncio
async def test_a_cached_read_reads_both_caches_and_writes_nothing(monkeypatch):
    """The REAL readers, on a client that records every call: two selects, no write verb."""
    sb = _RecordingSupabase()
    monkeypatch.setattr(tr, "get_supabase", lambda: sb)      # the legacy reader's binding
    monkeypatch.setattr(trc, "get_supabase", lambda: sb)     # get_cached_report's binding
    reached = _trip_everything(monkeypatch)
    _assert_cached_miss(await _cached_read(_FREE))
    verbs = [name for name, _args in sb.calls]
    assert [args[0] for name, args in sb.calls if name == "table"] == \
        ["research_reports", trc.TABLE_NAME]
    assert verbs.count("select") == 2 and verbs.count("execute") == 2
    assert not set(verbs) & {"insert", "update", "upsert", "delete", "rpc", "storage"}
    assert reached == [] and _nothing_started()


# ── a gate error is never billable (2026-12-21) ──────────────────────────────
#
# FREE PATH 1 used to gate INSIDE its `try/except Exception`: a gate error was logged as "Legacy
# cache check failed" and the request went on to FREE PATH 2 and then the 20-credit door. Both
# routes now gate a free hit outside any `try`, so it is a loud 500 and nothing after it runs.

class _GateBroke(RuntimeError):
    pass


def _broken_gate(*args, **kwargs):
    raise _GateBroke("the Congress gate raised")


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["report", "cached"])
@pytest.mark.parametrize("path", ["legacy", "cache"])
@pytest.mark.parametrize("user", [_FREE, _PRO, _NO_TIER])
async def test_a_gate_error_on_a_free_hit_is_loud_and_never_billable(route, path, user,
                                                                     monkeypatch):
    stored = _report()
    _Route(monkeypatch, **{"legacy" if path == "legacy" else "cached": stored})
    reached = _trip_everything(monkeypatch)
    if path == "legacy":
        # FREE PATH 1's hit never falls through to FREE PATH 2 either.
        monkeypatch.setattr(tr, "get_cached_report", _Tripwire("get_cached_report", reached))
    monkeypatch.setattr(tr, "gate_report_congress", _broken_gate)
    call = tr.get_ticker_report if route == "report" else tr.get_cached_ticker_report
    with pytest.raises(_GateBroke):
        await asyncio.wait_for(call(_TICKER, _PERSONA, user=user), timeout=2)
    assert reached == [] and _nothing_started()


@pytest.mark.parametrize("route", ["/report", "/report/cached"])
def test_a_gate_error_over_the_wire_is_a_500_never_a_report(route, monkeypatch):
    stored = _report()
    _Route(monkeypatch, legacy=stored)
    reached = _trip_everything(monkeypatch)
    monkeypatch.setattr(tr, "get_cached_report", _Tripwire("get_cached_report", reached))
    monkeypatch.setattr(tr, "gate_report_congress", _broken_gate)
    monkeypatch.setattr(settings, "MIN_SUPPORTED_APP_VERSION", "")
    rate_limiter.clear()
    _signed_in(_FREE)
    logging.disable(logging.CRITICAL)
    try:
        r = TestClient(app, raise_server_exceptions=False).get(
            f"/api/v1/stocks/{_TICKER}{route}", params={"persona": _PERSONA})
    finally:
        logging.disable(logging.NOTSET)
        for dep in (get_current_user, get_current_user_or_guest, get_current_user_id):
            app.dependency_overrides.pop(dep, None)
        rate_limiter.clear()
    assert r.status_code == 500, r.text
    for marker in _LEAK_MARKERS:
        assert marker not in r.text
    assert reached == [] and _nothing_started()


# ── over the wire: the version header and the cached read ────────────────────

@pytest.fixture
def wire(client, monkeypatch):
    """The real app over HTTP with the update gate off (a local .env may set a minimum)."""
    monkeypatch.setattr(settings, "MIN_SUPPORTED_APP_VERSION", "")
    try:
        yield client
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)
        app.dependency_overrides.pop(get_supabase, None)


def _signed_in(user: dict) -> None:
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_current_user_or_guest] = lambda: user
    app.dependency_overrides[get_current_user_id] = lambda: user["id"]


def _version_headers(header: Optional[str]) -> Dict[str, str]:
    return {} if header is None else {"X-App-Version": header}


def _assert_wire_shape(r: Any, shape: str, stored: Dict[str, Any]) -> None:
    assert r.status_code == 200, r.text
    body = r.json()
    if shape == "none":
        _assert_no_card(body, stored)
    elif shape == "lock":
        _assert_locked(body)
    else:
        assert body[HMS_KEY] == stored[HMS_KEY]


@pytest.mark.parametrize("header, user, shape", [
    ("1.05", _FREE, "none"), ("1.0", _NO_TIER, "none"), ("1.06", _FREE, "lock"),
    (None, _FREE, "lock"), ("1.05 (19)", _FREE, "lock"), ("1.05", _PRO, "full"),
])
@pytest.mark.parametrize("route", ["/report", "/report/cached"])
def test_the_direct_door_shapes_the_wire_for_the_app(wire, monkeypatch, header, user, shape,
                                                      route):
    stored = _report()
    _Route(monkeypatch, cached=stored)
    reached = _trip_everything(monkeypatch)
    _signed_in(user)
    r = wire.get(f"/api/v1/stocks/{_TICKER}{route}", params={"persona": _PERSONA},
                 headers=_version_headers(header))
    _assert_wire_shape(r, shape, stored)
    assert reached == []


@pytest.mark.parametrize("header, user, shape", [
    ("1.05", _FREE, "none"), ("1.06", _FREE, "lock"), (None, _FREE, "lock"),
    ("1.05", _PRO, "full"),
])
def test_the_research_door_shapes_the_wire_for_the_app(wire, research_fakes, header, user,
                                                        shape):
    stored = _report()
    _signed_in(user)
    app.dependency_overrides[get_supabase] = lambda: _Supabase(_research_row(stored))
    r = wire.get("/api/v1/research/reports/r-1/ticker-report", headers=_version_headers(header))
    _assert_wire_shape(r, shape, stored)


@pytest.mark.parametrize("extra", [{}, {"cache_only": "true"}, {"cache_only": "false"},
                                   {"cache_only": "maybe"}, {"allow_paid": "true"}])
def test_a_cached_read_miss_over_the_wire_is_a_404_in_the_error_contract(wire, monkeypatch,
                                                                          extra):
    """Whatever else the query carries: the cached path reads no flag and never generates."""
    _Route(monkeypatch)
    reached = _trip_everything(monkeypatch)
    _signed_in(_FREE)
    r = wire.get(f"/api/v1/stocks/{_TICKER}/report/cached",
                 params={"persona": _PERSONA, **extra})
    assert r.status_code == 404, r.text
    body = r.json()
    assert set(body) == {"error_code", "message", "user_message", "action", "details"}
    assert body["error_code"] == "REPORT_NOT_FOUND" and body["details"]["step"] == "cache_only"
    assert reached == [] and _nothing_started()


def test_the_cached_read_defaults_its_persona_like_the_report_door(wire, monkeypatch):
    seen: List[tuple] = []

    async def _read(t, p):
        seen.append((t, p))
        return None

    _Route(monkeypatch)
    monkeypatch.setattr(tr, "_check_legacy_report_cache", _read)
    monkeypatch.setattr(tr, "get_cached_report", _read)
    reached = _trip_everything(monkeypatch)
    _signed_in(_FREE)
    r = wire.get("/api/v1/stocks/aapl/report/cached")
    assert r.status_code == 404 and r.json()["details"]["persona"] == "warren_buffett"
    assert seen == [("AAPL", "warren_buffett")] * 2 and reached == []


def test_the_cached_read_signed_out_is_a_401_that_reaches_nothing(client, monkeypatch):
    reads: List[str] = []

    async def _read(t, p):
        reads.append(t)
        return _report()

    _Route(monkeypatch)
    monkeypatch.setattr(tr, "_check_legacy_report_cache", _read)
    monkeypatch.setattr(tr, "get_cached_report", _read)
    reached = _trip_everything(monkeypatch)
    monkeypatch.setattr(settings, "MIN_SUPPORTED_APP_VERSION", "")
    r = client.get(f"/api/v1/stocks/{_TICKER}/report/cached", params={"persona": _PERSONA})
    assert r.status_code == 401 and r.json()["error_code"] == "AUTH_REQUIRED", r.text
    assert reads == [] and reached == []


def test_the_report_door_over_the_wire_still_generates_on_a_miss(wire, monkeypatch):
    stored = _report()
    route = _Route(monkeypatch, generated=stored)
    _signed_in(_PRO)
    r = wire.get(f"/api/v1/stocks/{_TICKER}/report", params={"persona": _PERSONA})
    assert r.status_code == 200, r.text
    assert route.generations == 1


def test_the_cached_read_shares_the_report_rate_limit(wire, monkeypatch):
    """ONE `report:` window for both routes: the re-read never buys extra report calls."""
    monkeypatch.setattr(ReportRateLimit.dependency, "max_requests", 3)
    _Route(monkeypatch, cached=_report())
    reached = _trip_everything(monkeypatch)
    _signed_in(_FREE)
    paths = ["/report/cached", "/report", "/report/cached", "/report", "/report/cached"]
    codes = [wire.get(f"/api/v1/stocks/{_TICKER}{p}", params={"persona": _PERSONA}).status_code
             for p in paths]
    assert codes == [200, 200, 200, 429, 429]
    assert reached == []


def test_a_server_without_the_cached_read_answers_its_path_404_and_bills_nothing(monkeypatch):
    """Why a PATH and not a flag: a server from before this read (only the report door mounted)
    answers the cached path with a plain 404 — the app keeps the report it shows — where the
    same server IGNORES an unknown `cache_only` query parameter and runs the paid door."""
    from fastapi import APIRouter, FastAPI

    stored = _report()
    route = _Route(monkeypatch, generated=stored)
    old_router = APIRouter()
    old_router.add_api_route("/{ticker}/report", tr.get_ticker_report, methods=["GET"])
    old = FastAPI()
    old.include_router(old_router, prefix="/api/v1/stocks")
    old.dependency_overrides[get_current_user] = lambda: _PRO
    old.dependency_overrides[get_current_user_or_guest] = lambda: _PRO   # the rate limit's
    monkeypatch.setattr(settings, "MIN_SUPPORTED_APP_VERSION", "")
    rate_limiter.clear()
    try:
        c = TestClient(old)
        r = c.get(f"/api/v1/stocks/{_TICKER}/report/cached", params={"persona": _PERSONA})
        assert r.status_code == 404 and r.json() == {"detail": "Not Found"}
        assert route.generations == 0, "the cached path reached the paid door"
        # The flag form it replaced, on the same server: ignored, so it GENERATES.
        r = c.get(f"/api/v1/stocks/{_TICKER}/report",
                  params={"persona": _PERSONA, "cache_only": "true"})
        assert r.status_code == 200 and route.generations == 1
    finally:
        rate_limiter.clear()
