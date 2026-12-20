"""The shared 13F diff, its symbol alignment and the words written from it (2026-12-19).

`app/services/_whale_13f_diff.py` is the one implementation behind both whale writers. The
rows below are FMP extract rows with the figures that matter; real incidents are named.
"""

import asyncio
import copy
import math
import random
from datetime import date

import pytest

from app.services import _whale_13f_diff as d
from app.services import _whale_common as wc
from app.services import thirteen_f_splits as tfs
from app.services._whale_congress import build_congress_book
from app.services.whale_service import WhaleService
import scripts.hydrate_whales as hw
from types import SimpleNamespace

DATE = "2026-09-30"


def wc_date(y, q):
    return f"{y}-{ {1: '03-31', 2: '06-30', 3: '09-30', 4: '12-31'}[q] }"


def _r(sym, shares, price, cusip=None, name=None, **k):
    row = {"symbol": sym, "shares": shares, "value": shares * price, "sharesType": "SH",
           "putCallShare": "", **k}
    if cusip:
        row["securityCusip"] = cusip
    if name:
        row["nameOfIssuer"] = name
    return row


def _diff(curr, prev, ratios=None, unclassified=None):
    total = sum(h["value"] for h in wc.thirteen_f_holdings(curr))
    return d.diff_13f_quarters(curr, prev, DATE, total, ratios, unclassified)


def _got(group):
    return [(t["ticker"], t["action"], t["trade_type"]) for t in (group or {}).get("trades", [])]


# ── 1. One diff ───────────────────────────────────────────────────────────────


def test_both_writers_return_the_same_group():
    curr = [_r("A", 2_000, 100), _r("N", 500, 50)]
    prev = [_r("A", 1_000, 90), _r("X", 900, 20)]
    live = WhaleService.__new__(WhaleService)._diff_quarters(curr, prev, DATE, 225_000)
    night = hw.WhaleHydrator.__new__(hw.WhaleHydrator)._diff_quarters(curr, prev, DATE, 225_000)
    assert live == night
    assert _got(live) == [("A", "BOUGHT", "Increased"), ("N", "BOUGHT", "New"),
                          ("X", "SOLD", "Closed")]


def test_counts_totals_and_adds_cover_every_trade_not_the_stored_fifty():
    """Dalio's 994-trade filing reported "Net accumulating +$155.2M" from its top 50."""
    prev = [_r(f"S{i:03d}", 10_000, 10) for i in range(150)]
    curr = [_r(f"S{i:03d}", 10_000 - 1_000 - i, 10) for i in range(150)] + [
        _r(f"B{i:03d}", 100 + i, 100) for i in range(70)]
    g = _diff(curr, prev)
    assert (g["trade_count"], g["buy_count"], g["sell_count"], g["new_count"], g["closed_count"]) \
        == (220, 70, 150, 70, 0)
    assert len(g["trades"]) == 50
    bought = sum((100 + i) * 100 for i in range(70))
    sold = sum((1_000 + i) * 10 for i in range(150))
    assert (g["net_action"], g["net_amount"]) == ("SOLD", sold - bought)
    assert g["new_total"] == bought and len(g["adds"]) == 70
    assert g["adds"][0] == {"ticker": "B069", "amount": 16_900, "type": "New"}
    assert g["insights"][0] == f"Bought {wc.format_amount_short(bought)} across 70 positions"
    assert g["insights"][1] == f"Sold {wc.format_amount_short(sold)} across 150 positions"
    assert not any("Net accumulating" in i or "+" in i or "-" in i for i in g["insights"])
    assert len(d.take_flows(g).dollars) == 220 and "flows" not in g


def test_the_stored_trades_do_not_depend_on_row_order():
    """Equal amounts at the 50-trade cut must keep the same rows: a swapped one is inserted
    with a fresh `created_at` and pushed to every follower."""
    prev = [_r("Z", 10, 1_000)]
    curr = [_r(f"T{i:02d}", 100, 100) for i in range(80)] + prev
    first = _diff(curr, prev)
    for seed in range(5):
        shuffled = curr[:]
        random.Random(seed).shuffle(shuffled)
        assert _diff(shuffled, prev) == first


@pytest.mark.parametrize("curr, prev, expected", [
    ([], [_r("A", 10_000, 10)], []),                         # an empty current book is no exit
    ([_r("A", 10_000, 10)], [_r("A", 10_000, 10)], []),
    ([_r("A", 10_000, 12)], [_r("A", 10_000, 10)], []),      # the price moved, not the holder
    ([_r("A", 10_010, 10)], [_r("A", 10_000, 10)], []),      # under $1,000
    ([_r("A", 50, 10), _r("B", 5_000, 10)], [], [("B", "BOUGHT", "New")]),
    # A value with no share count says nothing about what was traded…
    ([{"symbol": "A", "value": 5e6, "shares": 0}, _r("B", 5_000, 10)],
     [_r("A", 10_000, 10), _r("B", 5_000, 10)], []),
    ([_r("A", 10_000, 10)], [{"symbol": "A", "value": 5e6, "shares": None}], []),
    # …but an EMPTY line (no shares, no value) is not a position, so the rest is an exit.
    ([_r("A", 0, 10), _r("B", 5_000, 10)], [_r("A", 10_000, 10), _r("B", 5_000, 10)],
     [("A", "SOLD", "Closed")]),
    ([_r("A", 10_000, 10, putCallShare="Put"), _r("B", 5_000, 10)], [_r("B", 5_000, 10)], []),
    ([_r("A", 4_000, 10), "junk", None, _r("A", 8_000, 10)], [_r("A", 10_000, 10)],
     [("A", "BOUGHT", "Increased")]),                        # split over managers, summed
    ([{"symbol": "A", "value": float("nan"), "shares": 10_000}, _r("B", 5_000, 10)],
     [_r("B", 5_000, 10)], []),
])
def test_outlier_rows(curr, prev, expected):
    g = _diff(curr, prev)
    assert _got(g) == expected
    for t in (g or {}).get("trades", []):
        assert math.isfinite(t["amount"]) and t["amount"] > 0


def test_a_previous_list_of_none_and_a_zero_total_do_not_raise():
    g = d.diff_13f_quarters([_r("A", 10_000, 10)], None, DATE, 0)
    assert _got(g) == [("A", "BOUGHT", "New")] and g["trades"][0]["new_allocation"] == 0
    assert d.diff_13f_quarters(None, None, DATE, 0) is None
    assert d.take_flows(None) == d.FiledFlows({}, {}, False)


# ── 2. Splits ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("held, expected", [
    (1.0, []),                                    # held through
    (0.3, [("KLAC", "SOLD", "Decreased")]),       # sold 70%: read as a +200% purchase
    (0.8, [("KLAC", "SOLD", "Decreased")]),       # sold 20%: was dropped
    (1.2, [("KLAC", "BOUGHT", "Increased")]),
    (3.0, [("KLAC", "BOUGHT", "Increased")]),
])
@pytest.mark.parametrize("ratio", [10.0, 5.0, 25.0, 2.0, 1.5, 0.1, 0.5])
def test_a_confirmed_split_reports_the_real_trade(ratio, held, expected):
    prev = [_r("KLAC", 100_000, 800.0)]
    curr = [_r("KLAC", 100_000 * ratio * held, 800.0 / ratio * 1.04)]
    g = _diff(curr, prev, {"KLAC": ratio})
    assert _got(g) == expected
    if expected:
        real = abs(held - 1) * 100_000 * 800.0 * 1.04
        assert g["trades"][0]["amount"] == pytest.approx(real, rel=0.02)


def test_an_already_adjusted_count_is_not_restated_twice():
    """The price did not move although a 10:1 is confirmed: FMP adjusted the old count."""
    prev, curr = [_r("A", 1_000_000, 80.0)], [_r("A", 1_010_000, 80.0)]
    g = _diff(curr, prev, {"A": 10.0})
    assert g["trades"][0]["action"] == "BOUGHT"
    assert g["trades"][0]["amount"] == pytest.approx(800_000)


@pytest.mark.parametrize("ratio", [0, -2, None, float("nan"), float("inf"), 1.0])
def test_a_useless_ratio_changes_nothing(ratio):
    assert wc.restate_prev_shares_confirmed(
        100, 1_000, ratio, prev_value=1_000, curr_value=1_000) == 100


def test_a_missing_price_falls_back_to_the_older_resolver():
    for pv, cv in ((0, 1_000), (1_000, 0)):
        assert wc.restate_prev_shares_confirmed(100, 1_000, 10.0, prev_value=pv, curr_value=cv) \
            == wc.restate_prev_shares_for_split(100, 1_000, 10.0)


def test_an_unchecked_split_is_withheld_and_a_plain_trade_is_not():
    prev = [_r("KLAC", 100_000, 800.0), _r("XOM", 100_000, 100.0), _r("TWO", 100_000, 90.0)]
    curr = [_r("KLAC", 1_000_000, 80.0), _r("XOM", 130_000, 100.0), _r("TWO", 150_000, 60.0)]
    assert _got(_diff(curr, prev, None, {"KLAC", "XOM", "TWO"})) == [("XOM", "BOUGHT", "Increased")]
    # Nothing says those two are split suspects → the diff stands.
    assert len(_got(_diff(curr, prev))) == 3


def test_the_suspects_are_ranked_by_dollars():
    prev = [_r("AAA", 1_000, 10), _r("KLAC", 100_000, 800), _r("HALF", 200_000, 90)]
    curr = [_r("AAA", 10_000, 1), _r("KLAC", 1_000_000, 80), _r("HALF", 200_000, 45)]
    ranked, inverse = tfs.rank_split_suspects(curr, prev)
    # HALF sold half through a 2:1: the same count, so its size is the change in value.
    assert ranked == ["KLAC", "HALF", "AAA"]
    assert inverse == {"KLAC", "AAA"}


