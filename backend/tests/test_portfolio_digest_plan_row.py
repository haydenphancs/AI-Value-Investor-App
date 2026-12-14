"""Weekly AI portfolio digest — the plan gate and the paywall row.

Owner 2026-12-10: "Pro/Max only", built switched off until counsel approves. So:
- `entitlements.portfolio_digest_unlocked` is the ONE gate (the routes use it; the paywall row's
  `included` reads it), and an unknown tier falls closed;
- the paywall row is ABSENT on every tier unless the caller passes the switch as exactly True,
  and PRESENT on every tier (the same key set everywhere) when it does.
"""

from __future__ import annotations

import inspect
import re

import pytest

from app.services import entitlements
from app.services import plan_features as pf

# 2026-12-13 (owner: "Saturday morning, no button"): written automatically, never "on request".
_AUTO_LEAD = "A short AI write-up of a portfolio's week, written automatically while Portfolio Insights is on: "
_CREDITS = {entitlements.TIER_FREE: 50, entitlements.TIER_PRO: 1200, entitlements.TIER_MAX: 4000}
_FORBIDDEN = re.compile(r"priorit|faster|advanced analytics|personaliz|queue|unlimited reports",
                        re.IGNORECASE)
# The digest is descriptive by rule; the paywall must not sell it as advice either.
_ADVICE = re.compile(r"\b(?:recommend|rebalanc|should|buy|sell|tips?|picks?|beat|outperform)",
                     re.IGNORECASE)


def _rows(tier, **kw):
    return pf.features_for_tier(tier, monthly_credits=_CREDITS[tier], report_cost=20, chat_cost=1,
                                **kw)


def _digest_rows(tier, **kw):
    return [r for r in _rows(tier, **kw) if r["key"] == pf.KEY_PORTFOLIO_DIGEST]


# ── the gate ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("tier,unlocked", [
    ("free", False), ("pro", True), ("premium", True), ("PRO", True), (" premium ", True),
    (None, False), ("", False), ("platinum", False), ("max", False),
])
def test_only_pro_and_max_unlock_the_digest(tier, unlocked):
    assert entitlements.portfolio_digest_unlocked(tier) is unlocked
    assert entitlements.required_tier_for_portfolio_digest(tier) == (None if unlocked else "pro")


def test_the_digest_floor_is_the_signals_floor():
    assert entitlements.PORTFOLIO_DIGEST_UNLOCKED_TIERS is entitlements.SIGNALS_UNLOCKED_TIERS


# ── the paywall row ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("tier", entitlements.TIER_ORDER)
def test_no_digest_row_by_default(tier):
    assert _digest_rows(tier) == []
    assert _rows(tier) == _rows(tier, portfolio_digest_enabled=False)


@pytest.mark.parametrize("value", ["true", 1, "True", object()])
def test_only_exactly_true_shows_the_row(value):
    assert _digest_rows(entitlements.TIER_PRO, portfolio_digest_enabled=value) == []


@pytest.mark.parametrize("tier", entitlements.TIER_ORDER)
def test_switched_on_every_tier_gets_one_well_formed_row(tier):
    (row,) = _digest_rows(tier, portfolio_digest_enabled=True)
    assert row["included"] is entitlements.portfolio_digest_unlocked(tier)
    assert row["group"] == pf.GROUP_PLAN and row["accent"] in pf.ACCENTS
    assert re.fullmatch(r"[a-z0-9.]+", row["icon"])
    blob = f"{row['title']} {row['detail']}"
    assert not _FORBIDDEN.search(blob) and not _ADVICE.search(blob), blob
    assert not re.search(r"\d", blob), "a figure on the paywall must come from entitlements"


@pytest.mark.parametrize("cap", [1, 3, 10, 200])
@pytest.mark.parametrize("tier", entitlements.TIER_ORDER)
def test_the_unlocked_row_says_written_automatically_and_states_only_the_cap_it_was_given(tier, cap):
    """2026-12-10 review: an account gets at most `PORTFOLIO_DIGEST_MAX_PER_USER_WEEK` a week, so
    the paid row states that cap; since 2026-12-13 the summary is written automatically (no
    button), so the row says so and never "on request". It states that cap — never "each portfolio every week". The cap is the ONLY figure on the row, and it
    is the argument, never a number of this module's own."""
    (row,) = _digest_rows(tier, portfolio_digest_enabled=True, portfolio_digest_max_per_week=cap)
    blob = f"{row['title']} {row['detail']}"
    assert not _FORBIDDEN.search(blob) and not _ADVICE.search(blob), blob
    assert "every week" not in blob and "each portfolio" not in blob, blob
    if entitlements.portfolio_digest_unlocked(tier):
        assert row["detail"].startswith(_AUTO_LEAD), blob
        assert "on request" not in row["detail"].lower(), blob
        assert f"Up to {cap} a week per account." in row["detail"], blob
        assert re.findall(r"\d+", blob) == [str(cap)], blob
    else:
        assert not re.search(r"\d", blob), "the locked row states no cap"


