"""Math/transform tests for the subscription/plan-catalog service.

Pure functions — no Supabase, no network. Covers catalog ordering,
price-label formatting, tier display names, and outlier inputs (empty,
out-of-order, missing/None price, unknown tier).

Plus the plan DISPLAY read behind `GET /users/me/subscription`
(`SubscriptionService.get_user_subscription`) during a downgrade hold (migration 225), over fakes
only: a scripted `subscriptions` read and hold, and the ledger fake of
tests/test_iap_downgrade_hold.py driving the real `IAPService`.
"""

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.api.v1.endpoints import users as users_ep
from app.config import settings
from app.services import iap_service as iap_svc
from app.services import subscription_service as ss
from app.services.subscription_service import (
    normalize_catalog,
    price_label,
    display_name_for_tier,
)
from test_iap_downgrade_hold import _HoldFake, _max_then_early_downgrade
from test_iap_entitlement import _USER, _service, service_clock  # noqa: F401  (a fixture)


def test_price_label_free_and_paid():
    assert price_label(0) == "Free"
    assert price_label(1499) == "$14.99"
    assert price_label(3999) == "$39.99"


def test_price_label_negative_is_free():
    # A bad/negative price must not render "$-0.01" — clamp to Free.
    assert price_label(-100) == "Free"


def test_display_name_for_tier():
    assert display_name_for_tier("free") == "Free"
    assert display_name_for_tier("pro") == "Pro"
    # 'premium' enum is surfaced as "Max".
    assert display_name_for_tier("premium") == "Max"
    # Unknown tier falls back to a capitalized label rather than crashing.
    assert display_name_for_tier("enterprise") == "Enterprise"


def test_normalize_catalog_orders_cheapest_first():
    rows = [
        {"tier": "premium", "monthly_credits": 4000, "price_cents": 3999, "display_name": "Max"},
        {"tier": "free", "monthly_credits": 50, "price_cents": 0, "display_name": "Free"},
        {"tier": "pro", "monthly_credits": 1200, "price_cents": 1499, "display_name": "Pro"},
    ]
    out = normalize_catalog(rows)
    assert [r["tier"] for r in out] == ["free", "pro", "premium"]


def test_normalize_catalog_stamps_price_label():
    rows = [
        {"tier": "free", "monthly_credits": 50, "price_cents": 0, "display_name": "Free"},
        {"tier": "pro", "monthly_credits": 1200, "price_cents": 1499, "display_name": "Pro"},
    ]
    out = normalize_catalog(rows)
    assert out[0]["price_label"] == "Free"
    assert out[1]["price_label"] == "$14.99"


def test_normalize_catalog_empty_is_empty():
    assert normalize_catalog([]) == []


def test_normalize_catalog_missing_price_cents_treated_as_zero():
    # A malformed row with no price_cents must not raise; treat as 0 / Free / sort first.
    rows = [
        {"tier": "pro", "monthly_credits": 1200, "price_cents": 1499, "display_name": "Pro"},
        {"tier": "mystery", "monthly_credits": 10, "display_name": "Mystery"},  # no price_cents
    ]
    out = normalize_catalog(rows)
    assert out[0]["tier"] == "mystery"
    assert out[0]["price_label"] == "Free"


def test_normalize_catalog_does_not_mutate_input():
    rows = [{"tier": "free", "price_cents": 0, "monthly_credits": 50, "display_name": "Free"}]
    _ = normalize_catalog(rows)
    assert "price_label" not in rows[0]  # input untouched; copies returned
    assert "features" not in rows[0]


# ── Paywall features are stamped here, so every path that serves a catalog carries them ──


def test_normalize_catalog_stamps_paywall_features():
    rows = [{"tier": "pro", "price_cents": 1499, "monthly_credits": 1200, "display_name": "Pro"}]
    out = normalize_catalog(rows, report_cost=20, chat_cost=1)
    features = out[0]["features"]
    assert features
    by_key = {f["key"]: f for f in features}
    assert "1,200 credits a month" == by_key["credits"]["title"]
    assert "15 watchlist tickers in Updates" == by_key["updates_tickers"]["title"]


def test_normalize_catalog_costs_default_to_settings():
    """The seven pre-existing call sites pass no costs. They must still produce a usable
    catalog rather than a feature list with the credit maths silently missing."""
    rows = [{"tier": "free", "price_cents": 0, "monthly_credits": 50, "display_name": "Free"}]
    out = normalize_catalog(rows)
    credits = next(f for f in out[0]["features"] if f["key"] == "credits")
    assert "AI research reports" in credits["detail"]
    assert "Cay AI replies" in credits["detail"]


