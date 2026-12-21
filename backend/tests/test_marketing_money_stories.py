"""Money stories: the surprise finder, the five-company walk, and the pictures (no network, no voice, no ffmpeg)."""

from __future__ import annotations

import dataclasses
import json
import math
import random
import re
from pathlib import Path

import pytest

from app.services.marketing import money_stories as M
from marketing import story_video as V

B = 1e9


def msft(**kw):
    base = dict(symbol="MSFT", name="Microsoft", fiscal_year="2026", revenue=331.84 * B, net_income=133.75 * B,
                cost_of_sales=106.37 * B, operating_profit=155.24 * B,
                sources=(("Server products and cloud services", 129.4 * B),
                         ("Microsoft 365 Commercial products and cloud services", 101.9 * B), ("XBOX", 21.9 * B),
                         ("LinkedIn", 19.9 * B), ("Windows and Devices", 16.9 * B), ("Other", 41.84 * B)))
    return M.CompanyMoney(**{**base, **kw})


def total(sym, rev, net, cos=None, fy="2025", name=None):
    return M.CompanyMoney(sym, name or sym.title(), fy, rev * B, net * B, None if cos is None else cos * B)


KO, PEP = total("KO", 47.94, 13.11, 18.4, name="Coca-Cola"), total("PEP", 93.92, 8.24, 43.07, name="PepsiCo")
WMT, COST = total("WMT", 713.16, 21.89, 535.39, "2026", "Walmart"), total("COST", 303.15, 9.23, 264.28, "2026", "Costco")
AMZN = total("AMZN", 716.92, 77.67, 356.4, name="Amazon")


def test_one_company_opens_with_a_question_holding_the_number_and_every_sum_is_100():
    s = M.one_company(msft())
    assert isinstance(s, M.Story) and s.kind == "not_only"
    sp = s.spec
    first = sp["lines"][0]["text"]
    assert first.endswith("?") and "just five of every hundred" in first and sp["hook"]["big"] == "$5"
    assert sum(int(b["amount"][1:]) for b in sp["blocks"]) == 100
    assert sum(c["n"] for c in sp["costs"]) + sp["left"]["n"] == 100
    assert sp["blocks"][-1]["gold"] and sp["blocks"][sp["top"]]["label"] == "Cloud & servers"
    assert json.loads(json.dumps(sp)) == sp


@pytest.mark.parametrize("change,reason", [
    ({"revenue": 0.0}, "revenue_unusable"), ({"revenue": float("nan")}, "revenue_unusable"),
    ({"revenue": None}, "revenue_unusable"), ({"net_income": None}, "net_income_unusable"),
    ({"net_income": 900 * B}, "net_income_unusable"), ({"fiscal_year": ""}, "fiscal_year_unusable"),
    ({"sources": ()}, "no_parts"), ({"sources": (("Windows and Devices", float("inf")),)}, "parts_unusable"),
    ({"sources": (("Windows and Devices", -1.0),)}, "parts_unusable"),
    ({"sources": ((None, 5.0 * B),)}, "parts_unusable"),
    ({"sources": (("LinkedIn", 400 * B),)}, "parts_above_revenue"),
    ({"operating_profit": None}, "no_cost_split"), ({"cost_of_sales": 0.0}, "no_cost_split"),
    ({"operating_profit": -5 * B}, "nothing_left"), ({"operating_profit": 300 * B}, "cost_split_inconsistent"),
    ({"cost_of_sales": 1 * B}, "cost_too_small_to_draw"),
])
def test_a_company_with_bad_or_untellable_figures_is_skipped_with_its_reason(change, reason):
    got = M.one_company(msft(**change))
    assert isinstance(got, M.Refused) and got.reason == reason


def test_no_surprise_means_no_video_and_no_dull_question():
    c = msft(symbol="NKE", name="Nike", sources=(("Footwear", 218 * B), ("Apparel", 113.84 * B)))
    assert M.one_company(c) == M.Refused(("NKE",), "no_strong_surprise")


def test_a_line_people_know_that_is_now_the_biggest_by_far_is_not_called_small():
    c = msft(sources=(("Windows and Devices", 250 * B), ("LinkedIn", 81.84 * B)))
    assert M.one_company(c) == M.Refused(("MSFT",), "no_strong_surprise")


