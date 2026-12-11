"""Portfolio breadth score v2 — the fixed-scale math (`app/services/portfolio_breadth.py`).

Owner 2026-12-10: "Fixed-scale breadth (Recommended)", "20 holdings / 6 sectors, 60/40
(Recommended)". Pins: the curve anchors, the golden table with its point splits, the
provable properties (P1, P2 restated, P3-P10), the DOCUMENTED non-monotone cases (a
decision, not an accident), the no-known-group fold, the exact detail strings, and the
vectors file the iOS mirror replays (`tests/data/portfolio_breadth_vectors_v2.json`).
Pure math: no I/O, no network.
"""

import json
import math
import random
from pathlib import Path

import pytest

from app.services import portfolio_breadth as b

VECTORS_PATH = Path(__file__).resolve().parent / "data" / "portfolio_breadth_vectors_v2.json"

T, F, E, H, I, U = ("Technology", "Financial Services", "Energy", "Healthcare",
                    "Industrials", "Utilities")


def _rows(spec):
    return [b.BreadthRow(ticker=t, value=v, group=g) for t, v, g in spec]


def _score(spec):
    book = b.exposures_from_rows(_rows(spec))
    return b.score_breadth(book.exposures)


def _equal(groups):
    """Equal-weight book: one holding per entry, entry = its group (None = unknown)."""
    return [(f"T{i:02d}", 1.0, g) for i, g in enumerate(groups)]


# ── Constants and curve anchors ──────────────────────────────────────────────────────────


def test_constants_are_the_owner_decision():
    assert b.SCORING_VERSION == 2
    assert b.TARGET_EFFECTIVE_HOLDINGS == 20.0 and b.TARGET_EFFECTIVE_SECTORS == 6.0
    assert (b.POSITION_BUDGET, b.SECTOR_BUDGET) == (60, 40)
    assert b.POSITION_BUDGET + b.SECTOR_BUDGET == 100 == b.POSITION_BUDGET_ALONE
    assert (b.POSITION_LABEL, b.SECTOR_LABEL) == ("Holdings Spread", "Sector Spread")
    assert [k for k, _, _ in b.BUDGETS] == ["position", "sector"]
    assert [t for _, t in b.MESSAGE_BANDS] == [
        "Excellent diversification", "Well diversified", "Moderately diversified",
        "Somewhat concentrated"]
    assert b.MESSAGE_FLOOR == "Highly concentrated"
    assert [f for f, _ in b.MESSAGE_BANDS] == [85, 70, 55, 40]
    assert b.ZONE_BANDS == ((70, "green"), (40, "yellow")) and b.ZONE_FLOOR == "red"


def test_crypto_group_is_the_service_bucket():
    from app.services.portfolio_insights_service import CRYPTO_BUCKET

    assert b.CRYPTO_GROUP == CRYPTO_BUCKET


@pytest.mark.parametrize("n,micro", [
    (2, 231378), (3, 366726), (5, 537244), (10, 768622), (15, 903969), (20, 1_000_000),
    (25, 1_000_000), (1000, 1_000_000),
])
def test_holdings_curve_anchors(n, micro):
    assert b.quality_micro(float(n), 20.0) == micro


@pytest.mark.parametrize("n,micro", [
    (2, 386853), (3, 613147), (4, 773706), (5, 898244), (6, 1_000_000), (11, 1_000_000),
])
def test_sector_curve_anchors(n, micro):
    assert b.quality_micro(float(n), 6.0) == micro


@pytest.mark.parametrize("n", [1.0, 0.5, 0.0, -3.0, float("nan"), float("inf"), float("-inf")])
def test_quality_is_zero_for_one_part_or_garbage(n):
    assert b.quality_micro(n, 20.0) == 0


def test_points_and_ratio_are_integer_half_up():
    assert b.points(500_000, 1) == 1          # exactly .5 goes up
    assert b.points(499_999, 1) == 0
    assert b.points(1_000_000, 60) == 60 and b.points(0, 40) == 0
    assert b.points(231378, 60) == 14 and b.points(386853, 40) == 15
    assert b.ratio_pct(30, 60) == 50 and b.ratio_pct(1, 3) == 33 and b.ratio_pct(2, 3) == 67
    assert b.ratio_pct(5, 0) == 0
    assert b.round_half_up(40.5) == 41 and b.round_half_up(2.5) == 3


