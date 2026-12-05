"""
`app/services/marketing/selection.py` — cadence, rotation and template choice (§12.5).

Written independently of the module, adversarially. The properties pinned here are the ones a
public brand feed depends on, each checked against a brute-force oracle or over long ranges:

* **The posting-day ordinal** equals a brute-force count of posting days from `EPOCH`, across
  week boundaries, a leap day, dates before the epoch, the non-leap year 2100 and the extremes
  of `datetime.date` — and consecutive posting days are numbered consecutively, so rest days do
  not burn picks.
* **Rotation**: every item once per cycle (no repeat inside a cycle of `len(pool)` posting days);
  any `2n - 1` consecutive posting days cover the whole pool; and with the caller feeding
  `recent` back (the production loop), ANY `n` consecutive posts are all different.
* **`recent`**: a recent item is never chosen while an unrecent one exists; an all-recent pool
  still gets an item; stale refs are harmless.
* **Templates**: a Journey item never gets `case_story`; every eligible template appears within
  a bounded number of posting days; the item and template rotations are independent (a shared
  salt would pin each item to one template forever — shown by flipping the salt).
* **Determinism**: same inputs, same output, whatever the pool order or duplicates.
* **Template wording** (2026-10-05, shorter videos): every template opens on the hook; none asks
  for a fourth "opening card" or for "things to understand" (the primer of the 09-26 study-verb
  hooks); the counted templates forbid a count, the question-shaped ones a yes/no hook; only a
  money_moves-only template tells the hook to name the company; and rewriting a template's TEXT
  (or reordering the list) can never move the public schedule — only the set of ids can.
"""

from __future__ import annotations

import dataclasses
import re
from datetime import date, timedelta
from typing import Dict, List, Optional, Sequence

import pytest

from app.services.marketing import content_pool
from app.services.marketing import selection as sel
from app.services.marketing.selection import (
    EPOCH,
    POST_WEEKDAYS,
    RECENT_WINDOW,
    TEMPLATES,
    Selection,
    choose,
    choose_item,
    choose_template,
    is_posting_day,
    posting_ordinal,
)


@pytest.fixture(autouse=True)
def _declared_post_weekdays(monkeypatch):
    """Batch 3: the posting days are the web setting MARKETING_POST_WEEKDAYS, read at CALL time — pin it to its
    declared default (Mon/Tue/Thu/Sat, pinned in the Batch 3 contract section below), so a developer's .env can
    never move a golden pick. A test that wants another cadence sets its own. The spotlight lane (2026-11-15) is
    pinned OFF the same way — its declared default — so `news_recent_limit` and every main-lane golden stay
    today's; a spotlight test turns it on itself."""
    monkeypatch.setattr(sel.settings, "MARKETING_POST_WEEKDAYS", "mon,tue,thu,sat")
    monkeypatch.setattr(sel.settings, "MARKETING_SPOTLIGHT_ENABLED", False)


def _pool(n: int, kind: str = "journey") -> List[str]:
    return [f"{kind}:item{i:03d}" for i in range(n)]


def _brute_ordinal(d: date) -> int:
    """Posting days in [EPOCH, d) — or minus the posting days in [d, EPOCH) before the epoch."""
    if d >= EPOCH:
        return sum(1 for i in range((d - EPOCH).days) if (EPOCH + timedelta(i)).weekday() in POST_WEEKDAYS)
    return -sum(1 for i in range((EPOCH - d).days) if (d + timedelta(i)).weekday() in POST_WEEKDAYS)


