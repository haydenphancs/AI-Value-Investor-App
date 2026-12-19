"""Politicians' trades: one derivation (`_whale_congress`) and the plan that stores it.

Every case here was a live defect found in the 2026-12-19 review (congress-01..17,
writer-jobs-1..3/6/8): sold-out stocks still shown as top holdings, the SMALLEST of several
same-day lots stored and pushed, one filing stored twice after FMP moved its date by a day,
and amended filings announced as new trades.
"""
from __future__ import annotations

from datetime import date

import pytest

from app.services import _whale_common as wc
from app.services._whale_congress import (
    CongressBook,
    StoredFiling,
    apply_congress_sync,
    build_congress_book,
    congress_asset_kind,
    is_crypto_trade_name,
    normalize_congress_ticker,
    pin_to_stored_dates,
    plan_congress_sync,
    read_stored_filings,
)

SMALL, MID, BIG = "$1,001 - $15,000", "$15,001 - $50,000", "$100,001 - $250,000"
TODAY = "2026-12-19"


def t(sym="AAPL", kind="Purchase", amount=SMALL, tx="2026-11-02", disc="2026-11-20",
      link="L1", owner="Self", asset="Stock", desc=None, **extra):
    return {"symbol": sym, "type": kind, "amount": amount, "transactionDate": tx,
            "disclosureDate": disc, "link": link, "owner": owner, "assetType": asset,
            "assetDescription": f"{sym} Inc" if desc is None else desc, **extra}


def book(*rows, **k) -> CongressBook:
    return build_congress_book(list(rows), TODAY, **k)


def holding(b, sym):
    return next((h for h in b.holdings if h["ticker"] == sym), None)


def rows_of(b, disc="2026-11-20"):
    return next(g for g in b.trade_groups if g["date"] == disc)["trades"]


def stored(b: CongressBook, *, drop=()) -> list[StoredFiling]:
    """The rows `apply_congress_sync` would have left behind for ``b``."""
    return [
        StoredFiling(id=f"g{i}", date=g["date"], trade_count=g["trade_count"], trades=[
            {**tr, "id": f"g{i}-{j}", "created_at": "2026-11-21T00:00:00+00:00"}
            for j, tr in enumerate(g["trades"]) if tr["ticker"] not in drop
        ])
        for i, g in enumerate(b.trade_groups)
    ]


# ── The walk ─────────────────────────────────────────────────────────────────


def test_a_full_sale_closes_the_position_whatever_its_range():
    b = book(t(amount=BIG, tx="2026-01-05", disc="2026-02-01"),
             t(kind="Sale (Full)", amount=SMALL, tx="2026-03-05", disc="2026-04-01"))
    assert b.holdings == []
    assert rows_of(b, "2026-04-01")[0]["trade_type"] == "Closed"


def test_a_partial_sale_is_never_closed_even_at_zero():
    b = book(t(kind="Sale (Partial)", amount=BIG))
    assert b.holdings == [] and rows_of(b)[0]["trade_type"] == "Decreased"


def test_a_members_own_exit_does_not_close_the_spouses_position():
    b = book(t(amount=MID, tx="2026-01-05", disc="2026-02-01", owner="Self"),
             t(amount=BIG, tx="2026-01-05", disc="2026-02-01", owner="Spouse"),
             t(kind="Sale (Full)", amount=MID, tx="2026-03-05", disc="2026-04-01", owner="Self"))
    assert holding(b, "AAPL")["value"] == pytest.approx(175_000.5)


def test_a_rebuy_after_an_exit_is_new_and_the_feed_order_does_not_matter():
    rows = [t(tx="2026-01-05", disc="2026-02-01"),
            t(kind="Sale (Full)", tx="2026-03-05", disc="2026-04-01"),
            t(tx="2026-06-05", disc="2026-07-01"),
            t("MSFT", tx="2026-06-05", disc="2026-07-01")]
    a, b = book(*rows), book(*reversed(rows))
    assert a == b
    assert {r["ticker"]: r["trade_type"] for r in rows_of(a, "2026-07-01")} == {
        "AAPL": "New", "MSFT": "New"}


def test_a_same_day_buy_and_full_sale_ends_flat():
    b = book(t(kind="Sale (Full)"), t(kind="Purchase"))
    assert b.holdings == []


# ── What counts as stock ─────────────────────────────────────────────────────