def test_sorted_sum_is_order_independent_and_ascending():
    xs = [0.1, 1e16, -1e16, 0.2, 0.3]
    assert b.sorted_sum(xs) == b.sorted_sum(list(reversed(xs)))
    total = 0.0
    for x in sorted(xs):
        total += x
    assert b.sorted_sum(xs) == total


# ── Golden table (design §10, splits pinned) ─────────────────────────────────────────────


GOLDEN = [
    ("AAPL+JPM equal", [("AAPL", 1, T), ("JPM", 1, F)], 29, 14, 15),
    ("+ XOM 1%", [("AAPL", 49.5, T), ("JPM", 49.5, F), ("XOM", 1, E)], 30, 14, 16),
    ("3 equal / 3 sectors", _equal([T, F, E]), 47, 22, 25),
    ("5 equal / 1 sector", _equal([T] * 5), 32, 32, 0),
    ("5 equal / 5 sectors", _equal([T, F, E, H, I]), 68, 32, 36),
    ("10 equal / 1 sector", _equal([T] * 10), 46, 46, 0),
    ("10 equal / 6 sectors 2/2/2/2/1/1", _equal([T, T, F, F, E, E, H, H, I, U]), 84, 46, 38),
    ("10 equal / 6 sectors 5/1/1/1/1/1", _equal([T] * 5 + [F, E, H, I, U]), 73, 46, 27),
    ("15 equal / 6 sectors 3/3/3/2/2/2",
     _equal([T] * 3 + [F] * 3 + [E] * 3 + [H] * 2 + [I] * 2 + [U] * 2), 93, 54, 39),
    ("20 equal / 6 sectors 4/4/3/3/3/3",
     _equal([T] * 4 + [F] * 4 + [E] * 3 + [H] * 3 + [I] * 3 + [U] * 3), 100, 60, 40),
    ("20 equal / 1 sector", _equal([T] * 20), 60, 60, 0),
    ("BTC/ETH/SOL 60/30/10",
     [("BTCUSD", 60, "Crypto"), ("ETHUSD", 30, "Crypto"), ("SOLUSD", 10, "Crypto")], 16, 16, 0),
    ("$1k/$3k/$6k tech", [("A", 1000, T), ("B", 3000, T), ("C", 6000, T)], 16, 16, 0),
    ("^GSPC + GCUSD + AAPL", [("^GSPC", 1, None), ("GCUSD", 1, None), ("AAPL", 1, T)], 22, 22, 0),
    ("VOO 90 + AAPL 10, no look-through", [("VOO", 90, None), ("AAPL", 10, T)], 4, 4, 0),
    ("NVDA 60 + DOGE 40", [("NVDA", 60, T), ("DOGEUSD", 40, "Crypto")], 28, 13, 15),
    ("AAPL 50 + JPM 25 + unknown 25", [("AAPL", 50, T), ("JPM", 25, F), ("X", 25, None)],
     30, 20, 10),
]


@pytest.mark.parametrize("name,spec,score,pos,sec", GOLDEN, ids=[g[0] for g in GOLDEN])
def test_golden_table(name, spec, score, pos, sec):
    r = _score(spec)
    assert (r.score, r.position_points, r.sector_points) == (score, pos, sec), name
    assert (r.position_max, r.sector_max) == (60, 40)
    assert r.message == b.message(score) and r.zone == b.zone(score)


def test_all_unknown_book_is_scored_on_holdings_alone():
    """No known group: the Sector Spread bar is omitted and Holdings Spread takes all 100
    points (decisions2: the `_BUDGETS_NO_CAP`-style fold). The design's 28 assumed a
    sector bar; under the fold 4 equal unknown holdings read ln4/ln20 of 100."""
    r = _score(_equal([None] * 4))
    assert r.sector_points is None and r.sector_max is None and r.sector_zone is None
    assert not r.has_sector_bar
    assert r.position_max == 100
    assert r.position_points == b.points(b.quality_micro(4.0, 20.0), 100) == 46
    assert r.score == 46


def test_all_excluded_book_is_scored_on_holdings_alone():
    """100 % bond funds: nothing known remains for sector breadth."""
    e = b.BreadthExposures(positions={"BND": 0.5, "AGG": 0.5}, known_groups={},
                           unknown=0.0, excluded={"Bonds": 1.0})
    r = b.score_breadth(e)
    assert r.sector_points is None and r.position_max == 100
    assert r.score == b.points(b.quality_micro(2.0, 20.0), 100) == 23


