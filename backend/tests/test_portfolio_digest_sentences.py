"""Weekly AI portfolio digest — the SENTENCES code writes and the model only picks
(`portfolio_digest_sentences`).

Pure: no network, no Supabase. Owner 2026-12-12: "Code writes, AI picks" and "All 5, fixed
wording". Covers every sentence form, every point x direction, the first summary, the
all-unchanged case, every driver kind, a sentence the advice scan refuses (dropped and logged,
never offered), ids, code's own fallback choice, and that every sentence passes the scan.
"""

from __future__ import annotations

import itertools
import logging

import pytest

from app.schemas.portfolio_digest import TREND_DOWN, TREND_SAME, TREND_UP, DigestRowResponse
from app.services import portfolio_digest_facts as f
from app.services import portfolio_digest_sentences as s
from app.services.portfolio_ai_compliance import scan_digest_fields

_KEYS = [k for k, _ in f.SNAPSHOT_AXES]
_HELD = ("NVDA", "AAPL", "MSFT", "INTC")


def _facts(changes, held=_HELD):
    """The two fields `build_catalogue` reads, plus the spans `build_facts` would give."""
    spans = list(held) + list(f.SNAPSHOT_LABELS.values()) + list(f.LEVEL_NAMES.values()) \
        + list(f.SECTION_TITLES.values()) + ["Caydex", "Snapshot", "Insiders", "Ownership"]
    return f.DigestFacts(
        week=None, today=None, holdings_count=len(held), held=tuple(held), spans=tuple(spans),
        sections={}, movers=(), changes=tuple(changes), baseline=None, stored=None,
        model_payload={}, complete=True)


def _ch(key, state, then=0, now=0, drivers=()):
    return f.AxisChange(key, state, now_level=now, then_level=then, drivers=tuple(drivers))


def _all_same():
    return [_ch(k, TREND_SAME, 3, 3) for k in _KEYS]


def _texts(changes, held=_HELD):
    return [x.text for x in s.build_catalogue(_facts(changes, held))]


def _scan_ok(text, held=_HELD):
    facts = _facts([], held)
    return not scan_digest_fields({"insight": text}, ("insight",), held=facts.held,
                                  facts_spans=facts.spans)


# ── every form passes the advice scan ────────────────────────────────────────────────────


def test_every_meaning_passes_the_scan_and_price_disclaims_fair_value():
    assert set(s.MEANINGS) == {(k, d) for k in _KEYS for d in (TREND_UP, TREND_DOWN)}
    for (key, _), text in s.MEANINGS.items():
        assert _scan_ok(text), text
        assert text.startswith("On average, the rated stocks now ")
        assert ("Price is not a fair-value estimate." in text) == (key == "price")


@pytest.mark.parametrize("text", [s.FIRST_SUMMARY_TEXT, s.NOTHING_CHANGED_TEXT, s.UNKNOWN_TEXT,
                                  s.NO_BASELINE_TEXT, s.NO_POINTS_TEXT])
def test_the_fixed_lines_pass_the_scan(text):
    assert _scan_ok(text)


def test_every_change_and_driver_form_for_every_point_and_level_passes_the_scan():
    seen = 0
    for key, (a, b) in itertools.product(_KEYS, itertools.permutations(range(1, 6), 2)):
        state = TREND_UP if b > a else TREND_DOWN
        label = f.SNAPSHOT_LABELS[key]
        texts = [s.change_text(_ch(key, state, a, b)),
                 s.change_text(_ch(key, f.STATE_NOT_RATED, a, 0)),
                 s.driver_text(label, f.Driver(f.DRIVER_RATING, "NVDA", a, b)),
                 s.driver_text(label, f.Driver(f.DRIVER_ADDED, "MSFT", 0, b)),
                 s.driver_text(label, f.Driver(f.DRIVER_REMOVED, "INTC", a, 0)),
                 s.driver_text(label, f.Driver(f.DRIVER_NOW_COUNTS, "AAPL", 0, b)),
                 s.driver_text(label, f.Driver(f.DRIVER_NO_LONGER_COUNTS, "AAPL", a, 0)),
                 s.driver_text(label, f.Driver(f.DRIVER_WEIGHT, "NVDA", a, b, larger=True)),
                 s.driver_text(label, f.Driver(f.DRIVER_WEIGHT, "NVDA", a, b, larger=False))]
        for text in texts:
            assert text and _scan_ok(text), text
            seen += 1
    assert seen == len(_KEYS) * 20 * 9


