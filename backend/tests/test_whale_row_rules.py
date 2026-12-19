"""Which stored trade rows are news (`_whale_row_rules`): the readers' guard against rows
stored late or stored again under a moved date. 2026-12-19 review, K1 / congress-07."""
from __future__ import annotations

import pytest

from app.services._whale_row_rules import (
    collapse_redated_twins,
    drop_redated_repeats,
    iso_day,
    is_late_backfill_row,
)


def row(id, day="2026-11-02", disc="2026-11-20", at="2026-11-21T02:00:00+00:00", **k):
    return {"id": id, "whale_id": "w", "ticker": "AAPL", "action": "BOUGHT",
            "amount_range": "$1,001 - $15,000", "date": day, "disclosure_date": disc,
            "created_at": at, **k}


LATER = "2026-11-24T02:00:00+00:00"


@pytest.mark.parametrize("stored,grouped,want", [
    ("2026-11-21T02:00:01+00:00", "2026-11-21T02:00:00+00:00", False),
    ("2026-11-24T02:00:00Z", "2026-11-21T02:00:00+00:00", False),      # exactly 3 days: repair
    ("2026-11-24T02:00:01", "2026-11-21T02:00:00+00:00", True),
    ("2026-11-20T02:00:00Z", "2026-11-21T02:00:00Z", False),           # row older than group
    (None, "2026-11-21T02:00:00Z", False), ("junk", "2026-11-21", False),
    ("2026-12-21", None, False),
])
def test_late_backfill_is_judged_against_the_rows_own_group(stored, grouped, want):
    assert is_late_backfill_row(row("a", at=stored, whale_trade_groups={"created_at": grouped})) is want
    assert is_late_backfill_row(row("a", at=stored, whale_trade_groups=[{"created_at": grouped}])) is want


@pytest.mark.parametrize("bad", [None, "x", 3, {}, {"created_at": LATER},
                                 {"created_at": LATER, "whale_trade_groups": []},
                                 {"created_at": LATER, "whale_trade_groups": "x"}])
def test_a_row_that_cannot_be_judged_is_kept(bad):
    assert is_late_backfill_row(bad) is False


@pytest.mark.parametrize("moved", [{"day": "2026-11-03"}, {"disc": "2026-11-19"},
                                   {"day": "2026-11-01", "disc": "2026-11-21"}])
def test_a_redated_repeat_is_dropped(moved):
    assert drop_redated_repeats([row("new", at=LATER, **moved)], [row("old")]) == []


@pytest.mark.parametrize("other", [
    {"day": "2026-11-04"}, {"ticker": "MSFT"}, {"action": "SOLD"}, {"whale_id": "w2"},
    {"amount_range": "$15,001 - $50,000"}, {"amount_range": None}, {"disc": None},
])
def test_anything_else_is_a_real_trade(other):
    fresh = row("new", **{"at": LATER, **other})
    assert drop_redated_repeats([fresh], [row("old")]) == [fresh]


def test_consecutive_days_in_one_ingestion_are_two_trades():
    a, b = row("a"), row("b", day="2026-11-03", at="2026-11-21T02:00:40+00:00")
    assert drop_redated_repeats([b], [a]) == [b]
    assert collapse_redated_twins([a, b]) == [a, b]


def test_matching_is_one_to_one():
    fresh = [row("n1", at=LATER), row("n2", day="2026-11-03", at=LATER)]
    assert len(drop_redated_repeats(fresh, [row("old")])) == 1
    assert len(drop_redated_repeats(fresh, [row("old"), row("old2", day="2026-11-03")])) == 0


def test_collapse_keeps_the_first_stored_copy_whatever_the_order():
    old, new = row("old"), row("new", day="2026-11-03", at=LATER)
    for rows in ([old, new], [new, old]):
        assert [r["id"] for r in collapse_redated_twins(rows)] == ["old"]


def test_13f_rows_and_empty_inputs_pass_through():
    a, b = row("a", amount_range=None), row("b", amount_range=None, at=LATER)
    assert collapse_redated_twins([a, b]) == [a, b]
    assert collapse_redated_twins([]) == [] == drop_redated_repeats([], [row("x")])


@pytest.mark.parametrize("v", [None, "", "2026-13-01", 5, {}, "not a date"])
def test_iso_day_never_raises(v):
    assert iso_day(v) is None


def _stored(i, tx, disc, stamp, group="g", sym="NVDA"):
    return {"id": i, "whale_id": "w", "trade_group_id": group, "ticker": sym, "action": "BOUGHT",
            "amount_range": "$1,001 - $15,000", "date": tx, "disclosure_date": disc,
            "created_at": f"{stamp}T00:00:00+00:00"}


def test_no_more_rows_are_dropped_than_the_filing_has_too_many():
    """Three trades, four rows: the AAPL copy goes, the second real NVDA lot stays."""
    rows = [_stored(1, "2026-10-01", "2026-11-01", "2026-11-02"),
            _stored(2, "2026-10-02", "2026-11-01", "2026-11-05"),
            _stored(3, "2026-10-05", "2026-11-01", "2026-11-02", sym="AAPL"),
            _stored(4, "2026-10-05", "2026-11-01", "2026-11-05", sym="AAPL")]
    assert [r["id"] for r in collapse_redated_twins(rows, at_most=1)] == [1, 2, 3]
    assert [r["id"] for r in collapse_redated_twins(rows)] == [1, 3]
    assert collapse_redated_twins(rows, at_most=0) == rows


def test_two_real_filings_a_day_apart_keep_the_trade_they_share():
    rows = [_stored(1, "2026-04-20", "2026-05-11", "2026-05-12", "a"),
            _stored(2, "2026-04-21", "2026-05-12", "2026-05-13", "b"),
            _stored(3, "2026-04-21", "2026-05-12", "2026-05-20", "b")]
    assert [r["id"] for r in collapse_redated_twins(rows, within_group=True)] == [1, 2]
    assert len(collapse_redated_twins(rows)) == 2