def _posting_days(start: date, count: int) -> List[date]:
    out, d = [], start
    while len(out) < count:
        if is_posting_day(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def _eligible_ids(kind: str) -> List[str]:
    """The templates the rotation can pick for `kind`: eligible and not retired (2026-12-05)."""
    return [t.id for t in TEMPLATES if kind in t.kinds and t.id not in sel.RETIRED_TEMPLATE_IDS]


# ── constants ─────────────────────────────────────────────────────────────────


def test_cadence_constants():
    assert POST_WEEKDAYS == (0, 1, 3, 5)
    assert len(set(POST_WEEKDAYS)) == len(POST_WEEKDAYS) and all(0 <= w <= 6 for w in POST_WEEKDAYS)
    assert EPOCH.weekday() == 0, "posting_ordinal's divmod assumes EPOCH is a Monday"
    assert sel.ITEM_SALT != sel.TEMPLATE_SALT
    assert {t.id for t in TEMPLATES} == {
        "myth_vs_fact", "three_takeaways", "case_story", "question_hook", "checklist"}
    assert set(sel.TEMPLATES_BY_ID) == {t.id for t in TEMPLATES}
    for t in TEMPLATES:
        assert t.kinds and t.kinds <= {"money_moves", "journey"}, t
        assert t.instructions.strip() and t.name.strip()
    assert sel.TEMPLATES_BY_ID["case_story"].kinds == frozenset({"money_moves"})
    # Every kind has at least two templates, or "rotation" would be a constant.
    for kind in ("money_moves", "journey"):
        assert len(_eligible_ids(kind)) >= 2


# ── template wording: every template opens on the hook (2026-10-05) ───────────


def test_every_template_opens_on_the_hook():
    """The hook is the first line a viewer hears, so the opener is the first thing each template
    asks for. "Opening card" asked for a fourth card against the prompt's exactly three; "things
    to understand" primed 5 of the 6 study-verb hooks ("Understand…") of the 2026-09-26 run."""
    for t in sel.TEMPLATES:
        assert t.instructions.startswith("Open"), (t.id, t.instructions[:40])
        low = t.instructions.lower()
        assert "opening card" not in low, t.id
        assert "to understand" not in low, t.id


@pytest.mark.parametrize("template_id", ["three_takeaways", "checklist"])
def test_the_counted_templates_forbid_a_count_in_the_hook(template_id):
    """"Three lessons from…" / "5 things to check" summarises instead of opening on a tension, and
    a number in the hook breaks the prompt's rule 5. These two are the templates built on a count."""
    low = sel.TEMPLATES_BY_ID[template_id].instructions.lower()
    assert re.search(r"\bnever\b.{0,80}?\bcount\b", low), low


@pytest.mark.parametrize("template_id", ["question_hook", "myth_vs_fact"])
def test_the_question_shaped_openers_rule_out_a_yes_no_hook(template_id):
    """The hook asks how, why or what; a yes/no myth question belongs in the script, never the hook."""
    low = sel.TEMPLATES_BY_ID[template_id].instructions.lower()
    assert re.search(r"\bnever (?:as )?a yes/no question\b", low), low


def test_only_a_case_study_template_tells_the_hook_to_name_the_company():
    """An investing lesson's hook names no company (the writer prompt's HOOK AND TITLES), so a
    template whose opener names the company must never be eligible for a Journey lesson."""
    naming = {t.id for t in sel.TEMPLATES if "naming the company" in t.instructions.lower()}
    assert naming == {"case_story"}, naming
    for tid in naming:
        assert sel.TEMPLATES_BY_ID[tid].kinds == frozenset({"money_moves"}), tid


def test_three_takeaways_matches_the_prompts_card_and_line_asks():
    """Three lessons, one per card, two script lines each: the writer prompt's exactly-3-cards and
    6-line ask. It used to add "an opening card" — four cards against the prompt's three."""
    from app.services.marketing import writer_prompts as wp

    low = sel.TEMPLATES_BY_ID["three_takeaways"].instructions.lower()
    assert "exactly three lessons" in low and "one lesson each" in low, low
    assert "two script lines each" in low, low
    assert (wp._ASK_CARD_COUNT, wp._LINES_PER_CARD) == (3, 2)


# ── posting ordinal ───────────────────────────────────────────────────────────


def test_posting_ordinal_matches_brute_force_over_six_years_around_the_epoch():
    """Every day from 2024 to 2030: before and after the epoch, every week boundary, the 2028
    leap day. Incremental oracle (one pass), independent of the module's divmod arithmetic."""
    start, end = date(2024, 1, 1), date(2030, 12, 31)
    expected = _brute_ordinal(start)
    d = start
    while d <= end:
        assert posting_ordinal(d) == expected, d
        if d.weekday() in POST_WEEKDAYS:
            expected += 1
        d += timedelta(days=1)


@pytest.mark.parametrize("d", [
    EPOCH, EPOCH - timedelta(days=1), EPOCH - timedelta(days=2), EPOCH + timedelta(days=6),
    EPOCH + timedelta(days=7), date(2028, 2, 28), date(2028, 2, 29), date(2028, 3, 1),
    date(2000, 2, 29), date(1999, 12, 31), date(1970, 1, 1), date(2100, 2, 28),
    date(2100, 3, 1), date(2100, 12, 31),
])
def test_posting_ordinal_spot_dates(d):
    assert posting_ordinal(d) == _brute_ordinal(d)


def test_known_ordinals_around_the_epoch():
    # Mon 9/21 = 0, Tue = 1, Wed (rest) = 2, Thu = 2, Fri (rest) = 3, Sat = 3, Sun (rest) = 4.
    got = [posting_ordinal(EPOCH + timedelta(days=i)) for i in range(8)]
    assert got == [0, 1, 2, 2, 3, 3, 4, 4]
    # The day before the epoch is a Sunday (rest): nothing lies in [Sun, Mon) → 0; Sat → -1.
    assert posting_ordinal(EPOCH - timedelta(days=1)) == 0
    assert posting_ordinal(EPOCH - timedelta(days=2)) == -1


def test_leap_day_and_2100_are_ordinary_days():
    # 2028-02-29 is a Tuesday — a posting day that exists; the next day continues the count.
    feb29 = date(2028, 2, 29)
    assert is_posting_day(feb29)
    assert posting_ordinal(date(2028, 3, 1)) == posting_ordinal(feb29) + 1
    assert posting_ordinal(feb29) == posting_ordinal(date(2028, 2, 28)) + 1  # Mon Feb 28 posts
    # 2100 is not a leap year: Sun Feb 28 → Mon Mar 1, no posting day in between.
    assert date(2100, 2, 28) + timedelta(days=1) == date(2100, 3, 1)
    assert posting_ordinal(date(2100, 3, 1)) == posting_ordinal(date(2100, 2, 28))


def test_every_week_has_exactly_four_posting_days_and_the_ordinal_advances_by_four():
    for d in (date(1, 1, 8), date(1970, 1, 5), EPOCH - timedelta(days=700), EPOCH,
              date(2100, 6, 1), date.max - timedelta(days=8)):
        week = [d + timedelta(days=i) for i in range(7)]
        assert sum(is_posting_day(x) for x in week) == 4
        assert posting_ordinal(d + timedelta(days=7)) - posting_ordinal(d) == 4


def test_consecutive_posting_days_have_consecutive_ordinals():
    """Rest days do not consume picks: posting day N+1 is ordinal(N) + 1, across the epoch."""
    days = _posting_days(EPOCH - timedelta(days=400), 700)
    ords = [posting_ordinal(d) for d in days]
    assert ords == list(range(ords[0], ords[0] + len(ords)))
    assert 0 in ords and ords[0] < 0


def test_extreme_dates_never_raise():
    for d in (date.min, date.min + timedelta(days=1), date.max, date.max - timedelta(days=1),
              date(2100, 1, 4)):
        s = choose(_pool(7), d)
        assert isinstance(s, Selection)
        if is_posting_day(d):
            assert s.source_ref in _pool(7) and s.template_id in _eligible_ids("journey")


# ── rest days ─────────────────────────────────────────────────────────────────


def test_rest_days_select_nothing_and_posting_days_select_something():
    pool = _pool(9) + _pool(6, "money_moves")
    for i in range(-30, 120):
        d = EPOCH + timedelta(days=i)
        s = choose(pool, d)
        if d.weekday() in POST_WEEKDAYS:
            assert not s.rest_day and s.source_ref in pool and s.template_id
            assert s.posting_ordinal == posting_ordinal(d)
        else:
            assert s == Selection(rest_day=True), (d, s)


def test_rest_days_do_not_burn_picks():
    """The Nth posting day gets the pick for ordinal N, whatever calendar gap precedes it."""
    pool = _pool(11)
    for d in _posting_days(EPOCH - timedelta(days=60), 120):
        assert choose(pool, d).source_ref == choose_item(pool, posting_ordinal(d))


# ── rotation over the pool ────────────────────────────────────────────────────


def _rotation(pool: Sequence[str], ordinals: range) -> Dict[int, str]:
    return {o: choose_item(pool, o) for o in ordinals}


@pytest.mark.parametrize("n", [4, 5, 7, 12, 36])
def test_no_item_repeats_within_a_cycle_of_len_pool_posting_days(n):
    """Posting ordinals map one-to-one onto rotation days (`EPOCH.toordinal() + ordinal`), and
    `pick_for_day` walks the pool in aligned cycles of `n` days. Over 2n+ posting days on each
    side of the epoch, every complete cycle is a permutation of the pool."""
    pool = _pool(n)
    picks = _rotation(pool, range(-3 * n, 3 * n))
    cycles: Dict[int, List[str]] = {}
    for o, key in picks.items():
        cycles.setdefault((EPOCH.toordinal() + o) // n, []).append(key)
    full = [c for c in cycles.values() if len(c) == n]
    assert len(full) >= 4
    for c in full:
        assert sorted(c) == sorted(pool), c


@pytest.mark.parametrize("n", [2, 3, 4, 5, 9, 35])
def test_any_2n_minus_1_consecutive_posting_days_cover_the_pool_and_no_back_to_back(n):
    pool = _pool(n)
    picks = [choose_item(pool, o) for o in range(-4 * n, 6 * n)]
    for i in range(len(picks) - 1):
        assert picks[i] != picks[i + 1], (i, picks[i])
    if n >= 4:  # below 4 the walk is the modular window, which covers in n consecutive days
        for i in range(len(picks) - (2 * n - 1) + 1):
            assert set(picks[i:i + 2 * n - 1]) == set(pool), i


def test_the_real_eligible_pool_rotates_through_every_item():
    pool = content_pool.eligible_keys()
    assert len(pool) >= 25
    n = len(pool)
    seen = [choose(pool, d).source_ref for d in _posting_days(EPOCH, 2 * n)]
    assert set(seen) == set(pool)


def _simulate(pool: Sequence[str], start: date, count: int) -> List[str]:
    """The production loop: each run passes the previous source_refs, MOST RECENT FIRST."""
    history: List[str] = []
    for d in _posting_days(start, count):
        s = choose(pool, d, recent=list(reversed(history)))
        assert s.source_ref is not None
        history.append(s.source_ref)
    return history


@pytest.mark.parametrize("n", [2, 3, 4, 7, 35, 61])
def test_with_recent_fed_back_any_n_consecutive_posts_are_all_different(n):
    pool = _pool(n)
    history = _simulate(pool, EPOCH - timedelta(days=30), 4 * n)
    for i in range(len(history) - n + 1):
        window = history[i:i + n]
        assert len(set(window)) == n, (i, window)


def test_recent_window_is_capped_for_large_pools():
    """Above RECENT_WINDOW + 1 items only the last RECENT_WINDOW picks are avoided — still no
    repeat inside any RECENT_WINDOW + 1 consecutive posts."""
    n = RECENT_WINDOW + 5
    history = _simulate(_pool(n), EPOCH, 3 * n)
    w = RECENT_WINDOW + 1
    for i in range(len(history) - w + 1):
        assert len(set(history[i:i + w])) == w, i


# ── recent-skip ───────────────────────────────────────────────────────────────


def test_a_recent_item_is_never_chosen_while_an_unrecent_one_exists():
    pool = _pool(8)
    for d in _posting_days(EPOCH - timedelta(days=20), 40):
        o = posting_ordinal(d)
        plain = choose_item(pool, o)
        # The rotation's own pick is recent → something else, and not recent either.
        s = choose(pool, d, recent=[plain])
        assert s.source_ref != plain and s.source_ref in pool
        # Exactly one unrecent item → that item, whichever it is.
        for keep in pool:
            recent = [k for k in pool if k != keep]          # n - 1 entries = the full window
            assert choose(pool, d, recent=recent).source_ref == keep, (d, keep)
            assert choose_item(pool, o, recent) == keep


def test_an_all_recent_pool_still_returns_an_item():
    pool = _pool(3)
    d = EPOCH
    # choose_item with EVERY item recent returns the rotation's own pick.
    assert choose_item(pool, 0, recent=pool) == choose_item(pool, 0)
    # choose() honours only the last n-1 refs, so the least recent of the three is picked.
    assert choose(pool, d, recent=["journey:item000", "journey:item001", "journey:item002"]).source_ref \
        == "journey:item002"
    # A one-item pool has a zero-length window: the item is chosen even though it is recent.
    assert choose(["journey:only"], d, recent=["journey:only"]).source_ref == "journey:only"


def test_stale_and_duplicate_recent_refs_are_harmless():
    pool = _pool(6)
    d = EPOCH + timedelta(days=1)
    base = choose(pool, d)
    assert choose(pool, d, recent=["money_moves:deleted", "journey:gone"]) == base
    s = choose(pool, d, recent=[base.source_ref] * 50)
    assert s.source_ref != base.source_ref
    assert choose(pool, d, recent=iter([base.source_ref])) == s  # any iterable


def test_an_empty_pool_selects_nothing_but_is_still_a_posting_day():
    for d in _posting_days(EPOCH, 4):
        s = choose([], d, recent=["journey:x"])
        assert s == Selection(rest_day=False, source_ref=None, template_id=None,
                              posting_ordinal=posting_ordinal(d))
    assert choose([], EPOCH + timedelta(days=2)) == Selection(rest_day=True)
    assert choose_item([], 0) is None and choose_item([], 5, ["x"]) is None


# ── templates ─────────────────────────────────────────────────────────────────


def test_a_journey_item_never_gets_case_story():
    for o in range(-500, 500):
        t = choose_template("journey", o)
        assert t != "case_story" and t in _eligible_ids("journey"), o
    pool = _pool(9, "journey")
    for d in _posting_days(EPOCH - timedelta(days=100), 300):
        assert choose(pool, d).template_id != "case_story"


def test_money_moves_items_do_get_case_story_sometimes():
    got = {choose_template("money_moves", o) for o in range(0, 50)}
    assert "case_story" in got


def test_the_template_matches_the_chosen_items_kind_in_a_mixed_pool():
    pool = _pool(7, "journey") + _pool(7, "money_moves")
    for d in _posting_days(EPOCH, 200):
        s = choose(pool, d)
        kind = s.source_ref.split(":", 1)[0]
        assert kind in sel.TEMPLATES_BY_ID[s.template_id].kinds, s


@pytest.mark.parametrize("kind", ["money_moves", "journey"])
def test_every_eligible_template_appears_within_a_bounded_number_of_posting_days(kind):
    ids = _eligible_ids(kind)
    bound = 2 * len(ids) - 1
    for start in range(-200, 400):
        window = {choose_template(kind, o) for o in range(start, start + bound)}
        assert window == set(ids), (kind, start, window)


def test_unknown_kind_has_no_template_rather_than_a_wrong_one():
    """A pool key with an unrecognised kind prefix has no eligible template; the module raises
    IndexError there. Pinned so a future kind is added deliberately, not by accident."""
    with pytest.raises(IndexError):
        choose_template("podcast", 0)


def _pairings(pool: Sequence[str], count: int) -> Dict[str, set]:
    out: Dict[str, set] = {}
    for d in _posting_days(EPOCH, count):
        s = choose(pool, d)
        out.setdefault(s.source_ref, set()).add(s.template_id)
    return out


def test_item_and_template_rotations_are_independent(monkeypatch):
    """Four Money Moves items against the three active templates (2026-12-05): each item meets every template over
    the cycles. The twin that proves this can fail: a pool as long as the template rotation (three items) pins each
    item to one template for good — equal-length rotations lock whatever the salts (the old five-and-five setup
    relied on the shared salt for that)."""
    assert len(_eligible_ids("money_moves")) == 3
    pairs = _pairings(_pool(4, "money_moves"), 200)
    assert len(pairs) == 4 and all(len(ts) == 3 for ts in pairs.values()), pairs
    locked = _pairings(_pool(3, "money_moves"), 200)
    assert all(len(ts) == 1 for ts in locked.values()), locked


# ── determinism ───────────────────────────────────────────────────────────────


def test_selection_is_a_pure_function_of_the_set_of_inputs():
    pool = _pool(12) + _pool(5, "money_moves")
    shuffled = list(reversed(pool)) + pool[:4]        # other order + duplicates
    for d in _posting_days(EPOCH - timedelta(days=10), 30):
        a = choose(pool, d, recent=pool[:3])
        assert a == choose(pool, d, recent=pool[:3])
        assert a == choose(shuffled, d, recent=list(pool[:3]))
        assert a == choose(tuple(pool), d, recent=tuple(pool[:3]))


#: Golden picks. Changing EPOCH, POST_WEEKDAYS, a salt or the template list reshuffles the
#: public schedule for every future day — update these only when that is the intent. 2026-12-05: re-pinned on
#: purpose when checklist and question_hook were retired (RETIRED_TEMPLATE_IDS, owner decision).
_GOLDEN_POOL = [f"journey:item{i:02d}" for i in range(10)] + [f"money_moves:case{i:02d}" for i in range(5)]
_GOLDEN = {
    date(2026, 9, 21): ("journey:item09", "myth_vs_fact", 0),
    date(2026, 9, 22): ("money_moves:case01", "myth_vs_fact", 1),
    date(2026, 9, 24): ("journey:item02", "myth_vs_fact", 2),
    date(2026, 9, 26): ("journey:item06", "three_takeaways", 3),
    date(2027, 1, 4): ("money_moves:case04", "three_takeaways", 60),
    date(2025, 12, 29): ("journey:item06", "myth_vs_fact", -152),
}


@pytest.mark.parametrize("d", sorted(_GOLDEN))
def test_golden_schedule(d):
    ref, template, ordinal = _GOLDEN[d]
    assert choose(_GOLDEN_POOL, d) == Selection(False, ref, template, ordinal)


def test_template_wording_and_order_never_move_the_schedule(monkeypatch):
    """Rewriting a template's TEXT (2026-10-05: every opener) must not reshuffle the public
    schedule: only the SET of template ids per kind feeds the rotation (`pick_for_day` sorts its
    pool). Proved with every name and instruction blanked and the list reversed — and, so this
    can fail, by dropping one id, which does move it."""
    days = _posting_days(EPOCH - timedelta(days=200), 400)
    before = [choose(_GOLDEN_POOL, d) for d in days]
    blank = tuple(dataclasses.replace(t, name="x", instructions="x") for t in reversed(TEMPLATES))
    monkeypatch.setattr(sel, "TEMPLATES", blank)
    assert [choose(_GOLDEN_POOL, d) for d in days] == before
    for d, (ref, template, ordinal) in _GOLDEN.items():
        assert choose(_GOLDEN_POOL, d) == Selection(False, ref, template, ordinal), d
    monkeypatch.setattr(sel, "TEMPLATES", tuple(t for t in blank if t.id != "three_takeaways"))
    assert [choose(_GOLDEN_POOL, d) for d in days] != before


def test_choose_never_returns_an_item_outside_the_pool():
    pool = _pool(5) + _pool(3, "money_moves")
    outsiders = ["journey:zzz", "money_moves:zzz"]
    for d in _posting_days(EPOCH, 60):
        s: Optional[str] = choose(pool, d, recent=outsiders + pool[:2]).source_ref
        assert s in pool


# ══ Drop 2 ("Company Weekly"): the class registry and the weekly series calendar ══════════════

from app.schemas import marketing as mschemas  # noqa: E402
from app.services.trillion_club import rules as tc_rules  # noqa: E402

#: APPEND-ONLY. Every template id a `marketing_scripts` row may hold, with the class it decides.
#: A stored row keeps its template_id for good, so an id that stops resolving (renamed, removed,
#: re-classed) turns an accepted day into a post with no gate. Add rows; never edit or drop one.
KNOWN_TEMPLATE_IDS = {
    "myth_vs_fact": "A", "three_takeaways": "A", "case_story": "A", "question_hook": "A", "checklist": "A",
    "ceo_buys": "C", "insider_buys": "C", "thirteen_f": "C", "congress_count": "C",
    "company_stakes": "F", "earnings": "F", "money_map": "F", "theme_explainer": "F",
    # 2026-11-15: the spotlight lane's single-company series (registered first, shipped with their code)
    "insider_spotlight": "C", "thirteen_f_spotlight": "C",
}


def test_every_known_template_id_still_resolves_to_its_class():
    for template_id, klass in KNOWN_TEMPLATE_IDS.items():
        assert sel.content_class_of(template_id) == klass, template_id
    # The registry holds nothing the pin does not know (a new id is added to the pin with it).
    assert set(sel.TEMPLATES_BY_ID) | set(sel.SERIES_BY_ID) == set(KNOWN_TEMPLATE_IDS)


def test_lesson_and_series_ids_are_disjoint_and_series_are_news_classes():
    assert not set(sel.TEMPLATES_BY_ID) & set(sel.SERIES_BY_ID)
    assert sel.LESSON not in sel.TEMPLATES_BY_ID and sel.LESSON not in sel.SERIES_BY_ID
    ids = [s.id for s in sel.SERIES]
    assert len(ids) == len(set(ids)) and set(ids) == set(sel.SERIES_BY_ID)
    for s in sel.SERIES:
        assert s.content_class in mschemas.NEWS_CLASSES, s
        assert s.name.strip() and s.id == s.id.strip().lower(), s
    assert {s.content_class for s in sel.SERIES} == set(mschemas.NEWS_CLASSES)
    assert set(mschemas.CONTENT_CLASSES) == {"A"} | {s.content_class for s in sel.SERIES}


@pytest.mark.parametrize("bad", [None, "", "lesson", "CEO_BUYS", " ceo_buys", "ceo_buys ", "news:ceo_buys",
                                 "x", 7, True, ["ceo_buys"]])
def test_content_class_of_anything_else_is_none(bad):
    assert sel.content_class_of(bad) is None


#: Drop 2a's series (the per-series switch's production default) and drop 2b's.
DROP_2A = frozenset({"ceo_buys", "insider_buys", "thirteen_f", "money_map"})
DROP_2B = frozenset({"congress_count", "company_stakes", "earnings", "theme_explainer"})


#: The spotlight lane's single-company series (2026-11-15): registered with the lane, shipped with their templates.
SPOTLIGHT = frozenset({"insider_spotlight", "thirteen_f_spotlight"})


def test_every_series_has_shipped():
    """Drop 2b shipped the last four main-lane series in CODE, and news-v22 (2026-11-15) the spotlight pair:
    SHIPPED_SERIES is every registered series. Production still runs only what the per-series switch lists (its
    default is the 2a four — test_marketing_news_series_switch.py pins that the 2b and spotlight days stay off
    with it), and the spotlight pair only on the spotlight lane (`spotlight_plan_for`)."""
    assert sel.SHIPPED_SERIES == DROP_2A | DROP_2B | SPOTLIGHT == frozenset(sel.SERIES_BY_ID)
    assert SPOTLIGHT == sel.SPOTLIGHT_SERIES
    assert not DROP_2A & DROP_2B and not (DROP_2A | DROP_2B) & SPOTLIGHT
    assert isinstance(sel.SHIPPED_SERIES, frozenset)


def test_lesson_constants_match_the_content_pool_and_the_template_registry():
    assert sel.LESSON_KINDS == (content_pool.MONEY_MOVES, content_pool.JOURNEY)
    assert set(sel.LESSON_TEMPLATE_IDS) <= set(sel.TEMPLATES_BY_ID)
    for kind in sel.LESSON_KINDS:
        fits = [t for t in sel.LESSON_TEMPLATE_IDS if kind in sel.TEMPLATES_BY_ID[t].kinds]
        # 2026-12-05 (owner): the weekly lesson IS a constant now — myth_vs_fact, the best lesson by reach and follows
        assert fits == ["myth_vs_fact"], (kind, fits)


# ── 13F season ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("due, quarter", [
    (date(2026, 11, 16), (2026, 3)),   # Nov 14 is a Saturday → Monday
    (date(2027, 2, 16), (2026, 4)),    # Sun Feb 14, then Washington's Birthday Mon Feb 15
    (date(2027, 5, 17), (2027, 1)),    # Sat May 15 → Monday
    (date(2026, 8, 14), (2026, 2)),    # a Friday: not rolled
])
def test_thirteen_f_season_edges(due, quarter):
    assert tc_rules.sec_13f_due_date(*quarter) == due
    assert sel.thirteen_f_season(due) == quarter
    assert sel.thirteen_f_season(due + timedelta(days=41)) == quarter
    assert sel.thirteen_f_season(due + timedelta(days=42)) is None
    assert sel.thirteen_f_season(due - timedelta(days=1)) is None


def test_thirteen_f_season_matches_a_brute_force_oracle_over_ten_years():
    seasons = []
    for year in range(2024, 2037):
        for q in (1, 2, 3, 4):
            due = tc_rules.sec_13f_due_date(year, q)
            seasons.append(((year, q), due, due + timedelta(days=sel.THIRTEEN_F_SEASON_DAYS)))
    d = date(2025, 1, 1)
    while d <= date(2035, 12, 31):
        expected = [yq for yq, lo, hi in seasons if lo <= d < hi]
        assert len(expected) <= 1, (d, expected)  # seasons never overlap
        assert sel.thirteen_f_season(d) == (expected[0] if expected else None), d
        d += timedelta(days=1)


def test_the_first_13f_tuesdays_of_the_q3_2026_wave():
    tuesdays = [d for d in (date(2026, 11, 16) + timedelta(days=i) for i in range(60))
                if d.weekday() == 1 and sel.thirteen_f_season(d)]
    assert tuesdays == [date(2026, 11, 17), date(2026, 11, 24), date(2026, 12, 1), date(2026, 12, 8),
                        date(2026, 12, 15), date(2026, 12, 22)]


@pytest.mark.parametrize("d", [date.min, date(1, 3, 31), date(1900, 6, 1), date(9999, 1, 2), date.max])
def test_the_calendar_never_raises_at_the_extremes(d):
    assert sel.thirteen_f_season(d) is None
    plan = sel.plan_for(d)
    assert plan.rest_day == (not is_posting_day(d))
    assert isinstance(sel.in_earnings_season(d), bool)


# ── Congress Count Tuesday and disclosure month ───────────────────────────────


@pytest.mark.parametrize("d", [date(2026, 11, 10), date(2026, 12, 8), date(2027, 1, 12)])
def test_known_congress_count_days(d):
    assert sel.is_congress_count_day(d)
    assert not sel.is_congress_count_day(d - timedelta(days=7))
    assert not sel.is_congress_count_day(d + timedelta(days=7))
    assert not sel.is_congress_count_day(d + timedelta(days=1))


def test_exactly_one_congress_tuesday_a_month_for_ten_years():
    per_month: Dict[tuple, List[date]] = {}
    d = date(2026, 1, 1)
    while d < date(2036, 1, 1):
        if sel.is_congress_count_day(d):
            per_month.setdefault((d.year, d.month), []).append(d)
        d += timedelta(days=1)
    assert len(per_month) == 120
    for days in per_month.values():
        assert len(days) == 1 and days[0].weekday() == 1 and 8 <= days[0].day <= 14
        month_end = days[0].replace(day=1) - timedelta(days=1)
        assert (days[0] - month_end).days >= 7  # at least 7 days after the disclosure month ended