def test_a_price_that_only_rose_by_a_third_is_not_worth_a_nightly_lookup():
    prev = [_r("UP", 10_000, 100), _r("REV", 10_000, 100), _r("DOWN", 10_000, 150)]
    curr = [_r("UP", 10_500, 140), _r("REV", 6_600, 140), _r("DOWN", 10_500, 100)]
    assert set(tfs.rank_split_suspects(curr, prev)[0]) == {"UP", "REV", "DOWN"}
    assert set(tfs.rank_split_suspects(curr, prev, nameable_only=True)[0]) == {"REV", "DOWN"}


class _Actions:
    def __init__(self):
        self.asked = []

    async def get_split_rows(self, symbol, start, end):
        self.asked.append(symbol)
        return []

    async def has_unclassified_adjustment(self, symbol, start, end, **_k):
        return False


@pytest.mark.parametrize("cap, asked", [(0, []), (1, ["KLAC"]), (None, ["KLAC", "AAA"])])
def test_the_cap_boundaries(cap, asked):
    prev = [_r("AAA", 1_000, 10), _r("KLAC", 100_000, 800)]
    curr = [_r("AAA", 10_000, 1), _r("KLAC", 1_000_000, 80)]
    acts = _Actions()
    _, unclassified, failed = asyncio.run(tfs.resolve_13f_split_adjustments(
        curr, prev, "2026-06-30", DATE, actions=acts, log_ctx="t", by_dollars=True, max_lookups=cap))
    assert acts.asked == asked
    assert unclassified == {"AAA", "KLAC"} - set(asked)
    assert failed == set()


# ── 3. One security under two symbols ─────────────────────────────────────────

BK = "064058100"


def test_a_symbol_fmp_lost_is_not_an_exit():
    """All 11 holders of Bank of New York read as "Closed" in 2026-Q3."""
    prev = [_r("ZZT", 100_000, 80, cusip="123456AB9"), _r("A", 10, 10_000)]
    curr = [_r(None, 100_000, 90, cusip="123456AB9"), _r("A", 10, 10_000)]
    assert _diff(curr, prev) is None
    c, p = d.align_13f_symbols(curr, prev)
    assert [h["ticker"] for h in wc.thirteen_f_holdings(c)] == ["ZZT", "A"]
    assert curr[0]["symbol"] is None, "the filing's own rows must not be mutated"
    assert d.align_13f_symbols(c, p) == (c, p), "idempotent"


def test_the_reviewed_table_names_a_symbol_lost_in_both_quarters():
    rows = [_r("", 10, 100, cusip=BK), _r("TOTB.DE", 10, 60, cusip="F92124100"),
            _r("TFPM.TO", 10, 20, cusip="89679M104"), _r("KKS.F", 10, 90, cusip="48581r205")]
    assert set(wc.thirteen_f_share_positions(rows)) == {"BK", "TTE", "TFPM", "KSPI"}


@pytest.mark.parametrize("sym, cusip, expected", [
    ("BRK-B", "084670702", "BRK-B"), ("BRK.B", "084670702", "BRK.B"), ("AAPL", BK, "AAPL"),
    ("ARIS.TO", "04016E101", "ARIS.TO"), ("XYZ.L", None, "XYZ.L"),
    ("--", None, ""), (None, "junk", ""), ("  msft ", None, "MSFT"),
])
def test_row_symbols_that_must_not_be_guessed(sym, cusip, expected):
    assert wc.thirteen_f_row_symbol({"symbol": sym, "securityCusip": cusip}) == expected


def test_a_rename_is_one_position_and_two_share_classes_are_two():
    prev = [_r("OLD", 1_000, 100, cusip="111111111"), _r("GOOG", 1_000, 100, cusip="02079K107")]
    curr = [_r("NEW", 1_200, 100, cusip="111111111"), _r("GOOGL", 1_000, 100, cusip="02079K305")]
    assert _got(_diff(curr, prev)) == [
        ("GOOG", "SOLD", "Closed"), ("GOOGL", "BOUGHT", "New"), ("NEW", "BOUGHT", "Increased")]


def test_an_old_symbol_still_filed_is_never_relabelled():
    prev = [_r("AAA", 1_000, 100, cusip="111111111")]
    curr = [_r("BBB", 1_000, 100, cusip="111111111"), _r("AAA", 500, 100, cusip="222222222")]
    assert d.align_13f_symbols(curr, prev)[1] == prev


def test_a_cusip_under_two_symbols_is_left_alone():
    prev = [_r("AAA", 1_000, 100, cusip="111111111"), _r("BBB", 10, 100, cusip="111111111")]
    curr = [_r("CCC", 1_000, 100, cusip="111111111")]
    assert d.align_13f_symbols(curr, prev) == (curr, prev)


@pytest.mark.parametrize("curr, prev", [
    (None, None), ([], []), ("x", []), ([None, "x", {}], [{"symbol": 5}]),
    ([_r("A", 1, 1, cusip=float("nan"))], [_r("B", 1, 1, cusip=123)]),
])
def test_alignment_survives_malformed_filings(curr, prev):
    before = copy.deepcopy((curr, prev))
    assert repr(d.align_13f_symbols(curr, prev)) == repr(before)


def test_unnamed_value_is_reported(caplog):
    caplog.set_level("WARNING")
    assert d.log_unnamed_13f_value([_r(None, 10, 100, name="LOST CO"), _r("A", 90, 100)]) == 1_000
    assert "10.0% of the share book has no symbol" in caplog.text and "LOST CO" in caplog.text
    caplog.clear()
    assert d.log_unnamed_13f_value([_r(None, 1, 1), _r("A", 900, 100)]) == 1
    assert d.log_unnamed_13f_value(None) == 0 and not caplog.records


# ── 4. Names ──────────────────────────────────────────────────────────────────


def test_trades_and_holdings_carry_the_issuer_name():
    curr = [_r("AAPL", 1_000, 200, name="APPLE INC")]
    assert _diff(curr, [])["trades"][0]["company_name"] == "APPLE INC"
    rows = [{"ticker": "AAPL", "company_name": "APPLE INC"}, {"ticker": "X", "company_name": "X"},
            {"ticker": "Y", "company_name": "Yum Brands"}, {"ticker": "Z"}, "junk"]
    d.apply_company_names(rows, {"AAPL": "Apple Inc.", "X": "", "Y": "YUM", "Z": None})
    assert [r["company_name"] for r in rows[:4]] == ["Apple Inc.", "X", "Yum Brands", "Z"]
    d.apply_company_names(None, {})


# ── 5. What the investor DID ──────────────────────────────────────────────────


def _behave(flows, sectors=None):
    net = sum(flows.values())
    group = {"net_action": "BOUGHT" if net >= 0 else "SOLD", "net_amount": abs(net), "trades": []}
    b = d.traded_behavior(group, sectors, flows=d.FiledFlows(flows))
    return f"{b['action']} {b['primaryFocus']} | {b['secondaryAction']} {b['secondaryFocus']}"


@pytest.mark.parametrize("flows, sectors, expected", [
    # Many small sells under one large purchase: a net BUYER (it counted trades).
    ({"OXY": 9e9, "A": -1e6, "B": -1e6, "C": -1e6}, {"OXY": "Energy"},
     "Accumulating energy stocks | Trimming A and B"),
    ({"CVX": -5e9, "OXY": -1e9}, {"CVX": "Energy", "OXY": "Energy"},
     "Reducing energy stocks | Holding other positions"),
    # An unknown closed position could turn the sector's sign → name tickers.
    ({"AAPL": -3e9, "EXIT": -4e9}, {"AAPL": "Technology"},
     "Reducing EXIT and AAPL | Holding other positions"),
    # A sector that nets to nothing is not a focus.
    ({"NVDA": 5e9, "AMD": -4.9e9, "XOM": 1e9}, {"NVDA": "Technology", "AMD": "Technology",
                                                "XOM": "Energy"},
     "Accumulating energy stocks | Trimming AMD"),
    # A broad fund is never a sector.
    ({"SPY": 5e9, "JPM": 1e9}, {"SPY": wc.SECTOR_OTHER, "JPM": "Financial Services"},
     "Accumulating SPY and JPM | Holding other positions"),
    ({"A": 5e9, "B": -4.99e9}, {}, "Rebalancing toward A | Trimming B"),
    ({"A": 1.0}, None, "Accumulating A | Holding other positions"),
])
def test_behaviour_is_dollars_and_what_was_traded(flows, sectors, expected):
    assert _behave(flows, sectors) == expected


def test_a_politician_who_sold_one_bank_is_not_reducing_bitcoin():
    group = {"net_action": "SOLD", "net_amount": 375_000.0,
             "trades": [{"ticker": "GS", "action": "SOLD", "amount": 375_000.0}]}
    b = d.traded_behavior(group)
    assert (b["action"], b["primaryFocus"]) == ("Reducing", "GS")
    assert "$" not in str(b)


@pytest.mark.parametrize("group", [
    None, {}, {"trades": None}, {"trades": ["x"], "net_amount": float("nan")},
    {"trades": [{"ticker": "", "action": "SOLD"}, {"ticker": "A", "action": "HELD"}],
     "net_action": "SOLD", "net_amount": 5}])
def test_behaviour_always_has_its_four_phrases(group):
    b = d.traded_behavior(group)
    assert set(b) == {"action", "primaryFocus", "secondaryAction", "secondaryFocus"}
    assert all(isinstance(v, str) and v for v in b.values())


def test_the_politician_text_never_names_a_holding_or_a_made_up_direction():
    holdings = [{"ticker": t} for t in ("AAPL", "MSFT", "NVDA")]
    one = {"net_action": "SOLD", "net_amount": 1.0, "net_amount_range": "$15,001 - $50,000",
           "trades": [{"ticker": "WBD", "action": "SOLD", "trade_type": "Decreased"}],
           "summary": "Pure selling activity with 1 position"}
    text = d.rule_based_sentiment(holdings, one, [{"name": "Technology", "allocation": 80}], True)
    assert "shows selling ($15,001 - $50,000) in WBD." in text
    assert not any(w in text for w in ("AAPL", "MSFT", "Technology", "Portfolio"))
    both = {"net_action": "BOUGHT", "net_amount": 0.0, "net_amount_range": None,
            "trades": [{"ticker": "A", "action": "SOLD"}, {"ticker": "B", "action": "BOUGHT"}]}
    text = d.rule_based_sentiment(holdings, both, [], True)
    assert "shows purchases in B; sales in A." in text and "net" not in text
    assert d.rule_based_sentiment(holdings, None, [], True).startswith("No recent trades")