def test_an_unknown_tier_gets_no_features_rather_than_free_s():
    """A tier this build does not recognise must not be described with Free's limits —
    that would state a limit the server is not enforcing for that plan. The empty list
    is the client's signal to fall back to its own bundled table."""
    rows = [{"tier": "mystery", "monthly_credits": 10, "display_name": "Mystery"}]
    out = normalize_catalog(rows)
    assert out[0]["features"] == []


def test_a_null_monthly_credits_is_coerced_instead_of_raising():
    """This column is edited by hand in Supabase Studio. It used to only fail
    `PlanResponse` validation; now it also feeds a division inside the copy builder."""
    rows = [{"tier": "free", "price_cents": 0, "monthly_credits": None, "display_name": "Free"}]
    out = normalize_catalog(rows)
    assert out[0]["monthly_credits"] == 0
    credits = next(f for f in out[0]["features"] if f["key"] == "credits")
    assert credits["title"] == "0 credits a month"


def test_the_fallback_catalog_carries_features_too(monkeypatch):
    """The whole reason features are stamped in `normalize_catalog` and not in the
    endpoint: `_FALLBACK_PLANS` holds no feature data, yet a Supabase outage must still
    render a complete paywall rather than three bare price tags."""
    import app.services.subscription_service as svc

    class _Boom:
        def table(self, *_a, **_k):
            raise RuntimeError("supabase down")

    monkeypatch.setattr(svc, "get_supabase", lambda: _Boom())
    catalog = svc.SubscriptionService().get_plan_catalog()

    assert [p["tier"] for p in catalog] == ["free", "pro", "premium"]
    for plan in catalog:
        assert plan["features"], f"{plan['tier']} served no features on the fallback path"
    assert all("features" not in row for row in svc._FALLBACK_PLANS)


# ── The plan shown during a downgrade hold (migration 225) ────────────────────────────────────
#
# A reviewer CONFIRMED it (2026-12-21): the hold keeps users.tier on Max for up to ~24 h while a
# Max-to-Pro downgrade's early renewal waits for the Max period to end, but this read showed the
# lineage's Pro row. iOS `PaywallViewModel.isPayingFor` needs `subscription.userTier ==
# accountTier`, so a store-backed Max payer saw a buy button on their own plan, the lower plans
# un-hidden and Pro offered for purchase.

# The display read, as `_HoldFake.calls` records it: (table, op, columns, in_ columns).
_DISPLAY_READ = ("subscriptions", "select", "tier, status, store, current_period_end, updated_at",
                 ())


@pytest.fixture
def _production_server(monkeypatch):
    """As in tests/test_iap_downgrade_hold.py: a row takes the deploy's `IAP_ENVIRONMENT`, which
    backend/.env may set to Sandbox, where nothing is ever held."""
    monkeypatch.setattr(settings, "IAP_ENVIRONMENT", "Production")
    monkeypatch.setattr(settings, "IAP_BILLING_GRACE_DAYS", 28)


def _serve(monkeypatch, sb, iap):
    """`SubscriptionService()` reads `sb`; the real `get_iap_service()` answers `iap`."""
    monkeypatch.setattr(ss, "get_supabase", lambda: sb)
    monkeypatch.setattr(iap_svc, "_iap_service", iap)


def _rows_of_user(sb) -> list:
    return [dict(r) for r in sb.db["subscriptions"] if r.get("user_id") == _USER]


@pytest.fixture
def held(service_clock, monkeypatch, _production_server):
    """The reviewer's repro, `_max_then_early_downgrade`: Max bought, its Pro downgrade's renewal
    charged 24 h before the Max period ends and delivered 20 h before it. The real
    `SubscriptionService` and `IAPService` read the one fake. Returns (sb, em): em = the Max
    period's end."""
    sb = _HoldFake(schema="lineage")
    s = _service(sb)
    _serve(monkeypatch, sb, s)
    sb, s, em = _max_then_early_downgrade(service_clock, sb=sb, s=s)
    return sb, em