@pytest.mark.parametrize("d, month", [
    (date(2026, 12, 8), "2026-11"), (date(2027, 1, 12), "2026-12"), (date(2026, 3, 10), "2026-02"),
    (date(2028, 3, 14), "2028-02"), (date(2026, 11, 1), "2026-10"),
])
def test_congress_disclosure_month_is_the_calendar_month_before(d, month):
    assert sel.congress_disclosure_month(d) == month


# ── earnings season ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("quarter_end", [date(2026, 3, 31), date(2026, 6, 30), date(2026, 9, 30),
                                         date(2026, 12, 31), date(2028, 3, 31)])
def test_earnings_season_bounds(quarter_end):
    def at(n: int) -> bool:
        return sel.in_earnings_season(quarter_end + timedelta(days=n))

    assert (at(0), at(9), at(10), at(56), at(57)) == (False, False, True, True, False)


def test_earnings_season_rolls_over_january_and_the_named_thursdays():
    assert not sel.in_earnings_season(date(2027, 1, 9)) and sel.in_earnings_season(date(2027, 1, 10))
    assert sel.in_earnings_season(date(2027, 2, 25)) and not sel.in_earnings_season(date(2027, 2, 26))
    assert sel.in_earnings_season(date(2026, 11, 19)) and not sel.in_earnings_season(date(2026, 11, 26))
    assert not sel.in_earnings_season(date(2026, 10, 8)) and sel.in_earnings_season(date(2026, 10, 15))
    assert sel.in_earnings_season(date(2027, 1, 14))


# ── plan_for and enabled_chain ────────────────────────────────────────────────


def test_the_named_days_plans():
    assert sel.plan_for(date(2026, 12, 8)).chain[:2] == ("congress_count", "thirteen_f")
    assert sel.plan_for(date(2026, 12, 8)).reason == "tuesday_congress_13f"
    assert sel.plan_for(date(2026, 11, 17)).chain[0] == "thirteen_f"
    assert sel.plan_for(date(2026, 11, 10)).chain[:2] == ("congress_count", "company_stakes")
    assert sel.plan_for(date(2026, 10, 13)).reason == "tuesday_congress"
    assert sel.plan_for(date(2026, 10, 20)) == sel.DayPlan(
        False, ("company_stakes", "money_map", sel.LESSON), "tuesday")
    # owner decisions 2026-11-20 ("if it's a quite week ... posting the theme"): the theme right after the Form 4 pair
    assert sel.plan_for(date(2026, 11, 16)) == sel.DayPlan(
        False, ("ceo_buys", "insider_buys", "theme_explainer", "money_map", sel.LESSON), "monday")
    assert sel.plan_for(date(2026, 11, 19)).chain[0] == "earnings"
    assert sel.plan_for(date(2026, 11, 26)) == sel.DayPlan(
        False, ("money_map", sel.LESSON), "thursday_off")
    assert sel.plan_for(date(2026, 11, 21)) == sel.DayPlan(False, (sel.LESSON,), "saturday")
    for rest in (date(2026, 11, 18), date(2026, 11, 20), date(2026, 11, 22)):
        assert sel.plan_for(rest) == sel.DayPlan(True)


def test_every_chain_ends_in_the_lesson_without_duplicates_for_ten_years():
    d = date(2026, 1, 1)
    while d < date(2036, 1, 1):
        plan = sel.plan_for(d)
        if not is_posting_day(d):
            assert plan == sel.DayPlan(True), d
        else:
            assert not plan.rest_day and plan.chain and plan.chain[-1] == sel.LESSON, (d, plan)
            assert plan.chain.count(sel.LESSON) == 1 and len(set(plan.chain)) == len(plan.chain), (d, plan)
            assert set(plan.chain) - {sel.LESSON} <= set(sel.SERIES_BY_ID), (d, plan)
            assert plan.reason != "lesson_only", d
            for classes in ({"A"}, {"A", "C"}, {"A", "F"}, {"A", "C", "F"}):
                chain = sel.enabled_chain(plan.chain, frozenset(classes))
                assert chain[-1] == sel.LESSON and len(set(chain)) == len(chain), (d, classes, chain)
                assert all(sel.SERIES_BY_ID[s].content_class in classes and s in sel.SHIPPED_SERIES
                           for s in chain[:-1]), (d, classes, chain)
        d += timedelta(days=1)


def test_enabled_chain_filters_by_class_shipping_and_order():
    tue = sel.plan_for(date(2026, 12, 8)).chain
    assert tue == ("congress_count", "thirteen_f", "company_stakes", "money_map", sel.LESSON)
    acf = frozenset({"A", "C", "F"})
    # every series has shipped: the default shipped set keeps the whole chain
    assert sel.enabled_chain(tue, acf) == tue
    assert sel.enabled_chain(tue, frozenset({"A", "C"})) == ("congress_count", "thirteen_f", sel.LESSON)
    assert sel.enabled_chain(tue, frozenset({"A", "F"})) == (
        "company_stakes", "money_map", sel.LESSON)
    assert sel.enabled_chain(tue, frozenset({"A"})) == (sel.LESSON,)
    # the shipped set (production passes the per-series switch) filters, keeping the chain's order
    assert sel.enabled_chain(tue, acf, shipped=DROP_2A) == ("thirteen_f", "money_map", sel.LESSON)
    assert sel.enabled_chain(tue, frozenset({"A", "C"}), shipped=DROP_2A) == ("thirteen_f", sel.LESSON)
    assert sel.enabled_chain(tue, acf, shipped=frozenset()) == (sel.LESSON,)
    monday = sel.plan_for(date(2026, 11, 16)).chain
    assert sel.enabled_chain(monday, acf, shipped=DROP_2A) == ("ceo_buys", "insider_buys", "money_map", sel.LESSON)
    assert sel.enabled_chain(monday, acf) == monday
    # unknown, duplicate and post-lesson steps are dropped; the lesson stays whatever the classes say
    assert sel.enabled_chain(("money_map", "nope", "money_map", sel.LESSON, "ceo_buys"), acf) == (
        "money_map", sel.LESSON)
    assert sel.enabled_chain(("ceo_buys", sel.LESSON), frozenset()) == (sel.LESSON,)
    assert sel.enabled_chain((), acf) == ()


def test_enabled_chain_reads_the_shipped_set_at_call_time(monkeypatch):
    """A series ships by its id joining SHIPPED_SERIES (and is withdrawn by leaving it); the default is
    read per call, never frozen at import."""
    tue = sel.plan_for(date(2026, 12, 8)).chain
    acf = frozenset({"A", "C", "F"})
    assert sel.enabled_chain(tue, acf)[:2] == ("congress_count", "thirteen_f")
    monkeypatch.setattr(sel, "SHIPPED_SERIES", sel.SHIPPED_SERIES - {"congress_count"})
    assert sel.enabled_chain(tue, acf)[:2] == ("thirteen_f", "company_stakes")


def test_classes_a_alone_is_todays_selection_byte_for_byte_for_two_years():
    """With MARKETING_CONTENT_CLASSES unset every posting day's chain is the lesson alone, and the
    lesson path (`lesson_refs` filter, no template narrowing) picks exactly what `choose` picks."""
    classes = mschemas.parse_content_classes("A")
    pool = _pool(9) + _pool(6, "money_moves")
    history: List[str] = []
    for d in _posting_days(date(2026, 10, 12), 2 * 52 * 4):
        assert sel.enabled_chain(sel.plan_for(d).chain, classes) == (sel.LESSON,), d
        recent = list(reversed(history))
        assert sel.lesson_refs(recent) == recent
        today = choose(pool, d, recent)
        assert choose(pool, d, sel.lesson_refs(recent), templates=None) == today, d
        history.append(today.source_ref)


# ── lesson_refs: news refs never starve the lesson rotation ───────────────────


def test_lesson_refs_keeps_only_lesson_refs_in_order():
    recent = ["news:ceo_buys:2026-11-09", "journey:a", "money_moves:b", "news:money_map:AAPL:FY2025",
              "journey", "journeys:x", None, 7, "money_moves:", "JOURNEY:c", "journey:d"]
    assert sel.lesson_refs(recent) == ["journey:a", "money_moves:b", "money_moves:", "journey:d"]
    assert sel.lesson_refs(iter(["journey:a"])) == ["journey:a"]
    assert sel.lesson_refs([]) == []


def _news_week_history(pool: Sequence[str], lessons: int, *, read_limit: int, use_filter: bool) -> List[str]:
    """The production loop once three news posts share the ledger with every lesson: each lesson
    day reads the newest `read_limit` refs of every kind (newest first), filters them (or not), and
    picks. Returns the lessons in order."""
    ledger: List[str] = []
    picked: List[str] = []
    days = _posting_days(date(2026, 11, 16), lessons * 4)
    for i, d in enumerate(days):
        if i % 4 != 3:      # Mon/Tue/Thu: a news post
            ledger.append(f"news:ceo_buys:{d.isoformat()}")
            continue
        recent = list(reversed(ledger))[:read_limit]
        s = choose(pool, d, sel.lesson_refs(recent) if use_filter else recent)
        picked.append(s.source_ref)
        ledger.append(s.source_ref)
    return picked


def test_34_consecutive_lessons_are_distinct_with_three_news_refs_per_lesson():
    """The real pool has 34 items; `choose` avoids the last min(33, 60) refs it is given. With news
    refs in the ledger the script service reads 240 rows (RECENT_WINDOW × 4 posting days) and
    filters them to lessons — remove either and the lesson feed repeats within 34 lessons."""
    pool = _pool(20) + _pool(14, "money_moves")
    news_read = sel.RECENT_WINDOW * len(POST_WEEKDAYS)
    assert news_read == 240
    picked = _news_week_history(pool, 70, read_limit=news_read, use_filter=True)
    for i in range(len(picked) - 34 + 1):
        assert len(set(picked[i:i + 34])) == 34, i

    def repeats(seq: List[str]) -> bool:
        return any(len(set(seq[i:i + 34])) < 34 for i in range(len(seq) - 34 + 1))

    # The test can fail: a 60-row read, or no filter, repeats lessons inside 34.
    assert repeats(_news_week_history(pool, 70, read_limit=sel.RECENT_WINDOW, use_filter=True))
    assert repeats(_news_week_history(pool, 70, read_limit=news_read, use_filter=False))


# ── the weekly lesson's template narrowing ────────────────────────────────────


@pytest.mark.parametrize("kind", ["money_moves", "journey"])
def test_choose_template_narrowed_to_the_lesson_templates(kind):
    got = {choose_template(kind, o, sel.LESSON_TEMPLATE_IDS) for o in range(-200, 200)}
    assert got == set(sel.LESSON_TEMPLATE_IDS)
    # None, or every eligible id, is the unchanged rotation.
    for o in range(-300, 300):
        assert choose_template(kind, o, None) == choose_template(kind, o) \
            == choose_template(kind, o, _eligible_ids(kind) + ["not_a_template"])


def test_choose_template_falls_back_when_nothing_allowed_fits(caplog):
    import logging

    with caplog.at_level(logging.WARNING, logger=sel.logger.name):
        assert choose_template("journey", 3, ["case_story"]) == choose_template("journey", 3)
        assert choose_template("journey", 3, []) == choose_template("journey", 3)
    assert sum("no allowed template" in r.getMessage() for r in caplog.records) == 2
    assert choose_template("journey", 5, "three_takeaways") == "three_takeaways"   # one id as a str
    with pytest.raises(IndexError):
        choose_template("podcast", 0, sel.LESSON_TEMPLATE_IDS)


def test_narrowing_the_templates_never_moves_the_item_rotation():
    pool = _pool(7, "journey") + _pool(7, "money_moves")
    for d in _posting_days(EPOCH - timedelta(days=100), 300):
        plain = choose(pool, d, pool[:3])
        narrow = choose(pool, d, pool[:3], templates=sel.LESSON_TEMPLATE_IDS)
        assert (narrow.rest_day, narrow.source_ref, narrow.posting_ordinal) == \
            (plain.rest_day, plain.source_ref, plain.posting_ordinal)
        assert narrow.template_id in sel.LESSON_TEMPLATE_IDS
    assert choose(pool, EPOCH + timedelta(days=2), templates=sel.LESSON_TEMPLATE_IDS) == Selection(rest_day=True)


# ── Batch 3 (2026-10-20, contract): the posting days are a switch ─────────────
#
# MARKETING_POST_WEEKDAYS (default mon,tue,thu,sat = POST_WEEKDAYS) is parsed by `parse_post_weekdays` — never
# empty, never raising, memoised so a bad live value logs once — and read at CALL time by `post_weekdays()`;
# `news_recent_limit()` sizes the script service's ledger read from it (D15, D17).

import logging  # noqa: E402

from app.config import Settings  # noqa: E402
from app.config import settings as _app_settings  # noqa: E402

_ALL_DAYS = "mon,tue,wed,thu,fri,sat,sun"


@pytest.fixture
def fresh_weekday_cache():
    """`parse_post_weekdays` memoises per raw string (so it logs once): every case starts from an empty cache."""
    sel._parse_post_weekdays_text.cache_clear()
    yield
    sel._parse_post_weekdays_text.cache_clear()


@pytest.mark.parametrize("raw, expected, level", [
    (None, (0, 1, 3, 5), logging.ERROR),
    (7, (0, 1, 3, 5), logging.ERROR),
    ([], (0, 1, 3, 5), logging.ERROR),                     # unhashable: never reaches the cache
    (["mon"], (0, 1, 3, 5), logging.ERROR),
    ("", (0, 1, 3, 5), logging.ERROR),
    (" , ", (0, 1, 3, 5), logging.ERROR),
    ("MON, tue,THU ,sat", (0, 1, 3, 5), None),
    ("mon,tue,thu,sat", (0, 1, 3, 5), None),
    (_ALL_DAYS, (0, 1, 2, 3, 4, 5, 6), None),
    ("sun,sat,fri,thu,wed,tue,mon", (0, 1, 2, 3, 4, 5, 6), None),    # weekday order, whatever the input
    ("sat", (5,), None),
    ("sun,mon", (0, 6), logging.WARNING),                  # no sat: warned, not forced
    ("mon,mon", (0,), logging.WARNING),
    ("mon,tue", (0, 1), logging.WARNING),
    ("mon,funday", (0,), logging.ERROR),                   # the unknown token dropped, the rest kept
    ("funday", (0, 1, 3, 5), logging.ERROR),               # nothing left: the default
    ("monday,tuesday,saturday", (0, 1, 3, 5), logging.ERROR),   # three-letter tokens only
    ("mon;tue;sat", (0, 1, 3, 5), logging.ERROR),          # one unknown token — never half-parsed
])
def test_batch3_parse_post_weekdays_matrix(fresh_weekday_cache, caplog, raw, expected, level):
    with caplog.at_level(logging.WARNING, logger=sel.logger.name):
        got = sel.parse_post_weekdays(raw)
    assert got == expected and isinstance(got, tuple)
    assert got and list(got) == sorted(set(got)) and all(0 <= d <= 6 for d in got)
    records = [r for r in caplog.records if r.name == sel.logger.name]
    assert all("MARKETING_POST_WEEKDAYS" in r.getMessage() for r in records)
    assert max((r.levelno for r in records), default=None) == level, [r.getMessage() for r in records]