def test_the_13f_text_is_unsigned():
    text = d.rule_based_sentiment(
        [{"ticker": "A"}], {"net_action": "SOLD", "net_amount": 2.23e9, "summary": "S"},
        [{"name": "Energy", "allocation": 60}])
    assert "net selling of $2.23B" in text or "net selling of $2.2B" in text
    assert "-$" not in text and "+$" not in text
    assert "top positions in" not in d.rule_based_sentiment([], None, None)


# ── 6. The model is told what happened to each ticker ─────────────────────────


class _Gemini:
    def __init__(self, text="ok"):
        self.prompts, self.text = [], text

    async def generate_text(self, *, prompt, system_instruction):
        self.prompts.append(prompt)
        if isinstance(self.text, Exception):
            raise self.text
        return {"text": self.text}


def _sentiment(gemini, group, congress=False, held=("HELD",)):
    h = hw.WhaleHydrator.__new__(hw.WhaleHydrator)
    h.gemini = gemini
    return asyncio.run(h._generate_ai_sentiment(
        "X", [{"ticker": t, "allocation": 50.0} for t in held], group,
        [{"name": "Energy", "allocation": 60}], is_congress=congress))


def test_the_13f_prompt_says_which_positions_are_still_held():
    """Given bare tickers the model wrote "completely exiting GOOGL" over a held position."""
    g = _diff([_r("GOOGL", 5_000, 100), _r("NEW1", 900, 100)],
              [_r("GOOGL", 90_000, 100), _r("GONE", 700, 100)])
    gem = _Gemini()
    _sentiment(gem, g)
    prompt, = gem.prompts
    assert "Top sells: GOOGL (reduced, still held), GONE (fully closed)" in prompt
    assert "Top buys: NEW1 (new position)" in prompt
    assert "3 (1 increased or new, 2 reduced or closed)" in prompt


def test_the_politician_prompt_holds_the_latest_disclosure_only():
    g = {"trade_count": 12, "net_action": "BOUGHT", "net_amount": 0, "net_amount_range": None,
         "trades": [{"ticker": "WBD", "action": "SOLD", "trade_type": "Closed"}]
         + [{"ticker": f"P{i}", "action": "BOUGHT", "trade_type": "New"} for i in range(11)]}
    gem = _Gemini()
    _sentiment(gem, g, congress=True)
    prompt, = gem.prompts
    assert "HELD" not in prompt and "Energy" not in prompt and hw._SECTOR_SCOPE_NOTE not in prompt
    assert "\n- Sales in WBD\n" in prompt and "fully closed" not in prompt
    assert "\n- Purchases, the largest in P0, P1, P2, P3, P4\n" in prompt
    assert "net" not in prompt.split("Requirements")[0]


def _filing(*rows):
    """The latest group of real-shaped STOCK Act feed rows."""
    feed = [{"symbol": s, "type": kind, "amount": rng, "transactionDate": "2026-11-01",
             "disclosureDate": "2026-11-20", "assetDescription": s, "assetType": asset,
             "owner": "Self", "comment": note, "link": f"u{i}"}
            for i, (s, kind, rng, asset, note) in enumerate(rows)]
    return build_congress_book(feed, date(2026, 12, 19)).trade_groups[0]


def test_each_side_of_a_disclosure_keeps_its_own_tickers_and_range():
    """Gottheimer's Dec 2026 filing read "net buying ($50K - $100K) in MSFT, CBZ, UTZ": CBZ and
    UTZ were only sold, and $50K - $100K is what he bought, not the net."""
    g = _filing(("MSFT", "Purchase", "$50,001 - $100,000", "Stock", ""),
                ("MSFT", "Sale (Partial)", "$15,001 - $50,000", "Stock", ""),
                ("CBZ", "Sale (Full)", "$15,001 - $50,000", "Stock", ""))
    text = d.rule_based_sentiment([], g, [], True)
    assert "shows purchases ($50K \u2013 $100K) in MSFT; sales ($30K \u2013 $100K) in " in text
    bought, sold = text.split(". Amounts")[0].split("; ")
    assert "CBZ" in sold and "CBZ" not in bought and "net" not in text
    gem = _Gemini()
    _sentiment(gem, g, congress=True)
    head = gem.prompts[0].split("Requirements")[0]
    assert "Purchases ($50K \u2013 $100K) in MSFT" in head and "net" not in head


def test_a_put_is_not_a_purchase_of_the_stock():
    g = _filing(("NVDA", "Purchase", "$1,000,001 - $5,000,000", "Stock Option", "50 put options"),
                ("AAPL", "Purchase", "$1,001 - $15,000", "Stock", ""))
    text = d.rule_based_sentiment([], g, [], True)
    assert "NVDA (Options)" in text and "AAPL" in text and "AAPL (" not in text
    gem = _Gemini()
    _sentiment(gem, g, congress=True)
    assert "NVDA (Options)" in gem.prompts[0] and "never shares or stock" in gem.prompts[0]


# ── 6a. Nothing written is not "nothing changed" ─────────────────────────────


def test_a_filing_of_only_puts_closes_every_share_position():
    """It read "stable positioning with no significant changes" over a book sold to zero."""
    g = _diff([_r("PLTR", 5_000, 100, putCallShare="Put")], [_r("EL", 200_000, 80)])
    assert _got(g) == [("EL", "SOLD", "Closed")]


def test_unreadable_share_rows_are_not_a_liquidation():
    withheld = []
    nameless = [{"symbol": None, "shares": 5_000, "value": 5e5, "putCallShare": ""}]
    assert d.diff_13f_quarters(nameless, [_r("EL", 200_000, 80)], DATE, 0, withheld=withheld) is None
    assert withheld == ["EL"]


def test_a_change_that_could_not_be_checked_is_not_called_stable():
    withheld = []
    curr, prev = [_r("AAA", 10_000_000, 10)], [_r("AAA", 1_000_000, 100)]
    assert d.diff_13f_quarters(curr, prev, DATE, 1e8, {}, {"AAA"}, withheld=withheld) is None
    assert withheld == ["AAA"]
    quiet = []
    assert d.diff_13f_quarters(prev, prev, DATE, 1e8, withheld=quiet) is None and quiet == []
    text = d.rule_based_sentiment([{"ticker": "AAA"}], None, [], unconfirmed=True)
    assert "could not be confirmed" in text and "stable" not in text
    assert "stable positioning" in d.rule_based_sentiment([{"ticker": "AAA"}], None, [])
    gem = _Gemini()
    h = hw.WhaleHydrator.__new__(hw.WhaleHydrator)
    h.gemini = gem
    asyncio.run(h._generate_ai_sentiment("X", [], None, [], unconfirmed=True))
    assert "could not be confirmed" in gem.prompts[0] and "No share changes" not in gem.prompts[0]


# ── 6b. The verb matches what happened to the position ───────────────────────


@pytest.mark.parametrize("curr, prev, expected", [
    # George Soros, 2026-Q3: "Reducing EA and DLR" beside "Exited: EA, DLR".
    ([_r("K", 100, 100)], [_r("K", 100, 100), _r("EA", 9_000, 100), _r("DLR", 8_000, 100)],
     "Exiting EA and DLR | Holding other positions"),
    # One closed, one still held: only the larger is named, with its own verb.
    ([_r("EIX", 1_000, 100)], [_r("EIX", 5_000, 100), _r("BK", 9_000, 100)],
     "Exiting BK | Holding other positions"),
    ([_r("EIX", 1_000, 100), _r("SE", 2_000, 100)], [_r("EIX", 9_000, 100), _r("BK", 5_000, 100)],
     "Reducing EIX | Opening SE"),
    ([_r("A", 9_000, 100)], [_r("A", 100, 100), _r("BK", 5_000, 100)],
     "Accumulating A | Exiting BK"),
])
def test_a_closed_position_is_never_called_reduced(curr, prev, expected):
    g = _diff(curr, prev)
    b = d.traded_behavior(g, {}, flows=d.take_flows(g))
    assert f"{b['action']} {b['primaryFocus']} | {b['secondaryAction']} {b['secondaryFocus']}" == expected


def test_the_verb_knows_positions_outside_the_stored_fifty():
    """Citadel 2026-Q2: "Adding to IVV and SPCX", and SPCX was a new position. The sector
    nets, not the sizes, pick what is named, so it can be outside the fifty."""
    curr = [_r(f"S{i:02d}", 1_000, 100) for i in range(60)] + [_r("NEW1", 10, 110)]
    prev = [_r(f"S{i:02d}", 2_000, 100) for i in range(60)]
    g = _diff(curr, prev)
    assert "NEW1" not in {t["ticker"] for t in g["trades"]}
    b = d.traded_behavior(g, {}, flows=d.take_flows(g))
    assert (b["secondaryAction"], b["secondaryFocus"]) == ("Opening", "NEW1")


def test_a_book_sold_to_nothing_holds_no_other_positions():
    g = _diff([_r("PLTR", 5_000, 100, putCallShare="Put")], [_r("EL", 200_000, 80)])
    b = d.traded_behavior(g, {}, flows=d.take_flows(g))
    assert (b["action"], b["primaryFocus"], b["secondaryFocus"]) == (
        "Exiting", "EL", "no share positions")
    text = d.rule_based_sentiment([], g, [])
    assert text.startswith("The latest filing reports no share positions. Recent filing shows "
                           "net selling of $16.0M.") and "concentrated" not in text
    gem = _Gemini()
    _sentiment(gem, g, held=())
    assert "Top Holdings: none (the filing reports no share positions)" in gem.prompts[0]