def test_excluded_value_leaves_sector_breadth_renormalised():
    """Named non-equity slices are left out; the sector score is over what remains."""
    with_bonds = b.score_breadth(b.BreadthExposures(
        positions={"AAPL": 0.3, "JPM": 0.3, "BND": 0.4},
        known_groups={T: 0.3, F: 0.3}, unknown=0.0, excluded={"Bonds": 0.4}))
    without = _score([("AAPL", 1, T), ("JPM", 1, F)])
    assert with_bonds.sector_points == without.sector_points == 15


def test_single_position_book_reads_zero_position_points():
    r = b.score_breadth(b.BreadthExposures(positions={"AAPL": 1.0}, known_groups={T: 1.0}))
    assert r.position_points == 0 and r.sector_points == 0 and r.score == 0
    assert r.message == "Highly concentrated" and r.zone == "red"


def test_empty_and_garbage_exposures_never_raise():
    r = b.score_breadth(b.BreadthExposures(positions={}))
    assert r.score == 0 and r.effective_holdings == 0.0
    r = b.score_breadth(b.BreadthExposures(
        positions={"A": float("nan"), "B": -1.0, "C": float("inf"), "D": 1.0, "E": 1.0},
        known_groups={T: float("nan"), F: 1.0}, unknown=float("inf"),
        excluded={"Bonds": -2.0}))
    assert r.effective_holdings == pytest.approx(2.0)
    assert r.sector_points == 0   # one usable known group, garbage unknown ignored


# ── Documented NON-monotone cases (pinned: a decision, not an accident) ──────────────────


def test_pinned_equal_add_to_an_existing_sector_drops_a_band():
    """AAPL, MSFT (Technology), JPM, JNJ, XOM, CAT equal = 70 "Well diversified"; adding
    NVDA (Technology) at equal size = 69 "Moderately diversified" (critique P2)."""
    base = [("AAPL", 1, T), ("MSFT", 1, T), ("JPM", 1, F), ("JNJ", 1, H), ("XOM", 1, E),
            ("CAT", 1, I)]
    before, after = _score(base), _score(base + [("NVDA", 1, T)])
    assert (before.score, before.position_points, before.sector_points) == (70, 36, 34)
    assert (after.score, after.position_points, after.sector_points) == (69, 39, 30)
    assert before.message == "Well diversified" and after.message == "Moderately diversified"
    assert before.zone == "green" and after.zone == "yellow"


def test_pinned_small_same_sector_and_unknown_adds_cost_a_point():
    """AAPL $40 Tech + JPM $20 Fin + XOM $15 Energy = 40 (19+21); MSFT $1 (Tech) → 39;
    ^GSPC $1 (unknown, folded into the largest known group) → 39."""
    base = [("AAPL", 40, T), ("JPM", 20, F), ("XOM", 15, E)]
    r0 = _score(base)
    assert (r0.score, r0.position_points, r0.sector_points) == (40, 19, 21)
    r1 = _score(base + [("MSFT", 1, T)])
    r2 = _score(base + [("^GSPC", 1, None)])
    assert (r1.score, r1.position_points, r1.sector_points) == (39, 19, 20)
    assert (r2.score, r2.position_points, r2.sector_points) == (39, 19, 20)


def test_pinned_first_known_group_ends_the_fold():
    """4 unknown = 46 on holdings alone; learning ONE sector adds a 0-point sector bar
    and shrinks the holdings budget to 60: the total drops (P4 is about sector points)."""
    before = _score(_equal([None] * 4))
    after = _score(_equal([T, None, None, None]))
    assert before.score == 46 and before.sector_points is None
    assert after.sector_points == 0 and after.position_max == 60
    assert after.score < before.score


# ── Properties over many random books ────────────────────────────────────────────────────


_GROUPS = [T, F, E, H, I, U, "Basic Materials", "Real Estate", "Crypto"]
_SEED = 20261210


