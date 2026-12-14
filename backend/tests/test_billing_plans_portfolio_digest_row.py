"""The weekly AI digest's paywall row: on only with the switch, only for an app that can draw it.

Owner 2026-12-10: the digest is "Pro/Max only" and built switched OFF
(`PORTFOLIO_DIGEST_ENABLED`) until counsel approves. Two things decide whether
`GET /billing/plans` carries its row (`plan_features.KEY_PORTFOLIO_DIGEST`):

1. The switch. `subscription_service` passes `settings.PORTFOLIO_DIGEST_ENABLED is True` to
   `features_for_tier`; off → no row for any caller. The catalogue is memoised process-wide, so
   the memo SLOT names the switch position (`_plans_memo_key`): a flip is never answered from
   the other position's memo, and every slot still expires after the TTL.
2. The app version. The shipped app is 1.04 and has no digest card; the card ships in 1.05
   (`entitlements.PORTFOLIO_DIGEST_MIN_APP_VERSION`). An older caller gets the catalogue WITHOUT
   the row, on a per-request copy. FAIL CLOSED, unlike the theme row's gate
   (`test_billing_plans_theme_row_version_gate.py`): no header, an unparseable one or a build
   suffix gets no row.
"""

from __future__ import annotations

import copy

import pytest
from fastapi.testclient import TestClient

import app.services.subscription_service as ss
from app.config import settings
from app.core.client_app_version import parse_app_version
from app.services import entitlements, plan_features
from app.services.subscription_service import SubscriptionService

_ROW = plan_features.KEY_PORTFOLIO_DIGEST
_THEME = plan_features.KEY_THEME_COMPANIES
_TIERS = ("free", "pro", "premium")
_CREDITS = {"free": 50, "pro": 1200, "premium": 4000}
_PLAN_ROWS = [
    {"tier": "free", "monthly_credits": 50, "price_cents": 0, "display_name": "Free"},
    {"tier": "pro", "monthly_credits": 1200, "price_cents": 1499, "display_name": "Pro"},
    {"tier": "premium", "monthly_credits": 4000, "price_cents": 3999, "display_name": "Max"},
]

# Headers that must get the row while the switch is on.
_NEW_ENOUGH = ["1.05", "1.5", "1.05.0", "1.05.1", "1.10", "2.0"]
# Headers that must NOT get it: older versions, and (fail closed) absent / unreadable ones.
_TOO_OLD_OR_UNREADABLE = [
    "1.04", "1.04.9", "1.4", "1.01", "1.0", "1.0.3",
    None, "", "garbage", "v1.05", "1.05 (20)", "1.05.0.1",
]


@pytest.fixture(autouse=True)
def _clear_memo():
    ss.reset_catalog_cache()
    yield
    ss.reset_catalog_cache()


class _Table:
    def __init__(self, sb):
        self._sb = sb

    def select(self, *a, **k):
        return self

    def eq(self, *a, **k):
        return self

    def execute(self):
        self._sb.reads += 1
        if self._sb.boom:
            raise RuntimeError("supabase is down")
        return type("R", (), {"data": [dict(r) for r in _PLAN_ROWS]})()


class _FakeSupabase:
    def __init__(self, boom: bool = False):
        self.reads = 0
        self.boom = boom

    def table(self, name):
        assert name == "plan_credits", name
        return _Table(self)


@pytest.fixture(autouse=True)
def _no_real_supabase_client(monkeypatch):
    """Every test here stubs the service's constructor. A test that forgets to would build the
    real Supabase singleton (`SubscriptionService.__init__` → `get_supabase()`); fail it loudly
    instead of letting it pass on a client it never meant to use."""

    def _refuse():
        raise AssertionError("a test reached the real get_supabase(): stub SubscriptionService.__init__")

    monkeypatch.setattr(ss, "get_supabase", _refuse)


@pytest.fixture
def real_service(monkeypatch):
    """The REAL `get_plan_catalog` (memo, switch, `normalize_catalog`) over a fake table, so the
    route tests also prove the service passes the switch through."""
    sb = _FakeSupabase()

    def _init(self):
        self.supabase = sb

    monkeypatch.setattr(SubscriptionService, "__init__", _init)
    return sb


def _switch(monkeypatch, on):
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_ENABLED", on)


def _get(version):
    from app.main import app

    headers = {} if version is None else {"X-App-Version": version}
    resp = TestClient(app).get("/api/v1/billing/plans", headers=headers)
    assert resp.status_code == 200, resp.text
    return {p["tier"]: p["features"] for p in resp.json()["plans"]}