@pytest.mark.parametrize("curr, prev", [
    ([{"symbol": "A", "shares": None, "value": None}], [_r("A", 1_000_000, 200)]),
    ([{"symbol": "A", "shares": 0, "value": 2e8}], [_r("A", 1_000_000, 200)]),
    ([_r("A", 1_000_000, 200)], [_r(None, 1_000_000, 200)]),
    ([_r("A", 1_000_000, 200)], [None, None]),
])
def test_one_unreadable_side_is_not_a_trade(curr, prev):
    withheld = []
    assert d.diff_13f_quarters(curr, prev, DATE, 2e8, withheld=withheld) is None
    assert withheld == ["A"]


@pytest.mark.parametrize("cs, pp, cp", [
    (1_500_000, 1_000, 100),       # 10:1, sold 85%: read "Bought $50.0M"
    (1_400_000, 100, 50),          # 2:1, sold 30%
    (1_100_000, 100, 50),          # 2:1, sold 45%
    (1_200_000, 100, 53),          # 2:1, up 6%, sold 40%: read "Bought $10.6M"
    (1_200_000, 100, 66.67),       # 3:2, sold 20%
    (1_000_000, 100, 66.67),       # 3:2, sold a third: no change in the share count
    (130_000, 10, 100),            # 1:10, bought 30%: read as a sale of 87%
])
def test_a_failed_lookup_never_turns_a_seller_into_a_buyer(cs, pp, cp):
    curr, prev = [_r("A", cs, cp)], [_r("A", 1_000_000, pp)]
    withheld = []
    assert d.diff_13f_quarters(curr, prev, DATE, 1e8, {}, {"A"}, withheld=withheld,
                               lookup_failed={"A"}) is None
    assert withheld == ["A"]


def test_a_failed_lookup_keeps_a_change_no_split_explains():
    curr, prev = [_r("A", 1_500_000, 70)], [_r("A", 1_000_000, 50)]
    g = d.diff_13f_quarters(curr, prev, DATE, 1e8, {}, {"A"}, lookup_failed={"A"})
    assert _got(g) == [("A", "BOUGHT", "Increased")]


def test_a_politicians_inferred_exit_is_not_stated():
    group = {"net_action": "SOLD", "net_amount": 1.0,
             "trades": [{"ticker": "GS", "action": "SOLD", "amount": 1.0, "trade_type": "Closed"}]}
    assert d.traded_behavior(group)["action"] == "Reducing"


# ── 6c. A split the previous filing already counted ──────────────────────────


@pytest.mark.parametrize("ps, pp, cs, cp, ratio, expected", [
    (1_000_000, 41.6, 1_000_000, 30.5, 10.0, 1_000_000),        # held; the price fell 27%
    (1_000_000, 190, 1_000_000, 300, 4.0, 1_000_000),           # held; the price rose 58%
    (94_500, 190.79, 281_295, 264.75, 4.0, None),               # Cathie Wood, CRWD: cannot be told
    (1_000_000, 100, 1_200_000, 72.5, 2.0, None),               # raw 2:1, sold 40%, rallied 45%
    (1_000_000, 878, 3_020_000, 180, 10.0, 10_000_000),         # Dalio, KLAC: sold 70% through it
    (1_000_000, 100, 600_000, 100, 10.0, 1_000_000),            # flat price: FMP adjusted it
    (1_000_000, 100, 4_000_000, 35, 4.0, 4_000_000),            # held through a raw 4:1
    (1_000_000, 10, 100_000, 100, 0.1, 100_000),                # raw 1:10 reverse
])
def test_a_confirmed_split_is_never_applied_twice(ps, pp, cs, cp, ratio, expected):
    got = wc.restate_prev_shares_confirmed(
        ps, cs, ratio, prev_value=ps * pp, curr_value=cs * cp)
    assert got is wc.SPLIT_SUPPRESS if expected is None else got == pytest.approx(expected)


@pytest.mark.parametrize("ps, pp, cs, cp, suspect, withheld", [
    (94_500, 190.79, 281_295, 264.75, True, False),     # CRWD is looked up at night too
    (10_000, 72, 10_000, 100, False, False),            # only the price moved, by 39%
    (10_000, 139, 86_800, 100, True, False),            # bought the dip: no split explains x8.7
    (10_000, 400, 20_000, 100, True, True),             # a 4:1 with half sold
    (10_000, 100, 40_000, 28, True, True),              # a 4:1 and a rally
    (10_000, 10, 1_000, 100, True, True),               # 1:10 reverse
])
def test_which_unchecked_rows_are_withheld(ps, pp, cs, cp, suspect, withheld):
    ranked, inverse = tfs.rank_split_suspects(
        [{"symbol": "X", "value": cs * cp, "shares": cs}],
        [{"symbol": "X", "value": ps * pp, "shares": ps}], nameable_only=True)
    assert (ranked == ["X"], "X" in inverse) == (suspect, withheld)


@pytest.mark.parametrize("answer", ["", RuntimeError("quota")])
def test_a_failed_model_call_falls_back_to_the_rule_based_text(answer):
    g = _diff([_r("A", 5_000, 100)], [_r("A", 9_000, 100)])
    text = _sentiment(_Gemini(answer), g)
    assert text == d.rule_based_sentiment(
        [{"ticker": "HELD", "allocation": 50.0}], g, [{"name": "Energy", "allocation": 60}])


# ── 7. Risk label ─────────────────────────────────────────────────────────────


def _perf(*quarters, newest=(2026, 3)):
    """Performance rows, newest first: (bought %, sold %) of the book per quarter."""
    y, q = newest
    rows = []
    for bought, sold in quarters:
        rows.append({"date": wc_date(y, q), "turnoverAlternateBuy": bought,
                     "turnoverAlternateSell": sold})
        y, q = (y - 1, 4) if q == 1 else (y, q - 1)
    return rows


def _risk(*quarters, top=10.0):
    return wc.risk_profile_13f(_perf(*quarters), DATE, top)


@pytest.mark.parametrize("pct, label", [
    (0, "conservative"), (4.99, "conservative"), (5, "moderate"), (19.99, "moderate"),
    (20, "aggressive"), (49.99, "aggressive"), (50, "very_aggressive"), (400, "very_aggressive")])
def test_the_risk_levels_are_cut_on_the_share_of_the_book_replaced(pct, label):
    assert _risk((pct, pct)) == label


def test_real_funds_land_where_their_trading_puts_them():
    """FMP's dollars bought / sold per quarter, 2026-Q3 back. By POSITIONS added and dropped,
    Millennium and Cathie Wood both read "conservative"."""
    assert _risk((0.78, 1.0), (7.0, 5.7), (1.1, 8.0), (2.0, 1.9), top=25) == "conservative"  # Buffett
    assert _risk((31, 25), (24, 28), (30, 26), (25, 27)) == "aggressive"                     # Millennium


def test_money_only_coming_in_or_only_going_out_is_not_trading():
    assert _risk((40, 2)) == _risk((2, 40)) == "conservative"


def test_one_stock_at_forty_percent_moves_the_label_up_one_level():
    assert [_risk((p, p), top=40.0) for p in (1, 10, 30, 90)] == [
        "moderate", "aggressive", "very_aggressive", "very_aggressive"]
    assert _risk((1, 1), top=39.99) == "conservative"
    for junk in (None, "x", float("nan"), float("inf"), -5, True):
        assert _risk((1, 1), top=junk) == "conservative"


def test_the_turnover_is_an_average_of_four_consecutive_quarters():
    assert wc.quarterly_turnover_pct(_perf((4, 4), (8, 8), (12, 12), (16, 16), (99, 99)), DATE) == 10
    gap = _perf((4, 4), (8, 8), (90, 90))
    del gap[1]
    assert wc.quarterly_turnover_pct(gap, DATE) == 4                 # never across a missing quarter
    shuffled = _perf((4, 4), (8, 8))[::-1] + _perf((77, 77))        # order is not trusted; the first
    assert wc.quarterly_turnover_pct(shuffled, DATE) == 6           # row of a repeated quarter wins


def test_a_book_that_is_starting_says_nothing_about_trading():
    """Pershing Square's new filer: 97% bought, none sold, in 2026-Q2. Norges: the same after a
    confidential quarter, and it read "High Risk"."""
    assert wc.quarterly_turnover_pct(_perf((10, 12), (97, 0), (0, 0), (90, 90)), DATE) == 10
    assert _risk((99.2, 0), (3, 3)) is None
    assert _risk((49.9, 0)) == "conservative"                        # money in, not a new book


@pytest.mark.parametrize("junk", [None, "x", "", float("nan"), float("inf"), -1, True, [], {}])
def test_an_unreadable_quarter_is_no_evidence_and_never_a_zero(junk):
    assert _risk((junk, 5)) is None and _risk((5, junk)) is None
    assert wc.quarterly_turnover_pct(_perf((30, 30), (junk, 5), (1, 1)), DATE) == 30


@pytest.mark.parametrize("rows, filed", [
    (None, DATE), ([], DATE), ({}, DATE), ("x", DATE), ([None, 3, {}], DATE),
    ([{"date": "soon", "turnoverAlternateBuy": 1, "turnoverAlternateSell": 1}], DATE),
    (_perf((1, 1)), None), (_perf((1, 1)), "x"),
    (_perf((1, 1), newest=(2026, 1)), DATE),       # two quarters behind the filing
    (_perf((1, 1), newest=(2026, 4)), DATE)])      # a later quarter than the filing's
def test_no_usable_performance_row_is_no_label(rows, filed):
    assert wc.risk_profile_13f(rows, filed, 90.0) is None


def test_a_performance_list_one_quarter_behind_still_answers():
    assert wc.quarterly_turnover_pct(_perf((7, 7), newest=(2026, 2)), DATE) == 7
    assert wc.quarterly_turnover_pct(_perf((7, 7)), "2026-11-16") == 7       # an actual filing date
    assert wc.quarterly_turnover_pct(_perf((7, 7), newest=(2025, 4)), "2026-03-31") == 7   # year turn