def _random_book(rng, *, n_max=14, unknown_p=0.15, integer=False):
    n = rng.randint(2, n_max)
    book = []
    for i in range(n):
        if integer:
            v = float(rng.randint(1, 5000))
        else:
            v = rng.choice([rng.uniform(1, 10), rng.uniform(10, 1000), rng.uniform(1000, 1e6),
                            rng.lognormvariate(5, 2)])
        g = None if rng.random() < unknown_p else rng.choice(_GROUPS[: rng.randint(1, 9)])
        book.append((f"S{i:02d}", v, g))
    return book


def _check_bounds(r):
    assert 0 <= r.position_points <= r.position_max
    if r.has_sector_bar:
        assert 0 <= r.sector_points <= r.sector_max
        assert r.position_max + r.sector_max == 100
    else:
        assert r.position_max == 100
    assert r.score == r.position_points + (r.sector_points or 0)
    assert 0 <= r.score <= 100
    assert r.message == b.message(r.score) and r.zone == b.zone(r.score)
    assert r.position_zone == b.zone(b.ratio_pct(r.position_points, r.position_max))


def test_p1_new_group_add_no_bigger_than_the_smallest_never_lowers_anything():
    rng = random.Random(_SEED)
    checked = 0
    for _ in range(3000):
        book = _random_book(rng)
        groups = {g for _, _, g in book if g}
        if not groups:
            continue      # the FIRST known group ends the fold (pinned above)
        new_groups = [g for g in _GROUPS if g not in groups]
        if not new_groups:
            continue
        smallest = min(v for _, v, _ in book)
        add = ("NEW", rng.uniform(0.01, 1.0) * smallest, rng.choice(new_groups))
        r0, r1 = _score(book), _score(book + [add])
        assert r1.position_points >= r0.position_points, (book, add)
        assert r1.sector_points >= r0.sector_points, (book, add)
        assert r1.score >= r0.score, (book, add)
        checked += 1
    assert checked > 1000


def test_p2_restated_equal_weight_adds_never_lower_holdings_spread():
    """(a) n+1 equal holdings never earn fewer Holdings Spread points than n; (b) the
    total never falls when the new equal holding opens a NEW group. (An equal add to an
    EXISTING group can lower the total — pinned above.)"""
    rng = random.Random(_SEED + 2)
    for _ in range(2000):
        n = rng.randint(1, 30)
        groups = [rng.choice(_GROUPS[:7]) for _ in range(n)]
        r0 = _score(_equal(groups))
        r1 = _score(_equal(groups + [rng.choice(_GROUPS)]))
        assert r1.position_points >= r0.position_points
        unused = [g for g in _GROUPS if g not in groups]
        if unused:
            r2 = _score(_equal(groups + [rng.choice(unused)]))
            assert r2.score >= r0.score, groups


def test_p3_robin_hood_transfer_never_lowers_holdings_spread():
    rng = random.Random(_SEED + 3)
    for _ in range(2000):
        book = _random_book(rng, unknown_p=0.0)
        vals = sorted(range(len(book)), key=lambda i: book[i][1])
        lo, hi = vals[0], vals[-1]
        gap = book[hi][1] - book[lo][1]
        if gap <= 0:
            continue
        t = rng.uniform(0, gap / 2)       # never crosses
        moved = list(book)
        moved[hi] = (book[hi][0], book[hi][1] - t, book[hi][2])
        moved[lo] = (book[lo][0], book[lo][1] + t, book[lo][2])
        assert _score(moved).position_points >= _score(book).position_points


def test_p3_robin_hood_transfer_between_groups_never_lowers_sector_spread():
    rng = random.Random(_SEED + 33)
    for _ in range(1500):
        k = rng.randint(2, 8)
        known = {g: rng.uniform(0.5, 100.0) for g in _GROUPS[:k]}
        ranked = sorted(known, key=known.get)
        lo, hi = ranked[0], ranked[-1]
        t = rng.uniform(0, (known[hi] - known[lo]) / 2)
        moved = dict(known)
        moved[hi] -= t
        moved[lo] += t
        pos = {f"P{i}": 1.0 for i in range(5)}
        r0 = b.score_breadth(b.BreadthExposures(positions=pos, known_groups=known))
        r1 = b.score_breadth(b.BreadthExposures(positions=pos, known_groups=moved))
        assert r1.sector_points >= r0.sector_points