@pytest.mark.parametrize("asset,kind", [
    ("Stock Option", "Options"), ("Corporate Bond", "Bond"), ("Cryptocurrency", "Crypto"),
    ("Municipal Security", "Bond"), ("Non-Public Stock", "Private company"),
])
def test_non_stock_trades_are_listed_but_hold_no_position(asset, kind):
    b = book(t("NVDA", amount=BIG, asset=asset), t("AAPL", asset="Stock"))
    assert [h["ticker"] for h in b.holdings] == ["AAPL"]
    row = next(r for r in rows_of(b) if r["ticker"] == "NVDA")
    assert row["company_name"].endswith(f" · {kind}") and row["trade_type"] == "Increased"


@pytest.mark.parametrize("asset", ["", None, "Other Securities", "Other", "REIT", "ETF",
                                   "preferred-shares", "A type nobody has seen"])
def test_everything_not_denied_is_stock_like(asset):
    assert congress_asset_kind(asset) == "Stock"


def test_an_options_full_sale_never_closes_the_stock():
    b = book(t("PYPL", tx="2026-01-05", disc="2026-02-01"),
             t("PYPL", kind="Sale (Full)", asset="Stock Option", tx="2026-03-05", disc="2026-04-01"))
    assert holding(b, "PYPL") is not None


def test_a_stock_and_an_option_lot_of_equal_size_are_two_trades():
    b = book(t("BE", amount=BIG, asset="Stock Option"), t("BE", amount=BIG, asset="Stock"))
    row, = rows_of(b)
    assert row["amount"] == pytest.approx(2 * 175_000.5)
    assert row["company_name"].endswith(" · Stock + Options")
    assert holding(b, "BE")["value"] == pytest.approx(175_000.5)


def test_crypto_is_recognisable_from_the_stored_name():
    b = book(t("BTCUSD", asset="Cryptocurrency", desc="Bitcoin"))
    assert is_crypto_trade_name(rows_of(b)[0]["company_name"])
    assert not is_crypto_trade_name("Coinbase · Stock + Crypto") and not is_crypto_trade_name(None)


# ── Malformed rows ───────────────────────────────────────────────────────────


def test_malformed_rows_never_raise_and_never_invent_a_date():
    b = book(None, "x", {}, {"symbol": "AAPL"}, t(disc=None, tx=None), t(disc="garbage", tx=""),
             t(disc="2099-01-01"), t(kind=None), t(kind=7), t(sym=None, desc=""), t(amount=None),
             t(amount="$NaN - $inf", sym="MSFT", tx="2026-11-03"), t(asset=5, sym="KO"),
             t(tx="0001-01-01"), t(tx="9999-12-31"), t(disc="0001-01-01", tx=None))
    assert b.feed_floor == "2026-11-20" and b.last_disclosure_date == "2026-11-20"
    assert {g["date"] for g in b.trade_groups} == {"2026-11-20"}


@pytest.mark.parametrize("raw", [[], None, [{}], [None]])
def test_an_empty_feed_is_an_empty_book(raw):
    b = build_congress_book(raw, TODAY)
    assert (b.holdings, b.trade_groups, b.total_value, b.last_disclosure_date) == ([], [], 0, None)


@pytest.mark.parametrize("raw,want", [
    ("BRK/B", "BRK-B"), ("brk.b", "BRK-B"), ("$BTCUSD", "BTCUSD"), (" aapl ", "AAPL"),
    ("VZ TMUS", ""), ("--", ""), ("N/A", ""), (None, ""), ("JPM-PC", "JPM-PC"), ("0700.HK", "0700.HK"),
])
def test_tickers_are_normalised(raw, want):
    assert normalize_congress_ticker(raw) == want


@pytest.mark.parametrize("desc,asset,want", [
    ("AAPL - Apple Inc. - Common Stock", "Stock", "AAPL"), ("ACN", "Stock", "ACN"),
    ("Apple Inc", "Stock", None), ("US - Treasury Note", "Government Securities", None),
])
def test_a_blank_symbol_is_recovered_only_from_a_strict_description(desc, asset, want):
    b = book(t("", desc=desc, asset=asset))
    assert ([g["trades"][0]["ticker"] for g in b.trade_groups] or [None]) == [want]
    assert b.last_disclosure_date == "2026-11-20"       # the disclosure still happened


def test_an_exchange_is_neither_a_purchase_nor_a_sale():
    b = book(t("HZN", kind="Exchange"))
    assert b.trade_groups == [] and b.holdings == [] and b.feed_dates == {"2026-11-20"}