def _keys(features):
    return [f["key"] for f in features]


def _features(tier, *, digest):
    return plan_features.features_for_tier(
        tier, monthly_credits=_CREDITS[tier], report_cost=settings.REPORT_CREDIT_COST,
        chat_cost=settings.CHAT_CREDIT_COST, portfolio_digest_enabled=digest,
        portfolio_digest_max_per_week=settings.PORTFOLIO_DIGEST_MAX_PER_USER_WEEK,
    )


def _theme_withheld(version):
    parsed = parse_app_version(version)
    return parsed is not None and parsed < entitlements.THEME_LOCK_MIN_APP_VERSION


def _expected_others(tier, version):
    """Every row except the digest's, exactly as the service emits them (the theme row only
    where the theme gate keeps it)."""
    drop = {_ROW} | ({_THEME} if _theme_withheld(version) else set())
    return [k for k in _keys(_features(tier, digest=False)) if k not in drop]


# ── switch off: no row for anyone ─────────────────────────────────────────────────────


@pytest.mark.parametrize("version", _NEW_ENOUGH + _TOO_OLD_OR_UNREADABLE)
def test_switched_off_no_version_gets_the_row(real_service, monkeypatch, version):
    _switch(monkeypatch, False)
    plans = _get(version)
    assert set(plans) == set(_TIERS)
    for tier in _TIERS:
        assert _ROW not in _keys(plans[tier]), (version, tier)
        assert _keys(plans[tier]) == _expected_others(tier, version), (version, tier)


# ── switch on: the row follows the app version ───────────────────────────────────────


@pytest.mark.parametrize("version", _NEW_ENOUGH)
def test_switched_on_a_new_app_gets_one_row_on_every_tier_with_the_right_included(
    real_service, monkeypatch, version,
):
    _switch(monkeypatch, True)
    plans = _get(version)
    expected_included = {"free": False, "pro": True, "premium": True}
    for tier in _TIERS:
        rows = [f for f in plans[tier] if f["key"] == _ROW]
        assert len(rows) == 1, (version, tier, _keys(plans[tier]))
        assert rows[0]["included"] is expected_included[tier], (version, tier, rows[0])
        assert rows[0]["included"] is entitlements.portfolio_digest_unlocked(tier)
        # The row the route serves is the row the service built, untouched.
        (built,) = [f for f in _features(tier, digest=True) if f["key"] == _ROW]
        assert rows[0] == built
        assert [k for k in _keys(plans[tier]) if k != _ROW] == _expected_others(tier, version)


@pytest.mark.parametrize("version", _TOO_OLD_OR_UNREADABLE)
def test_switched_on_an_old_absent_or_unreadable_version_gets_no_row(
    real_service, monkeypatch, version,
):
    _switch(monkeypatch, True)
    plans = _get(version)
    for tier in _TIERS:
        assert _ROW not in _keys(plans[tier]), (version, tier)
        assert _keys(plans[tier]) == _expected_others(tier, version), (version, tier)


def test_a_fallback_catalogue_follows_the_same_rules_and_is_not_memoised(monkeypatch):
    """A failed `plan_credits` read serves the seeded catalogue through the same
    `normalize_catalog`, so it carries the row too — and it is never memoised."""
    sb = _FakeSupabase(boom=True)

    def _init(self):
        self.supabase = sb

    monkeypatch.setattr(SubscriptionService, "__init__", _init)
    _switch(monkeypatch, True)
    assert all(_ROW in _keys(f) for f in _get("1.05").values())
    assert all(_ROW not in _keys(f) for f in _get("1.04").values())
    assert ss._catalog_cache == {}, "a fallback catalogue was memoised"
    assert sb.reads == 2


# ── the memo ──────────────────────────────────────────────────────────────────────────


@pytest.fixture
def memoised(monkeypatch):
    """Stands in for the service's memoised catalogue: the SAME list on every call."""
    shared = []
    for row, label in zip(_PLAN_ROWS, ("Free", "$14.99", "$39.99")):
        shared.append({**row, "price_label": label,
                       "features": _features(row["tier"], digest=True)})
    # The route still builds `SubscriptionService()`; never let that build the real client.
    monkeypatch.setattr(SubscriptionService, "__init__", lambda self: None)
    monkeypatch.setattr(SubscriptionService, "get_plan_catalog", lambda self: shared)
    return shared