def test_batch3_a_bad_value_read_100_times_logs_once(fresh_weekday_cache, caplog, monkeypatch):
    monkeypatch.setattr(sel.settings, "MARKETING_POST_WEEKDAYS", "mon,funday")
    with caplog.at_level(logging.WARNING, logger=sel.logger.name):
        for _ in range(100):
            assert sel.parse_post_weekdays("mon,funday") == (0,)
            assert sel.post_weekdays() == (0,) and sel.news_recent_limit() == sel.RECENT_WINDOW
    mine = [r for r in caplog.records if r.name == sel.logger.name]
    assert [r.levelno for r in mine] == [logging.ERROR, logging.WARNING], [r.getMessage() for r in mine]
    assert "funday" in mine[0].getMessage()
    # another raw value is its own entry, and logs its own line
    with caplog.at_level(logging.WARNING, logger=sel.logger.name):
        assert sel.parse_post_weekdays("tue,funday,sat") == (1, 5)
    assert sum(r.levelno == logging.ERROR for r in caplog.records if r.name == sel.logger.name) == 2


def test_batch3_parse_post_weekdays_never_echoes_an_unbounded_value(fresh_weekday_cache, caplog):
    with caplog.at_level(logging.WARNING, logger=sel.logger.name):
        assert sel.parse_post_weekdays(",".join(f"z{i}{'q' * 500}" for i in range(50))) == sel.DEFAULT_POST_WEEKDAYS
    msgs = [r.getMessage() for r in caplog.records if r.name == sel.logger.name]
    assert msgs and all(len(m) < 400 for m in msgs)


def test_batch3_config_literal_equals_weekday_tokens(fresh_weekday_cache):
    """config.py imports no app module, so its validator carries an inline copy of WEEKDAY_TOKENS. Read by AST (the
    literal itself) and by behaviour: the declared default — and the validator's own fallback — parse to
    POST_WEEKDAYS, every token survives in weekday order, and the validator's output always parses to what the raw
    value parses to (the two layers never disagree)."""
    import ast
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "app" / "config.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "_post_weekdays_fail_closed")
    literals = [ast.literal_eval(a.value) for a in ast.walk(fn)
                if isinstance(a, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "known" for t in a.targets)]
    assert literals == [sel.WEEKDAY_TOKENS] == [("mon", "tue", "wed", "thu", "fri", "sat", "sun")]
    assert [(EPOCH + timedelta(days=i)).weekday() for i in range(7)] == list(range(7))    # index = weekday()
    default = Settings.model_fields["MARKETING_POST_WEEKDAYS"].default
    assert default == "mon,tue,thu,sat"
    assert sel.parse_post_weekdays(default) == POST_WEEKDAYS == sel.DEFAULT_POST_WEEKDAYS
    for fallback in ("", "funday", None, 3):
        assert Settings(MARKETING_POST_WEEKDAYS=fallback).MARKETING_POST_WEEKDAYS == default
    assert Settings(MARKETING_POST_WEEKDAYS=",".join(reversed(sel.WEEKDAY_TOKENS))).MARKETING_POST_WEEKDAYS == \
        ",".join(sel.WEEKDAY_TOKENS)
    for raw in ("MON, tue,THU ,sat", "sun,mon", "mon,funday", "wed", _ALL_DAYS, "mon,tue,wed,thu,fri", " , ",
                "mon;tue"):
        assert sel.parse_post_weekdays(Settings(MARKETING_POST_WEEKDAYS=raw).MARKETING_POST_WEEKDAYS) == \
            sel.parse_post_weekdays(raw), raw


def test_batch3_news_recent_limit_follows_the_switch_at_call_time(monkeypatch, fresh_weekday_cache):
    """D17: RECENT_WINDOW posting days of history at the cadence in force NOW — the shared settings object is
    patched in place, nothing reloaded: the read happens on every call, and switching back gives today's 240."""
    assert sel.settings is _app_settings                   # selection reads the one settings object the app reads
    monkeypatch.setattr(sel.settings, "MARKETING_POST_WEEKDAYS", Settings.model_fields["MARKETING_POST_WEEKDAYS"].default)
    assert sel.post_weekdays() == POST_WEEKDAYS and sel.news_recent_limit() == 240
    monkeypatch.setattr(sel.settings, "MARKETING_POST_WEEKDAYS", _ALL_DAYS)
    assert sel.post_weekdays() == (0, 1, 2, 3, 4, 5, 6) and sel.news_recent_limit() == 420
    monkeypatch.setattr(sel.settings, "MARKETING_POST_WEEKDAYS", "mon,tue,wed,thu,fri")
    assert sel.news_recent_limit() == 300
    monkeypatch.setattr(sel.settings, "MARKETING_POST_WEEKDAYS", "funday")      # a bad value reads as the default
    assert sel.news_recent_limit() == 240
    monkeypatch.setattr(sel.settings, "MARKETING_POST_WEEKDAYS", "mon,tue,thu,sat")
    assert sel.news_recent_limit() == 240 == sel.RECENT_WINDOW * len(POST_WEEKDAYS)


# ── Batch 3 (2026-10-20, WP-C): the posting-day calendar follows the switch ───
#
# `is_posting_day`, `posting_ordinal` and `plan_for` read MARKETING_POST_WEEKDAYS at call time (an explicit
# `weekdays` overrides it); `plan_for` gives Wednesday and Friday Thursday's calendar and Sunday the Money Map tail
# (D16). With the default every answer is today's: proved against LEGACY copies of the live functions (git HEAD
# 56dcb662), pasted verbatim — only renamed, the module's unchanged helpers read through `sel` — so the new code
# is never checked against its own arithmetic.

from collections import Counter  # noqa: E402

_LEGACY_POST_WEEKDAYS = (0, 1, 3, 5)
_LEGACY_MONDAY = ("ceo_buys", "insider_buys", "money_map", "theme_explainer", sel.LESSON)
_LEGACY_TUESDAY_TAIL = ("company_stakes", "theme_explainer", "money_map", sel.LESSON)
_LEGACY_THURSDAY_TAIL = ("money_map", "theme_explainer", sel.LESSON)


def _legacy_is_posting_day(run_date: date) -> bool:
    return run_date.weekday() in _LEGACY_POST_WEEKDAYS


def _legacy_posting_ordinal(run_date: date) -> int:
    days = (run_date - EPOCH).days
    weeks, offset = divmod(days, 7)  # EPOCH is a Monday, so `offset` is the weekday
    return weeks * len(_LEGACY_POST_WEEKDAYS) + sum(1 for w in _LEGACY_POST_WEEKDAYS if w < offset)


def _legacy_choose(pool, run_date: date, recent=(), *, templates=None) -> Selection:
    if not _legacy_is_posting_day(run_date):
        return Selection(rest_day=True)
    ordinal = _legacy_posting_ordinal(run_date)
    recent_list: List[str] = list(recent)
    pool_list = sorted(set(pool))
    window = max(0, min(len(pool_list) - 1, RECENT_WINDOW))
    key = choose_item(pool_list, ordinal, recent_list[:window])
    if key is None:
        return Selection(rest_day=False, posting_ordinal=ordinal)
    kind = key.split(":", 1)[0]
    return Selection(
        rest_day=False, source_ref=key, template_id=choose_template(kind, ordinal, templates),
        posting_ordinal=ordinal,
    )


def _legacy_plan_for(d: date) -> sel.DayPlan:
    if not _legacy_is_posting_day(d):
        return sel.DayPlan(rest_day=True)
    weekday = d.weekday()
    if weekday == 0:
        return sel.DayPlan(False, _LEGACY_MONDAY, "monday")
    if weekday == 1:
        congress = sel.is_congress_count_day(d)
        season = sel.thirteen_f_season(d) is not None
        head = (("congress_count",) if congress else ()) + (("thirteen_f",) if season else ())
        reason = "tuesday" + ("_congress" if congress else "") + ("_13f" if season else "")
        return sel.DayPlan(False, head + _LEGACY_TUESDAY_TAIL, reason)
    if weekday == 3:
        if sel.in_earnings_season(d):
            return sel.DayPlan(False, ("earnings",) + _LEGACY_THURSDAY_TAIL, "thursday_earnings")
        return sel.DayPlan(False, _LEGACY_THURSDAY_TAIL, "thursday_off")
    if weekday == 5:
        return sel.DayPlan(False, (sel.LESSON,), "saturday")
    return sel.DayPlan(False, (sel.LESSON,), "lesson_only")


def _theme_moved(plan: sel.DayPlan) -> sel.DayPlan:
    """A legacy plan as the theme moves leave it: news-v23 phase 3 (owner 2026-11-19: weekly theme posts lead
    WEDNESDAY) took `theme_explainer` out of every other day's chain; owner decisions 2026-11-20 ("if it's a quite week
    - if we don't have enough data, then use different topic like posting the theme") put it back on MONDAY right
    after the Form 4 pair — so a quiet Form 4 week posts a theme, not the Money Map."""
    chain = tuple(s for s in plan.chain if s != "theme_explainer")
    if plan.reason == "monday":
        cut = chain.index("insider_buys") + 1
        chain = chain[:cut] + ("theme_explainer",) + chain[cut:]
    return sel.DayPlan(plan.rest_day, chain, plan.reason)


def _cadence(monkeypatch, raw: str) -> None:
    monkeypatch.setattr(sel.settings, "MARKETING_POST_WEEKDAYS", raw)


@pytest.mark.parametrize("raw", [None, "mon,tue,thu,sat", " Sat,thu , TUE,mon"], ids=["unset", "canonical", "loose"])
def test_batch3_the_default_cadence_is_byte_identical_for_two_years(monkeypatch, raw):
    """D15-D17: with MARKETING_POST_WEEKDAYS unset (its declared default) or any spelling of it, every day from a year
    before EPOCH to two years after it gets exactly the live code's answers — the posting day, the ordinal, the series
    plan, and `choose` fed back its own picks as production feeds them (the newest `news_recent_limit()` refs, newest
    first), for the real pool's size (34) and the golden pool."""
    _cadence(monkeypatch, Settings.model_fields["MARKETING_POST_WEEKDAYS"].default if raw is None else raw)
    assert sel.post_weekdays() == _LEGACY_POST_WEEKDAYS and sel.news_recent_limit() == 240
    pools = {"pool_34": _pool(20) + _pool(14, "money_moves"), "golden": _GOLDEN_POOL}
    history: Dict[str, List[str]] = {name: [] for name in pools}
    d, end, posting = EPOCH - timedelta(days=365), EPOCH + timedelta(days=730), 0
    while d <= end:
        assert sel.is_posting_day(d) is _legacy_is_posting_day(d), d
        assert sel.posting_ordinal(d) == _legacy_posting_ordinal(d), d
        # news-v23 phase 3 (owner 2026-11-19): the theme explainer leads WEDNESDAY; owner decisions 2026-11-20: and it
        # follows Monday's Form 4 pair — on the default calendar (no Wednesday) every plan is the legacy plan with the
        # theme moved (`_theme_moved`), nothing else
        assert sel.plan_for(d) == _theme_moved(_legacy_plan_for(d)), d
        for name, pool in pools.items():
            recent = history[name][::-1][:sel.news_recent_limit()]
            got = sel.choose(pool, d, recent)
            assert got == _legacy_choose(pool, d, recent), (name, d)
            if not got.rest_day:
                history[name].append(got.source_ref)
        posting += _legacy_is_posting_day(d)
        d += timedelta(days=1)
    assert posting == len(history["golden"]) == len(history["pool_34"]) > 600


#: Weekday sets the brute-force oracle walks: the default, every day, a working week, and one-day weeks at either end.
_WEEKDAY_SETS = {"default": (0, 1, 3, 5), "every_day": (0, 1, 2, 3, 4, 5, 6), "mon_fri": (0, 1, 2, 3, 4),
                 "sat": (5,), "sun": (6,)}


def _per_weekday_ordinal(d: date, days: Sequence[int]) -> int:
    """An oracle independent of the module's `weeks × len + partial`: each posting weekday's dates counted on
    proleptic ordinals in [EPOCH, d) — minus those in [d, EPOCH) before the epoch. Exact at `date.min` / `date.max`."""
    lo, hi, sign = ((EPOCH.toordinal(), d.toordinal(), 1) if d >= EPOCH else (d.toordinal(), EPOCH.toordinal(), -1))
    total = 0
    for w in days:
        first = lo + (w - date.fromordinal(lo).weekday()) % 7
        if first < hi:
            total += (hi - first - 1) // 7 + 1
    return sign * total


@pytest.mark.parametrize("name", sorted(_WEEKDAY_SETS))
def test_batch3_posting_ordinal_matches_brute_force_for_any_weekday_set(monkeypatch, name):
    """For each calendar — through the setting AND through the explicit `weekdays` — the ordinal equals a day-by-day
    count over ±3 years around EPOCH (a leap day, week and year boundaries) and a per-weekday count at the extremes of
    `datetime.date`; consecutive posting days get consecutive ordinals, and a week moves the ordinal by its size."""
    days = _WEEKDAY_SETS[name]
    _cadence(monkeypatch, ",".join(sel.WEEKDAY_TOKENS[w] for w in days))
    assert sel.post_weekdays() == days and sel.news_recent_limit() == RECENT_WINDOW * len(days)
    start, end = EPOCH - timedelta(days=3 * 366), EPOCH + timedelta(days=3 * 366)
    expected = -sum(1 for i in range((EPOCH - start).days) if (start + timedelta(days=i)).weekday() in days)
    d = start
    while d <= end:
        assert sel.posting_ordinal(d) == sel.posting_ordinal(d, days) == expected == _per_weekday_ordinal(d, days), d
        assert sel.is_posting_day(d) is sel.is_posting_day(d, days) is (d.weekday() in days), d
        expected += d.weekday() in days
        d += timedelta(days=1)
    for d in (date.min, date.min + timedelta(days=1), date(1, 1, 8), date(1970, 1, 1), date(2000, 2, 29),
              date(2100, 3, 1), date(9999, 12, 24), date.max - timedelta(days=1), date.max):
        assert sel.posting_ordinal(d) == sel.posting_ordinal(d, days) == _per_weekday_ordinal(d, days), d
        if d <= date.max - timedelta(days=7):
            assert sel.posting_ordinal(d + timedelta(days=7)) - sel.posting_ordinal(d) == len(days), d


def test_batch3_the_switch_is_read_at_call_time(monkeypatch):
    """D15: the shared settings object flipped in place, no reload — the next call answers on the new calendar, and
    flipping back gives exactly the old answers. An explicit `weekdays` overrides the setting either way."""
    wed = date(2026, 11, 4)                       # in earnings season: 35 days after the Q3 quarter end
    pool = _pool(9) + _pool(6, "money_moves")

    def answers():
        return sel.is_posting_day(wed), sel.posting_ordinal(wed), sel.plan_for(wed), sel.choose(pool, wed)

    assert sel.settings is _app_settings
    before = answers()
    assert before[:3] == (False, 26, sel.DayPlan(True)) and before[3] == Selection(rest_day=True)
    _cadence(monkeypatch, _ALL_DAYS)
    posting, ordinal, plan, pick = answers()
    assert (posting, ordinal) == (True, 44)       # 6 weeks of 7 days since EPOCH, plus Mon and Tue
    assert plan == sel.DayPlan(False, ("theme_explainer", "earnings", "money_map", sel.LESSON), "wednesday_earnings")
    assert not pick.rest_day and pick.source_ref in pool and pick.posting_ordinal == 44
    # an explicit calendar beats the setting, both ways
    assert sel.plan_for(wed, POST_WEEKDAYS) == sel.DayPlan(True) and not sel.is_posting_day(wed, POST_WEEKDAYS)
    assert sel.posting_ordinal(wed, POST_WEEKDAYS) == 26
    _cadence(monkeypatch, "mon,tue,thu,sat")
    assert answers() == before
    assert sel.is_posting_day(wed, (2,)) and sel.plan_for(wed, [2, 2]).reason == "wednesday_earnings"