# ── Same-day lots, ranges, groups ────────────────────────────────────────────


def test_same_day_lots_are_summed_not_collapsed_to_the_smallest():
    b = book(t("MSFT", amount="$500,001 - $1,000,000", comment="a"),
             t("MSFT", amount=BIG, comment="b"), t("MSFT", amount=SMALL, comment="c"))
    row, = rows_of(b)
    assert row["amount_range"] == "$601,003 - $1,265,000"
    assert wc.parse_congress_amount_bounds(row["amount_range"]) == (601_003.0, 1_265_000.0)
    group = b.trade_groups[0]
    assert group["trade_count"] == len(group["trades"]) == 1
    assert group["net_amount_range"] == wc.format_amount_range(601_003, 1_265_000)


def test_an_open_ended_lot_makes_the_sum_open_ended_and_an_unreadable_one_is_ignored():
    b = book(t(amount="Over $50,000,000"), t(amount=SMALL), t(amount="???"))
    assert rows_of(b)[0]["amount_range"] == "Over $50,001,001"


def test_every_trade_of_a_large_filing_is_kept_in_a_total_order():
    rows = [t(f"T{i:03d}") for i in range(294)]
    b = book(*rows)
    assert b.trade_groups[0]["trade_count"] == len(rows_of(b)) == 294
    assert rows_of(b) == rows_of(book(*reversed(rows)))
    assert len(b.holdings) == 294


def test_a_balanced_filing_claims_no_direction():
    b = book(t("AAPL"), t("MSFT", kind="Sale (Partial)"))
    g = b.trade_groups[0]
    assert g["net_amount_range"] is None and g["net_amount"] == 0
    assert any(i.startswith("Bought") for i in g["insights"])
    assert any(i.startswith("Sold") for i in g["insights"])
    assert not any("Net" in i for i in g["insights"])


def test_the_stored_insight_gives_the_range_back():
    g = book(t(kind="Sale (Full)", amount=MID)).trade_groups[0]
    assert wc.congress_range_from_insights(g["insights"], g["net_action"]) == g["net_amount_range"]
    assert wc.congress_range_from_insights(g["insights"], "BOUGHT") is None
    assert wc.congress_range_from_insights(
        ["Net buying of $752K – $3.9M (disclosed range)"], "BOUGHT") == "$752K – $3.9M"
    for junk in (None, "x", [None, 3], ["Bought  (disclosed range)"], {"a": 1}):
        assert wc.congress_range_from_insights(junk, "BOUGHT") is None


# ── Amended filings ──────────────────────────────────────────────────────────


def _filing(n, disc, link, tx0="2024-05-"):
    return [t(f"T{i}", tx=f"{tx0}{10 + i}", disc=disc, link=link) for i in range(n)]


def test_an_amended_filing_shows_only_what_it_adds():
    original = _filing(6, "2024-06-14", "L1")
    b = book(*original, *_filing(6, "2026-08-05", "L2"),
             t("NEW", tx="2024-05-20", disc="2026-08-05", link="L2"))
    assert [r["ticker"] for r in rows_of(b, "2026-08-05")] == ["NEW"]
    assert b.total_value == pytest.approx(book(*original).total_value + 8_000.5)


def test_a_filing_of_only_repeats_has_no_group_but_is_known_to_the_feed():
    b = book(*_filing(6, "2024-06-14", "L1"), *_filing(6, "2026-08-05", "L2"))
    assert [g["date"] for g in b.trade_groups] == ["2024-06-14"]
    assert "2026-08-05" in b.feed_dates and b.last_disclosure_date == "2026-08-05"


def test_a_corrected_amount_replaces_the_original_once():
    b = book(*_filing(6, "2024-06-14", "L1"),
             *_filing(5, "2026-08-05", "L2"),
             t("T5", tx="2024-05-15", disc="2026-08-05", link="L2", amount=BIG))
    assert holding(b, "T5")["value"] == pytest.approx(175_000.5)
    assert [r["ticker"] for r in rows_of(b, "2026-08-05")] == ["T5"]