def test_no_label_calls_a_stock_portfolio_safe():
    from app.services.whale_service import RISK_PROFILE_LABELS as labels
    assert set(wc.RISK_LEVELS) <= set(labels)
    assert not [v for v in labels.values() if "safe" in v.lower() or "value" in v.lower()]


# ── 7a. A filer whose early 13Fs are not its full book ────────────────────────

PERSHING = "0002026053"


def test_the_quarters_before_pershings_hand_over_are_not_its_book():
    from app.services.marketing import company_news_rules as R
    rows = [{"year": y, "quarter": q, "date": wc_date(y, q)}
            for y, q in ((2026, 3), (2026, 2), (2026, 1), (2025, 4))]
    kept = wc.full_book_13f_dates(PERSHING, rows)
    assert kept == rows[:2] and wc.full_book_13f_dates("2026053", rows) == kept
    assert wc.select_13f_comparison(kept).previous == (2026, 2)
    # FMP dropping Q3 for a night must not read Q2 as a whole portfolio of new positions.
    assert not wc.select_13f_comparison(wc.full_book_13f_dates(PERSHING, rows[1:])).compared
    for cik in ("0001067983", None, "", 5):
        assert wc.full_book_13f_dates(cik, rows) is rows
    for odd in (None, {}, "x"):
        assert wc.full_book_13f_dates(PERSHING, odd) is odd
    nameless = [{"date": None}, None]
    assert wc.full_book_13f_dates(PERSHING, nameless) == nameless      # the selection counts them
    # One fact, stated in two places.
    assert {c: f"{y}-Q{q}" for c, (y, q) in wc.THIRTEEN_F_FIRST_FULL_BOOK.items()} == {
        R.THIRTEEN_F_SUCCESSORS[old]: since for old, since in R.THIRTEEN_F_SUCCESSOR_SINCE.items()}


def test_pershings_return_is_not_read_from_the_howard_hughes_years(monkeypatch):
    """The fallback return compounds calendar years; the new filer's 2025 was one stock."""
    from app.services.whale_service import WhaleService as W
    import inspect
    for fn in (hw.WhaleHydrator._process_13f, W._process_13f_path):
        assert "perf_data_list = full_book_13f_dates(cik, perf_data_list)" in inspect.getsource(fn)
    years = [{"date": f"{y}-12-31", "performancePercentage1year": 10.0} for y in (2027, 2026, 2025)]
    assert [r["date"][:4] for r in wc.full_book_13f_dates(PERSHING, years)] == ["2027", "2026"]


def test_rederiving_by_hand_never_rewrites_pershings_old_quarters_from_the_new_filer(monkeypatch):
    """The group stored for 2025-Q4 is the old filer's whole book; the new CIK lists that quarter
    too, with Howard Hughes alone."""
    done, db = _rederive(BOOKS, cik="1")
    assert done["rewritten"] == 1 and db.writes
    # Read from the OLD filer, which here lists nothing.
    monkeypatch.setattr(_FilerFMP, "old_filer", ("0001336528", {}))
    done, db = _rederive(BOOKS, cik=PERSHING)
    assert sum(done.values()) == 0 and db.writes == []


@pytest.mark.parametrize("group_date, trades", [
    ("2025-12-31", [("MSFT", "New"), ("QSR", "Decreased")]),
    ("2026-03-31", [("MSFT", "Increased")]),       # the old filer's LAST quarter: no sweep owns it
    ("2026-09-30", None),                           # the new filer's latest: the nightly sweep's
])
def test_pershings_older_quarters_are_rewritten_from_the_old_filer(monkeypatch, group_date, trades):
    old = {(2026, 1): [_r("MSFT", 9_000, 100), _r("QSR", 1_000, 50)],
           (2025, 4): [_r("MSFT", 5_000, 100), _r("QSR", 1_000, 50)],
           (2025, 3): [_r("QSR", 4_000, 50)]}
    new = {(2026, 3): [_r("MSFT", 9_500, 100)], (2026, 2): [_r("MSFT", 9_000, 100)],
           (2026, 1): [_r("HHH", 100, 80)], (2025, 4): [_r("HHH", 90, 80)]}
    monkeypatch.setattr(_FilerFMP, "old_filer", ("0001336528", old))
    done, db = _rederive(new, cik=PERSHING, group_date=group_date)
    assert done["rewritten"] == (trades is not None) and not done["left"] and not done["errors"]
    if trades:
        assert sorted((t["ticker"], t["trade_type"]) for t in db.t["whale_trades"]) == trades


# ── 7b. Every split suspect is looked up; a failure is not asked for ever ─────


def test_the_nightly_cap_covers_the_largest_book():
    prev = [_r(f"S{i:04d}", 1_000_000, 100) for i in range(1_100)]
    curr = [_r(f"S{i:04d}", 2_000_000, 50) for i in range(1_100)]
    acts = _Counting()
    ratios, unclassified, failed = asyncio.run(tfs.resolve_13f_split_adjustments(
        curr, prev, "2026-06-30", DATE, actions=acts, log_ctx="t", by_dollars=True,
        max_lookups=tfs.NIGHTLY_SPLIT_LOOKUP_CAP))
    assert len(acts.asked) == 1_100 and not unclassified and not failed


class _Counting:
    def __init__(self):
        self.asked = set()

    async def get_split_rows(self, t, *a, **k):
        self.asked.add(t)
        return []

    async def has_unclassified_adjustment(self, *a, **k):
        return False


def test_split_retries_end_after_the_window_and_never_on_a_bad_date():
    end = date(2026, 9, 30)
    last = date.fromordinal(end.toordinal() + tfs.SPLIT_RETRY_DAYS)
    assert not tfs.split_retries_over("2026-09-30", last)
    assert tfs.split_retries_over("2026-09-30", date.fromordinal(last.toordinal() + 1))
    assert tfs.split_retries_over(end, date(2027, 6, 1))
    for bad in (None, "", "soon", 5):
        assert not tfs.split_retries_over(bad, date(2099, 1, 1))
    # Filings are due 45 days after the quarter's end: the window is well past that.
    assert tfs.SPLIT_RETRY_DAYS >= 90


# ── 8. A profile that does not say whether it is a fund ───────────────────────


class _Table:
    def __init__(self, rows):
        self.rows = rows

    def __getattr__(self, _n):
        return lambda *a, **k: self

    def execute(self):
        if isinstance(self.rows, Exception):
            raise self.rows
        return type("R", (), {"data": self.rows})()


class _ProfileFMP:
    def __init__(self, profiles=None, fail=False):
        self.profiles, self.fail, self.request_failures, self.calls = profiles or {}, fail, 0, []

    async def get_company_profiles_batch(self, batch):
        self.calls += batch
        if self.fail:
            raise RuntimeError("429")
        return [self.profiles[t] for t in batch if t in self.profiles]


BANK_LIKE = {"symbol": "SPY", "sector": "Financial Services"}
FUND = {**BANK_LIKE, "isEtf": True, "isFund": False}


def _resolve(writer, fmp, rows, monkeypatch):
    holdings = [{"ticker": "SPY", "allocation": 100.0, "value": 1.0}]
    if writer == "night":
        h = hw.WhaleHydrator.__new__(hw.WhaleHydrator)
        monkeypatch.setattr(hw, "FMP_SEMAPHORE", asyncio.Semaphore(5))
        h.fmp, h._profile_cache, h._sector_profile_calls = fmp, {}, 0
        h.sb = type("S", (), {"table": lambda self, n: _Table(rows)})()
        return asyncio.run(h._resolve_13f_sector_map(holdings, {}))[0]
    import app.services.whale_service as ws
    monkeypatch.setattr(ws, "get_supabase",
                        lambda: type("S", (), {"table": lambda self, n: _Table(rows)})())

    async def _exec(q):
        return q.execute()
    monkeypatch.setattr(ws, "sb_exec", _exec)
    svc = WhaleService.__new__(WhaleService)
    svc.fmp = fmp
    return asyncio.run(svc._resolve_live_sector_map(holdings, {}, {}))[0]


@pytest.mark.parametrize("writer", ["night", "live"])
def test_spy_is_not_a_bank(monkeypatch, writer):
    old_row = [{"ticker": "SPY", "profile_json": BANK_LIKE}]
    fmp = _ProfileFMP({"SPY": FUND})
    assert _resolve(writer, fmp, old_row, monkeypatch) == {"SPY": wc.SECTOR_OTHER}
    assert fmp.calls == ["SPY"]
    # A row that says it is a fund costs nothing…
    fmp = _ProfileFMP()
    new_row = [{"ticker": "SPY", "profile_json": FUND}]
    assert _resolve(writer, fmp, new_row, monkeypatch) == {"SPY": wc.SECTOR_OTHER}
    assert fmp.calls == []
    # …and when FMP fails, a missing donut beats "Financial Services": accepted, it was stamped
    # as checked and kept for the quarter.
    assert _resolve(writer, _ProfileFMP(fail=True), old_row, monkeypatch) == {"SPY": None}
    # FMP answered and has no such profile: final, so it is not asked again every night.
    assert _resolve(writer, _ProfileFMP(), old_row, monkeypatch) == {"SPY": wc.SECTOR_OTHER}
    # Any other sector is no fund's default, and still stands in for a failed lookup.
    tech = [{"ticker": "SPY", "profile_json": {"symbol": "SPY", "sector": "Technology"}}]
    assert _resolve(writer, _ProfileFMP(fail=True), tech, monkeypatch) == {"SPY": "Technology"}


def test_the_profile_table_is_read_off_the_event_loop():
    import inspect
    body = "\n".join(
        l for l in inspect.getsource(hw.WhaleHydrator._resolve_13f_sector_map).splitlines()
        if not l.lstrip().startswith("#"))
    assert "await asyncio.to_thread(self._read_profile_rows, chunk)" in body
    assert ".execute()" not in body


# ── 9. Older quarters, by hand ────────────────────────────────────────────────