def test_the_memoised_catalogue_is_never_edited(memoised):
    before = copy.deepcopy(memoised)
    assert all(_ROW not in _keys(f) for f in _get("1.04").values())
    assert all(_ROW not in _keys(f) for f in _get(None).values())
    # 1.0 withholds BOTH rows in one copy.
    old = _get("1.0")
    assert all(_ROW not in _keys(f) and _THEME not in _keys(f) for f in old.values())
    assert memoised == before, "an old app's filter edited the catalogue shared by every caller"
    assert all(_ROW in _keys(f) for f in _get("1.05").values())


def test_a_switch_flip_is_never_answered_from_the_other_positions_memo(real_service, monkeypatch):
    _switch(monkeypatch, True)
    assert all(_ROW in _keys(f) for f in _get("1.05").values())
    _switch(monkeypatch, False)                      # no reset: the memo is still warm
    assert all(_ROW not in _keys(f) for f in _get("1.05").values())
    _switch(monkeypatch, True)
    assert all(_ROW in _keys(f) for f in _get("1.05").values())
    assert real_service.reads == 2, "each switch position reads once, then serves its own memo"
    assert set(ss._catalog_cache) == {
        "plans", ss._plans_memo_key(True, settings.PORTFOLIO_DIGEST_MAX_PER_USER_WEEK),
    }


def test_every_memo_slot_expires(real_service, monkeypatch):
    _switch(monkeypatch, True)
    _get("1.05")
    key = ss._plans_memo_key(True, settings.PORTFOLIO_DIGEST_MAX_PER_USER_WEEK)
    assert key in ss._catalog_cache, "the route stored the catalogue under another slot"
    stamp, rows = ss._catalog_cache[key]
    ss._catalog_cache[key] = (stamp - ss._CATALOG_TTL_SECONDS - 1, rows)
    _get("1.05")
    assert real_service.reads == 2, "the switched-on slot never expires"


@pytest.mark.parametrize("value", [False, None, "true", "True", 1, object()])
def test_only_exactly_true_leaves_todays_memo_key(value):
    """Switch off keeps the pre-digest key byte for byte; only True exactly moves slot."""
    assert ss._plans_memo_key(value) == "plans"
    assert ss._plans_memo_key(True) != "plans"
    # Off, the cap changes nothing: no digest row, so no new slot.
    for cap in (1, 10, 200, None, 0):
        assert ss._plans_memo_key(value, cap) == "plans"


# ── the weekly cap the row states (2026-12-10 review, capped per account; automatic since 12-13) ─


def _served_digest_detail(tier, version="1.05"):
    (row,) = [f for f in _get(version)[tier] if f["key"] == _ROW]
    return row["detail"]


@pytest.mark.parametrize("cap", [1, 7, 200])
def test_the_served_row_states_the_cap_the_ledger_enforces(real_service, monkeypatch, cap):
    """The paid row states `PORTFOLIO_DIGEST_MAX_PER_USER_WEEK` — the number
    `claim_portfolio_digest_attempt` is given — and says the write-up is written automatically
    (2026-12-13: no button), never on request."""
    _switch(monkeypatch, True)
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_MAX_PER_USER_WEEK", cap)
    for tier in ("pro", "premium"):
        detail = _served_digest_detail(tier)
        assert detail.startswith("A short AI write-up of a portfolio's week, written automatically "
                                  "while Portfolio Insights is on: "), detail
        assert "on request" not in detail.lower(), detail
        assert f"Up to {cap} a week per account." in detail, detail
        assert "every week" not in detail and "each portfolio" not in detail, detail
    # Free's locked row names what Free keeps and states no cap.
    assert str(cap) not in _served_digest_detail("free")


def test_a_new_cap_is_never_answered_from_the_old_caps_memo(real_service, monkeypatch):
    _switch(monkeypatch, True)
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_MAX_PER_USER_WEEK", 10)
    assert "Up to 10 a week" in _served_digest_detail("pro")
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_MAX_PER_USER_WEEK", 4)   # memo still warm
    assert "Up to 4 a week" in _served_digest_detail("pro")
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_MAX_PER_USER_WEEK", 10)
    assert "Up to 10 a week" in _served_digest_detail("pro")
    assert real_service.reads == 2, "each cap reads once, then serves its own memo"
    assert len([k for k in ss._catalog_cache if k != "plans"]) == 2