def test_two_reports_of_one_day_with_the_same_trades_count_once():
    """Mullin, 2025-10-01: seven and eight rows of the same trades, every range doubled."""
    b = book(t("ISRG", amount=BIG, link="L1", desc="Intuitive"),
             t("ADBE", kind="Sale", link="L1"),
             t("ISRG", amount=BIG, link="L2", desc="Intuitive Surgical, Inc."),
             t("ADBE", kind="Sale (Full)", link="L2"), t("IHF", link="L2"))
    assert {r["ticker"]: r["amount_range"] for r in rows_of(b)} == {
        "ISRG": BIG, "ADBE": SMALL, "IHF": SMALL}
    assert next(r for r in rows_of(b) if r["ticker"] == "ADBE")["trade_type"] == "Closed"


def test_a_full_and_a_partial_sale_in_two_reports_are_two_trades():
    b = book(t(kind="Sale (Partial)", link="L1"), t(kind="Sale (Full)", link="L2"))
    assert rows_of(b)[0]["amount"] == pytest.approx(16_001)


def test_the_same_trades_made_the_next_day_are_not_an_amendment():
    """Three sales on Oct 30 and the same three on Oct 31 are six sales."""
    syms = ("AAPL", "MSFT", "NVDA")
    b = book(*[t(s, kind="Sale (Partial)", tx="2026-10-30") for s in syms],
             *[t(s, kind="Sale (Partial)", tx="2026-10-31", disc="2026-11-25", link="L2") for s in syms])
    assert [g["trade_count"] for g in b.trade_groups] == [3, 3]


def test_no_number_or_name_depends_on_the_feed_order():
    rows = [t(amount=SMALL, desc="Apple"), t(amount=BIG, desc="Apple Inc."),
            t("MSFT", tx="2026-11-01"), t(kind="Sale (Partial)", owner="Spouse"),
            t(amount=SMALL, desc="Apple Computer", link="L2")]
    first = book(*rows)
    import itertools
    assert all(book(*p) == first for p in itertools.permutations(rows))


def test_two_equal_lots_in_one_filing_and_recurring_trades_both_survive():
    b = book(t(comment="lot 1"), t(comment="lot 2"),
             t(tx="2026-11-03"), t(tx="2026-12-02", disc="2026-12-10", link="L2"))
    assert holding(b, "AAPL")["value"] == pytest.approx(4 * 8_000.5)


def test_one_matching_trade_does_not_make_a_small_filing_an_amendment():
    """A day-away match needs a filing that mostly repeats: consecutive-day trades are real."""
    b = book(t(tx="2026-11-02"), t(tx="2026-11-03", disc="2026-11-25", link="L2"))
    assert b.trade_groups[0]["date"] == "2026-11-25" and len(b.trade_groups) == 2


# ── change_percent ───────────────────────────────────────────────────────────


def test_change_percent_is_what_the_newest_filing_changed_and_zero_elsewhere():
    b = book(t("AAPL", tx="2026-01-05", disc="2026-02-01"),
             t("KO", tx="2026-01-05", disc="2026-02-01"),
             t("MSFT", tx="2026-11-02", disc="2026-11-20"))
    assert holding(b, "MSFT")["change_percent"] == pytest.approx(33.33)
    assert holding(b, "AAPL")["change_percent"] == holding(b, "KO")["change_percent"] == 0.0


def test_a_correction_changes_the_book_by_the_difference_only():
    b = book(*_filing(6, "2024-06-14", "L1"), *_filing(5, "2026-08-05", "L2"),
             t("T5", tx="2024-05-15", disc="2026-08-05", link="L2", amount=MID))
    assert holding(b, "T5")["allocation"] == pytest.approx(44.83, abs=.01)
    assert holding(b, "T5")["change_percent"] == pytest.approx(44.83 - 16.67, abs=.02)


def test_a_first_ever_filing_counts_from_nothing():
    assert holding(book(t()), "AAPL")["change_percent"] == 100.0


# ── The hash ─────────────────────────────────────────────────────────────────


def test_the_hash_sees_a_late_disclosure_of_old_trades(monkeypatch):
    recent = [t(f"R{i}", tx="2026-10-15", disc="2026-11-17") for i in range(60)]
    late = [t("OLD", tx="2025-11-21", disc="2026-08-24")]
    floor = [t("F", tx="2021-01-01", disc="2021-02-01")]
    before = wc.congressional_raw_hash(recent + floor)
    assert wc.congressional_raw_hash(recent + floor + late) != before
    assert wc.congressional_raw_hash(list(reversed(recent + floor))) == before
    monkeypatch.setattr(wc, "CONGRESS_DERIVATION_VERSION", wc.CONGRESS_DERIVATION_VERSION + 1)
    assert wc.congressional_raw_hash(recent + floor) != before