class _DB:
    """The four tables `rederive_older_13f` touches, in memory."""

    def __init__(self, groups, trades):
        self.t = {"whales": [{"id": "w", "name": "Cathie", "cik": "1", "data_source": "13f"}],
                  "whale_trade_groups": groups, "whale_trades": trades,
                  "company_profile_cache": [], "whale_profile_cache": [], "whale_alerts": []}
        self.writes = []

    def table(self, name):
        return _Q(self, name)


class _Q:
    def __init__(self, db, name):
        self.db, self.name, self.f, self.op, self.payload, self.rng = db, name, [], "select", None, None

    def select(self, *a): return self
    def order(self, *a, **k): return self
    def limit(self, *a): return self

    def eq(self, c, v):
        self.f.append(lambda r: str(r.get(c)) == str(v)); return self

    def in_(self, c, vs):
        vs = {str(v) for v in vs}
        self.f.append(lambda r: str(r.get(c)) in vs); return self

    def range(self, a, b):
        self.rng = (a, b); return self

    def delete(self):
        self.op = "delete"; return self

    def update(self, p):
        self.op, self.payload = "update", p; return self

    def upsert(self, rows, **k):
        self.op, self.payload = "upsert", rows; return self

    def execute(self):
        rows = self.db.t[self.name]
        hit = [r for r in rows if all(f(r) for f in self.f)]
        if self.op != "select":
            self.db.writes.append((self.name, self.op))
        if self.op == "delete":
            self.db.t[self.name] = [r for r in rows if r not in hit]
        elif self.op == "update":
            for r in hit:
                r.update(self.payload)
        elif self.op == "upsert":
            for new in self.payload:
                key = lambda r: tuple(str(r[c]) for c in ("trade_group_id", "ticker", "action", "date"))
                old = next((r for r in rows if key(r) == key(new)), None)
                if old:
                    old.update(new)
                else:
                    rows.append({**new, "id": f"n{len(rows)}", "created_at": "NOW"})
        if self.rng:
            hit = hit[self.rng[0]:self.rng[1] + 1]
        return type("R", (), {"data": [dict(r) for r in hit]})()


class _FilerFMP:
    request_failures = 0
    old_filer = None                 # (cik, books): what another CIK files

    def __init__(self, books, listed=None, fail=()):
        self.books, self.fail = books, set(fail)
        self.listed = listed or list(books)

    async def get_institutional_filing_dates(self, cik, *, strict=False):
        assert strict
        if self.old_filer and cik == self.old_filer[0]:
            return [{"year": y, "quarter": q, "date": wc_date(y, q)} for y, q in self.old_filer[1]]
        return [{"year": yq[0], "quarter": yq[1], "date": wc_date(*yq)} if yq else
                {"year": None, "quarter": None, "date": None} for yq in self.listed]

    async def get_institutional_holdings(self, cik, y, q, *, strict=False):
        assert strict
        if (y, q) in self.fail:
            raise RuntimeError("503")
        if self.old_filer and cik == self.old_filer[0]:
            return copy.deepcopy(self.old_filer[1].get((y, q), []))
        return copy.deepcopy(self.books.get((y, q), []))


def _rederive(books, *, period=None, dry_run=False, listed=None, fail=(), lookups_fail=False,
              group_date="2025-12-31", cik="1", use_actions=False):
    db = _DB(
        [{"id": "g", "whale_id": "w", "date": group_date, "trade_count": 1, "net_action": "BOUGHT",
          "net_amount": 1, "summary": "old", "insights": []}],
        [{"id": "t1", "trade_group_id": "g", "ticker": "A", "action": "BOUGHT", "date": group_date,
          "created_at": "THEN", "amount": 1},
         {"id": "t2", "trade_group_id": "g", "ticker": "STALE", "action": "BOUGHT",
          "date": group_date, "created_at": "THEN"}])
    db.t["whales"][0]["cik"] = cik
    h = hw.WhaleHydrator.__new__(hw.WhaleHydrator)
    h.sb, h.fmp, h.dry_run, h._profile_cache = db, _FilerFMP(books, listed, fail), dry_run, {}

    class _Acts(_Actions):
        async def get_split_rows(self, *a):
            return None if lookups_fail else []
    h.corporate_actions = _Actions() if use_actions else _Acts()
    return asyncio.run(h.rederive_older_13f(period=period)), db


BOOKS = {(2026, 3): [_r("A", 1, 1)],
         (2025, 4): [_r("A", 9_000, 100), _r("B", 500, 100)],
         (2025, 3): [_r("A", 5_000, 100)]}


def test_an_older_group_is_rewritten_in_place():
    done, db = _rederive(BOOKS)
    assert done == {"rewritten": 1, "cleared": 0, "left": 0, "errors": 0}
    group, = db.t["whale_trade_groups"]
    assert (group["id"], group["trade_count"], group["net_amount"]) == ("g", 2, 450_000)
    assert group["insights"][0] == "Bought $450K across 2 positions"
    assert [(t["ticker"], t["created_at"]) for t in db.t["whale_trades"]] == [
        ("A", "THEN"), ("B", "NOW")], "a surviving trade keeps its push cursor; a stale one goes"
    assert "whale_alerts" not in {n for n, _ in db.writes}


def test_the_latest_quarter_belongs_to_the_nightly_sweep():
    done, db = _rederive(BOOKS, group_date="2026-09-30")
    assert sum(done.values()) == 0 and db.writes == []


@pytest.mark.parametrize("kwargs, key", [
    ({"dry_run": True}, "rewritten"),
    ({"fail": [(2025, 3)]}, "left"),
    ({"fail": [(2025, 4)]}, "left"),
    ({"books": {**BOOKS, (2025, 3): []}}, "left"),
    ({"books": {**BOOKS, (2025, 4): [_r(None, 9_000, 100)]}}, "left"),
    ({"books": {**BOOKS, (2025, 3): [{"symbol": "A", "shares": None, "value": None}]}}, "left"),
    ({"listed": [(2026, 3), (2025, 4), None]}, "left"),              # an unreadable dates row
    ({"group_date": "2025-11-14"}, "left"),                           # not a listed quarter
    ({"books": {**BOOKS, (2025, 3): [_r("A", 900, 1_000)]}, "lookups_fail": True}, "left"),
])
def test_an_older_quarter_is_left_alone_unless_everything_was_read(kwargs, key):
    kwargs = dict(kwargs)
    done, db = _rederive(kwargs.pop("books", BOOKS), **kwargs)
    assert done[key] == 1 and sum(done.values()) == 1
    assert db.writes == []


@pytest.mark.parametrize("positions, answers_on, key", [
    (100, None, "rewritten"),        # one of 100 never answers: withheld, the rest is corrected
    (49, None, "left"),              # too many of a small book: read as an outage
    (49, 2, "rewritten")])           # a hiccup: the second ask answers
def test_one_stock_fmp_never_prices_does_not_block_an_older_quarter(
        monkeypatch, positions, answers_on, key):
    flat = [_r(f"P{i:03d}", 1_000, 100) for i in range(positions - 2)]
    books = {(2026, 3): [_r("A", 1, 1)],
             (2025, 4): flat + [_r("DEAD", 1_345_000, 74.35), _r("A", 9_000, 100)],
             (2025, 3): flat + [_r("DEAD", 1_000_000, 100), _r("A", 5_000, 100)]}
    asked = []

    async def rows(self, t, *a, **k):
        if t != "DEAD":
            return []
        asked.append(t)
        return [] if answers_on and len(asked) >= answers_on else None
    monkeypatch.setattr(_Actions, "get_split_rows", rows)
    done, db = _rederive(books, use_actions=True)
    assert done[key] == 1 and len(asked) == 2
    if key == "rewritten":
        # 34.5% more shares at 34.5% less a share: FOUR at Two Sigma. Only a lookup can tell.
        assert ("DEAD" in {t["ticker"] for t in db.t["whale_trades"]}) is bool(answers_on)


@pytest.mark.parametrize("dead_now, dead_before, others, key", [
    ((31_000, 6), (25_000, 8), 18, "rewritten"),      # Akre's CCCS: 1 of 20 positions, ~2%
    ((134_500, 7.435), (100_000, 10), 18, "left"),    # ~10% of the book
    ((66_000, 6.5), (50_000, 11), 18, "left"),        # 4.5% of the book now, 5.8% before
    ((31_000, 6), (25_000, 8), 2, "left")])           # a three-position book
def test_one_small_unpriced_stock_does_not_block_a_small_book(
        monkeypatch, dead_now, dead_before, others, key):
    """Akre 2026-Q1 kept a sale of shares he had bought: FMP has no prices for one stock."""
    flat = [_r(f"P{i:02d}", 5_000, 100) for i in range(others - 1)]
    books = {(2026, 3): [_r("A", 1, 1)],
             (2025, 4): flat + [_r("DEAD", *dead_now), _r("A", 6_000, 100)],
             (2025, 3): flat + [_r("DEAD", *dead_before), _r("A", 5_000, 100)]}

    async def rows(self, t, *a, **k):
        return None if t == "DEAD" else []
    monkeypatch.setattr(_Actions, "get_split_rows", rows)
    done, db = _rederive(books, use_actions=True)
    assert done[key] == 1 and sum(done.values()) == 1
    if key == "rewritten":
        assert "A" in {t["ticker"] for t in db.t["whale_trades"]}
    else:
        assert db.writes == []


def test_an_outage_is_not_a_stock_without_prices(monkeypatch):
    """A fund with one split suspect: its one failed lookup is also what an outage looks like."""
    flat = [_r(f"P{i:02d}", 5_000, 100) for i in range(17)]
    books = {(2026, 3): [_r("A", 1, 1)],
             (2025, 4): flat + [_r("DEAD", 31_000, 6), _r("A", 6_000, 100)],
             (2025, 3): flat + [_r("DEAD", 25_000, 8), _r("A", 5_000, 100)]}
    prices = SimpleNamespace(request_failures=7)
    monkeypatch.setattr(hw, "get_fmp_client", lambda: prices)
    down = []

    async def rows(self, t, *a, **k):
        if t != "DEAD":
            return []
        prices.request_failures += bool(down)
        return None
    monkeypatch.setattr(_Actions, "get_split_rows", rows)
    assert _rederive(books, use_actions=True, dry_run=True)[0]["rewritten"] == 1
    down.append(1)
    done, db = _rederive(books, use_actions=True)
    assert done["left"] == 1 and db.writes == []