def test_p4_learning_an_unknown_sector_never_lowers_sector_spread():
    rng = random.Random(_SEED + 4)
    checked = 0
    for _ in range(3000):
        book = _random_book(rng, unknown_p=0.4)
        unknown = [i for i, (_, _, g) in enumerate(book) if g is None]
        if not unknown or not any(g for _, _, g in book):
            continue
        i = rng.choice(unknown)
        learned = list(book)
        learned[i] = (book[i][0], book[i][1], rng.choice(_GROUPS))
        r0, r1 = _score(book), _score(learned)
        assert r1.sector_points >= r0.sector_points, (book, learned[i])
        assert r1.position_points == r0.position_points
        checked += 1
    assert checked > 500


def test_p6_scaling_every_value_by_a_power_of_two_changes_nothing():
    rng = random.Random(_SEED + 6)
    for _ in range(1000):
        book = _random_book(rng)
        k = rng.choice([-20, -3, 1, 7, 30])
        scaled = [(t, v * (2.0 ** k), g) for t, v, g in book]
        assert _score(scaled) == _score(book)


def test_p7_row_order_changes_nothing():
    rng = random.Random(_SEED + 7)
    for _ in range(1000):
        book = _random_book(rng)
        shuffled = list(book)
        rng.shuffle(shuffled)
        assert _score(shuffled) == _score(book)


def test_p8_splitting_a_holding_within_its_group_never_lowers_holdings_spread():
    rng = random.Random(_SEED + 8)
    for _ in range(1500):
        book = _random_book(rng, integer=True)
        i = rng.randrange(len(book))
        t, v, g = book[i]
        v2 = float(int(v) * 2)       # integers: every sum is exact
        doubled = [(tt, vv * 2.0, gg) for tt, vv, gg in book]
        split = list(doubled)
        split[i] = (t, v2 / 2, g)
        split.append((t + "X", v2 / 2, g))
        r0, r1 = _score(doubled), _score(split)
        assert r1.position_points >= r0.position_points
        assert r1.sector_points == r0.sector_points


def test_p9_duplicate_rows_equal_one_merged_row():
    rng = random.Random(_SEED + 9)
    for _ in range(1000):
        book = _random_book(rng, integer=True)
        i = rng.randrange(len(book))
        t, v, g = book[i]
        dup = [(tt, vv * 2.0, gg) for tt, vv, gg in book]
        merged = _score(dup)
        dup[i] = (t, v, g)
        dup.append((t.lower() if rng.random() < 0.5 else t, v, g))
        assert _score(dup) == merged


def test_p9_class_share_spellings_merge():
    a = _score([("BRK.B", 50, F), ("BRK-B", 50, F), ("AAPL", 100, T)])
    c = _score([("BRK-B", 100, F), ("AAPL", 100, T)])
    assert a == c
    assert b.position_key(" brk/b ") == "BRK-B" == b.position_key("BRK.B")


def test_p10_bounds_over_random_books():
    rng = random.Random(_SEED + 10)
    for _ in range(3000):
        book = _random_book(rng, n_max=40, unknown_p=rng.choice([0.0, 0.3, 1.0]))
        _check_bounds(_score(book))


def test_outlier_magnitudes_stay_finite_and_bounded():
    books = [
        [("A", 1e-300, T), ("B", 1e300, F)],
        [("A", 1e308, T), ("B", 1e308, F), ("C", 1e308, E)],
        [("A", 5e-324, T), ("B", 5e-324, F)],
        [("A", 1.0, T)] + [(f"Z{i}", 1e-12, F) for i in range(500)],
    ]
    for book in books:
        r = _score(book)
        _check_bounds(r)
        assert math.isfinite(r.effective_holdings)


# ── Detail lines (exact strings; facts only) ─────────────────────────────────────────────


def _details(spec, *, counting=False):
    book = b.exposures_from_rows(_rows(spec))
    r = b.score_breadth(book.exposures)
    e = book.exposures
    pos = b.position_detail(book.largest_ticker, book.largest_weight,
                            entered_positions=book.entered_positions,
                            effective_holdings=r.effective_holdings,
                            counting_fund_holdings=counting)
    return pos, b.sector_detail(e.known_groups, e.unknown, e.excluded)


def test_detail_two_equal_sectors_ties_break_by_name():
    pos, sec = _details([("JPM", 1, F), ("AAPL", 1, T)])
    assert pos == "Largest: AAPL 50% · weighted like 2 equal-size holdings"
    assert sec == "Financial Services holds 50% of value · 2 sectors"