def test_a_row_ageing_out_of_the_oldest_disclosure_is_not_a_change():
    recent = [t(f"R{i}", tx="2026-10-15", disc="2026-11-17") for i in range(60)]
    old = [t("A", tx="2021-01-01", disc="2021-02-01"), t("B", tx="2021-01-02", disc="2021-02-01")]
    assert wc.congressional_raw_hash(recent + old) == wc.congressional_raw_hash(recent + old[1:])


@pytest.mark.parametrize("raw,want", [
    ("$1,001-$15,000", (1001, 15000)), ("$1,001 – $15,000", (1001, 15000)),
    ("Spouse/DC Over $1,000,000", (1_000_000, None)), ("$1,001 -", (0, 0)), ("-5", (0, 0)),
])
def test_range_spellings(raw, want):
    assert wc.parse_congress_amount_bounds(raw) == want


@pytest.mark.parametrize("raw", [[], [{}], [None, "x"], [t(disc=None)]])
def test_the_hash_survives_junk(raw):
    assert len(wc.congressional_raw_hash(raw)) == 64


# ── Syncing to what is stored ────────────────────────────────────────────────


def _plan(b, st, today=date(2026, 12, 19)):
    b = pin_to_stored_dates(b, st)
    return b, plan_congress_sync(b, st, today=today)


def _written(plan):
    return {(g["date"], r["ticker"], r["date"]) for g in plan.groups for r in g["trades"]}


OLD = t("Z", tx="2026-01-05", disc="2026-02-01", link="L0")      # the feed's floor


def test_a_resync_writes_nothing_and_deletes_nothing():
    b = book(OLD, t(), t("MSFT", amount=BIG))
    _, p = _plan(b, stored(b))
    assert (_written(p), p.delete_trade_ids, p.delete_group_ids, p.newest_is_new) == (set(), [], [], False)


@pytest.mark.parametrize("feed_date", ["2026-11-19", "2026-11-21"])
def test_a_filing_redated_by_a_day_stays_where_it_is_stored(feed_date):
    b = book(OLD, t(), t("MSFT"))
    moved = book(OLD, t(disc=feed_date), t("MSFT", disc=feed_date))
    pinned, p = _plan(moved, stored(b))
    assert [g["date"] for g in pinned.trade_groups] == ["2026-11-20", "2026-02-01"]
    assert all(r["disclosure_date"] == "2026-11-20" for r in pinned.trade_groups[0]["trades"])
    assert (_written(p), p.delete_trade_ids, p.delete_group_ids, p.newest_is_new) == (set(), [], [], False)


def test_a_trade_redated_by_a_day_keeps_its_stored_row():
    st = stored(book(OLD, t(tx="2026-11-02")))
    _, p = _plan(book(OLD, t(tx="2026-11-03")), st)
    assert _written(p) == set() and p.delete_trade_ids == []


def test_consecutive_day_trades_of_one_stock_are_two_rows():
    st = stored(book(OLD, t(tx="2026-11-02")))
    _, p = _plan(book(OLD, t(tx="2026-11-02"), t(tx="2026-11-03")), st)
    assert _written(p) == {("2026-11-20", "AAPL", "2026-11-03")} and p.delete_trade_ids == []


def test_a_filing_stored_twice_loses_the_copy_the_feed_no_longer_has():
    b = book(OLD, t(), t("MSFT"))
    twin = stored(book(OLD, t(disc="2026-11-19"), t("MSFT", disc="2026-11-19")))[0]
    twin = StoredFiling(id="twin", date=twin.date, trade_count=2,
                        trades=[{**r, "id": f"w{i}"} for i, r in enumerate(twin.trades)])
    _, p = _plan(b, stored(b) + [twin])
    assert p.delete_group_ids == ["twin"] and sorted(p.delete_trade_ids) == ["w0", "w1"]


def test_two_different_filings_a_day_apart_are_both_kept():
    b = book(OLD, t("AAPL"), t("MSFT", disc="2026-11-21", link="L2"))
    _, p = _plan(b, stored(b))
    assert p.delete_group_ids == []


def test_a_stored_smallest_lot_is_repaired_in_place():
    b = book(OLD, t(amount=SMALL), t(amount=BIG))
    st = stored(b)
    st[0].trades[0]["amount_range"], st[0].trades[0]["amount"] = SMALL, 8000.5
    _, p = _plan(b, st)
    assert _written(p) == {("2026-11-20", "AAPL", "2026-11-02")} and p.delete_trade_ids == []