def test_two_unpriced_stocks_still_block_a_small_book(monkeypatch):
    flat = [_r(f"P{i:02d}", 5_000, 100) for i in range(17)]
    books = {(2026, 3): [_r("A", 1, 1)],
             (2025, 4): flat + [_r("X", 130, 10), _r("Y", 130, 10), _r("A", 6_000, 100)],
             (2025, 3): flat + [_r("X", 100, 13), _r("Y", 100, 13), _r("A", 5_000, 100)]}

    async def rows(self, t, *a, **k):
        return None if t in ("X", "Y") else []
    monkeypatch.setattr(_Actions, "get_split_rows", rows)
    done, db = _rederive(books, use_actions=True)
    assert done["left"] == 1 and db.writes == []


def test_a_quarter_in_which_nothing_changed_loses_its_invented_trades():
    """PIF 2026-Q1: the same four positions, share for share, under a card of four sales, beside
    $17,571 of a stock FMP gives no symbol (and a junk row)."""
    same = {**BOOKS, (2025, 4): [_r("A", 5_000, 90), None],      # only the price moved
            (2025, 3): [_r("A", 5_000, 100), {**_r("", 100, 10), "symbol": None}]}
    done, db = _rederive(same)
    assert done == {"rewritten": 0, "cleared": 1, "left": 0, "errors": 0}
    assert db.t["whale_trade_groups"] == [] and db.t["whale_trades"] == []
    assert not {n for n, _ in db.writes} & {"whale_alerts", "whales", "whale_filing_snapshots"}
    done, db = _rederive(same, dry_run=True)
    assert done["cleared"] == 1 and db.writes == []


@pytest.mark.parametrize("now, before", [
    # A 10:1 split nobody could name: its change is withheld, so "no trade" is "not known".
    ([_r("A", 5_000, 100), _r("S", 10_000, 1)], [_r("A", 5_000, 100), _r("S", 1_000, 10)]),
    # A position FMP gives no symbol, ~2% of the book: whatever it did cannot be stated.
    ([_r("A", 5_000, 90), {**_r("", 900, 10), "symbol": None}], [_r("A", 5_000, 100)]),
    ([_r("A", 5_000, 90)], [_r("A", 5_000, 100), {**_r("--", 900, 10), "symbol": "--"}]),
    # A really sold; FMP lost its share count, or its value.
    ([_r("B", 5_000, 90), {**_r("A", 5_000, 100), "shares": None}],
     [_r("B", 5_000, 100), _r("A", 9_000, 100)]),
    ([_r("B", 5_000, 90), {**_r("A", 5_000, 1), "value": None}],
     [_r("B", 5_000, 100), {**_r("A", 9_000, 1), "value": None}]),
    # One filing served for both quarters.
    ([_r("A", 5_000, 100)], [_r("A", 5_000, 100)])])
def test_a_quarter_that_could_not_be_checked_whole_keeps_its_card(monkeypatch, now, before):
    async def unclassified(self, t, *a, **k):
        return t == "S"
    monkeypatch.setattr(_Actions, "has_unclassified_adjustment", unclassified)
    done, db = _rederive({**BOOKS, (2025, 4): now, (2025, 3): before}, use_actions=True)
    assert done["left"] == 1 and sum(done.values()) == 1 and db.writes == []


@pytest.mark.parametrize("curr, prev, summary", [
    # 0.9% of the book net sold, in four sells against one buy.
    ([("BIG", 10_000, 100), ("B", 200, 100)] + [(f"S{i}", 70, 100) for i in range(4)],
     [("BIG", 10_000, 100), ("B", 100, 100)] + [(f"S{i}", 120, 100) for i in range(4)],
     "1 buy and 4 sells"),
    # Most of the book sold: 45% of the previous one, not 900% of what is left.
    ([("A", 500, 100), ("B", 600, 100)], [("A", 1_500, 100), ("B", 500, 100)],
     "Significant reduction with 1 sell"),
    # A 9.5% net sale of the previous book is 10.5% of what is left: not "significant".
    ([("A", 780, 100), ("B", 125, 100)], [("A", 900, 100), ("B", 100, 100)],
     "Portfolio rebalancing"),
    ([("A", 1_500, 100), ("B", 400, 100)], [("A", 500, 100), ("B", 500, 100)],
     "Heavy accumulation with 1 buy")])
def test_the_summary_weighs_the_net_dollars_against_the_larger_book(curr, prev, summary):
    g = _diff([_r(*x) for x in curr], [_r(*x) for x in prev])
    assert g["summary"] == summary


def test_a_group_is_cleared_when_fmp_lists_no_adjacent_quarter():
    done, db = _rederive(BOOKS, listed=[(2026, 3), (2025, 4), (2025, 2)])
    assert done["cleared"] == 1
    assert db.t["whale_trade_groups"] == [] and db.t["whale_trades"] == []
    assert ("whale_alerts", "update") not in db.writes, "the banner is about the latest quarter"


def test_a_period_filter_touches_no_other_quarter():
    done, db = _rederive(BOOKS, period="2025-Q3")
    assert sum(done.values()) == 0 and db.writes == []


def test_one_broken_filer_is_counted_and_does_not_stop_the_run():
    h = hw.WhaleHydrator.__new__(hw.WhaleHydrator)
    h.sb, h.dry_run, h.fmp = _DB([], []), False, object()
    assert asyncio.run(h.rederive_older_13f())["errors"] == 1


def test_a_failed_write_costs_one_quarter_and_still_refreshes_the_profile(monkeypatch):
    """One 520 left the fund's other quarters untried and the old figures cached for a day."""
    books = {(2026, 3): [_r("A", 1, 1)], (2026, 2): [_r("A", 7_000, 100)],
             (2026, 1): [_r("A", 6_000, 100)], (2025, 4): [_r("A", 5_000, 100)]}
    groups = [{"id": f"g{i}", "whale_id": "w", "date": day, "trade_count": 0, "net_action": "SOLD",
               "net_amount": 0, "summary": "old", "insights": []}
              for i, day in enumerate(("2026-06-30", "2026-03-31"))]
    db = _DB(groups, [])
    db.t["whale_profile_cache"] = [{"whale_id": "w"}]
    h = hw.WhaleHydrator.__new__(hw.WhaleHydrator)
    h.sb, h.fmp, h.dry_run, h._profile_cache = db, _FilerFMP(books), False, {}
    h.corporate_actions = _Actions()
    real = hw.WhaleHydrator._write_older_group

    def flaky(self, whale_id, group_id, *rest):
        if group_id == "g0":
            raise RuntimeError("520")
        return real(self, whale_id, group_id, *rest)
    monkeypatch.setattr(hw.WhaleHydrator, "_write_older_group", flaky)
    done = asyncio.run(h.rederive_older_13f())
    assert done == {"rewritten": 1, "cleared": 0, "left": 0, "errors": 1}
    assert [g["summary"] == "old" for g in db.t["whale_trade_groups"]] == [True, False]
    assert db.t["whale_profile_cache"] == []


# ── A position FMP served without a share count or a value ───────────────────


@pytest.mark.parametrize("row, gaps", [
    ({"sharesNumber": 10, "value": 1_000}, set()),
    ({"sharesNumber": "10", "value": "100"}, set()),
    ({"shares": 10, "value": 1_000}, set()),
    ({"sharesNumber": 0, "shares": 10, "value": 1_000}, set()),
    ({"sharesNumber": 0, "value": 0}, set()),                    # an empty line, and it says so
    ({"sharesNumber": None, "shares": 0, "value": 0}, set()),
    ({"sharesNumber": None, "value": 1_000}, {"shares"}),
    ({"sharesNumber": 0, "value": 1_000}, {"shares"}),
    ({"sharesNumber": "n/a", "value": 1_000}, {"shares"}),
    ({"sharesNumber": -5, "value": 1_000}, {"shares"}),
    ({"sharesNumber": float("nan"), "value": 1_000}, {"shares"}),
    ({"sharesNumber": None, "value": 0}, {"shares"}),
    ({"sharesNumber": 10}, {"value"}),
    ({"sharesNumber": 10, "value": 0}, {"value"}),
    ({"sharesNumber": 10, "value": float("inf")}, {"value"}),
    ({"sharesNumber": 10, "value": []}, {"value"}),
    ({}, {"shares", "value"}),
    ({"sharesNumber": None, "value": 999.99}, set()),            # a line too small to hide a trade
])
def test_what_a_share_row_does_not_say(row, gaps):
    assert wc._13f_row_gaps(row) == gaps


def _gone(sym, shares, price, *missing):
    return {**_r(sym, shares, price), **{k: None for k in missing}}


_B, _B0 = _r("B", 5_000, 90), _r("B", 5_000, 100)