# ── the forms ────────────────────────────────────────────────────────────────────────────


def test_change_text():
    assert s.change_text(_ch("profitability", TREND_UP, 2, 3)) == \
        "The Profitability rating moved up from Soft to Moderate."
    assert s.change_text(_ch("health", TREND_DOWN, 4, 1)) == \
        "The Financial Health rating moved down from Solid to Low."
    assert s.change_text(_ch("growth", f.STATE_NOT_RATED, 2, 0)) == \
        "No holding is rated on Growth now; it was Soft in the last summary."
    for state in (TREND_SAME, f.STATE_FIRST, f.STATE_NO_EARLIER, f.STATE_UNKNOWN,
                  f.STATE_NO_BASELINE):
        assert s.change_text(_ch("growth", state, 3, 3)) is None
    assert s.change_text(_ch("growth", TREND_UP, 0, 3)) is None        # no level then
    assert s.change_text(_ch("growth", f.STATE_NOT_RATED, 0, 0)) is None


def test_driver_text():
    L = "Profitability"
    assert s.driver_text(L, f.Driver(f.DRIVER_RATING, "NVDA", 3, 4)) == \
        "NVDA's Profitability rating moved from Moderate to Solid."
    # Both speak of the amount, never of the list: a holding whose amount was typed in or cleared
    # was there all along (app check 2026-12-27: INTC, still listed, read "no longer in the portfolio").
    assert s.driver_text(L, f.Driver(f.DRIVER_ADDED, "MSFT", 0, 5)) == \
        "MSFT, which had no amount in the last summary, is rated High on Profitability."
    assert s.driver_text(L, f.Driver(f.DRIVER_REMOVED, "INTC", 1, 0)) == \
        "INTC no longer has an amount in this portfolio; it was rated Low on Profitability."
    assert s.driver_text(L, f.Driver(f.DRIVER_NOW_COUNTS, "AAPL", 0, 4)) == \
        "AAPL now counts on Profitability, rated Solid."
    assert s.driver_text(L, f.Driver(f.DRIVER_NO_LONGER_COUNTS, "AAPL", 2, 0)) == \
        "AAPL no longer counts on Profitability; it was rated Soft."
    assert s.driver_text(L, f.Driver(f.DRIVER_WEIGHT, "NVDA", 4, 4, larger=True)) == \
        "NVDA now makes up a larger share of the largest holdings' value; it is rated Solid on Profitability."
    assert "smaller share" in s.driver_text(L, f.Driver(f.DRIVER_WEIGHT, "NVDA", 4, 4, larger=False))
    # A driver missing the level it would state is never written.
    assert s.driver_text(L, f.Driver(f.DRIVER_RATING, "NVDA", 0, 4)) is None
    assert s.driver_text(L, f.Driver(f.DRIVER_ADDED, "MSFT", 0, 0)) is None
    assert s.driver_text(L, f.Driver(f.DRIVER_REMOVED, "INTC", 0, 0)) is None
    assert s.driver_text(L, f.Driver(f.DRIVER_WEIGHT, "NVDA", 4, 4, larger=None)) is None
    assert s.driver_text(L, f.Driver("other", "NVDA", 3, 4)) is None


def test_join_names():
    assert s.join_names([]) == "" and s.join_names(["A"]) == "A"
    assert s.join_names(["A", "B"]) == "A and B"
    assert s.join_names(["A", "", "B", "C"]) == "A, B and C"


# ── the catalogue ────────────────────────────────────────────────────────────────────────