def test_a_copy_stored_under_the_day_beside_it_is_not_announced_again():
    newest = t(tx="2026-11-30", disc="2026-12-10")
    for day in ("2026-12-09", "2026-12-11"):
        st = stored(book(OLD, {**newest, "disclosureDate": day}))
        assert _plan(book(OLD, newest), st)[1].newest_is_new is False


def test_a_group_whose_trades_never_landed_is_still_announced():
    b = book(OLD, t(tx="2026-11-30", disc="2026-12-10"))
    st = stored(b)
    st[0].trades.clear()
    assert _plan(b, st)[1].newest_is_new is True


def test_a_short_filing_is_not_a_copy_of_a_bigger_one_made_the_next_day():
    """Roy, 2026-05-11 and -12: same stock, same direction, different trades. When the first
    left the feed its $5M+ trade was deleted for good."""
    first = t("AESI", amount="$5,000,001 - $25,000,000", tx="2026-04-30", disc="2026-05-11", link="A")
    second = t("AESI", amount=BIG, tx="2026-03-30", disc="2026-05-12", link="B")
    st = stored(book(first, second, feed_floor="2020-01-01"))
    for floor in ("2026-05-12", "2020-01-01"):
        _, p = _plan(book(second, feed_floor=floor), st)
        assert (p.delete_trade_ids, p.delete_group_ids) == ([], [])
    # Same stock and size on the next trading day, inside a bigger filing.
    small = t("AAPL", tx="2026-04-30", disc="2026-05-11", link="A")
    bigger = [t(s, tx="2026-05-01", disc="2026-05-12", link="B") for s in ("AAPL", "KO", "T", "VZ")]
    st = stored(book(small, *bigger, feed_floor="2020-01-01"))
    _, p = _plan(book(*bigger, feed_floor="2020-01-01"), st)
    assert p.delete_group_ids == []


def test_a_fragment_of_a_redated_filing_is_recognised():
    whole = [t(s, tx="2026-11-02") for s in ("AAPL", "HON", "EL", "NVDA", "SBUX", "T")]
    frag = stored(book(OLD, *[{**r, "disclosureDate": "2026-11-19"} for r in whole[:2]]))
    b, p = _plan(book(OLD, *whole), frag)
    assert b.trade_groups[0]["date"] == "2026-11-19" and p.delete_trade_ids == []
    assert {s for _d, s, _t in _written(p)} >= {"EL", "NVDA", "SBUX", "T"}


def test_at_the_floor_a_copy_goes_only_when_another_run_stored_it():
    rows = [t(disc="2026-11-20"), t("MSFT", disc="2026-11-20")]
    b = book(*rows, t("KO", disc="2026-12-01", link="L9"), feed_floor="2026-11-19")
    st = stored(b)
    twin = StoredFiling(id="twin", date="2026-11-19", trade_count=2, trades=[
        {**r, "id": f"w{i}"} for i, r in enumerate(st[1].trades)])
    _, p = _plan(b, st + [twin])
    assert p.delete_group_ids == []                         # one run saw both: two filings
    for r in twin.trades:
        r["created_at"] = "2026-11-25T00:00:00+00:00"
    _, p = _plan(b, st + [twin])
    assert p.delete_group_ids == ["twin"]


def test_a_filing_cut_by_the_floor_never_overwrites_the_stored_one():
    """51 stored trades, "SOLD $5.0M – $12.5M"; one row left in the feed made it "BOUGHT
    $1K – $15K, 1 trade" with 51 rows still under it, for good."""
    whole = [t(f"T{i}", kind="Sale (Full)", amount=BIG) for i in range(5)] + [t("KO")]
    st = stored(book(OLD, *whole))
    _, p = _plan(book(t("KO"), feed_floor="2026-11-20"), st)
    assert (p.groups, p.delete_trade_ids, p.delete_group_ids) == ([], [], [])
    _, p = _plan(book(t("KO"), feed_floor="2026-11-20"), [])
    assert p.groups == []                                   # nor is a fragment created