@pytest.mark.parametrize("junk", [[7], [-1], [True], ["wed"], [2.0], [2, None]])
def test_batch3_an_explicit_calendar_that_is_not_weekdays_is_refused_and_the_setting_never_raises(monkeypatch, junk):
    """An explicit `weekdays` is code, not configuration: one that is not `date.weekday()` numbers is a ValueError, never
    a silently different calendar. The SETTING is configuration: junk there reads as the default and never raises."""
    wed, thu = date(2026, 11, 4), date(2026, 11, 5)
    for call in (lambda: sel.is_posting_day(wed, junk), lambda: sel.posting_ordinal(wed, junk),
                 lambda: sel.plan_for(wed, junk)):
        with pytest.raises(ValueError, match="date.weekday"):
            call()
    for value in (None, 7, ["wed"], "", "funday"):
        _cadence(monkeypatch, value)
        assert not sel.is_posting_day(wed) and sel.is_posting_day(thu)
        assert sel.plan_for(wed) == sel.DayPlan(True) and sel.choose(_pool(5), wed) == Selection(rest_day=True)
        assert sel.posting_ordinal(thu) == _legacy_posting_ordinal(thu)
    # an EMPTY explicit calendar is consistent, not junk: no posting day, every ordinal 0 (the setting never is empty)
    assert not sel.is_posting_day(thu, ()) and sel.posting_ordinal(thu, ()) == 0 and sel.plan_for(thu, ()).rest_day


def _plans(start: date, end: date):
    d = start
    while d < end:
        yield d, sel.plan_for(d)
        d += timedelta(days=1)


def test_batch3_the_seven_day_calendar(monkeypatch):
    """D16 at seven days: Wednesday and Friday lead with earnings in season and run the Money Map tail out of it;
    Sunday runs the Money Map tail ALWAYS — never earnings (it leads Wed/Thu/Fri); Saturday is the lesson alone;
    Monday, Tuesday and Thursday plan exactly as on the default calendar. Ten years, every chain ending once in the
    lesson, no rest day, never the `lesson_only` guard."""
    tail = ("money_map", sel.LESSON)
    _cadence(monkeypatch, _ALL_DAYS)
    # news-v23 phase 3: Wednesday LEADS with the weekly theme post, earnings right after it while in season
    assert sel.plan_for(date(2026, 11, 4)) == sel.DayPlan(False, ("theme_explainer", "earnings") + tail,
                                                          "wednesday_earnings")
    assert sel.plan_for(date(2026, 11, 6)) == sel.DayPlan(False, ("earnings",) + tail, "friday_earnings")
    assert sel.plan_for(date(2026, 12, 2)) == sel.DayPlan(False, ("theme_explainer",) + tail, "wednesday_off")
    assert sel.plan_for(date(2026, 12, 4)) == sel.DayPlan(False, tail, "friday_off")
    sunday = date(2026, 11, 8)
    assert sel.in_earnings_season(sunday) and sel.plan_for(sunday) == sel.DayPlan(False, tail, "sunday")
    seen = Counter()
    for d, plan in _plans(date(2026, 1, 1), date(2036, 1, 1)):
        weekday = d.weekday()
        assert not plan.rest_day and plan.chain[-1] == sel.LESSON and plan.chain.count(sel.LESSON) == 1, (d, plan)
        assert len(set(plan.chain)) == len(plan.chain) and plan.reason != "lesson_only", (d, plan)
        assert set(plan.chain) - {sel.LESSON} <= set(sel.SERIES_BY_ID), (d, plan)
        if weekday in (0, 1):
            assert plan == sel.plan_for(d, POST_WEEKDAYS) == _theme_moved(_legacy_plan_for(d)), d
        elif weekday == 3:
            # news-v23 phase 3: the Thursday right after a season that ended on its Wednesday also leads with earnings
            # (Wednesday posts the theme first; Thursday's 8-day window takes the reports it used to cover)
            extra = not sel.in_earnings_season(d) and sel.in_earnings_season(d - timedelta(days=1))
            want = _theme_moved(_legacy_plan_for(d))
            if extra:
                want = sel.DayPlan(False, ("earnings",) + tail, "thursday_earnings")
                seen["thursday_after"] += 1
            assert plan == want, d
            assert sel.plan_for(d, POST_WEEKDAYS) == _theme_moved(_legacy_plan_for(d)), d
        elif weekday in (2, 4):
            season = sel.in_earnings_season(d)
            head = ("theme_explainer",) if weekday == 2 else ()
            assert plan.chain == head + (("earnings",) if season else ()) + tail, d
            assert plan.reason == ("wednesday" if weekday == 2 else "friday") + ("_earnings" if season else "_off"), d
            seen["midweek_earnings"] += season
        elif weekday == 5:
            assert plan == sel.DayPlan(False, (sel.LESSON,), "saturday"), d
        else:
            assert plan == sel.DayPlan(False, tail, "sunday") and "earnings" not in plan.chain, d
            seen["sunday_in_season"] += sel.in_earnings_season(d)
    # not vacuous: the ten years hold hundreds of earnings Wednesdays/Fridays and in-season Sundays
    assert seen["midweek_earnings"] > 300 and seen["sunday_in_season"] > 150, seen
    assert seen["thursday_after"] >= 5, seen       # the post-season Thursday exists in ten years (2026-11-26 …)
    # every weekday's plan at the extremes of `datetime.date` (no quarter end before year 1, no 13F calendar)
    for d in [date.min + timedelta(days=i) for i in range(7)] + [date.max - timedelta(days=i) for i in range(7)]:
        plan = sel.plan_for(d)
        assert not plan.rest_day and plan.chain[-1] == sel.LESSON and plan.reason != "lesson_only", (d, plan)


#: The owner's production series at switch-on (plan, owner decision 5: every series except theme_explainer).
_PRODUCTION_SERIES = "ceo_buys,insider_buys,thirteen_f,money_map,earnings,company_stakes,congress_count"


@pytest.mark.parametrize("series_raw", [_PRODUCTION_SERIES, "ceo_buys,insider_buys,thirteen_f,money_map"],
                         ids=["production", "default_switch"])
def test_batch3_one_lesson_only_day_a_week_at_seven_days(monkeypatch, series_raw):
    """With classes A,C,F at seven days a week, Saturday stays the week's ONE lesson-only day (every other day has a
    news series whose chain can post), so the lesson keeps its weekly slot and the news days are six — the runway and
    `news_recent_limit()` both rest on it."""
    _cadence(monkeypatch, _ALL_DAYS)
    shipped = sel.parse_news_series(series_raw)
    assert "theme_explainer" not in shipped
    acf = frozenset({"A", "C", "F"})
    day = date(2026, 10, 19)                       # a Monday
    for _week in range(3 * 52):
        lesson_days = [d for d in (day + timedelta(days=i) for i in range(7))
                       if sel.enabled_chain(sel.plan_for(d).chain, acf, shipped=shipped) == (sel.LESSON,)]
        assert [d.weekday() for d in lesson_days] == [5], (day, lesson_days)
        day += timedelta(days=7)


# ── the cadence switched mid-week: no lesson repeats, none is skipped ─────────

_SEVEN, _MON_FRI, _DEFAULT = _ALL_DAYS, "mon,tue,wed,thu,fri", "mon,tue,thu,sat"
#: The flips (D17, the spec's switch matrix): 4 → 7 on a Wednesday, 7 → 4 on a Thursday and back on the Friday,
#: 7 → Mon-Fri, back to the default. Applied in the morning, before the day's selection.
_FLIPS = {date(2026, 11, 4): _SEVEN, date(2027, 3, 4): _DEFAULT, date(2027, 3, 5): _SEVEN,
          date(2027, 9, 8): _MON_FRI, date(2028, 3, 2): _DEFAULT}
#: When no news day ever falls back, Saturday is the week's only lesson — the read's worst case. A week without
#: Saturday then has no lesson at all, and a lasting 7 → 4 switch is the accepted gap (pinned in the next test):
#: this regime runs the first three flips and then holds seven days for two and a half years.
_FLIPS_SATURDAY_ONLY = {date(2026, 11, 4): _SEVEN, date(2027, 3, 4): _DEFAULT, date(2027, 3, 5): _SEVEN}
_SIM_START, _SIM_END = date(2026, 10, 19), date(2029, 10, 19)


def _simulate_lessons(monkeypatch, n: int, classes: str, fallback_every: Optional[int],
                      flips: Dict[date, str]) -> List[str]:
    """Three years of production days, with the real `plan_for` / `enabled_chain` / `choose` / `lesson_refs` /
    `news_recent_limit` over a NEWEST-FIRST ledger of every posting day's ref (rest days store none, as
    `recent_source_refs` reads them). Classes "A": every posting day is a lesson. Classes "A,C,F" (the production
    series): a news day writes a `news:` ref, except every `fallback_every`-th news day, which falls through to the
    lesson (None: never). The cadence flips at the start of each day in `flips`; returns the lessons in order."""
    pool = _pool(n)
    enabled = mschemas.parse_content_classes(classes)
    shipped = sel.parse_news_series(_PRODUCTION_SERIES)
    templates = sel.LESSON_TEMPLATE_IDS if enabled != frozenset({"A"}) else None
    ledger: List[str] = []
    lessons: List[str] = []
    news_days = 0
    calendar = sel.parse_post_weekdays(_DEFAULT)
    _cadence(monkeypatch, _DEFAULT)
    d = _SIM_START
    while d <= _SIM_END:
        if d in flips:
            _cadence(monkeypatch, flips[d])
            calendar = sel.parse_post_weekdays(flips[d])
        plan = sel.plan_for(d)
        # not vacuous: every flip really changed the calendar the day runs on
        assert plan.rest_day is (d.weekday() not in calendar), d
        if not plan.rest_day:
            chain = sel.enabled_chain(plan.chain, enabled, shipped=shipped)
            lesson = chain == (sel.LESSON,)
            if not lesson:
                lesson = bool(fallback_every) and news_days % fallback_every == fallback_every - 1
                news_days += 1
            if lesson:
                recent = ledger[::-1][:sel.news_recent_limit()]
                pick = sel.choose(pool, d, sel.lesson_refs(recent), templates=templates)
                assert not pick.rest_day and pick.source_ref in pool, (d, pick)
                lessons.append(pick.source_ref)
                ledger.append(pick.source_ref)
            else:
                ledger.append(f"news:{chain[0]}:{d.isoformat()}")
        d += timedelta(days=1)
    return lessons


def _repeats(lessons: List[str], n: int) -> List[int]:
    """The start of every n consecutive lessons that are NOT all different."""
    return [i for i in range(len(lessons) - n + 1) if len(set(lessons[i:i + n])) < n]


@pytest.mark.parametrize("regime", ["A", "ACF_every_5th_falls_back", "ACF_saturday_only"])
@pytest.mark.parametrize("n", [12, 34, 45])
def test_batch3_a_cadence_switch_mid_week_never_repeats_or_skips_a_lesson(monkeypatch, n, regime):
    """The proof behind the module docstring, by simulation: whatever the posting days do mid-week — 4 → 7 on a
    Wednesday, 7 → 4 on a Thursday and back on the Friday, 7 → Mon-Fri, back to the default — any n consecutive
    lessons are all different (none repeats) and every n-aligned block is the whole pool (none is skipped): once the
    read holds pool − 1 lessons, the recent window decides every pick, whatever the renumbered ordinal says.

    The Saturday-only regime is the read's worst case — one lesson a week at seven days — and is what makes
    `news_recent_limit()` scale with the cadence: its 420 rows hold 60 Saturdays, a constant 240 only 34, and a pool
    of 45 then repeats (mutation M13)."""
    classes, fallback, flips = {
        "A": ("A", None, _FLIPS),
        "ACF_every_5th_falls_back": ("A,C,F", 5, _FLIPS),
        "ACF_saturday_only": ("A,C,F", None, _FLIPS_SATURDAY_ONLY),
    }[regime]
    lessons = _simulate_lessons(monkeypatch, n, classes, fallback, flips)
    assert len(lessons) >= 3 * n, len(lessons)                 # several whole cycles, or the claim is vacuous
    assert _repeats(lessons, n) == []
    for i in range(0, len(lessons) - n + 1, n):
        assert sorted(lessons[i:i + n]) == sorted(_pool(n)), i


def test_batch3_switching_seven_days_back_to_four_keeps_todays_pool_whole(monkeypatch):
    """The accepted gap (spec risks; the selection docstring): more than 60 weeks at seven days with Saturday the only
    lesson, then back to four days for good. The 240-row read right after the switch holds ~34 weeks of seven-day
    history — 34 lessons — so today's pool of 34 (and up to 36) still never repeats; a pool of 45 does, and even then
    never a lesson fewer than 35 lessons old. (A 4 → 7 switch has no such gap: the read grows.)"""
    flips = {date(2026, 11, 4): _SEVEN, date(2028, 3, 2): _DEFAULT}

    def nearest_repeat(lessons: List[str]) -> Optional[int]:
        last: Dict[str, int] = {}
        gaps = []
        for i, ref in enumerate(lessons):
            if ref in last:
                gaps.append(i - last[ref])
            last[ref] = i
        return min(gaps) if gaps else None

    for n in (34, 36):
        lessons = _simulate_lessons(monkeypatch, n, "A,C,F", None, flips)
        assert len(lessons) >= 3 * n and _repeats(lessons, n) == [], n
    lessons = _simulate_lessons(monkeypatch, 45, "A,C,F", None, flips)
    assert _repeats(lessons, 45), "the gap no longer bites: update the selection docstring and the docs"
    assert nearest_repeat(lessons) >= 35


# ══ The spotlight lane (owner decision 2026-11-15: "Add a second daily post" on "Tue, Thu, Sat") ══════════
#
# A second run on a spotlight day. Pinned here: its switches are read at call time and fail CLOSED (an unreadable
# weekday value is no day, never the default; a lane whose hours would run into the main run's is closed and
# logged once); its calendar (`spotlight_plan_for`) never holds the lesson or a weekly Form 4 roundup and always
# ends in SKIP, with the 13F spotlight leading the week's LAST spotlight day in season; `enabled_chain` keeps SKIP
# as a terminal; and with the lane closed `news_recent_limit` and the main calendar are today's, byte for byte.

_SPOT_DEFAULT = (1, 3, 5)          # tue, thu, sat — MARKETING_SPOTLIGHT_WEEKDAYS' declared default
_ACF = frozenset({"A", "C", "F"})


@pytest.fixture
def fresh_spotlight_caches():
    """The spotlight parse and the lane-closed ERROR are memoised per value (so they log once): every case starts
    from empty caches."""
    sel._parse_spotlight_weekdays_text.cache_clear()
    sel._log_lane_closed.cache_clear()
    sel._news_series_once.cache_clear()
    yield
    sel._parse_spotlight_weekdays_text.cache_clear()
    sel._log_lane_closed.cache_clear()
    sel._news_series_once.cache_clear()


#: The per-series switch the spotlight tests run under (C0, 2026-11-16: whether a date is a spotlight day depends on
#: it — a chain left with no series once the main lane's are dropped is no spotlight day): the 2a four plus the
#: shipped spotlight pair, the switch-on order's production value. Pinned, so a developer's .env cannot move it.
_SPOT_SERIES = "ceo_buys,insider_buys,thirteen_f,money_map,insider_spotlight,thirteen_f_spotlight"


def _lane(monkeypatch, *, on=True, days="tue,thu,sat", hour=10, attempts=6, run_hour=16, classes="A,C,F",
          series=_SPOT_SERIES):
    """Set the spotlight lane's settings on the shared settings object (patched in place, restored by monkeypatch)."""
    for name, value in (("MARKETING_SPOTLIGHT_ENABLED", on), ("MARKETING_SPOTLIGHT_WEEKDAYS", days),
                        ("MARKETING_SPOTLIGHT_HOUR_ET", hour), ("MARKETING_MAX_RUN_ATTEMPTS", attempts),
                        ("MARKETING_RUN_HOUR_ET", run_hour), ("MARKETING_CONTENT_CLASSES", classes),
                        ("MARKETING_NEWS_SERIES", series)):
        monkeypatch.setattr(sel.settings, name, value)