def test_detail_one_sector_is_singular():
    pos, sec = _details(_equal([T] * 5))
    assert sec == "All of the value is in Technology"
    assert pos == "Largest: T00 20% · weighted like 5 equal-size holdings"


def test_detail_unknown_share_is_raw_not_folded():
    _, sec = _details([("AAPL", 50, T), ("JPM", 25, F), ("X", 25, None)])
    assert sec == "Technology holds 50% of value · 2 sectors · sector unknown for 25%"
    _, sec = _details([("VOO", 90, None), ("AAPL", 10, T)])
    assert sec == "Technology holds 10% of value · sector unknown for 90%"


def test_detail_crypto_counts_as_a_group():
    _, sec = _details([("NVDA", 60, T), ("DOGEUSD", 40, "Crypto")])
    assert sec == "Technology holds 60% of value · 2 groups"
    _, sec = _details([("BTCUSD", 1, "Crypto"), ("ETHUSD", 1, "Crypto")])
    assert sec == "All of the value is in Crypto"


def test_detail_excluded_slices_are_named_and_not_counted():
    sec = b.sector_detail({T: 0.35, F: 0.35}, 0.0, {"Bonds": 0.30})
    assert sec == "Financial Services holds 35% of value · 2 sectors · Bonds 30% not counted"
    sec = b.sector_detail({T: 0.6}, 0.0, {"Commodities": 0.1, "Bonds": 0.3})
    assert sec == "Technology holds 60% of value · Bonds and Commodities 40% not counted"
    sec = b.sector_detail({T: 0.5}, 0.1, {"Bonds": 0.2, "Commodities": 0.1, "Currencies": 0.1})
    assert sec == ("Technology holds 50% of value · sector unknown for 10% · "
                   "Bonds, Commodities and Currencies 40% not counted")


def test_detail_no_known_group_has_no_sector_line():
    assert b.sector_detail({}, 1.0, {}) is None
    assert b.sector_detail({}, 0.0, {"Bonds": 1.0}) is None
    assert b.sector_detail({T: float("nan")}, 1.0, {}) is None


def test_detail_never_overstates_near_the_whole():
    sec = b.sector_detail({T: 0.997, F: 0.003}, 0.0, {})
    assert sec == "Technology holds >99% of value · 2 sectors"
    sec = b.sector_detail({T: 0.9999, F: 0.0001}, 0.0, {})
    assert sec == "Technology holds >99% of value · 2 sectors"
    _, sec = _details([("AAPL", 999, T), ("X", 1, None)])
    assert sec == "Technology holds >99% of value · sector unknown for <1%"


def test_position_detail_wording():
    assert b.position_detail("VOO", 1.0, entered_positions=1, effective_holdings=27.4,
                             counting_fund_holdings=True) == (
        "Largest: VOO 100% · weighted like 27 equal-size holdings, counting fund holdings")
    assert b.position_detail("AAPL", 0.999, entered_positions=2, effective_holdings=1.002,
                             counting_fund_holdings=False) == (
        "Largest: AAPL >99% · weighted like 1 equal-size holding")
    assert b.position_detail("AAPL", 0.31, entered_positions=5, effective_holdings=4.23,
                             counting_fund_holdings=False) == (
        "Largest: AAPL 31% · weighted like 4.2 equal-size holdings")


_ADVICE_WORDS = ("should", "consider", "add ", "reduce", "buy", "sell", "rebalance", "trim",
                 "recommend", "too much", "too little", "overweight", "underweight")


def test_detail_lines_and_verdicts_carry_no_advice():
    rng = random.Random(_SEED + 11)
    texts = [t for _, t in b.MESSAGE_BANDS] + [b.MESSAGE_FLOOR, b.POSITION_LABEL, b.SECTOR_LABEL]
    for _ in range(300):
        book = _random_book(rng, unknown_p=0.3)
        pos, sec = _details(book, counting=rng.random() < 0.5)
        texts += [pos, sec or ""]
    texts.append(b.sector_detail({T: 0.5}, 0.1, {"Bonds": 0.4}) or "")
    for text in texts:
        low = text.lower()
        assert not any(w in low for w in _ADVICE_WORDS), text


# ── Vectors (the iOS mirror's replay contract) ───────────────────────────────────────────