def test_an_aged_out_filing_loses_nothing_however_many_rows_it_holds():
    """The surplus clean-up was not idempotent: A, B and C went one per run."""
    rows = [{"id": i, "ticker": "AAPL", "action": "BOUGHT", "amount_range": SMALL, "date": d,
             "disclosure_date": "2025-03-01", "created_at": f"2025-03-0{n}T00:00:00Z"}
            for n, (i, d) in enumerate((("A", "2025-02-01"), ("B", "2025-02-02"), ("C", "2025-02-03")), 2)]
    b = book(t())
    _, p = _plan(b, stored(b) + [StoredFiling(id="aged", date="2025-03-01", trade_count=1, trades=rows)])
    assert p.delete_trade_ids == []


def test_an_amendments_repeats_do_not_come_back_when_the_original_ages_out():
    orig, amend = _filing(6, "2024-06-14", "L1"), _filing(6, "2026-08-05", "L2")
    new = t("NEW", tx="2024-05-20", disc="2026-08-05", link="L2")
    full = book(*orig, *amend, new, feed_floor="2020-01-01")
    short = book(*amend, new, feed_floor="2025-01-01")
    for st in (stored(full), [s for s in stored(full) if s.date == "2024-06-14"]):
        b, p = _plan(short, st)
        group = next(g for g in b.trade_groups if g["date"] == "2026-08-05")
        assert [r["ticker"] for r in group["trades"]] == ["NEW"] and group["trade_count"] == 1
        assert p.delete_trade_ids == []


def test_the_best_match_claims_a_stored_date():
    a = t("AAPL", tx="2026-11-02")
    st = stored(book(OLD, a))
    b, p = _plan(book(OLD, {**a, "disclosureDate": "2026-11-19"},
                      t("AAPL", tx="2026-11-10", disc="2026-11-21", link="L2", amount=BIG),
                      t("KO", tx="2026-11-10", disc="2026-11-21", link="L2")), st,
                 today=date(2026, 11, 25))
    assert [g["date"] for g in b.trade_groups][:2] == ["2026-11-21", "2026-11-20"]
    assert p.delete_trade_ids == [] and p.newest_is_new


def test_rows_the_filing_no_longer_has_go_but_never_at_or_below_the_floor():
    b = book(OLD, t())
    st = stored(b)
    for s in st:
        s.trades.append({"id": f"{s.id}-x", "ticker": "GONE", "action": "BOUGHT", "date": "2026-01-02"})
    _, p = _plan(b, st)
    assert p.delete_trade_ids == ["g0-x"]


def test_a_filing_aged_out_of_the_feed_is_left_alone():
    b = book(t())
    aged = StoredFiling(id="aged", date="2025-03-01", trade_count=1, trades=[
        {"id": "a1", "ticker": "KO", "action": "BOUGHT", "date": "2025-02-01"}])
    _, p = _plan(b, stored(b) + [aged])
    assert (p.delete_trade_ids, p.delete_group_ids) == ([], [])


def test_an_empty_book_deletes_nothing():
    _, p = _plan(book(), stored(book(OLD, t())))
    assert (p.groups, p.delete_trade_ids, p.delete_group_ids, p.newest_is_new) == ([], [], [], False)


def test_a_stored_amendment_of_pure_repeats_is_removed():
    b = book(*_filing(6, "2024-06-14", "L1"), *_filing(6, "2026-08-05", "L2"), feed_floor="2020-01-01")
    fake = StoredFiling(id="am", date="2026-08-05", trade_count=1, trades=[
        {"id": "am1", "ticker": "T1", "action": "BOUGHT", "date": "2024-05-11"}])
    _, p = _plan(b, stored(b) + [fake])
    assert p.delete_group_ids == ["am"] and p.delete_trade_ids == ["am1"]


def test_only_the_newest_filings_are_created_but_every_stored_one_is_repaired():
    rows = [t(f"M{m}D{d}", tx=f"2026-{m:02d}-01", disc=f"2026-{m:02d}-{d}", link=f"L{m}{d}")
            for m in range(1, 11) for d in ("10", "20")]
    b = book(*rows)
    st = [s for s in stored(b) if s.date == "2026-01-20"]
    st[0].trades[0]["trade_type"] = "Closed"
    _, p = _plan(b, st)
    dates = sorted(g["date"] for g in p.groups)
    assert len(dates) == 13 and dates[0] == "2026-01-20" and dates[1] == "2026-05-10"