@pytest.mark.parametrize("now, before, unread", [
    ([_B, _gone("A", 5_000, 100, "shares")], [_B0, _r("A", 9_000, 100)], ["A"]),
    ([_B, _gone("A", 5_000, 100, "value")], [_B0, _r("A", 9_000, 100)], ["A"]),
    # Both gone: it read as "sold everything".
    ([_B, _gone("A", 5_000, 100, "shares", "value")], [_B0, _r("A", 9_000, 100)], ["A"]),
    # Nothing before, or nothing now: a new or a closed position of unknown size.
    ([_B, _gone("A", 5_000, 100, "value")], [_B0], ["A"]),
    ([_B], [_B0, _gone("A", 5_000, 100, "shares")], ["A"]),
    # Two managers hold A and one line lost its count: the sum read as a sale.
    ([_B, _r("A", 5_000, 100, "C1"), _gone("A", 4_000, 100, "shares") | {"securityCusip": "C1"}],
     [_B0, _r("A", 9_000, 100, "C1")], ["A"]),
    # ... and so under two CUSIPs of one ticker.
    ([_B, _r("A", 5_000, 100, "037833100"), _gone("A", 4_000, 100, "shares") | {"securityCusip": "594918104"}],
     [_B0, _r("A", 9_000, 100, "037833100")], ["A"]),
    ([_B, _gone("A", 4_000, 100, "shares") | {"securityCusip": "594918104"}, _r("A", 5_000, 100, "037833100")],
     [_B0, _r("A", 9_000, 100, "037833100")], ["A"]),
    # ... even when the lines that were read add up to the same count.
    ([_B, _r("A", 5_000, 100), _gone("A", 4_000, 100, "shares")],
     [_B0, _r("A", 5_000, 100), _gone("A", 9_000, 100, "shares")], ["A"]),
    # ... whichever line FMP lists first.
    ([_B, _gone("A", 4_000, 100, "shares"), _r("A", 5_000, 100)], [_B0, _r("A", 9_000, 100)], ["A"]),
    # A different field lost in each quarter, under the same count.
    ([_B, _r("A", 5_000, 90), _gone("A", 4_000, 90, "shares")],
     [_B0, _r("A", 2_500, 100), _gone("A", 2_500, 100, "value")], ["A"]),
    # Half a share of a $700,000 stock: no count to compare with.
    ([_B, {**_r("A", 0, 0), "shares": 0.5, "value": 350_000}], [_B0], ["A"]),
    # The same count, but no value to see a split by: half of A may have been sold after a 2:1.
    ([_B, _gone("A", 9_000, 100, "value")], [_B0, _r("A", 9_000, 100)], ["A"]),
    # Two lines, one unpriced, the same count: the split lookup saw it and found nothing.
    ([_B, _r("A", 4_500, 100), _gone("A", 4_500, 100, "value")], [_B0, _r("A", 9_000, 100)], []),
    ([_B, _r("A", 9_000, 0)], [_B0, _r("A", 9_000, 0)], []),     # a worthless stock, held
    # $344 of SPY is less than one share (ARK, 2026-Q2), and under the smallest trade.
    ([_B], [_B0, {**_r("A", 0, 0), "value": 344}], []),
    # An empty line is no position: A really was sold.
    ([_B, _r("A", 0, 0)], [_B0, _r("A", 9_000, 100)], []),
    # A put says nothing about the shares.
    ([_B, _gone("A", 5_000, 100, "shares") | {"putCallShare": "Put"}], [_B0, _r("B", 0, 0)], []),
])
def test_a_position_not_served_whole_is_not_known(now, before, unread):
    withheld, unreadable = [], []
    group = d.diff_13f_quarters(now, before, DATE, 1e6, withheld=withheld, unreadable=unreadable)
    assert unreadable == unread and withheld == unread
    assert _got(group) == ([("A", "SOLD", "Closed")] if now[-1]["symbol"] == "A" and not unread
                           and now[-1]["shares"] == 0 else [])


@pytest.mark.parametrize("kw", [
    {"split_ratios": {"A": 2.0}},                                          # half of it was sold
    {"unclassified_tickers": {"A"}, "lookup_failed": {"A"}},               # nobody knows yet
])
def test_the_same_count_across_a_split_is_not_a_hold(kw):
    now = [_B, _r("A", 4_500, 50), _gone("A", 4_500, 50, "value")]
    unreadable = []
    assert d.diff_13f_quarters(now, [_B0, _r("A", 9_000, 100)], DATE, 1e6, unreadable=unreadable,
                               **kw) is None
    assert unreadable == ["A"]


@pytest.mark.parametrize("tiny, unread", [
    ({"shares": 0, "value": 344}, []), ({"shares": 3, "value": 0}, []),
    ({"shares": None, "value": 344}, []),
    # A count or a value nobody can size, or one that could hide a real trade.
    ({"shares": None, "value": 0}, ["A"]), ({"shares": 11, "value": 0}, ["A"]),
    ({"shares": 0, "value": 1_000}, ["A"]), ({"shares": None, "value": None}, ["A"]),
])
def test_a_tiny_line_never_hides_a_large_trade(tiny, unread):
    now = [_B, _r("A", 450_000, 100), {**_r("A", 0, 0), **tiny}]
    unreadable = []
    group = d.diff_13f_quarters(now, [_B0, _r("A", 900_000, 100)], DATE, 1e8, unreadable=unreadable)
    assert unreadable == unread
    assert _got(group) == ([] if unread else [("A", "SOLD", "Decreased")])
    if group:
        assert group["net_amount"] == pytest.approx(45_000_000, rel=1e-4)


def test_half_a_share_before_is_a_new_position_now():
    """ARK held $344 of SPY: bought for real next quarter, the purchase was skipped."""
    group = d.diff_13f_quarters([_B, _r("A", 5_000, 700)], [_B0, {**_r("A", 0, 0), "value": 344}],
                                DATE, 1e7)
    assert _got(group) == [("A", "BOUGHT", "New")]


def test_the_hash_sees_a_gap_the_sums_do_not():
    """Once FMP completes or drops the stray line, the quarter must be derived again."""
    now, clean = [_r("A", 5_000, 100)], [_r("A", 9_000, 100)]
    stray = clean + [_gone("A", 1, 1, "shares", "value")]
    of = lambda prev: wc.thirteen_f_raw_hash(now, basis="b", previous_raw=prev)
    assert of(stray) != of(clean) == of(clean + [_r("A", 0, 0)])


@pytest.mark.parametrize("stored, names", [
    (["A"], True), (["Z", "A", "A"], True), (["Z"], False), ([], False), ([None, ""], False),
])
def test_whether_the_stored_card_names_an_unread_position(stored, names):
    from app.services.whale_service import stored_13f_card_names

    db = _DB([{"id": "h", "whale_id": "x", "date": DATE}, {"id": "o", "whale_id": "w", "date": "2025-01-01"},
              {"id": "g", "whale_id": "w", "date": DATE}],
             [{"id": i, "trade_group_id": "g", "ticker": t} for i, t in enumerate(stored)]
             + [{"id": 99, "trade_group_id": "h", "ticker": "A"}, {"id": 98, "trade_group_id": "o", "ticker": "A"}])
    unread = ["A"] + [f"P{i}" for i in range(400)]
    assert asyncio.run(stored_13f_card_names(db, "w", DATE, unread)) is names and not db.writes
    assert asyncio.run(stored_13f_card_names(db, "nobody", DATE, unread)) is False
    db.table = lambda name: 1 / 0                                  # Supabase is down
    assert asyncio.run(stored_13f_card_names(db, "w", DATE, unread)) is None


def test_a_tiny_line_under_another_cusip_hides_nothing_either():
    """TotalEnergies files as two CUSIPs: three shares of one at $0 hid a $45M sale."""
    cusip = lambda row, c: {**row, "securityCusip": c}
    now = [_B, cusip(_r("TTE", 450_000, 100), "F92124100"), cusip({**_r("TTE", 3, 0), "value": 0}, "89151E109")]
    before = [_B0, cusip(_r("TTE", 900_000, 100), "F92124100")]
    unreadable = []
    group = d.diff_13f_quarters(now, before, DATE, 1e8, unreadable=unreadable)
    assert unreadable == [] and _got(group) == [("TTE", "SOLD", "Decreased")]
    now[2] = cusip({**_r("TTE", 5_000, 0), "value": 0}, "89151E109")          # $500,000 of it
    assert d.diff_13f_quarters(now, before, DATE, 1e8, unreadable=unreadable) is None
    assert unreadable == ["TTE"]


def test_an_amendment_that_restates_the_row_fills_the_gap():
    link = "https://www.sec.gov/Archives/edgar/data/1/0000000001-26-00000{}-index.htm"
    first = {**_gone("A", 5_000, 100, "shares"), "link": link.format(1), "filingDate": "2026-11-14"}
    fixed = {**_r("A", 5_000, 100), "link": link.format(2), "filingDate": "2026-12-01"}
    for rows, unread in ([first, fixed], []), ([fixed, first], []), ([first], ["A"]):
        unreadable = []
        group = d.diff_13f_quarters([_B, *rows], [_B0, _r("A", 9_000, 100)], DATE, 1e6,
                                    unreadable=unreadable)
        assert unreadable == unread and bool(group) is not bool(unread)


def test_the_share_positions_never_carry_the_gaps():
    gaps = {}
    out = wc.thirteen_f_share_positions([_B, _gone("A", 5_000, 100, "shares"), None], gaps=gaps)
    assert gaps == {"A": {"shares"}} and {k for p in out.values() for k in p} == {
        "symbol", "name", "value", "shares"}


@pytest.mark.parametrize("down", [False, True])
def test_the_rebuild_leaves_a_card_that_names_an_unread_position(monkeypatch, down):
    """A card rewritten from what is left says "1 trade" above the row it could not read."""
    books = {**BOOKS, (2025, 4): [_gone("A", 9_000, 100, "shares"), _r("B", 500, 100)]}
    done, db = _rederive(books)
    assert done["left"] == 1 and done["rewritten"] == 0 and db.writes == []

    async def _answer(sb, whale_id, date, tickers, *, log_ctx=""):
        return None if down else False
    monkeypatch.setattr(hw, "stored_13f_card_names", _answer)
    done, db = _rederive(books)
    if down:                                              # the card could not be read
        assert done["left"] == 1 and db.writes == []
        return
    assert done["rewritten"] == 1                         # it holds no trade in A
    group, = db.t["whale_trade_groups"]
    assert group["trade_count"] == 1 == len(db.t["whale_trades"])


def test_the_rebuild_leaves_a_split_quarter_whose_value_fmp_lost():
    """A split 2:1 and half sold: the same count, and no value to see the split by."""
    books = {**BOOKS, (2025, 4): [_gone("A", 9_000, 50, "value"), _r("B", 500, 90)],
             (2025, 3): [_r("A", 9_000, 100), _r("B", 500, 100)]}
    done, db = _rederive(books)
    assert done["left"] == 1 and db.writes == []