def test_an_unreadable_filed_label_is_folded_never_drawn():
    c = msft(sources=(("Server products and cloud services", 250 * B), ("QCT", 40 * B), ("Windows and Devices", 17 * B),
                      ("A segment with a name far too long to be drawn", 24.84 * B)))
    s = M.one_company(c)
    assert isinstance(s, M.Story)
    assert [b["label"] for b in s.spec["blocks"]] == ["Cloud & servers", "Everything else", "Windows & devices"]


def test_mostly_unknown_parts_are_refused():
    c = msft(sources=(("Server products and cloud services", 120 * B), ("Windows and Devices", 17 * B), ("QCT", 194 * B)))
    assert M.one_company(c).reason == "mostly_everything_else"


def test_each_named_part_rounds_the_ordinary_way_and_everything_else_takes_the_slack():
    c = msft(symbol="GOOGL", name="Alphabet", revenue=100 * B, net_income=33 * B, cost_of_sales=40 * B,
             operating_profit=32 * B,
             sources=(("Google Search & other", 55.7 * B), ("Google Cloud", 14.6 * B),
                      ("Google subscriptions, platforms, and devices", 11.9 * B), ("YouTube ads", 10 * B), ("Other", 7.8 * B)))
    s = M.one_company(c)
    assert s.spec["sum"] == "$56 + $15 + $19 + $10"
    assert s.spec["foot"][0].startswith("Alphabet annual report")


def test_split_100_always_adds_up_on_random_figures():
    rng = random.Random(7)
    for _ in range(500):
        v = [rng.random() ** 4 * 10 ** rng.randint(-3, 12) for _ in range(rng.randint(1, 7))]
        if sum(v) > 0:
            got = M.split_100(v)
            assert sum(got) == 100 and all(abs(g - 100 * x / math.fsum(v)) < 1.0 for g, x in zip(got, v))
    for bad in ([], [0.0], [1, -1], [float("nan")]):
        with pytest.raises(ValueError):
            M.split_100(bad)


def test_numbers_are_said_and_drawn_the_same():
    assert M.say_int(0) == "zero" and M.say_int(40) == "forty" and M.say_int(713) == "seven hundred thirteen"
    assert (M.say_billions(21.89 * B), M.draw_billions(21.89 * B)) == ("twenty-one point nine billion", "$21.9B")
    assert (M.say_billions(10.98 * B), M.draw_billions(10.98 * B)) == ("eleven billion", "$11B")
    assert (M.say_billions(713.16 * B), M.draw_billions(713.16 * B)) == ("seven hundred thirteen billion", "$713B")
    assert M.draw_billions(99.96 * B) == "$100B" and M.say_billions(99.96 * B) == "one hundred billion"


def test_two_rivals_show_real_dollars_and_a_reason_for_each():
    s = M.pair(PEP, KO)
    assert isinstance(s, M.Story) and s.kind == "bigger_loses" and s.template == "money_rivals"
    said = [x["text"] for x in s.spec["lines"]]
    assert said[0] == "PepsiCo takes in about twice as much money as Coca-Cola."
    assert said[1] == "So why does Coca-Cola make more profit?"
    assert "snacks" in said[2] and "syrup" in said[3]
    assert said[4] == "So Coca-Cola keeps more of each dollar. Thirteen point one billion in profit, against eight point two."
    assert s.spec["revenue"] == ["$93.9B", "$47.9B"] and s.spec["profit"] == ["$8.2B", "$13.1B"]


def test_the_same_revenue_and_the_same_slice_have_their_own_question():
    s = M.pair(WMT, AMZN)
    assert s.kind == "same_revenue" and "more than three times the profit" in s.spec["lines"][1]["text"]
    assert "goods cost seventy-five. stores, staff and other bills take the rest." in s.spec["lines"][2]["text"].lower()
    s = M.pair(COST, WMT)
    assert s.kind == "same_slice" and s.template == "money_pair" and s.spec["keeps"] == ["$3", "$3"]
    said = " ".join(x["text"] for x in s.spec["lines"])
    assert "both keep about three" in said and "more than twice as much" in said
    assert "final circles to scale" in s.spec["foot"][0]