def _spot_records(caplog):
    return [r for r in caplog.records if r.name == sel.logger.name]


def test_spotlight_constants():
    assert sel.SKIP == "skip" and sel.LESSON == "lesson" and sel.CHAIN_TERMINALS == {sel.LESSON, sel.SKIP}
    for terminal in sel.CHAIN_TERMINALS:
        assert terminal not in sel.SERIES_BY_ID and terminal not in sel.TEMPLATES_BY_ID
        assert sel.content_class_of(terminal) is None
    assert sel.SPOTLIGHT_SERIES == SPOTLIGHT and SPOTLIGHT <= set(sel.SERIES_BY_ID)
    assert all(sel.SERIES_BY_ID[s].content_class == "C" for s in SPOTLIGHT)
    assert sel.WEEKLY_ROUNDUP_SERIES == {"ceo_buys", "insider_buys"} <= set(sel.SERIES_BY_ID)
    assert not sel.WEEKLY_ROUNDUP_SERIES & sel.SPOTLIGHT_SERIES
    # news-v22 (2026-11-15): shipped with their templates — still off until MARKETING_NEWS_SERIES lists them
    assert SPOTLIGHT <= sel.SHIPPED_SERIES
    # the schema's lane vocabulary (migration 210)
    assert mschemas.RUN_LANES == (mschemas.RUN_LANE_MAIN, mschemas.RUN_LANE_SPOTLIGHT) == ("main", "spotlight")
    assert "nothing_qualified" in mschemas.SCRIPT_REJECT_REASONS


@pytest.mark.parametrize("raw, expected, level", [
    ("tue,thu,sat", (1, 3, 5), None),
    (" SAT, tue ,THU ", (1, 3, 5), None),                      # weekday order, case and spaces folded
    ("sun", (6,), None),
    ("mon,mon", (0,), None),
    (_ALL_DAYS, (0, 1, 2, 3, 4, 5, 6), None),
    ("", (), None),                                            # blank = a deliberate "no day": closed, quiet here
    (" , ", (), None),
    ("tue,funday", (1,), logging.ERROR),                       # the unknown token dropped, the rest kept
    ("funday", (), logging.ERROR),                             # nothing left: NO day — never the default
    ("tuesday,saturday", (), logging.ERROR),                   # three-letter tokens only
    ("tue;thu", (), logging.ERROR),                            # one unknown token — never half-parsed
    (None, (), logging.ERROR),
    (7, (), logging.ERROR),
    ([], (), logging.ERROR),                                   # unhashable: never reaches the cache
    (["tue"], (), logging.ERROR),
])
def test_spotlight_parse_weekdays_matrix_fails_closed(fresh_spotlight_caches, caplog, raw, expected, level):
    with caplog.at_level(logging.WARNING, logger=sel.logger.name):
        got = sel.parse_spotlight_weekdays(raw)
    assert got == expected and isinstance(got, tuple)
    assert list(got) == sorted(set(got)) and all(0 <= d <= 6 for d in got)
    assert got != _SPOT_DEFAULT or raw in ("tue,thu,sat", " SAT, tue ,THU ")     # never a silent default
    records = _spot_records(caplog)
    assert all("MARKETING_SPOTLIGHT_WEEKDAYS" in r.getMessage() for r in records)
    assert max((r.levelno for r in records), default=None) == level, [r.getMessage() for r in records]


def test_spotlight_a_bad_weekday_value_read_100_times_logs_once(fresh_spotlight_caches, caplog, monkeypatch):
    _lane(monkeypatch, days="tue,funday")
    with caplog.at_level(logging.WARNING, logger=sel.logger.name):
        for _ in range(100):
            assert sel.spotlight_weekdays() == (1,)
            assert sel.spotlight_lane_open() and sel.is_spotlight_day(date(2026, 11, 17))
    assert [r.levelno for r in _spot_records(caplog)] == [logging.ERROR]
    with caplog.at_level(logging.WARNING, logger=sel.logger.name):
        assert sel.parse_spotlight_weekdays(",".join(f"z{i}{'q' * 500}" for i in range(50))) == ()
    assert all(len(r.getMessage()) < 400 for r in _spot_records(caplog))


def test_spotlight_config_literal_equals_weekday_tokens_and_never_falls_back_to_its_default(caplog):
    """config.py imports no app module, so `_spotlight_weekdays_fail_closed` carries an inline copy of WEEKDAY_TOKENS.
    Read by AST and by behaviour: the declared default is Tue/Thu/Sat; junk, a non-string or no known day is "" with an
    ERROR (no spotlight day — NEVER the default, unlike MARKETING_POST_WEEKDAYS); blank is "" quietly; and the
    validator's output always parses to what the raw value parses to."""
    import ast
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "app" / "config.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "_spotlight_weekdays_fail_closed")
    literals = [ast.literal_eval(a.value) for a in ast.walk(fn)
                if isinstance(a, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "known" for t in a.targets)]
    assert literals == [sel.WEEKDAY_TOKENS]
    default = Settings.model_fields["MARKETING_SPOTLIGHT_WEEKDAYS"].default
    assert default == "tue,thu,sat" and sel.parse_spotlight_weekdays(default) == _SPOT_DEFAULT
    for junk in ("funday", None, 3, ["tue"], "tue;thu"):
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="app.config"):
            assert Settings(MARKETING_SPOTLIGHT_WEEKDAYS=junk).MARKETING_SPOTLIGHT_WEEKDAYS == "", junk
        assert any("MARKETING_SPOTLIGHT_WEEKDAYS" in r.getMessage() for r in caplog.records
                   if r.name == "app.config" and r.levelno >= logging.ERROR), junk
    for blank in ("", "  ", ",,"):
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="app.config"):
            assert Settings(MARKETING_SPOTLIGHT_WEEKDAYS=blank).MARKETING_SPOTLIGHT_WEEKDAYS == ""
        assert not [r for r in caplog.records if r.name == "app.config" and r.levelno >= logging.ERROR], blank
    assert Settings(MARKETING_SPOTLIGHT_WEEKDAYS="SAT, tue,thu").MARKETING_SPOTLIGHT_WEEKDAYS == "tue,thu,sat"
    for raw in ("tue,thu,sat", "sun,mon", "tue,funday", "funday", "", " , ", _ALL_DAYS, "tue;thu"):
        assert sel.parse_spotlight_weekdays(Settings(MARKETING_SPOTLIGHT_WEEKDAYS=raw).MARKETING_SPOTLIGHT_WEEKDAYS) == \
            sel.parse_spotlight_weekdays(raw), raw


def test_spotlight_settings_are_declared_fail_closed():
    fields = Settings.model_fields
    assert fields["MARKETING_SPOTLIGHT_ENABLED"].default is False
    assert fields["MARKETING_SPOTLIGHT_HOUR_ET"].default == 10
    # pydantic v2 keeps the bounds in FieldInfo.metadata: an hour outside 0-23 fails the deploy
    bounds = {type(m).__name__: m for m in fields["MARKETING_SPOTLIGHT_HOUR_ET"].metadata}
    assert bounds["Ge"].ge == 0 and bounds["Le"].le == 23
    for bad in (-1, 24):
        with pytest.raises(Exception):
            Settings(MARKETING_SPOTLIGHT_HOUR_ET=bad)
    # the declared defaults satisfy the hour rule with the declared run hour and attempts (10 + 6 <= 16)
    assert sel.spotlight_hours_problem(fields["MARKETING_SPOTLIGHT_HOUR_ET"].default,
                                       fields["MARKETING_MAX_RUN_ATTEMPTS"].default,
                                       fields["MARKETING_RUN_HOUR_ET"].default) is None


@pytest.mark.parametrize("hour, attempts, run_hour, ok", [
    (10, 6, 16, True),            # the defaults: the last spotlight attempt ends by 16:00
    (9, 6, 16, True),
    (0, 1, 1, True),
    (0, 6, 6, True),
    (11, 6, 16, False),           # 17:00 > 16:00
    (10, 7, 16, False),
    (16, 6, 16, False),           # equal hours: the two lanes would race the cross-lane read
    (18, 6, 16, False),           # after the main run: the run-health timing could not cover it
    (23, 1, 23, False),
    (10, 0, 16, False),           # no attempt at all
    (10, -3, 12, False),          # a negative cap never opens a late hour
    (24, 1, 23, False), (-1, 1, 16, False), (10, 6, 24, False),
    (True, 6, 16, False), (10, True, 16, False), (10, 6, True, False),    # bools are not hours
    ("10", 6, 16, False), (10.0, 6, 16, False), (None, 6, 16, False),
])
def test_spotlight_hours_problem_matrix(hour, attempts, run_hour, ok):
    problem = sel.spotlight_hours_problem(hour, attempts, run_hour)
    assert (problem is None) == ok, problem
    if problem is not None:
        assert isinstance(problem, str) and 0 < len(problem) < 300


def test_spotlight_hours_problem_names_the_fix():
    msg = sel.spotlight_hours_problem(11, 6, 16)
    assert "MARKETING_SPOTLIGHT_HOUR_ET 11" in msg and "MARKETING_RUN_HOUR_ET 16" in msg and "10 or earlier" in msg
    assert "no spotlight hour fits" in sel.spotlight_hours_problem(3, 6, 4)


def test_spotlight_lane_off_reads_nothing_and_logs_nothing(fresh_spotlight_caches, caplog, monkeypatch):
    """The switch off is the main lane's byte-for-byte state: whatever junk the other spotlight settings hold, the lane
    is closed, no date is a spotlight day, and nothing is logged."""
    for on in (False, None, "true", 1, "True"):          # only the bool True opens it
        _lane(monkeypatch, on=on, days="funday", hour=23, attempts=0, classes="A")
        with caplog.at_level(logging.DEBUG, logger=sel.logger.name):
            assert sel.spotlight_on() is False and sel.spotlight_lane_open() is False
            assert not any(sel.is_spotlight_day(date(2026, 11, 14) + timedelta(i)) for i in range(7))
        assert _spot_records(caplog) == [], on


def test_spotlight_lane_open_with_the_defaults_and_the_spotlight_days(fresh_spotlight_caches, caplog, monkeypatch):
    _lane(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=sel.logger.name):
        assert sel.spotlight_on() and sel.spotlight_lane_open()
        week = [date(2026, 11, 16) + timedelta(i) for i in range(7)]      # Mon .. Sun
        assert [sel.is_spotlight_day(d) for d in week] == [False, True, False, True, False, True, False]
    assert _spot_records(caplog) == []


@pytest.mark.parametrize("kw, needle", [
    ({"hour": 11}, "MARKETING_SPOTLIGHT_HOUR_ET 11"),
    ({"hour": 16}, "MARKETING_RUN_HOUR_ET 16"),
    ({"hour": 18}, "MARKETING_SPOTLIGHT_HOUR_ET 18"),
    ({"attempts": 7}, "MARKETING_MAX_RUN_ATTEMPTS 7"),
    ({"run_hour": 15}, "MARKETING_RUN_HOUR_ET 15"),
    ({"attempts": 0}, "below 1"),
    ({"hour": True}, "not an integer"),
    ({"days": ""}, "names no day"),
    ({"days": "funday"}, "names no day"),
    ({"classes": "A"}, "no news class"),
    ({"classes": "A,bogus"}, "no news class"),
])
def test_spotlight_lane_closed_is_an_error_logged_once(fresh_spotlight_caches, caplog, monkeypatch, kw, needle):
    """The switch on but the lane cannot run (the hour rule, no day, no news class): CLOSED — every date is no
    spotlight day — and ONE ERROR names why, however often the lane is asked (kick, claim, ledger-read sizing)."""
    _lane(monkeypatch, **kw)
    with caplog.at_level(logging.WARNING, logger=sel.logger.name):
        for _ in range(50):
            assert sel.spotlight_lane_open() is False
            assert not sel.is_spotlight_day(date(2026, 11, 17))
            assert sel.news_recent_limit() == 240                 # the main lane's read, byte for byte
    closed = [r for r in _spot_records(caplog) if "spotlight lane CLOSED" in r.getMessage()]
    assert len(closed) == 1 and closed[0].levelno == logging.ERROR and needle in closed[0].getMessage(), \
        [r.getMessage() for r in _spot_records(caplog)]


def test_spotlight_the_lane_reopens_when_the_setting_is_fixed(fresh_spotlight_caches, monkeypatch):
    _lane(monkeypatch, hour=11)
    assert not sel.spotlight_lane_open()
    monkeypatch.setattr(sel.settings, "MARKETING_SPOTLIGHT_HOUR_ET", 10)        # read at call time, nothing frozen
    assert sel.spotlight_lane_open() and sel.is_spotlight_day(date(2026, 11, 19))


def test_spotlight_news_recent_limit_follows_the_lane(fresh_spotlight_caches, monkeypatch):
    """Closed (the default), the read is today's 240, byte for byte. Open, it also holds the spotlight's runs:
    60 × (main days + spotlight days) — at most 840 (seven + seven), under PostgREST's ~1,000-row page."""
    assert sel.news_recent_limit() == 240                                   # the autouse fixture: lane off
    _lane(monkeypatch, on=False)
    assert sel.news_recent_limit() == 240
    _lane(monkeypatch)
    assert sel.news_recent_limit() == 420 == sel.RECENT_WINDOW * (4 + 3)
    _lane(monkeypatch, days="sat")
    assert sel.news_recent_limit() == 300
    monkeypatch.setattr(sel.settings, "MARKETING_POST_WEEKDAYS", _ALL_DAYS)
    _lane(monkeypatch, days=_ALL_DAYS)
    assert sel.news_recent_limit() == 840 < 1000
    _lane(monkeypatch, days=_ALL_DAYS, hour=12)                            # closed by the hour rule
    assert sel.news_recent_limit() == 420


def _week_monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def test_spotlight_plan_for_the_q3_2026_season():
    """The named days around the Q3 2026 13F wave (due Mon 2026-11-16, in season to Sun 2026-12-27): Saturday — the
    week's last spotlight day — leads with the 13F spotlight; Tue/Thu run it second; off season it is gone."""
    # owner decisions 2026-11-20: the theme right after the insider list (a quiet Form 4 window posts a theme)
    lead = ("thirteen_f_spotlight", "insider_spotlight", "theme_explainer", "money_map", sel.SKIP)
    season = ("insider_spotlight", "theme_explainer", "thirteen_f_spotlight", "money_map", sel.SKIP)
    off = ("insider_spotlight", "theme_explainer", "money_map", sel.SKIP)
    plan = lambda d: sel.spotlight_plan_for(d, _SPOT_DEFAULT)     # noqa: E731
    assert plan(date(2026, 11, 14)) == sel.DayPlan(False, off, "spotlight")             # Sat, the wave not due yet
    assert plan(date(2026, 11, 17)) == sel.DayPlan(False, season, "spotlight_13f")      # Tue
    assert plan(date(2026, 11, 19)) == sel.DayPlan(False, season, "spotlight_13f")      # Thu
    assert plan(date(2026, 11, 21)) == sel.DayPlan(False, lead, "spotlight_13f_lead")   # Sat
    assert plan(date(2026, 12, 26)) == sel.DayPlan(False, lead, "spotlight_13f_lead")   # the season's last Saturday
    assert plan(date(2026, 12, 29)) == sel.DayPlan(False, off, "spotlight")             # Tue, season over
    for rest in (date(2026, 11, 16), date(2026, 11, 18), date(2026, 11, 20), date(2026, 11, 22)):
        assert plan(rest) == sel.DayPlan(True)