def test_a_moved_point_gives_change_same_drivers_and_meaning_in_order_with_ids():
    changes = _all_same()
    changes[0] = _ch("profitability", TREND_UP, 3, 4, [f.Driver(f.DRIVER_RATING, "NVDA", 3, 4),
                                                       f.Driver(f.DRIVER_ADDED, "MSFT", 0, 5)])
    cat = s.build_catalogue(_facts(changes))
    assert [(x.id, x.kind, x.axis) for x in cat] == [
        ("S1", s.KIND_CHANGE, "profitability"),
        ("S2", s.KIND_SAME, None),
        ("S3", s.KIND_DRIVER, "profitability"),
        ("S4", s.KIND_DRIVER, "profitability"),
        ("S5", s.KIND_MEANING, "profitability"),
    ]
    assert cat[1].text == "The Growth, Price, Financial Health and Insiders & Ownership ratings stayed at the same level."
    assert cat[4].text == s.MEANINGS[("profitability", TREND_UP)]
    assert s.needs_choice(cat)
    assert s.default_pick(cat) == ["S1", "S3", "S5"]
    assert s.picks_to_text(cat, ["S5", "S1"]) == f"{cat[4].text} {cat[0].text}"
    assert s.picks_to_text(cat, ["S9"]) == ""


def test_drivers_are_capped_per_point():
    drivers = [f.Driver(f.DRIVER_RATING, t, 3, 4) for t in ("NVDA", "AAPL", "MSFT")]
    changes = _all_same()
    changes[1] = _ch("growth", TREND_UP, 3, 4, drivers)
    kinds = [x.kind for x in s.build_catalogue(_facts(changes))]
    assert kinds.count(s.KIND_DRIVER) == f.DRIVERS_PER_AXIS


def test_nothing_changed_is_said_only_when_all_five_were_compared():
    cat = s.build_catalogue(_facts(_all_same()))
    assert [x.text for x in cat] == [s.NOTHING_CHANGED_TEXT]
    assert not s.needs_choice(cat) and s.default_pick(cat) == ["S1"]
    four = _all_same()
    four[2] = _ch("price", f.STATE_UNKNOWN)
    assert _texts(four) == [
        "The Profitability, Growth, Financial Health and Insiders & Ownership ratings stayed at the same level.",
        s.UNKNOWN_TEXT]


def test_the_first_summary():
    cat = s.build_catalogue(_facts([_ch(k, f.STATE_FIRST, 0, 3) for k in _KEYS]))
    assert [x.text for x in cat] == [s.FIRST_SUMMARY_TEXT]
    assert not s.needs_choice(cat) and s.default_pick(cat) == ["S1"]


def test_a_failed_last_summary_read_is_said_never_the_first_summary():
    cat = s.build_catalogue(_facts([_ch(k, f.STATE_NO_BASELINE, 0, 3) for k in _KEYS]))
    assert [x.text for x in cat] == [s.NO_BASELINE_TEXT]
    assert s.default_pick(cat) == ["S1"]


def test_a_point_no_longer_rated_is_a_change_but_has_no_meaning():
    changes = _all_same()
    changes[3] = _ch("health", f.STATE_NOT_RATED, 4, 0)
    cat = s.build_catalogue(_facts(changes))
    assert [x.kind for x in cat] == [s.KIND_CHANGE, s.KIND_SAME]
    assert cat[0].text == "No holding is rated on Financial Health now; it was Solid in the last summary."


def test_two_moved_points_offer_both_and_default_picks_the_first():
    changes = _all_same()
    changes[0] = _ch("profitability", TREND_DOWN, 4, 3, [f.Driver(f.DRIVER_RATING, "NVDA", 4, 3)])
    changes[4] = _ch("ownership", TREND_UP, 2, 3, [f.Driver(f.DRIVER_RATING, "AAPL", 2, 3)])
    cat = s.build_catalogue(_facts(changes))
    assert [(x.kind, x.axis) for x in cat] == [
        (s.KIND_CHANGE, "profitability"), (s.KIND_CHANGE, "ownership"), (s.KIND_SAME, None),
        (s.KIND_DRIVER, "profitability"), (s.KIND_DRIVER, "ownership"),
        (s.KIND_MEANING, "profitability"), (s.KIND_MEANING, "ownership")]
    picked = [x for x in cat if x.id in s.default_pick(cat)]
    assert {x.axis for x in picked} == {"profitability"} and len(picked) == 3