@pytest.mark.parametrize("a,b,reason", [
    (KO, WMT, "not_rivals"), (KO, KO, "not_rivals"), (KO, total("HD", 164.7, 14.2), "not_rivals"),
    (dataclasses.replace(KO, symbol="XYZ"), PEP, "not_rivals"),
    (KO, PEP, "no_strong_surprise"),                                         # the wrong way round
    (PEP, total("KO", 47.94, 8.25), "no_strong_surprise"),                   # nearly the same profit
    (PEP, total("KO", 47.94, -5), "no_profit"), (PEP, total("KO", 47.94, 0.0), "no_profit"),
    (PEP, dataclasses.replace(KO, fiscal_year="2028"), "fiscal_years_apart"),
    (PEP, dataclasses.replace(KO, fiscal_year="2026"), "no_reason"),         # the reason was read in another 10-K
    (total("MSFT", 331.8, 133.7), total("AAPL", 478.8, 160.0), "no_strong_surprise"),   # bigger AND better
    (COST, total("WMT", 713.16, 15.0, 535.39, "2026"), "no_strong_surprise"),
    (total("TGT", 104.8, 3.6, 75.5), total("COST", 303.15, 7.7, 264.28), "no_strong_surprise"),   # 3.4 % is not 2.5 %
    (total("COST", 300, 4.6, 264), total("TGT", 240, 5.9, 170), "no_strong_surprise"),            # both draw $2
    (COST, total("WMT", 480, 14.7, 360, "2026"), "no_strong_surprise"),                           # same slice, 1.6x
])
def test_a_weak_or_misleading_match_up_is_refused_with_its_reason(a, b, reason):
    got = M.pair(a, b)
    assert isinstance(got, M.Refused) and got.reason == reason


@pytest.mark.parametrize("x,said", [
    (1.75, "nearly twice"), (1.94, "about twice"), (2.0, "about twice"), (2.26, "more than twice"),
    (2.5, "more than twice"), (2.75, "nearly three times"), (2.9, "about three times"), (3.55, "more than three times"),
    (9.2, "about nine times"),
])
def test_times_is_true_for_the_figure_behind_it(x, said):
    assert M._times(x) == said


def test_the_size_of_the_gap_decides_the_question():
    sbux = total("SBUX", 37.94, 2.53, fy="2026", name="Starbucks")
    mcd = total("MCD", 26.86, 8.56, name="McDonald's")
    s = M.pair(sbux, mcd)
    assert s.spec["lines"][0]["text"] == "Starbucks takes in about eleven billion dollars more than McDonald's."
    assert "more than three times the profit" in s.spec["lines"][1]["text"]
    for rev, kind in ((82.0, "bigger_loses"), (84.5, None), (94.0, None), (95.5, "same_revenue"), (104.5, "same_revenue"),
                      (106.0, None)):
        got = M.pair(total("PEP", 100, 8, name="PepsiCo"), total("KO", rev, 20, name="Coca-Cola"))
        assert (got.kind if isinstance(got, M.Story) else None) == kind, rev
    weak = M.pair(total("PEP", 100, 8, name="PepsiCo"), total("KO", 100, 11, name="Coca-Cola"))
    assert isinstance(weak, M.Refused)                                        # the same revenue, 1.4x the profit


def test_the_ending_answers_the_question_and_never_contradicts_the_picture():
    grocer = msft(symbol="TGT", name="Target", revenue=104.78 * B, net_income=3.7 * B, cost_of_sales=75.5 * B,
                  operating_profit=12 * B, sources=(("Food & beverage", 24.1 * B), ("Household essentials", 18 * B),
                                                     ("Hardlines", 15.8 * B), ("Apparel & accessories", 15.7 * B),
                                                     ("Home furnishings & decor", 15.6 * B), ("Beauty", 13.2 * B)))
    s = M.one_company(grocer)
    drawn = {b["label"]: int(b["amount"][1:]) for b in s.spec["blocks"]}
    assert s.kind == "not_only" and drawn["Everything else"] > drawn["Food & drinks"]
    assert s.spec["lines"][-2]["text"] == "So food and drinks bring in more than clothes and accessories."
    for make in SPECS.values():
        assert "somewhere else" not in json.dumps(make())


def test_every_pair_of_rivals_can_be_drawn(logo):
    names = {"PG": "Procter & Gamble", "GM": "General Motors", "F": "Ford Motor", "MDLZ": "Mondelez International", "UPS": "United Parcel Service",
             "VZ": "Verizon Communications", "AMD": "Advanced Micro Devices", "LULU": "Lululemon Athletica",
             "MCD": "McDonald's", "SBUX": "Starbucks", "ABNB": "Airbnb", "GOOGL": "Alphabet", "CRM": "Salesforce"}
    for p in M.RIVALS:
        x, y = sorted(p)
        s = M.pair(total(x, 100, 10, 70, name=names.get(x)), total(y, 240, 24, 168, name=names.get(y)))
        assert isinstance(s, M.Story), (x, y, s)
        V.preflight(s.spec, [logo, logo])