@pytest.mark.parametrize("weekdays", [(1, 3, 5), (0, 2, 4), (6,), (1,), (0, 1, 2, 3, 4, 5, 6), (5, 6)])
def test_spotlight_chains_for_ten_years_never_hold_the_lesson_or_a_weekly_roundup(weekdays):
    """Over ten years of dates and any weekday set: a spotlight day's chain is never the lesson and never a weekly
    Form 4 roundup (their key rolls with the date — a spotlight day would re-post Monday's), always ends in exactly
    one SKIP with no duplicate, names only registered series; and each in-season week has exactly one 13F-led day —
    its last spotlight day — whenever that day is in season, and none otherwise."""
    leads: Dict[date, List[date]] = {}
    d = date(2026, 1, 1)
    while d < date(2036, 1, 1):
        plan = sel.spotlight_plan_for(d, weekdays)
        if d.weekday() not in weekdays:
            assert plan == sel.DayPlan(True), d
        else:
            chain = plan.chain
            assert not plan.rest_day and chain[-1] == sel.SKIP and chain.count(sel.SKIP) == 1, (d, plan)
            assert sel.LESSON not in chain and not set(chain) & sel.WEEKLY_ROUNDUP_SERIES, (d, plan)
            assert len(set(chain)) == len(chain) and set(chain[:-1]) <= set(sel.SERIES_BY_ID), (d, plan)
            in_season = sel.thirteen_f_season(d) is not None
            assert ("thirteen_f_spotlight" in chain) == in_season, (d, plan)
            assert chain[0] in ("insider_spotlight", "thirteen_f_spotlight") and "money_map" in chain, (d, plan)
            if chain[0] == "thirteen_f_spotlight":
                assert plan.reason == "spotlight_13f_lead" and in_season and d.weekday() == max(weekdays), d
                leads.setdefault(_week_monday(d), []).append(d)
            else:
                assert plan.reason == ("spotlight_13f" if in_season else "spotlight"), (d, plan)
        d += timedelta(days=1)
    assert leads, "the 13F lead never happened — the rule is vacuous"
    assert all(len(days) == 1 for days in leads.values()), leads
    last = max(weekdays)
    monday = _week_monday(date(2026, 1, 1))
    while monday < date(2035, 12, 24):
        day = monday + timedelta(days=last)
        expected = [day] if sel.thirteen_f_season(day) is not None and date(2026, 1, 1) <= day else []
        assert leads.get(monday, []) == expected, (monday, leads.get(monday))
        monday += timedelta(days=7)


def test_spotlight_plan_reads_the_setting_and_an_empty_set_rests_every_day(fresh_spotlight_caches, monkeypatch):
    sat, fri = date(2026, 11, 21), date(2026, 11, 20)
    _lane(monkeypatch)
    assert sel.spotlight_plan_for(sat).reason == "spotlight_13f_lead" and sel.spotlight_plan_for(fri).rest_day
    monkeypatch.setattr(sel.settings, "MARKETING_SPOTLIGHT_WEEKDAYS", "tue,fri")      # read at call time
    assert sel.spotlight_plan_for(fri).reason == "spotlight_13f_lead" and sel.spotlight_plan_for(sat).rest_day
    for empty in ("", "funday", None):
        monkeypatch.setattr(sel.settings, "MARKETING_SPOTLIGHT_WEEKDAYS", empty)
        assert all(sel.spotlight_plan_for(sat + timedelta(i)) == sel.DayPlan(True) for i in range(7)), empty
        assert not any(sel.is_spotlight_day(sat + timedelta(i)) for i in range(7)), empty
    # an explicit EMPTY calendar is consistent: no spotlight day
    assert sel.spotlight_plan_for(sat, ()) == sel.DayPlan(True)


@pytest.mark.parametrize("junk", [[7], [-1], [True], ["sat"], [5.0], [5, None]])
def test_spotlight_an_explicit_calendar_that_is_not_weekdays_is_refused(junk):
    with pytest.raises(ValueError, match="date.weekday"):
        sel.spotlight_plan_for(date(2026, 11, 21), junk)


def test_spotlight_the_main_calendar_never_names_a_spotlight_series_or_skips():
    """The main lane is untouched: for ten years `plan_for` never holds a spotlight series or the SKIP terminal, and
    still ends in the lesson."""
    d = date(2026, 1, 1)
    while d < date(2036, 1, 1):
        chain = sel.plan_for(d).chain
        assert not set(chain) & (sel.SPOTLIGHT_SERIES | {sel.SKIP}), (d, chain)
        assert not chain or chain[-1] == sel.LESSON, (d, chain)
        d += timedelta(days=1)


def test_spotlight_enabled_chain_keeps_skip_as_its_terminal(monkeypatch):
    """SKIP is a terminal exactly like LESSON: kept whatever the classes say, nothing after it is kept (so a lesson can
    never follow it), and the same class switch and per-series switch gate the spotlight lane as the main one."""
    in_season = sel.spotlight_plan_for(date(2026, 11, 19), _SPOT_DEFAULT).chain
    lead = sel.spotlight_plan_for(date(2026, 11, 21), _SPOT_DEFAULT).chain
    off = sel.spotlight_plan_for(date(2026, 11, 14), _SPOT_DEFAULT).chain
    skip = sel.SKIP
    for chain in (in_season, lead, off):
        assert sel.enabled_chain(chain, frozenset({"A"})) == (skip,)
        # the pair NOT listed in the per-series switch (its default): a spotlight day's chain is Money Map, the skip
        assert sel.enabled_chain(chain, _ACF, shipped=frozenset({"money_map"})) == ("money_map", skip)
        assert sel.enabled_chain(chain, frozenset({"A", "C"}), shipped=frozenset({"money_map"})) == (skip,)
        assert sel.enabled_chain(chain, _ACF, shipped=frozenset()) == (skip,)       # MARKETING_NEWS_SERIES ""
        assert sel.LESSON not in sel.enabled_chain(chain, _ACF)
    # shipped (news-v22) and listed, the pair runs in the calendar's order
    assert sel.SPOTLIGHT_SERIES <= sel.SHIPPED_SERIES
    assert sel.enabled_chain(lead, _ACF) == lead
    assert sel.enabled_chain(in_season, _ACF, shipped=frozenset({"insider_spotlight", "money_map"})) == (
        "insider_spotlight", "money_map", skip)
    assert sel.enabled_chain(in_season, frozenset({"A", "C"})) == ("insider_spotlight", "thirteen_f_spotlight", skip)
    assert sel.enabled_chain(in_season, frozenset({"A", "F"})) == ("theme_explainer", "money_map", skip)
    # nothing after the first terminal, whichever it is
    assert sel.enabled_chain(("money_map", skip, sel.LESSON), _ACF) == ("money_map", skip)
    assert sel.enabled_chain((skip, sel.LESSON), _ACF) == (skip,)
    assert sel.enabled_chain((sel.LESSON, skip), _ACF) == (sel.LESSON,)
    assert sel.enabled_chain(("money_map", skip, "money_map", skip), _ACF) == ("money_map", skip)


def test_spotlight_the_main_lane_never_moves_when_the_lane_opens(fresh_spotlight_caches, monkeypatch):
    """The main lane's calendar and lesson rotation do not depend on the spotlight lane: for two years of posting days,
    every plan, enabled chain and rotation pick is the same with the lane off (its default) and open — only the
    ledger-read SIZE grows (240 → 420), so the main lane's day is byte for byte today's while the lane is off."""
    pool = _pool(9) + _pool(6, "money_moves")
    days = _posting_days(date(2026, 10, 12), 2 * 52 * 4)

    def answers():
        history: List[str] = []
        out = []
        for d in days:
            plan = sel.plan_for(d)
            assert plan.chain[-1] == sel.LESSON and sel.SKIP not in plan.chain
            pick = choose(pool, d, list(reversed(history)), templates=sel.LESSON_TEMPLATE_IDS)
            history.append(pick.source_ref)
            out.append((plan, sel.enabled_chain(plan.chain, _ACF), sel.posting_ordinal(d), pick))
        return out

    off = answers()
    assert sel.news_recent_limit() == 240
    _lane(monkeypatch)
    assert sel.spotlight_lane_open()
    assert answers() == off
    assert sel.news_recent_limit() == 420


# ── C0 (2026-11-16): the spotlight never competes for a series the MAIN lane would use that day ────────────────
# The second review's major: a spotlight Money Map sent the main lane's same-day Money Map (rule (c)) to the lesson —
# a second weekly lesson. `spotlight_chain` now drops every series of the main lane's enabled chain that day, and a
# spotlight chain left with no series is NO spotlight day (`spotlight_day_problem`): the claim gate, the kick and the
# digest share that one predicate.

_DEFAULT_SERIES = "ceo_buys,insider_buys,thirteen_f,money_map"   # MARKETING_NEWS_SERIES' declared default
_OFF_SEASON_THU = date(2026, 12, 3)     # earnings off season (64 days after Sep 30), inside the Q3 13F season


def test_c0_the_dates_the_review_names():
    assert _OFF_SEASON_THU.weekday() == 3 and not sel.in_earnings_season(_OFF_SEASON_THU)
    assert sel.thirteen_f_season(_OFF_SEASON_THU) == (2026, 3)
    assert sel.plan_for(_OFF_SEASON_THU, POST_WEEKDAYS).chain == ("money_map", sel.LESSON)


@pytest.mark.parametrize("series, day, chain, dropped", [
    # the review's case: an off-season Thursday, the 2a default — the main chain is Money Map → lesson, so the
    # spotlight's only series leaves: no series, no spotlight day
    (_DEFAULT_SERIES, _OFF_SEASON_THU, (sel.SKIP,), ("money_map",)),
    # the spotlight pair listed: the Thursday keeps the pair, never Money Map
    (_SPOT_SERIES, _OFF_SEASON_THU, ("insider_spotlight", "thirteen_f_spotlight", sel.SKIP), ("money_map",)),
    # Tuesday: the main tail holds Money Map (stakes → theme → Money Map → lesson)
    (_SPOT_SERIES, date(2026, 11, 17), ("insider_spotlight", "thirteen_f_spotlight", sel.SKIP), ("money_map",)),
    # Saturday: the main day is the lesson alone — Money Map stays the spotlight's fallback
    (_DEFAULT_SERIES, date(2026, 11, 21), ("money_map", sel.SKIP), ()),
    (_SPOT_SERIES, date(2026, 11, 21),
     ("thirteen_f_spotlight", "insider_spotlight", "money_map", sel.SKIP), ()),
    # Money Map pulled from the switch: nothing to drop, nothing left but the pair
    ("insider_spotlight", _OFF_SEASON_THU, ("insider_spotlight", sel.SKIP), ()),
    ("ceo_buys,insider_buys", _OFF_SEASON_THU, (sel.SKIP,), ()),
])
def test_c0_the_spotlight_chain_leaves_out_the_main_lanes_series(series, day, chain, dropped):
    news = sel.parse_news_series(series)
    got = sel.spotlight_chain(day, classes=_ACF, news_series=news, weekdays=_SPOT_DEFAULT)
    assert got.chain == chain and got.main_lane == dropped
    assert got.has_series == any(s != sel.SKIP for s in chain)
    assert not set(got.chain) & sel.main_lane_series(day, _ACF, news)
    assert got.plan == sel.spotlight_plan_for(day, _SPOT_DEFAULT)


def test_c0_a_main_rest_day_or_a_main_chain_without_money_map_leaves_it_to_the_spotlight(monkeypatch):
    news = sel.parse_news_series(_DEFAULT_SERIES)
    # Thursday not a main posting day: the main lane has no chain, so nothing leaves the spotlight's
    monkeypatch.setattr(sel.settings, "MARKETING_POST_WEEKDAYS", "mon,tue,sat")
    assert sel.main_lane_series(_OFF_SEASON_THU, _ACF, news) == frozenset()
    assert sel.spotlight_chain(_OFF_SEASON_THU, classes=_ACF, news_series=news,
                               weekdays=_SPOT_DEFAULT).chain == ("money_map", sel.SKIP)
    # no class F: neither lane holds Money Map
    assert sel.spotlight_chain(_OFF_SEASON_THU, classes=frozenset({"A", "C"}), news_series=news,
                               weekdays=_SPOT_DEFAULT).chain == (sel.SKIP,)
    # a spotlight rest day stays one
    assert sel.spotlight_chain(date(2026, 12, 2), classes=_ACF, news_series=news,
                               weekdays=_SPOT_DEFAULT) == sel.SpotlightChain(sel.DayPlan(True), ())


@pytest.mark.parametrize("series, day, problem", [
    (_DEFAULT_SERIES, _OFF_SEASON_THU, sel.SPOTLIGHT_NO_SERIES),
    (_DEFAULT_SERIES, date(2026, 11, 17), sel.SPOTLIGHT_NO_SERIES),     # Tuesday: Money Map is the main tail's
    (_DEFAULT_SERIES, date(2026, 11, 21), None),                        # Saturday: Money Map is the spotlight's
    (_SPOT_SERIES, _OFF_SEASON_THU, None),
    (_SPOT_SERIES, date(2026, 12, 2), sel.SPOTLIGHT_WEEKDAY_NOT_LISTED),
    ("", date(2026, 11, 21), sel.SPOTLIGHT_NO_SERIES),                  # no news series at all
])
def test_c0_the_shared_predicate_names_why_a_day_is_not_a_spotlight_day(fresh_spotlight_caches, monkeypatch,
                                                                        series, day, problem):
    _lane(monkeypatch, series=series)
    assert sel.spotlight_day_problem(day) == problem
    assert sel.is_spotlight_day(day) is (problem is None)
    assert sel.spotlight_chain_now(day).has_series is (problem is None)
    _lane(monkeypatch, on=False, series=series)
    assert sel.spotlight_day_problem(day) == sel.SPOTLIGHT_LANE_CLOSED and not sel.is_spotlight_day(day)


def test_c0_the_predicate_reads_the_switches_now_and_never_crowds_the_log(fresh_spotlight_caches, caplog, monkeypatch):
    """The claim gate, the digest and the run-health checks ask the predicate for many dates: a bad per-series token
    is logged ONCE (memoised on the value), the shipped set is part of the memo key, and a change of the switch is
    read at the next call (nothing frozen)."""
    _lane(monkeypatch, series=_DEFAULT_SERIES + ",nonsense")
    with caplog.at_level(logging.WARNING, logger=sel.logger.name):
        for i in range(100):
            sel.is_spotlight_day(date(2026, 11, 16) + timedelta(days=i % 14))
    bad = [r for r in _spot_records(caplog) if "MARKETING_NEWS_SERIES" in r.getMessage()]
    assert len(bad) == 1 and bad[0].levelno == logging.ERROR
    assert not sel.is_spotlight_day(_OFF_SEASON_THU)
    monkeypatch.setattr(sel.settings, "MARKETING_NEWS_SERIES", _DEFAULT_SERIES + ",insider_spotlight")
    assert sel.is_spotlight_day(_OFF_SEASON_THU)
    monkeypatch.setattr(sel, "SHIPPED_SERIES", sel.SHIPPED_SERIES - {"insider_spotlight"})
    assert not sel.is_spotlight_day(_OFF_SEASON_THU)


def test_c0_with_the_news_classes_off_the_series_switch_is_never_read(fresh_spotlight_caches, caplog, monkeypatch):
    """Classes "A" alone close the lane first (`spotlight_lane_open`); the chain helper itself never reads the
    per-series switch then, exactly like the kick."""
    _lane(monkeypatch, classes="A", series="nonsense")
    with caplog.at_level(logging.WARNING, logger=sel.logger.name):
        assert sel.spotlight_chain_now(date(2026, 11, 21)).chain == (sel.SKIP,)
    assert not [r for r in _spot_records(caplog) if "MARKETING_NEWS_SERIES" in r.getMessage()]