def test_a_sentence_the_scan_refuses_is_dropped_and_logged_and_ids_stay_dense(caplog):
    changes = _all_same()
    changes[0] = _ch("profitability", TREND_UP, 3, 4, [f.Driver(f.DRIVER_RATING, "ZZZZ", 3, 4)])
    with caplog.at_level(logging.ERROR):
        cat = s.build_catalogue(_facts(changes), ctx="portfolio=p1")
    assert "SENTENCE_REFUSED" in caplog.text and "portfolio=p1" in caplog.text
    assert all("ZZZZ" not in x.text for x in cat)
    assert [x.id for x in cat] == [f"S{i}" for i in range(1, len(cat) + 1)]
    assert [x.kind for x in cat] == [s.KIND_CHANGE, s.KIND_SAME, s.KIND_MEANING]


def test_no_changes_is_an_empty_catalogue():
    cat = s.build_catalogue(_facts([]))
    assert cat == () and s.default_pick(cat) == [] and not s.needs_choice(cat)
    assert s.catalogue_payload(cat) == []


def test_the_payload_is_ids_and_texts_only():
    cat = s.build_catalogue(_facts(_all_same()))
    assert s.catalogue_payload(cat) == [{"id": "S1", "text": s.NOTHING_CHANGED_TEXT}]
    assert s.by_id(cat)["S1"].kind == s.KIND_SAME


def test_the_sentences_never_say_buy_sell_or_should():
    import re
    from pathlib import Path

    src = Path(s.__file__).read_text()
    strings = re.findall(r'"([^"\n]*)"', src)
    for text in strings:
        assert not re.search(r"\b(buy|sell|should|recommend|consider)\b", text, re.I), text



# ── 2026-12-12 review ────────────────────────────────────────────────────────────────────


def test_an_earlier_summary_without_points_has_its_own_line():
    cat = s.build_catalogue(_facts([_ch(k, f.STATE_NO_POINTS, 0, 3) for k in _KEYS]))
    assert [(x.kind, x.text) for x in cat] == [(s.KIND_NO_POINTS, s.NO_POINTS_TEXT)]
    assert s.FIRST_SUMMARY_TEXT not in s.NO_POINTS_TEXT


@pytest.mark.parametrize("state, text", [(f.STATE_FIRST, s.FIRST_SUMMARY_TEXT),
                                         (f.STATE_NO_POINTS, s.NO_POINTS_TEXT)])
def test_the_line_saying_why_nothing_is_compared_always_leads(state, text):
    """The model may leave it out; the rows then show bare levels with nothing saying why."""
    changes = [_ch(k, state, 0, 3) for k in _KEYS[:4]] + [_ch(_KEYS[4], f.STATE_UNKNOWN)]
    cat = s.build_catalogue(_facts(changes))
    unknown = next(x.id for x in cat if x.kind == s.KIND_UNKNOWN)
    required = next(x.id for x in cat if x.text == text)
    assert s.with_required(cat, [unknown]) == [required, unknown]
    assert s.with_required(cat, [required, unknown]) == [required, unknown]   # once
    assert s.with_required(cat, []) == [required]


def test_with_required_adds_nothing_when_points_are_compared():
    cat = s.build_catalogue(_facts([_ch("growth", TREND_UP, 2, 3)] + [
        _ch(k, TREND_SAME, 3, 3) for k in _KEYS if k != "growth"]))
    picks = [x.id for x in cat][:2]
    assert s.with_required(cat, picks) == picks


def test_with_required_never_passes_max_picks():
    cat = s.build_catalogue(_facts([_ch(k, f.STATE_FIRST, 0, 3) for k in _KEYS]))
    ids = ["S9", "S8", "S7", "S6"]
    assert len(s.with_required(cat, ids)) == s.MAX_PICKS