def test_every_reviewed_reason_fits_names_its_year_and_holds_no_unexplained_number():
    for sym, (year, said, drawn) in M.WHY.items():
        assert re.fullmatch(r"20\d\d", year) and said.endswith(".") and not re.search(r"\d", said + drawn), sym
        assert any(sym in p for p in M.RIVALS), sym
    assert all(len(p) == 2 for p in M.RIVALS)


def test_costs_are_called_costs():
    for c, words in ((msft(), "Cost of what it sells"), (msft(symbol="TSLA"), "Cost of making"),
                     (msft(symbol="TGT"), "Cost of the goods"), (msft(symbol="META"), "Cost of its services")):
        drawn, said = M._cost_words(c.symbol)
        assert drawn == words and "cost" in said
    sp = M.one_company(msft()).spec
    assert [x["label"] for x in sp["costs"]] == ["Cost of what it sells", "Running costs"]
    assert "making what it sells" not in json.dumps(sp)


def test_rank_skips_lately_used_names_and_the_line_up_takes_turns():
    stories, refused = M.rank([msft(), KO, PEP, msft()])
    assert [s.symbols for s in stories] == [("MSFT",), ("PEP", "KO")]
    assert {r.symbols[0] for r in refused} == {"KO", "PEP"}
    assert [s.symbols for s in M.rank([msft(), KO, PEP], used={"PEP"})[0]] == [("MSFT",)]
    same = [M.Story("money_pair", "thin_slice", (x, "WMT"), 90, {}) for x in ("KO", "NFLX", "PG")]
    one = M.Story("money_one", "not_only", ("MSFT",), 60, {})
    assert [s.symbols for s in M.line_up(same + [one], 9, max_uses=2)] == [("KO", "WMT"), ("MSFT",), ("NFLX", "WMT")]
    assert [s.symbols for s in M.line_up(same, 9, max_uses=2)] == [("KO", "WMT")]      # never Walmart twice running


def _ranked(n):
    return [M.Story("money_one", "not_only", (f"S{i}",), 99 - i, {}) for i in range(n)]


@pytest.mark.asyncio
async def test_the_first_company_that_passes_wins_and_the_walk_stops_at_five():
    seen = []

    async def third(s):
        seen.append(s.symbols[0])
        return s if len(seen) == 3 else M.Refused(s.symbols, "no_strong_surprise")

    p = await M.pick_first(_ranked(9), third)
    assert p.story.symbols == ("S2",) and len(p.tried) == 2 and seen == ["S0", "S1", "S2"]
    seen.clear()

    async def never(s):
        seen.append(s.symbols[0])
        return M.Refused(s.symbols, "money_map_stale")

    p = await M.pick_first(_ranked(9), never)
    assert p.story is None and len(seen) == M.MAX_COMPANY_TRIES == 5 and not p.outage
    assert [r.reason for r in p.tried] == ["money_map_stale"] * 5
    p = await M.pick_first([], never)
    assert p.story is None and p.tried == () and not p.outage


@pytest.mark.asyncio
async def test_a_dead_source_is_an_outage_never_nothing_qualified():
    async def down(s):
        raise RuntimeError("feed down")

    async def mixed(s):
        if s.symbols == ("S0",):
            raise RuntimeError("feed down")
        return None                    # an answer that is neither is never taken for a pass

    p = await M.pick_first(_ranked(9), down)
    assert p.story is None and p.outage and {r.reason for r in p.tried} == {"source_unavailable"}
    p = await M.pick_first(_ranked(9), mixed)
    assert p.story is None and not p.outage and p.tried[1].reason == "recheck_unreadable"


def test_a_partial_breakdown_is_refused_and_sales_between_parts_never_become_blocks():
    bd = {"fiscal_year": "2025", "reported_revenue": 52.9 * B, "net_income": -0.3 * B, "cost_of_sales": 34 * B,
          "operating_expense": 20 * B, "revenue_sources": [{"name": "Client Computing Group", "value": 32 * B}]}
    assert M.from_breakdown("INTC", "Intel", {**bd, "degraded": ["x"]}).reason == "source_partial"
    assert M.from_breakdown("INTC", "Intel", {**bd, "intersegment_eliminations": 17.7 * B}).sources == ()
    assert M.from_breakdown("INTC", "Intel", {}).reason == "revenue_unusable"