def test_switched_off_a_cap_change_keeps_one_slot(real_service, monkeypatch):
    _switch(monkeypatch, False)
    for cap in (10, 4, 10):
        monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_MAX_PER_USER_WEEK", cap)
        assert all(_ROW not in _keys(f) for f in _get("1.05").values())
    assert real_service.reads == 1
    assert set(ss._catalog_cache) == {"plans"}


@pytest.mark.parametrize("bad", [0, -3, True, False, "10", 10.0, None, object()])
def test_an_unusable_cap_states_the_limit_without_a_number(monkeypatch, caplog, bad):
    """Never a wrong number on a paid row: anything but a positive int keeps the "written
    automatically" wording and says a weekly limit applies, with no figure — and logs it."""
    monkeypatch.setattr(settings, "PORTFOLIO_DIGEST_MAX_PER_USER_WEEK", 10)
    with caplog.at_level("WARNING", logger=ss.logger.name):
        plans = ss.normalize_catalog(_PLAN_ROWS, portfolio_digest_enabled=True,
                                     portfolio_digest_max_per_week=bad)
    by_tier = {p["tier"]: p["features"] for p in plans}
    for tier in ("pro", "premium"):
        (row,) = [f for f in by_tier[tier] if f["key"] == _ROW]
        if bad is None:      # None means "read the setting", exactly like the other defaults
            assert "Up to 10 a week per account." in row["detail"]
            continue
        assert "written automatically while Portfolio Insights is on" in row["detail"], row["detail"]
        assert "A weekly limit per account applies." in row["detail"]
        assert not any(ch.isdigit() for ch in row["detail"]), row["detail"]
    if bad is not None:
        assert "PLAN_CATALOG digest row" in caplog.text
        assert ss._plans_memo_key(True, bad) == "plans+portfolio_digest:cap=None"


def test_the_catalogue_and_the_ledger_read_the_same_cap_setting():
    """The row's number and the ledger's limit come from ONE setting. Comments stripped, so a
    note naming the setting cannot stand in for the code that reads it."""
    import inspect
    import re

    from app.services import portfolio_digest_service as pds

    def _code(mod):
        return re.sub(r'"""[\s\S]*?"""|#[^\n]*', "", inspect.getsource(mod))

    catalog = _code(ss)
    assert "def get_plan_catalog" in catalog
    m = re.search(r"def get_plan_catalog[\s\S]*?(?=\n    def |\Z)", catalog)
    assert "settings.PORTFOLIO_DIGEST_MAX_PER_USER_WEEK" in m.group(0)
    assert re.search(r'"p_max_per_user":\s*int\(settings\.PORTFOLIO_DIGEST_MAX_PER_USER_WEEK\)',
                     _code(pds))


@pytest.mark.parametrize("value", ["true", "True", 1])
def test_the_service_emits_the_row_only_for_exactly_true(monkeypatch, value):
    _switch(monkeypatch, value)
    for plan in ss.normalize_catalog(_PLAN_ROWS):
        assert _ROW not in _keys(plan["features"]), (value, plan["tier"])
    for plan in ss.normalize_catalog(_PLAN_ROWS, portfolio_digest_enabled=value):
        assert _ROW not in _keys(plan["features"]), (value, plan["tier"])


def test_normalize_catalog_defaults_the_switch_to_settings(monkeypatch):
    _switch(monkeypatch, True)
    assert all(_ROW in _keys(p["features"]) for p in ss.normalize_catalog(_PLAN_ROWS))
    _switch(monkeypatch, False)
    assert all(_ROW not in _keys(p["features"]) for p in ss.normalize_catalog(_PLAN_ROWS))
    # An explicit argument wins over the setting, both ways.
    assert all(_ROW in _keys(p["features"])
               for p in ss.normalize_catalog(_PLAN_ROWS, portfolio_digest_enabled=True))
    _switch(monkeypatch, True)
    assert all(_ROW not in _keys(p["features"])
               for p in ss.normalize_catalog(_PLAN_ROWS, portfolio_digest_enabled=False))


# ── the constant ──────────────────────────────────────────────────────────────────────


def test_the_minimum_is_a_readable_version_above_the_last_release_without_the_card():
    """An unreadable minimum makes `client_is_at_least` answer False for everyone — the row
    would silently never show. 1.04 (the version shipping on 2026-12-10) has no digest card."""
    minimum = parse_app_version(entitlements.PORTFOLIO_DIGEST_MIN_APP_VERSION)
    assert minimum == (1, 5, 0)
    assert minimum > parse_app_version("1.04")