@pytest.mark.parametrize("disc,known,want", [
    ("2026-12-10", (), True), ("2026-12-10", ("2026-12-10",), False),
    # A DIFFERENT filing made the day before or after one we have is news too.
    ("2026-12-10", ("2026-12-09",), True), ("2026-12-10", ("2026-12-11",), True),
    ("2026-12-01", (), False),                                  # 18 days old: never "new"
])
def test_only_a_filing_never_stored_and_recent_is_announced(disc, known, want):
    st = [StoredFiling(id=d, date=d, trades=[{"id": d, "ticker": "KO", "action": "SOLD", "date": d}])
          for d in known]
    assert _plan(book(OLD, t(tx="2026-11-30", disc=disc)), st)[1].newest_is_new is want


# ── Writing it ───────────────────────────────────────────────────────────────


class _DB:
    def __init__(self, returns_rows=True):
        self.log, self.returns_rows = [], returns_rows

    def table(self, name):
        return _Q(self, name)


class _Q:
    def __init__(self, db, name):
        self.db, self.name, self.op = db, name, None

    def upsert(self, rows, on_conflict=None):
        self.op = ("upsert", rows, on_conflict); return self

    def delete(self):
        self.op = ("delete", None, None); return self

    def select(self, *_a):
        self.op = ("select", None, None); return self

    def in_(self, _col, vals):
        self.vals = vals; return self

    def eq(self, *_a):
        return self

    def execute(self):
        verb, rows, _ = self.op
        self.db.log.append((verb, self.name, rows if verb == "upsert" else getattr(self, "vals", None)))
        data = []
        if self.name == "whale_trade_groups":
            if verb == "upsert" and self.db.returns_rows:
                data = [{"id": f"id-{r['date']}", "date": r["date"]} for r in rows]
            if verb == "select":
                data = [{"id": f"id-{d}", "date": d} for d in self.vals]
        return type("R", (), {"data": data})()


@pytest.mark.parametrize("returns_rows", [True, False])
def test_trades_go_before_their_group_and_no_payload_touches_created_at(returns_rows):
    from app.services.whale_service import _whale_trade_row
    b = book(OLD, *[t(f"T{i:03d}") for i in range(900)])
    _, p = _plan(b, [])
    p.delete_trade_ids, p.delete_group_ids = [f"t{i}" for i in range(150)], ["dead"]
    db = _DB(returns_rows)
    done = apply_congress_sync(db, "w", p, _whale_trade_row)
    assert (done["groups"], done["trades"], done["deleted_trades"], done["deleted_groups"]) == (2, 901, 150, 1)
    assert [(v, n) for v, n, _ in db.log][-3:] == [
        ("delete", "whale_trades"), ("delete", "whale_trades"), ("delete", "whale_trade_groups")]
    payloads = [r for v, n, rows in db.log if v == "upsert" for r in rows]
    assert not any("created_at" in r or "id" in r for r in payloads)
    ids = {r["trade_group_id"] for v, n, rows in db.log if n == "whale_trades" and v == "upsert" for r in rows}
    assert ids == {"id-2026-11-20", "id-2026-02-01"}


def test_an_empty_plan_touches_nothing():
    db = _DB()
    _, p = _plan(book(), [])
    apply_congress_sync(db, "w", p, lambda *a: {})
    assert db.log == []


def test_an_unreadable_store_raises_instead_of_reading_as_empty():
    class Boom:
        def table(self, _n):
            raise RuntimeError("520")
    with pytest.raises(RuntimeError):
        read_stored_filings(Boom(), "w")


def test_a_sale_whose_amount_cannot_be_read_is_still_a_sale():
    """The net is 0 then, and "net >= 0" called it BOUGHT, in green, over "Pure selling"."""
    odd = "Undetermined value"
    g = book(t(kind="Sale (Full)", amount=odd)).trade_groups[0]
    assert (g["net_action"], g["net_amount_range"]) == ("SOLD", None)
    assert g["summary"].startswith("Pure selling")
    g = book(t(amount=odd)).trade_groups[0]
    assert g["net_action"] == "BOUGHT"
    many = [t(s, amount=odd) for s in ("A", "B", "C")]
    g = book(*many, t("D", kind="Sale (Full)", amount=odd)).trade_groups[0]
    assert "accumulation" not in g["summary"]


def test_a_balanced_filing_has_no_range_and_no_side():
    g = book(t("AAPL"), t("MSFT", kind="Sale (Full)")).trade_groups[0]
    assert (g["net_amount"], g["net_amount_range"]) == (0, None)
    assert any(line.startswith("Bought $") for line in g["insights"])      # the feed reads "$0"