# ── the pictures ──────────────────────────────────────────────────────────────

@pytest.fixture
def logo(tmp_path):
    from PIL import Image
    p = tmp_path / "logo.png"
    Image.new("RGBA", (250, 90), (20, 90, 200, 255)).save(p)
    return p


def _scene(spec, logo):
    words, t = [], 0.0
    for ln in spec["lines"]:
        ws = []
        for w in ln["text"].split():
            ws.append((w, t, t + .3))
            t += .34
        words.append(ws)
        t += .3
    return V.scene(spec, [logo] * len(spec["symbols"]), words, t + .75), t + .75


SPECS = {
    "not_only": lambda: M.one_company(msft()).spec, "same_slice": lambda: M.pair(COST, WMT).spec,
    "bigger_loses": lambda: M.pair(PEP, KO).spec, "same_revenue": lambda: M.pair(WMT, AMZN).spec,
    "a_little_bigger": lambda: M.pair(total("SBUX", 37.91, 2.53, fy="2026", name="Starbucks"),
                                      total("MCD", 26.89, 8.56, name="McDonald's")).spec,
    "one_thing": lambda: M.one_company(msft(symbol="META", name="Meta", sources=(("Advertising", 324 * B),))).spec,
    "thin": lambda: M.one_company(msft(symbol="WMT", name="Walmart", revenue=713.16 * B, net_income=21.9 * B,
                                       cost_of_sales=535.39 * B, operating_profit=29.8 * B, sources=(
                                           ("Walmart U S", 483 * B), ("Walmart International", 130 * B),
                                           ("Sams Club", 93 * B)))).spec,
    "beaten": lambda: M.one_company(msft(symbol="KO", name="Coca-Cola", revenue=47.94 * B, net_income=13.1 * B,
                                         cost_of_sales=18.4 * B, operating_profit=13.8 * B, sources=(
                                             ("Concentrate operations", 28.5 * B),
                                             ("Finished product operations", 19.44 * B)))).spec,
}


@pytest.mark.parametrize("name", SPECS)
def test_every_layout_fits_and_stays_clear_of_the_apps_buttons(name, logo):
    import numpy as np
    sc, end = _scene(SPECS[name](), logo)
    t = 2.75                                                    # after the falling bills, which carry no figure
    while t < end:
        a = np.asarray(sc.frame(t)).astype(int)
        ink = np.abs(a - np.array(V.INK)).max(axis=2) > 40
        assert not ink[900:, 900:].any(), f"{name}: ink under the buttons at {t:.2f}s"
        assert not ink[1600:].any(), f"{name}: ink below the footer at {t:.2f}s"
        if t > 4:
            assert not ink[:270].any(), f"{name}: ink above the safe line at {t:.2f}s"
        t += .9


def test_the_renderer_refuses_what_it_cannot_draw_honestly(logo):
    spec = SPECS["not_only"]()
    for change in ({"version": "x"}, {"template": "x"}, {"left": {**spec["left"], "n": 9}},
                   {"blocks": [{**spec["blocks"][0], "label": "W" * 60}] + spec["blocks"][1:]},
                   {"blocks": [{**spec["blocks"][0], "amount": "$12"}] + spec["blocks"][1:]}):
        with pytest.raises(V.StoryRefused):
            V.preflight({**spec, **change}, [logo])
    with pytest.raises(V.StoryRefused):
        V.scene(spec, [logo], [[("a", 0, 1)]], 3)


def test_no_price_advice_or_person_word_can_reach_a_line():
    for make in SPECS.values():
        said = " ".join(x["text"] for x in make()["lines"]).lower()
        assert not re.search(r"\b(buy now|sell|stock|share price|invest in|undervalued|should)\b", said)


def test_nothing_in_the_daily_run_uses_it_yet():
    from pathlib import Path
    root = Path(M.__file__).parent
    assert [p.name for p in root.glob("*.py") if p.name != "money_stories.py" and "money_stories" in p.read_text()] == []
    assert "story_video" not in (Path(V.__file__).parent / "main.py").read_text()