def test_during_the_hold_the_display_names_the_held_plan_and_its_period(held):
    sb, em = held
    (row,) = _rows_of_user(sb)
    assert (row["tier"], sb._tier()) == ("pro", "premium"), "the repro, else this proves nothing"
    shown = ss.SubscriptionService().get_user_subscription(_USER)
    assert (shown["tier"], shown["current_period_end"]) == ("premium", em.isoformat())
    assert (shown["status"], shown["store"]) == ("active", "app_store")
    assert _rows_of_user(sb)[0]["tier"] == "pro", "shown, never written"


@pytest.mark.asyncio
async def test_the_route_agrees_with_users_tier_during_the_hold(held):
    """What the paywall compares (`isPayingFor`): the same tier as users.tier, a store behind it,
    an entitling status and a period that has not ended — so Max reads "Current Plan"."""
    sb, em = held
    out = await users_ep.get_my_subscription(user={"id": _USER, "tier": sb._tier()})
    assert (out.tier, out.display_name, out.status, out.store) == (
        sb._tier(), "Max", "active", "app_store")
    assert out.current_period_end == em.isoformat()
    assert iap_svc._parse_iso(out.current_period_end) > sb.now


def test_the_held_display_ends_with_the_max_period(held, service_clock):
    """At the Max period's end the hold is gone and the row shows exactly as before. ACCEPTED,
    not fixed here: until the hourly sweep (`_reconcile_ended_holds`) brings users.tier down, the
    display already reads Pro while users.tier still reads Max — at most one sweep interval."""
    sb, em = held
    service_clock(sb, em + timedelta(minutes=1))
    shown = ss.SubscriptionService().get_user_subscription(_USER)
    assert shown == iap_svc.pick_display_subscription(_rows_of_user(sb))
    assert (shown["tier"], sb._tier()) == ("pro", "premium"), "the accepted window"
    iap_svc.get_iap_service().sweep_expired_subscriptions()
    shown = ss.SubscriptionService().get_user_subscription(_USER)
    assert shown["tier"] == sb._tier() == "pro"


def test_a_max_payer_costs_no_read_past_the_display(service_clock, monkeypatch,
                                                     _production_server):
    """Before the downgrade (the same story, looked at while the Max row stands): the top tier is
    never outranked, so the display read is the ONLY read, and the row shows as before."""
    sb = _HoldFake(schema="lineage")
    s = _service(sb)
    _serve(monkeypatch, sb, s)
    seen = {}

    def display_while_max(sb, _s):
        before = len(sb.calls)
        seen["shown"] = ss.SubscriptionService().get_user_subscription(_USER)
        seen["reads"] = sb.calls[before:]
        seen["before"] = iap_svc.pick_display_subscription(_rows_of_user(sb))

    _max_then_early_downgrade(service_clock, sb=sb, s=s, before_renewal=display_while_max)
    assert seen["shown"]["tier"] == "premium" and seen["shown"] == seen["before"]
    assert seen["reads"] == [_DISPLAY_READ]


def test_a_pro_that_holds_nothing_is_shown_exactly_as_before(service_clock, monkeypatch,
                                                             _production_server):
    """The same story with the Pro BOUGHT (a PURCHASE never holds): the hold is read, answers
    None, and the row shows byte for byte as before — agreeing with users.tier."""
    sb = _HoldFake(schema="lineage")
    s = _service(sb)
    _serve(monkeypatch, sb, s)
    sb, s, em = _max_then_early_downgrade(service_clock, sb=sb, s=s, reason="PURCHASE",
                                          relay=True)
    before = len(sb.calls)
    shown = ss.SubscriptionService().get_user_subscription(_USER)
    assert shown == iap_svc.pick_display_subscription(_rows_of_user(sb))
    assert shown["tier"] == sb._tier() == "pro"
    assert sb.calls[before] == _DISPLAY_READ and len(sb.calls) > before + 1, "the hold was read"


# Each read inside `IAPService.downgrade_hold`, by what `_HoldFake.fail_when` sees.
_HOLD_READS = {
    "account rows": lambda t, op, cols, ins: t == "subscriptions" and cols == "*",
    "comp floor": lambda t, op, cols, ins: t == "users" and op == "select",
    "198 probe": lambda t, op, cols, ins: t == "subscription_transactions" and cols == "id",
    "balance": lambda t, op, cols, ins: t == "user_credits",
    "paid period": lambda t, op, cols, ins: t == "subscription_credit_periods",
    "register": lambda t, op, cols, ins: (t == "subscription_transactions"
                                          and "revoked_signed_at" in cols),
}