def test_default_pick_leads_with_a_moved_point_not_one_no_longer_rated():
    """A point with no rating now has neither driver nor meaning: code's own choice explains
    a point that MOVED first."""
    changes = [_ch("profitability", f.STATE_NOT_RATED, 3, 0),
               _ch("growth", TREND_UP, 2, 3, [f.Driver(f.DRIVER_RATING, "NVDA", 2, 4)])] + [
        _ch(k, TREND_SAME, 3, 3) for k in _KEYS if k not in ("profitability", "growth")]
    cat = s.build_catalogue(_facts(changes))
    picked = [next(x for x in cat if x.id == i) for i in s.default_pick(cat)]
    assert picked[0].axis == "growth" and picked[0].kind == s.KIND_CHANGE
    assert [x.kind for x in picked] == [s.KIND_CHANGE, s.KIND_DRIVER, s.KIND_MEANING]


def test_the_meanings_say_what_each_rating_measures():
    up = s.MEANINGS[("ownership", TREND_UP)]
    assert "how much insiders and institutions own" in up and "past year" not in up
    assert "against their sectors" not in s.MEANINGS[("health", TREND_UP)]


# ── the AI Insight never repeats a row (owner 2026-12-18: the changed ratings are their own rows) ──


def _row(key, state, then, now):
    return f._snapshot_row(_ch(key, state, then, now))


def test_every_moved_sentence_becomes_what_the_move_says():
    """Every point and pair of levels through the writer AND the reader of that sentence."""
    seen = 0
    for key, (a, b) in itertools.product(_KEYS, itertools.permutations(range(1, 6), 2)):
        state = TREND_UP if b > a else TREND_DOWN
        text = s.change_text(_ch(key, state, a, b))
        assert s.without_row_repeats(text, [_row(key, state, a, b)]) == s.MEANINGS[(key, state)]
        seen += 1
    assert seen == len(_KEYS) * 20


def test_a_meaning_already_picked_is_not_said_twice():
    moved, meaning = s.change_text(_ch("growth", TREND_UP, 3, 4)), s.MEANINGS[("growth", TREND_UP)]
    driver = "NVDA's Growth rating moved from Moderate to Solid."
    rows = [_row("growth", TREND_UP, 3, 4)]
    assert s.without_row_repeats(f"{moved} {driver} {meaning}", rows) == f"{driver} {meaning}"
    assert s.without_row_repeats(f"{moved} {driver}", rows) == f"{meaning} {driver}"
    assert s.without_row_repeats(f"{moved} {moved}", rows) == meaning


def test_three_moved_points_keep_one_line_each():
    moves = [("profitability", TREND_UP, 3, 4), ("price", TREND_DOWN, 4, 3), ("ownership", TREND_UP, 2, 3)]
    text = " ".join(s.change_text(_ch(*m)) for m in moves)
    assert s.without_row_repeats(text, [_row(*m) for m in moves]) == " ".join(
        s.MEANINGS[(k, t)] for k, t, _, _ in moves)


def test_a_sentence_its_rows_do_not_show_stays():
    text = s.change_text(_ch("growth", TREND_UP, 3, 4))
    for rows in ([], [_row("growth", TREND_SAME, 4, 4)], [_row("growth", TREND_DOWN, 4, 3)],
                 [_row("price", TREND_UP, 3, 4)],
                 [DigestRowResponse(label="Growth", value="Solid", trend=None)]):
        assert s.without_row_repeats(text, rows) == text
    gone = s.change_text(_ch("growth", f.STATE_NOT_RATED, 2, 0))
    assert s.without_row_repeats(gone, [_row("growth", f.STATE_NOT_RATED, 2, 0)]) == gone


def test_every_other_sentence_passes_through():
    changes = [_ch("growth", TREND_UP, 2, 3, [
                   f.Driver(f.DRIVER_RATING, "NVDA", 2, 4), f.Driver(f.DRIVER_ADDED, "MSFT", 0, 4)]),
               _ch("price", f.STATE_UNKNOWN), _ch("health", f.STATE_FIRST, 0, 3)] + [
        _ch(k, TREND_SAME, 3, 3) for k in ("profitability", "ownership")]
    rows = [f._snapshot_row(c) for c in changes]
    for x in s.build_catalogue(_facts(changes)):
        got = s.without_row_repeats(x.text, rows)
        assert got == (s.MEANINGS[("growth", TREND_UP)] if x.kind == s.KIND_CHANGE else x.text)
    assert s.without_row_repeats("", rows) == ""