# ── the week's picked stories, each with its own drawing (marketing/story_scenes.py, 2026-12-20) ────────────────

from marketing import story_scenes as SC  # noqa: E402

PICKED = {s["template"]: s for s in json.loads(
    (Path(__file__).parent / "data" / "marketing_story_scenes_2026_12_21.json").read_text())}


@pytest.fixture()
def square(tmp_path):
    from PIL import Image
    p = tmp_path / "logo.png"
    Image.new("RGBA", (200, 200), (200, 30, 40, 255)).save(p)
    return p


def test_every_picked_scene_has_a_checked_spec():
    assert set(PICKED) == set(SC.SCENES)


@pytest.mark.parametrize("name", sorted(PICKED))
def test_a_picked_story_draws_every_moment_and_its_picture_inside_the_platform_buttons(name, square, tmp_path):
    import numpy as np
    from PIL import Image
    spec = PICKED[name]
    logos = [square] * len(spec["symbols"])
    V.preflight(spec, logos)
    words, end = V._clock(spec)
    sc = V.scene(spec, logos, words, end)
    for w in words:                                  # one frame in the middle of every line
        a = np.asarray(sc.frame((w[0][1] + w[-1][2]) / 2)).astype(int)
        ink = np.abs(a - np.array(V.INK)).sum(axis=2) > 24
        assert not ink[900:, 900:].any(), "drawn under the platform's buttons"
        assert not ink[1625:].any() and not ink[:, :40].any()
        if w is not words[0]:                        # only the opening's falling bills start above the frame
            assert not ink[:260].any()
    assert (np.asarray(sc.frame(end - .01)) != np.asarray(sc.frame(0))).mean() < .02      # it ends where it starts
    out = tmp_path / "p.jpg"
    V.still(spec, logos, out)
    with Image.open(out) as im:
        assert im.size == V.STILL_SIZE and im.format == "JPEG"


@pytest.mark.parametrize("name", sorted(PICKED))
def test_a_picked_story_is_a_question_first_and_never_says_what_our_posts_never_say(name):
    from app.services.marketing import studio_rules as R
    spec = PICKED[name]
    lines = [ln["text"] for ln in spec["lines"]]
    assert lines[0].endswith("?") and lines[-1].startswith("Follow for the next")
    assert spec["foot"][-1] == "Not investment advice · AI voice"
    assert [R.wording_problems(x) for x in lines[:-1]] == [[]] * (len(lines) - 1)


def test_a_reworded_line_or_a_missing_one_is_refused_not_drawn_out_of_step(square):
    spec = PICKED["father_and_son"]
    for change in (lambda ls: ls.pop(2), lambda ls: ls[4].update(text="But earlier both sold more than that.")):
        bad = json.loads(json.dumps(spec))
        change(bad["lines"])
        with pytest.raises(V.StoryRefused):
            V.preflight(bad, [square])


def test_the_pictures_are_to_scale():
    assert sum(r[0] for r in SC.TrustList.ROWS) == 100

    class Count:
        n = 0.0

        def rectangle(self, b, fill):
            self.n += (b[2] - b[0]) / 19
    for n in (10, 21.4308, 300):
        c = Count()
        SC.squares(c, 0, 0, n, SC.RED, 1, 20)
        assert c.n == pytest.approx(n, abs=.06)


def test_the_owners_cut_lines_stay_out_of_every_picked_story():
    """2026-12-20: "remove 'the filing doesn't say why'" and "no need to mention late 45 days, this video and the rest"."""
    said = json.dumps(list(PICKED.values())) + Path(SC.__file__).read_text()
    assert not re.search(r"say why|no reason|forty-five days|45 days", said)
    assert not re.search(r'"[^"\n]*\b(sold|bought)\b[^"\n]*"', Path(SC.__file__).read_text().split("class FiveMembers")[1].split("class FirstPurchase")[0])


# ── the post picture in the Money Map frame (owner 2026-12-20: "Redo all nine", "add stock code") ─────────────────


def _framed(spec, logos, tmp_path):
    from PIL import Image
    from marketing import story_frame as SF
    fr = SF.derive(spec)
    assert fr is not None, "a story without a frame would fall back to the old picture"
    out = tmp_path / "f.jpg"
    V.still(spec, logos, out)
    with Image.open(out) as im:
        assert im.size == V.STILL_SIZE and im.format == "JPEG"
    assert out.stat().st_size <= 950_000
    return fr