def test_c0_over_two_years_no_spotlight_chain_holds_a_series_of_the_main_chain_that_day():
    """For every date of two years, with the production switch (every series but theme_explainer, plus the pair) and
    the 2a default: the spotlight chain and the main chain share no series — so rule (c) cannot fire between two runs
    of one day under one set of settings — and a spotlight chain with no series is exactly a non-spotlight day."""
    prod = sel.parse_news_series("ceo_buys,insider_buys,thirteen_f,money_map,congress_count,company_stakes,earnings,"
                                 "insider_spotlight,thirteen_f_spotlight")
    for news in (prod, sel.parse_news_series(_DEFAULT_SERIES)):
        d = date(2026, 11, 1)
        while d < date(2028, 11, 1):
            spot = sel.spotlight_chain(d, classes=_ACF, news_series=news, weekdays=_SPOT_DEFAULT)
            main = sel.main_lane_series(d, _ACF, news)
            assert not set(spot.chain) & main, (d, spot, main)
            assert not spot.chain or spot.chain[-1] == sel.SKIP
            d += timedelta(days=1)


# ── news-v23 phase 3 (owner 2026-11-19): the weekly theme post leads WEDNESDAY; owner decisions 2026-11-20: it is
# Monday's fallback right after the Form 4 pair, and no other main-lane day holds it ───────────────────────────────

from app.services.marketing import company_news_rules as _R  # noqa: E402

_WEDS = ("mon,tue,wed,thu,sat", _ALL_DAYS, "wed,thu", "wed,thu,fri")


@pytest.mark.parametrize("raw", _WEDS + ("mon,tue,thu,sat", "mon,wed,sat"))
def test_phase3_the_theme_runs_on_wednesday_only_leading_it_and_earnings_follows_in_season(monkeypatch, raw):
    """The owner's weekly theme post: on every posting day of ten years the theme explainer LEADS a WEDNESDAY, with
    earnings right after it while in season, then the Money Map tail and the lesson; and (owner decisions 2026-11-20,
    "if it's a quite week - if we don't have enough data, then use different topic like posting the theme") it is
    MONDAY's fallback right after the Form 4 pair — no other main-lane day holds it. A Monday theme is a quiet Form 4
    week's post; the 28-day rule keeps any two theme posts different themes. Mutation-checked by hand (2026-11-20):
    putting theme_explainer back into the Tuesday or Thursday chain, behind the Money Map on Monday, or earnings ahead
    of it on Wednesday, turned this red."""
    _cadence(monkeypatch, raw)
    weds = mons = 0
    for d, plan in _plans(date(2026, 1, 1), date(2036, 1, 1)):
        if plan.rest_day:
            continue
        if d.weekday() == sel.THEME_WEEKDAY:
            weds += 1
            season = sel.in_earnings_season(d)
            assert plan.chain == ("theme_explainer",) + (("earnings",) if season else ()) + ("money_map", sel.LESSON), d
        elif d.weekday() == 0:
            mons += 1
            assert plan.chain == ("ceo_buys", "insider_buys", "theme_explainer", "money_map", sel.LESSON), d
        else:
            assert "theme_explainer" not in plan.chain, (d, plan)
    assert (weds > 500) == ("wed" in raw), weds          # ten years of Wednesdays when listed, none otherwise
    assert (mons > 500) == ("mon" in raw), mons


def _old_earnings_led(d: date, days) -> bool:
    """The calendar BEFORE phase 3 (the legacy copy's rule, D16): earnings led every in-season Wed / Thu / Fri the
    calendar lists, with a 7-day window."""
    return d.weekday() in (2, 3, 4) and d.weekday() in days and sel.in_earnings_season(d)


@pytest.mark.parametrize("raw", _WEDS)
def test_phase3_no_reporting_day_is_lost_now_that_wednesday_posts_the_theme(monkeypatch, raw):
    """THE PROOF the owner's brief asks for. An earnings post on run day r covers the report days [r − n, r − 1] (n =
    `R.earnings_window_days(r)`). Before phase 3 a Wednesday in season LED with earnings ([W − 7, W − 1]); now it leads
    with the theme, so its earnings is only a fallback. For every calendar that lists Wednesday AND Thursday, over two
    years, every report day an earnings-LED run of the OLD calendar covered is covered by an earnings-LED run of the new
    one: Thursday's eighth window day (W − 7) takes the first day of the Wednesday's window, and the Thursday right after
    a season that ended on its Wednesday leads too (2026-11-25 is such a Wednesday — the season's last day).
    Mutation-checked by hand (2026-11-20): with Thursday's window at 7 days, or without the post-season Thursday, days
    are lost (red)."""
    _cadence(monkeypatch, raw)
    days = sel.post_weekdays()
    assert 2 in days and 3 in days
    old: set = set()
    new: set = set()
    d = date(2026, 1, 1)
    while d < date(2028, 1, 1):
        if _old_earnings_led(d, days):
            old.update(d - timedelta(days=i) for i in range(1, 8))
        plan = sel.plan_for(d)
        if not plan.rest_day and plan.chain[0] == "earnings":
            new.update(d - timedelta(days=i) for i in range(1, _R.earnings_window_days(d) + 1))
        d += timedelta(days=1)
    lost = sorted(x for x in old - new if date(2026, 1, 15) <= x < date(2027, 12, 1))
    assert not lost, lost[:10]
    assert len(old) > 300


def test_phase3_the_thursday_window_and_the_post_season_thursday_are_both_needed(monkeypatch):
    """Not vacuous: with the old 7-day Thursday window, or without the Thursday after a Wednesday season end, the 7-day
    calendar loses report days (the proof above would be red)."""
    _cadence(monkeypatch, _ALL_DAYS)
    days = sel.post_weekdays()

    def lost(window, extra: bool) -> int:
        old, new = set(), set()
        d = date(2026, 1, 1)
        while d < date(2028, 1, 1):
            if _old_earnings_led(d, days):
                old.update(d - timedelta(days=i) for i in range(1, 8))
            leads = d.weekday() in (3, 4) and (sel.in_earnings_season(d) or (
                extra and d.weekday() == 3 and sel.in_earnings_season(d - timedelta(days=1))))
            if leads:
                new.update(d - timedelta(days=i) for i in range(1, window(d) + 1))
            d += timedelta(days=1)
        return len(old - new)

    assert lost(_R.earnings_window_days, True) == 0
    assert lost(lambda d: 7, True) > 0
    assert lost(_R.earnings_window_days, False) > 0
    assert sel.earnings_leads(date(2026, 11, 26)) and not sel.in_earnings_season(date(2026, 11, 26))
    assert _R.earnings_window_days(date(2026, 11, 26)) == 8 and _R.earnings_window_days(date(2026, 11, 27)) == 7


def test_phase3_the_post_season_thursday_needs_a_wednesday_in_the_calendar(monkeypatch):
    """On a calendar WITHOUT Wednesday nothing moved (no Wednesday earnings run to replace): the Thursday after the
    season keeps its Money Map day — the default calendar's plans are the legacy plans minus the theme."""
    _cadence(monkeypatch, "mon,tue,thu,sat")
    thu = date(2026, 11, 26)
    assert sel.plan_for(thu) == sel.DayPlan(False, ("money_map", sel.LESSON), "thursday_off")
    _cadence(monkeypatch, "mon,tue,wed,thu,sat")
    assert sel.plan_for(thu) == sel.DayPlan(False, ("earnings", "money_map", sel.LESSON), "thursday_earnings")


# ── owner decision 2026-11-27: ONE quiet-week backup theme a week ("1 backup theme a week (Recommended)") ────────────────


def test_week_cap_the_lead_is_exactly_the_main_chain_that_opens_on_the_theme(monkeypatch):
    """`theme_is_fallback` says "not a backup" for exactly the main-lane days whose chain OPENS on the theme (Wednesday's
    lead, every posting calendar holding Wednesday) — every other theme step of either lane is a backup; and
    `theme_week` is the Monday..Sunday week holding the day, both ends inclusive, for ten years of days."""
    _cadence(monkeypatch, _ALL_DAYS)
    assert sel.THEME_FALLBACKS_PER_WEEK == 1
    leads = 0
    for d, plan in _plans(date(2026, 1, 1), date(2036, 1, 1)):
        lead = plan.chain[:1] == ("theme_explainer",)
        leads += lead
        assert sel.theme_is_fallback(d, main_lane=True) is (not lead), d
        assert sel.theme_is_fallback(d, main_lane=False) is True, d             # the spotlight lane never leads
        start, end = sel.theme_week(d)
        assert start.weekday() == 0 and end - start == timedelta(days=6) and start <= d <= end, d
    assert leads > 500
    # the ET week's edges: a Sunday closes the week its Monday opened; the next Monday opens a new one
    sun, mon = date(2026, 11, 22), date(2026, 11, 23)
    assert sel.theme_week(sun) == (date(2026, 11, 16), sun) and sel.theme_week(mon) == (mon, date(2026, 11, 29))


# ── Replacement runs (migration 215, owner decision 2026-11-27: "🔄 Next company") ────────────────────────────────────


@pytest.mark.parametrize("value, on", [(True, True), (False, False), ("true", False), (1, False), (None, False)])
def test_replacement_on_is_true_only_for_an_exact_true(monkeypatch, value, on):
    from app.config import Settings

    assert Settings.model_fields["MARKETING_REPLACE_ENABLED"].default is False          # off until switched on
    monkeypatch.setattr(sel.settings, "MARKETING_REPLACE_ENABLED", value)
    assert sel.replacement_on() is on


def test_a_replacement_chain_is_money_map_then_skip_never_the_lesson():
    from app.schemas import marketing as schemas

    assert schemas.REPLACEABLE_SERIES == ("money_map",) and set(schemas.REPLACEABLE_SERIES) <= sel.SHIPPED_SERIES
    on = frozenset({"money_map", "ceo_buys"})
    assert sel.replacement_chain(frozenset({"A", "C", "F"}), on) == ("money_map", sel.SKIP)
    assert sel.replacement_chain(frozenset({"F"}), frozenset({"money_map"})) == ("money_map", sel.SKIP)
    for classes, series in ((frozenset({"A", "C"}), on), (frozenset({"A"}), on),
                            (frozenset({"A", "C", "F"}), frozenset({"ceo_buys"})), (frozenset(), frozenset())):
        assert sel.replacement_chain(classes, series) == (sel.SKIP,), (classes, series)
    assert sel.LESSON not in sel.replacement_chain(frozenset({"A", "C", "F"}), on)


@pytest.mark.parametrize("classes, series, expected", [
    ("A,C,F", "ceo_buys,money_map", ("money_map", "skip")),
    ("A,C,F", "ceo_buys,insider_buys", ("skip",)),
    ("A,C", "money_map", ("skip",)),
    ("A", "money_map", ("skip",)),                       # the lesson alone: MARKETING_NEWS_SERIES is not even read
    ("A,C,F", "", ("skip",)),
])
def test_the_replacement_chain_now_reads_the_two_switches(monkeypatch, classes, series, expected):
    monkeypatch.setattr(sel.settings, "MARKETING_CONTENT_CLASSES", classes)
    monkeypatch.setattr(sel.settings, "MARKETING_NEWS_SERIES", series)
    assert sel.replacement_chain_now() == expected


# ── Replacement runs (migration 215), slice B3: the build's plan — Money Map or the skip, never the calendar ──────────


def test_the_replacement_plan_reason_is_its_own_and_never_a_calendar_plan():
    """`script_service._select_replacement` records plan `replacement`: no day's calendar ever produces it, on either
    lane, so a replacement's trail can never be read as a day's own selection (and the other way round)."""
    assert sel.REPLACEMENT_PLAN_REASON == "replacement"
    start = date(2026, 1, 1)
    reasons = set()
    for i in range(366 * 2):
        d = start + timedelta(days=i)
        reasons.add(sel.plan_for(d, weekdays=range(7)).reason)
        reasons.add(sel.spotlight_plan_for(d, weekdays=range(7)).reason)
    assert sel.REPLACEMENT_PLAN_REASON not in reasons and len(reasons) > 5


def test_a_replacement_chain_never_holds_a_calendar_series_whatever_the_switches_list():
    """Every shipped series listed, every class on: the replacement chain is still exactly (money_map, SKIP) — the
    day's calendar (the CEO roundup a Monday leads with, the 13F spotlight a Saturday's spotlight leads with, the
    weekly theme, earnings) never reaches it, and neither does the lesson. Each replaceable series is a known, shipped
    class-F series (the replacement posts a company FACT, never a filing about a person)."""
    from app.schemas import marketing as schemas

    every = frozenset(sel.SHIPPED_SERIES)
    assert sel.replacement_chain(frozenset({"A", "C", "F"}), every) == ("money_map", sel.SKIP)
    assert sel.replacement_chain(frozenset({"A", "B", "C", "F", "Z"}), every | {"bogus"}) == ("money_map", sel.SKIP)
    for sid in schemas.REPLACEABLE_SERIES:
        assert sid in sel.SERIES_BY_ID and sid in sel.SHIPPED_SERIES and sel.content_class_of(sid) == "F"
    for d in (date(2026, 11, 16), date(2026, 11, 21), date(2026, 11, 18), date(2026, 11, 19)):
        calendar = {s for s in sel.plan_for(d, weekdays=range(7)).chain} | {
            s for s in sel.spotlight_plan_for(d, weekdays=range(7)).chain}
        assert set(sel.replacement_chain(frozenset({"A", "C", "F"}), every)) & (calendar - {"money_map", sel.SKIP}) \
            == set(), d


# ══ 2026-12-05: checklist and question_hook retired (owner: "retiring checklist and re-routing earnings and
# question_hook: do what you need to … the goal is the have more users view and follow") ═══════════════════════

def test_the_retired_templates_are_still_registered_but_never_picked():
    """A stored row's template_id resolves for good (TEMPLATES_BY_ID, the class registry), but the rotation never
    picks a retired template again — for every kind, every ordinal, narrowed or not, even when asked for by name."""
    assert sel.RETIRED_TEMPLATE_IDS == {"checklist", "question_hook"}
    assert sel.RETIRED_TEMPLATE_IDS <= set(sel.TEMPLATES_BY_ID)
    for kind in ("money_moves", "journey"):
        for o in range(-400, 400):
            assert choose_template(kind, o) not in sel.RETIRED_TEMPLATE_IDS, (kind, o)
            assert choose_template(kind, o, sel.LESSON_TEMPLATE_IDS) == "myth_vs_fact", (kind, o)
            assert choose_template(kind, o, ["checklist", "question_hook"]) not in sel.RETIRED_TEMPLATE_IDS


def test_with_a_news_class_on_every_weekly_lesson_is_a_myth_vs_fact():
    assert sel.LESSON_TEMPLATE_IDS == ("myth_vs_fact",)
    pool = _pool(7, "journey") + _pool(7, "money_moves")
    picked = {choose(pool, d, templates=sel.LESSON_TEMPLATE_IDS).template_id
              for d in _posting_days(EPOCH - timedelta(days=100), 300)}
    assert picked == {"myth_vs_fact"}


def test_retiring_falls_back_to_every_eligible_template_rather_than_none(monkeypatch):
    """If a kind's only templates were all retired, the rotation still returns one that fits the kind."""
    monkeypatch.setattr(sel, "RETIRED_TEMPLATE_IDS", frozenset(t.id for t in TEMPLATES))
    assert choose_template("journey", 3) in {t.id for t in TEMPLATES if "journey" in t.kinds}