@pytest.mark.parametrize("read", sorted(_HOLD_READS))
def test_every_failed_read_inside_the_hold_warns_and_shows_the_stored_row(
        read, held, monkeypatch, caplog):
    """Through the REAL `IAPService`, each read the hold makes failing surfaces as `IAPError`, so
    the display warns and shows the Pro row as stored: never a 5xx, never "no row". A fresh
    service each time (nothing cached, as in a new process), so the 198 probe runs too."""
    sb, em = held
    monkeypatch.setattr(iap_svc, "_iap_service", _service(sb))
    assert ss.SubscriptionService().get_user_subscription(_USER)["tier"] == "premium", "held"
    monkeypatch.setattr(iap_svc, "_iap_service", _service(sb))
    sb.fail_when = _HOLD_READS[read]
    with caplog.at_level(logging.WARNING, logger=ss.__name__):
        shown = ss.SubscriptionService().get_user_subscription(_USER)
    assert shown == iap_svc.pick_display_subscription(_rows_of_user(sb))
    assert shown["tier"] == "pro"
    warned = [r.getMessage() for r in caplog.records
              if r.name == ss.__name__ and r.levelno == logging.WARNING]
    assert len(warned) == 1 and f"user={_USER}" in warned[0] and "IAPError" in warned[0], warned


# ── The same rules over a scripted read and hold ─────────────────────────────────────────────


class _ScriptedRead:
    """The `subscriptions` SELECT chain, answering scripted rows or raising at `.execute()`."""

    def __init__(self, rows=None, raises=None):
        self.rows, self.raises, self.tables = rows, raises, []

    def table(self, name):
        self.tables.append(name)
        return self

    def select(self, *_a, **_k):
        return self

    def eq(self, *_a, **_k):
        return self

    def execute(self):
        if self.raises is not None:
            raise self.raises
        return SimpleNamespace(data=self.rows)


class _ScriptedHold:
    """Stands in for the IAP singleton: records each `downgrade_hold`, answers `hold` or raises."""

    def __init__(self, hold=None, raises=None):
        self.hold, self.raises, self.calls = hold, raises, []

    def downgrade_hold(self, user_id):
        self.calls.append(user_id)
        if self.raises is not None:
            raise self.raises
        return self.hold


def _scripted(monkeypatch, rows=None, *, hold=None, raises=None, read_raises=None):
    read, iap = _ScriptedRead(rows, read_raises), _ScriptedHold(hold, raises)
    _serve(monkeypatch, read, iap)
    return read, iap


_T0 = datetime.now(timezone.utc).replace(microsecond=0)
_HELD = {"tier": "premium", "period_end": (_T0 + timedelta(hours=20)).isoformat(),
         "original_transaction_id": "otid-1", "period_id": 7}


def _sub(tier, status="active", *, ends=timedelta(days=20), written=timedelta(days=-10)):
    return {"tier": tier, "status": status, "store": "app_store",
            "current_period_end": (_T0 + ends).isoformat(),
            "updated_at": (_T0 + written).isoformat()}


# id → (rows as PostgREST returns them, how many times the hold is read). The hold is read only
# when the picked row ranks below the top tier, ranked exactly as the picker ranks it, AND its
# status still entitles.
_DISPLAY_CASES = {
    "pro": ([_sub("pro")], 1),
    "max": ([_sub("premium")], 0),
    "max-upper-case": ([_sub("PREMIUM")], 0),
    # A lapsed pick reads no hold: a hold needs an entitling renewal row, which the picker
    # would have picked over any lapsed one (review round 5).
    "expired-pro": ([_sub("pro", "expired", ends=-timedelta(days=3))], 0),
    "revoked-pro": ([_sub("pro", "revoked")], 0),
    # An entitling STATUS past its end is not picked as live, but its status still entitles:
    # read, as before (the gate is the status alone, never a re-derived end check).
    "active-pro-past-its-end": ([_sub("pro", ends=-timedelta(days=2))], 1),
    # The gate reads the status as the picker does: case-insensitively.
    "pro-upper-case-status": ([_sub("pro", "ACTIVE")], 1),
    "expired-max": ([_sub("premium", "expired", ends=-timedelta(days=3))], 0),
    "pro-in-billing-grace": ([_sub("pro", "grace_period", ends=-timedelta(days=2))], 1),
    "no-tier": ([{**_sub("pro"), "tier": None}], 1),
    "two-lineages-max-wins": ([_sub("pro"), _sub("premium", ends=timedelta(days=5))], 0),
    "two-lineages-pro-beside-a-lapsed-max": (
        [_sub("premium", "expired", ends=-timedelta(days=1), written=-timedelta(hours=1)),
         _sub("pro")], 1),
    "two-lapsed-lineages": (
        [_sub("pro", "revoked", written=-timedelta(days=1)),
         _sub("premium", "expired", ends=-timedelta(days=9), written=-timedelta(days=9))], 0),
}