@pytest.mark.parametrize("bad", [None, 0, -1, True, False, "10", 10.0, 2.5, object()])
def test_an_unusable_cap_is_never_stated_as_a_number(bad):
    (row,) = _digest_rows(entitlements.TIER_PRO, portfolio_digest_enabled=True,
                          portfolio_digest_max_per_week=bad)
    assert row["detail"].startswith(_AUTO_LEAD), row["detail"]
    assert "A weekly limit per account applies." in row["detail"]
    assert not re.search(r"\d", row["detail"]), row["detail"]
    assert pf.portfolio_digest_cap(bad) is None


def test_the_cap_changes_only_the_digest_row():
    """Passing a cap must not move any other row, and with the switch off it emits nothing."""
    base = _rows(entitlements.TIER_PRO, portfolio_digest_enabled=True)
    capped = _rows(entitlements.TIER_PRO, portfolio_digest_enabled=True,
                   portfolio_digest_max_per_week=10)
    assert [r for r in base if r["key"] != pf.KEY_PORTFOLIO_DIGEST] == \
        [r for r in capped if r["key"] != pf.KEY_PORTFOLIO_DIGEST]
    assert _rows(entitlements.TIER_PRO, portfolio_digest_max_per_week=10) == \
        _rows(entitlements.TIER_PRO)


def test_switched_on_the_key_set_is_the_same_on_every_tier():
    keys = {t: [r["key"] for r in _rows(t, portfolio_digest_enabled=True)]
            for t in entitlements.TIER_ORDER}
    assert len({tuple(k) for k in keys.values()}) == 1
    assert pf.KEY_PORTFOLIO_DIGEST in keys[entitlements.TIER_FREE]


def test_switched_on_the_row_sits_in_the_plan_block_before_the_always_rows():
    rows = _rows(entitlements.TIER_PRO, portfolio_digest_enabled=True)
    idx = [r["key"] for r in rows].index(pf.KEY_PORTFOLIO_DIGEST)
    assert all(r["group"] == pf.GROUP_PLAN for r in rows[:idx + 1])


def test_an_unrecognised_tier_still_yields_no_rows():
    assert pf.features_for_tier("platinum", monthly_credits=1, report_cost=20, chat_cost=1,
                                portfolio_digest_enabled=True) == []


def test_the_module_reads_no_settings():
    """The switch is the caller's argument: plan_features stays pure."""
    code = re.sub(r'"""[\s\S]*?"""|#[^\n]*', "", inspect.getsource(pf))
    assert "def features_for_tier" in code     # the strip left the code
    for banned in ("PORTFOLIO_DIGEST_ENABLED", "from app.config", "import settings", "settings."):
        assert banned not in code, banned


@pytest.mark.parametrize("tier", entitlements.TIER_ORDER)
def test_the_unlocked_row_names_only_the_sections_the_summary_has(tier):
    """2026-12-14 review: the row sold "where the value sits … upcoming earnings", but since
    2026-12-12 ("only keep those two") the summary has two parts: Top Movers and Snapshot
    ratings. The row names exactly those while `SECTION_KEYS` is that pair."""
    from app.schemas import portfolio_digest as schema

    (row,) = _digest_rows(tier, portfolio_digest_enabled=True, portfolio_digest_max_per_week=10)
    if not entitlements.portfolio_digest_unlocked(tier):
        return
    assert tuple(schema.SECTION_KEYS) == (schema.SECTION_MOVERS, schema.SECTION_SNAPSHOTS), (
        "the summary's sections changed: reword the paid row to name them"
    )
    detail = row["detail"].lower()
    assert "top movers" in detail and "snapshot ratings" in detail, row["detail"]
    for gone in ("where the value sits", "upcoming earnings", "allocation", "concentrat"):
        assert gone not in detail, (gone, row["detail"])