@pytest.mark.parametrize("name", sorted(n for n in PICKED if "frame" in PICKED[n]))
def test_every_framed_scene_draws_its_picture_and_names_each_company_with_its_code(name, square, tmp_path):
    spec = PICKED[name]
    fr = _framed(spec, [square] * len(spec["symbols"]), tmp_path)
    assert fr["badge"] != "logo" or fr["code"] in spec["symbols"] or fr["code"].replace(".", "-") in spec["symbols"]
    for c in fr["cards"]:
        if c["kind"] == "list":
            for logo, name_, code, *_ in c["rows"]:
                if logo is not None:                       # a company: its stock code is shown beside its name
                    assert code and code.replace(".", "-") == spec["symbols"][logo], name_


def test_money_one_and_rivals_derive_their_frame_from_their_own_figures(square, tmp_path):
    one = M.one_company(msft())
    fr = _framed(one.spec, [square], tmp_path)
    assert fr["code"] == "MSFT" and fr["title"][1] == "MICROSOFT MONEY?"
    shown = [r[2] for r in fr["cards"][0]["rows"]]
    assert sorted(shown) == sorted(b["amount"] for b in one.spec["blocks"])
    two = M.pair(PEP, KO)
    fr = _framed(two.spec, [square, square], tmp_path)
    assert fr["title"] == ["PEPSICO TAKES IN MORE.", "COCA-COLA MAKES MORE."] and fr["code"] == "PEP · KO"
    circ = fr["cards"][0]["rows"]
    assert [r[2] for r in circ] == ["$93.9B", "$47.9B"] and [r[4] for r in circ] == ["$8.2B", "$13.1B"]
    assert fr["callout"][0] == "So Coca-Cola keeps more"


def test_the_same_slice_pair_keeps_the_older_picture(square, tmp_path):
    from marketing import story_frame as SF
    s = M.pair(COST, WMT)
    assert s.template == "money_pair" and SF.derive(s.spec) is None
    V.still(s.spec, [square, square], tmp_path / "p.jpg")


@pytest.mark.parametrize("bad", [
    "x", {}, {"tag": "NEWS!", "title": ["A", "B"], "sub": "", "badge": None, "cards": [{"kind": "bars"}]},
    {"tag": "LEARN", "title": ["A"], "sub": "", "badge": None, "cards": [{"kind": "bars"}]},
    {"tag": "LEARN", "title": ["A", "B"], "sub": "", "badge": "face", "cards": [{"kind": "bars"}]},
    {"tag": "LEARN", "title": ["A", "B"], "sub": "", "badge": None, "cards": []},
    {"tag": "LEARN", "title": ["A", "B"], "sub": "", "badge": None, "cards": [{"kind": "pie"}]},
    {"tag": "LEARN", "title": ["A", "B"], "sub": "", "badge": None, "cards": [{"kind": "bars"}], "callout": ["a", "b"]},
])
def test_a_malformed_frame_is_refused(bad):
    from marketing import story_frame as SF
    with pytest.raises(V.StoryRefused):
        SF.check_frame(bad)


def test_cards_taller_than_the_page_or_a_word_too_wide_are_refused_never_clipped(square, tmp_path):
    from marketing import story_frame as SF
    rows = [[f"Row {i}", None, "$1", 1, "green"] for i in range(5)]
    fr = {"tag": "LEARN", "title": ["A", "B"], "sub": "s", "badge": None, "cards": [{"kind": "bars", "title": "t", "rows": rows}] * 3}
    with pytest.raises(V.StoryRefused, match="picture_too_tall"):
        SF.draw(fr, [], ["foot", "x"])
    fr = {"tag": "LEARN", "title": ["A" * 80, "B"], "sub": "s", "badge": None, "cards": [{"kind": "bars", "title": "t", "rows": rows[:1]}]}
    with pytest.raises(V.StoryRefused, match="text_too_wide"):
        SF.draw(fr, [], ["foot", "x"])
    fr = {"tag": "LEARN", "title": ["A", "B"], "sub": "s", "badge": None,
          "cards": [{"kind": "bars", "title": "t", "rows": [["r", None, "$1", 1, "pink"]]}]}
    with pytest.raises(V.StoryRefused, match="frame_colour"):
        SF.draw(fr, [], ["foot", "x"])