def _evaluate(vector_input):
    """One vector input → the expected block. Also used to (re)generate the file."""
    if "rows" in vector_input:
        rows = [b.BreadthRow(ticker=r["ticker"], value=r["value"], group=r.get("group"),
                             excluded=r.get("excluded"))
                for r in vector_input["rows"]]
        book = b.exposures_from_rows(rows)
        e = book.exposures
        largest_ticker, largest_weight = book.largest_ticker, book.largest_weight
        entered, counting = book.entered_positions, False
    else:
        x = vector_input["exposures"]
        e = b.BreadthExposures(positions=x["positions"], known_groups=x["known_groups"],
                               unknown=x["unknown"], excluded=x["excluded"])
        lg = vector_input["largest"]
        largest_ticker, largest_weight = lg["ticker"], lg["weight"]
        entered, counting = lg["entered_positions"], lg["counting_fund_holdings"]
    r = b.score_breadth(e)
    return {
        "effective_holdings": r.effective_holdings,
        "effective_sectors": r.effective_sectors,
        "position_quality_micro": r.position_quality_micro,
        "sector_quality_micro": r.sector_quality_micro,
        "position_points": r.position_points,
        "position_max": r.position_max,
        "sector_points": r.sector_points,
        "sector_max": r.sector_max,
        "score": r.score,
        "message": r.message,
        "zone": r.zone,
        "position_zone": r.position_zone,
        "sector_zone": r.sector_zone,
        "sector_count": sum(1 for v in e.known_groups.values()
                            if isinstance(v, (int, float)) and math.isfinite(v) and v > 0),
        "position_detail": b.position_detail(
            largest_ticker, largest_weight, entered_positions=entered,
            effective_holdings=r.effective_holdings, counting_fund_holdings=counting,
        ) if largest_ticker else None,
        "sector_detail": b.sector_detail(e.known_groups, e.unknown, e.excluded),
    }


def _vectors():
    return json.loads(VECTORS_PATH.read_text())


def test_vectors_file_shape():
    data = _vectors()
    assert data["scoring_version"] == b.SCORING_VERSION
    c = data["constants"]
    assert c == {
        "target_effective_holdings": b.TARGET_EFFECTIVE_HOLDINGS,
        "target_effective_sectors": b.TARGET_EFFECTIVE_SECTORS,
        "quality_scale": b.QUALITY_SCALE,
        "position_budget": b.POSITION_BUDGET,
        "sector_budget": b.SECTOR_BUDGET,
        "position_budget_alone": b.POSITION_BUDGET_ALONE,
        "message_bands": [[f, t] for f, t in b.MESSAGE_BANDS],
        "message_floor": b.MESSAGE_FLOOR,
        "zone_bands": [[f, t] for f, t in b.ZONE_BANDS],
        "zone_floor": b.ZONE_FLOOR,
        "position_label": b.POSITION_LABEL,
        "sector_label": b.SECTOR_LABEL,
    }
    vectors = data["vectors"]
    assert len(vectors) >= 40
    names = [v["name"] for v in vectors]
    assert len(set(names)) == len(names)
    kinds = {("rows" if "rows" in v["input"] else "exposures") for v in vectors}
    assert kinds == {"rows", "exposures"}
    # The set covers every branch the mirror has to reproduce.
    exp = [v["expected"] for v in vectors]
    assert any(x["sector_points"] is None for x in exp)                 # the 100-point fold
    assert any(x["score"] == 100 for x in exp) and any(x["score"] == 0 for x in exp)
    assert {x["message"] for x in exp} == {t for _, t in b.MESSAGE_BANDS} | {b.MESSAGE_FLOOR}
    assert any("not counted" in (x["sector_detail"] or "") for x in exp)
    assert any("sector unknown" in (x["sector_detail"] or "") for x in exp)
    assert any("counting fund holdings" in (x["position_detail"] or "") for x in exp)
    assert any(">99%" in (x["sector_detail"] or "") for x in exp)


def test_python_reproduces_every_vector_exactly():
    for v in _vectors()["vectors"]:
        got = _evaluate(v["input"])
        want = v["expected"]
        assert got.keys() == want.keys(), v["name"]
        for key, value in want.items():
            if key in ("effective_holdings", "effective_sectors") and value is not None:
                # Exact in Python; the Swift replay compares with a 1e-9 relative bound.
                assert got[key] == value, (v["name"], key, got[key], value)
            else:
                assert got[key] == value, (v["name"], key, got[key], value)