@pytest.mark.parametrize("case", sorted(_DISPLAY_CASES))
def test_with_no_hold_the_display_is_exactly_as_before(case, monkeypatch):
    rows, reads = _DISPLAY_CASES[case]
    _, iap = _scripted(monkeypatch, [dict(r) for r in rows])
    shown = ss.SubscriptionService().get_user_subscription("u1")
    assert shown == iap_svc.pick_display_subscription([dict(r) for r in rows])
    assert iap.calls == ["u1"] * reads


@pytest.mark.parametrize("data", [[], None], ids=["empty-list", "null-data"])
def test_no_row_reads_no_hold(data, monkeypatch):
    _, iap = _scripted(monkeypatch, data, hold=dict(_HELD))
    assert ss.SubscriptionService().get_user_subscription("u1") is None
    assert iap.calls == []


def test_a_max_row_is_never_overlaid_and_reads_no_hold(monkeypatch):
    live_max = _sub("premium")
    _, iap = _scripted(monkeypatch, [dict(live_max)], hold=dict(_HELD))
    assert ss.SubscriptionService().get_user_subscription("u1") == live_max
    assert iap.calls == []


def test_a_hold_above_the_row_is_shown_with_its_tier_and_period(monkeypatch):
    pro = _sub("pro", ends=timedelta(days=30))
    _, iap = _scripted(monkeypatch, [dict(pro)], hold=dict(_HELD))
    shown = ss.SubscriptionService().get_user_subscription("u1")
    assert shown == {**pro, "tier": "premium", "current_period_end": _HELD["period_end"]}
    assert iap.calls == ["u1"]


def test_a_failed_hold_read_warns_and_shows_the_row_as_stored(monkeypatch, caplog):
    pro = _sub("pro")
    _, iap = _scripted(monkeypatch, [dict(pro)],
                       raises=iap_svc.IAPError("could not read the credit period in force"))
    with caplog.at_level(logging.WARNING, logger=ss.__name__):
        shown = ss.SubscriptionService().get_user_subscription("u-7")
    assert shown == pro and iap.calls == ["u-7"]
    warned = [r.getMessage() for r in caplog.records
              if r.name == ss.__name__ and r.levelno == logging.WARNING]
    assert len(warned) == 1, warned
    assert "user=u-7" in warned[0]
    assert "IAPError: could not read the credit period in force" in warned[0]


@pytest.mark.asyncio
async def test_the_route_answers_the_stored_row_when_the_hold_is_unreadable(monkeypatch):
    """Never a 5xx, and never the no-row answer (users.tier with `store: null`)."""
    pro = _sub("pro")
    _scripted(monkeypatch, [dict(pro)], raises=iap_svc.IAPError("could not read subscriptions"))
    out = await users_ep.get_my_subscription(user={"id": "u1", "tier": "premium"})
    assert (out.tier, out.display_name, out.status, out.store, out.current_period_end) == (
        "pro", "Pro", "active", "app_store", pro["current_period_end"])


@pytest.mark.asyncio
async def test_a_bug_in_the_hold_read_stays_loud(monkeypatch):
    """Only the typed read failure degrades: anything else is a bug and stays a 500."""
    _scripted(monkeypatch, [_sub("pro")], raises=KeyError("a bug, not an outage"))
    with pytest.raises(KeyError):
        ss.SubscriptionService().get_user_subscription("u1")
    with pytest.raises(KeyError):
        await users_ep.get_my_subscription(user={"id": "u1", "tier": "premium"})


def test_a_failed_subscriptions_read_is_still_unreadable_and_reads_no_hold(monkeypatch):
    cause = ConnectionError("{'message': 'canceling statement due to statement timeout'}")
    read, iap = _scripted(monkeypatch, read_raises=cause, hold=dict(_HELD))
    with pytest.raises(ss.SubscriptionUnreadable) as exc:
        ss.SubscriptionService().get_user_subscription("u1")
    assert str(exc.value) == "ConnectionError" and exc.value.__cause__ is cause
    assert read.tables == ["subscriptions"] and iap.calls == []
