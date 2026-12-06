"""The animated Money Map's pure picker (`app/services/marketing/money_map_anim.py`, owner 2026-12-06: "Yes, as
recommended"): the 64-word cap and its drop order (decision (e): L3 shortens BEFORE the teaching line drops; then L2's
part; a restore pass), the SIGN-AWARE teaching-line eligibility (ported from the approved mock's
`series_a/r3/test_sign_rules.py`, its 23 fixture checks), the sha256 pick that skips the last three spoken lines, the
cost-ghost rows and the ring each line draws. Pure: no I/O, no network, no settings."""
from __future__ import annotations

import ast
import copy
import hashlib
import inspect
from pathlib import Path

import pytest

from app.schemas import marketing as sch
from app.services.marketing import money_map_anim as M
from app.services.marketing import news_templates as T
from app.services.marketing import template_onscreen as onscreen
from tests.test_marketing_news_templates import (THU, amazon, coca_cola, comcast, compose, costco, mcdonalds,
                                                 rivian)

_MODULE = Path(M.__file__)


def _flow(rows):
    return [dict(label=label, value=value, ratio=ratio, style="fill") for label, value, ratio in rows]


def _profit_spec(flow, segments=(("Footwear", "$30.5B"), ("Apparel", "$15.7B"), ("Everything else", "$143M"))):
    return {"layout": "bars", "header": {"logo": "NKE", "name": "Nike", "chip": "NKE"}, "title": "How Nike makes money",
            "subtitle": "Fiscal 2026 · annual results", "kicker": "MONEY MAP",
            "segments": [dict(label=a, value=b, ratio=0.5, style="fill") for a, b in segments],
            "flow": _flow(flow), "callout": "For every $100 of revenue, $6.70 was net income"}


#: The mock's Nike record (Dec 4), its flow as stored: values UNSIGNED, the sign only in the label.
NKE = _profit_spec([("Revenue", "$46.4B", 1.0), ("Gross profit", "$19.9B", 0.4291),
                    ("Operating profit", "$3.8B", 0.0819), ("Net income", "$3.1B", 0.067)])
#: A flow of revenue and net income only (no gross or operating step).
NKE_ONLY_NET = [("Revenue", "$46.4B", 1.0), ("Net income", "$3.1B", 0.067)]
#: The worker tests' Rivian loss fixture as the mock composed it: a costs card "after other items", two parts, a note.
RIVN = {
    "layout": "bars", "header": {"logo": "RIVN", "name": "Rivian Automotive", "chip": "RIVN"},
    "title": "How Rivian Automotive makes money", "subtitle": "Fiscal 2025 · annual results", "kicker": "MONEY MAP",
    "segments": [{"label": "Automotive", "value": "$4.6B", "ratio": 1.0, "style": "fill"},
                 {"label": "Software and services", "value": "$1.2B", "ratio": 0.2554, "style": "fill"}],
    "flow": [{"label": "Revenue", "value": "$5.8B", "ratio": 1.0, "style": "fill"},
             {"label": "Gross loss", "value": "$80M", "ratio": 0.0138, "style": "outline"},
             {"label": "Operating loss", "value": "$4B", "ratio": 0.6828, "style": "outline"},
             {"label": "Net loss", "value": "$3.9B", "ratio": 0.6638, "style": "outline"}],
    "callout": "For every $100 of revenue, the net loss was $66.38",
    "costs": {"revenue": {"label": "Revenue", "value": "$5.8B", "ratio": 0.5943},
              "net": {"label": "Net loss", "value": "$3.9B"},
              "total": {"label": "Costs, after other items", "value": "$9.7B", "ratio": 0.9887},
              "parts": [{"label": "Cost of sales", "value": "$5.9B", "ratio": 0.6025},
                        {"label": "Operating expenses", "value": "$3.9B", "ratio": 0.3975}],
              "note": "+$110M from interest, tax and other items made the loss smaller",
              "callout": ["For every $100 of revenue, costs were $166.38,", "so the net loss was $66.38"]}}


def _with_flow(spec, rows):
    out = copy.deepcopy(spec)
    out["flow"] = _flow(rows)
    return out


_SIGN_SENSITIVE = ("mm.teach.net", "mm.teach.op", "mm.p.gross")


def _pool_has(spec):
    pool = set(M.eligible(M.teach_facts(spec)))
    return {k: (k in pool) for k in _SIGN_SENSITIVE}


# ══ the mock's 23 sign-aware fixture checks (series_a/r3/test_sign_rules.py), one by one ═════════════════════════════


def test_sign_1_operating_loss_then_net_profit():
    """The round-2 bug: unsigned values made "net ≤ operating" true ($3.1B ≤ $5.0B) and offered mm.teach.net and
    mm.teach.op on an "Operating loss" row."""
    f1 = _with_flow(NKE, [("Revenue", "$46.4B", 1.0), ("Gross profit", "$19.9B", 0.4289),
                          ("Operating loss", "$5.0B", 0.1078), ("Net income", "$3.1B", 0.0668)])
    assert M.ghost_rows(f1["flow"]) == [False, True, True, False]                                         # check 1
    assert _pool_has(f1) == {"mm.teach.net": False, "mm.teach.op": False, "mm.p.gross": True}             # check 2


def test_sign_2_profit_then_loss_in_a_loss_year():
    f2 = _with_flow(RIVN, [("Revenue", "$5.8B", 1.0), ("Gross profit", "$1.0B", 0.1724),
                           ("Operating loss", "$4B", 0.6828), ("Net loss", "$3.9B", 0.6638)])
    assert M.ghost_rows(f2["flow"]) == [False, True, True, False]                                         # check 3
    assert _pool_has(f2) == {"mm.teach.net": False, "mm.teach.op": False, "mm.p.gross": False}            # check 4


def test_sign_3_all_profit():
    assert M.ghost_rows(NKE["flow"]) == [False, True, True, True]                                         # check 5
    assert _pool_has(NKE) == {"mm.teach.net": True, "mm.teach.op": True, "mm.p.gross": True}              # check 6


def test_sign_3b_all_profit_net_above_operating():
    f3b = _with_flow(NKE, [("Revenue", "$46.4B", 1.0), ("Gross profit", "$19.9B", 0.4289),
                           ("Operating profit", "$3.8B", 0.0819), ("Net income", "$4.4B", 0.0948)])
    assert M.ghost_rows(f3b["flow"]) == [False, True, True, False]                                        # check 7
    assert _pool_has(f3b) == {"mm.teach.net": False, "mm.teach.op": True, "mm.p.gross": True}             # check 8


def test_sign_3c_must_reject_net_slightly_above_operating_at_the_same_drawn_figure():
    """Both drawn "$3.1B": the ratios (unrounded) decide — no ghost on the net row, and no mm.teach.net."""
    f3c = _with_flow(NKE, [("Revenue", "$46.4B", 1.0), ("Gross profit", "$19.9B", 0.4289),
                           ("Operating profit", "$3.1B", 0.0664), ("Net income", "$3.1B", 0.0672)])
    assert M.ghost_rows(f3c["flow"]) == [False, True, True, False]                                        # check 9
    assert M.teach_facts(f3c).net_le_op is False                                                          # check 10
    assert _pool_has(f3c) == {"mm.teach.net": False, "mm.teach.op": True, "mm.p.gross": True}             # check 11


def test_sign_3d_the_mirror_net_slightly_below_operating():
    f3d = _with_flow(NKE, [("Revenue", "$46.4B", 1.0), ("Gross profit", "$19.9B", 0.4289),
                           ("Operating profit", "$3.1B", 0.0672), ("Net income", "$3.1B", 0.0664)])
    assert M.ghost_rows(f3d["flow"]) == [False, True, True, True]                                         # check 12
    assert _pool_has(f3d) == {"mm.teach.net": True, "mm.teach.op": True, "mm.p.gross": True}              # check 13


def test_sign_3e_no_ratios_the_drawn_amounts_decide():
    f3e = _with_flow(NKE, [("Revenue", "$46.4B", None), ("Gross profit", "$19.9B", None),
                           ("Operating profit", "$950M", None), ("Net income", "$1.0B", None)])
    assert M.ghost_rows(f3e["flow"]) == [False, True, True, False]                                        # check 14
    assert M.teach_facts(f3e).net_le_op is False                                                          # check 15


def _function(name):
    tree = ast.parse(_MODULE.read_text())
    return next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)


def _names_in(fn):
    """Every Name / Attribute / string constant in `fn`'s body, its docstring excluded (AST: comments never count)."""
    body = fn.body[1:] if (fn.body and isinstance(fn.body[0], ast.Expr)
                           and isinstance(fn.body[0].value, ast.Constant)) else fn.body
    out = set()
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Name):
                out.add(node.id)
            elif isinstance(node, ast.Attribute):
                out.add(node.attr)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                out.add(node.value)
    return out


def test_sign_3f_one_shared_compare_helper():
    """check 16: neither rule compares on its own — `ghost_rows` and `teach_facts` call `compare`, and only `compare`
    reads a ratio or a drawn amount (AST-scoped to each function: a comment or docstring cannot satisfy it)."""
    for name in ("ghost_rows", "teach_facts"):
        names = _names_in(_function(name))
        assert "compare" in names, name
        assert not names & {"_ratio", "_amount", "ratio", "value", "Decimal"}, (name, names & {"_ratio", "_amount"})
    cmp_names = _names_in(_function("compare"))
    assert {"_ratio", "_amount"} <= cmp_names
    readers = [fn.name for fn in ast.parse(_MODULE.read_text()).body if isinstance(fn, ast.FunctionDef)
               and fn.name not in ("compare", "_ratio") and _names_in(fn) & {"_ratio", "_amount"}]
    assert readers == [], readers


def test_sign_4_all_loss():
    assert M.ghost_rows(RIVN["flow"]) == [False, True, False, False]                                      # check 17
    assert _pool_has(RIVN) == {"mm.teach.net": False, "mm.teach.op": False, "mm.p.gross": False}          # check 18
    assert "mm.teach.loss2" in M.eligible(M.teach_facts(RIVN))                                            # check 19


def test_sign_5_must_reject_a_gross_loss_in_a_profit_year():
    """mm.p.gross and mm.teach.op both name gross PROFIT."""
    f5 = _with_flow(NKE, [("Revenue", "$46.4B", 1.0), ("Gross loss", "$1.0B", 0.0216),
                          ("Operating profit", "$3.8B", 0.0819), ("Net income", "$3.1B", 0.0668)])
    assert M.ghost_rows(f5["flow"]) == [False, True, False, True]                                         # check 20
    assert _pool_has(f5) == {"mm.teach.net": True, "mm.teach.op": False, "mm.p.gross": False}             # check 21


def test_sign_6_the_label_parser():
    assert [M.step_sign(x) for x in ("Revenue", "Gross profit", "Gross loss", "Operating loss", "Net income",
                                     "Net loss")] == ["profit", "profit", "loss", "loss", "profit", "loss"]  # check 22
    # fail closed: an unknown label or a non-string has NO sign (never read as a profit)
    assert [M.step_sign(x) for x in ("", "Everything else", None, 3, "Net", "lossy")] == [None] * 6


def test_sign_7_the_ghost_rule_is_this_modules():
    """check 23 (the mock's "series_a uses sign_rules.ghost_rows"): the production rule is THIS module's — the
    eligibility table and the ghost read the same `step_sign` (AST, comments excluded)."""
    assert "step_sign" in _names_in(_function("ghost_rows"))
    assert "step_sign" in _names_in(_function("teach_facts"))


# ══ compare / ghost_rows edges ═══════════════════════════════════════════════════════════════════════════════════════


def test_compare_ratios_first_then_drawn_amounts_else_none():
    a, b = {"value": "$3.1B", "ratio": 0.0664}, {"value": "$3.1B", "ratio": 0.0672}
    assert M.compare(b, a) == 1 and M.compare(a, b) == -1 and M.compare(a, dict(a)) == 0
    # one ratio missing → the drawn amounts (here equal → 0)
    assert M.compare({"value": "$3.1B", "ratio": None}, a) == 0
    assert M.compare({"value": "$950M"}, {"value": "$1.0B"}) == -1
    assert M.compare({"value": "$1,200"}, {"value": "$1.2K"}) == 0
    # a bool is never a ratio; an unreadable figure is incomparable (None), never a guess
    assert M.compare({"value": "$2B", "ratio": True}, {"value": "$1B", "ratio": 0.5}) == 1
    assert M.compare({"value": "−$2B"}, {"value": "$1B"}) is None
    assert M.compare({"value": None}, {"value": "$1B"}) is None
    assert M.compare("x", {"value": "$1B"}) is None
    assert M.compare({"value": "$1B", "ratio": float("nan")}, {"value": "$2B", "ratio": 0.3}) == -1


def test_ghost_rows_edges():
    assert M.ghost_rows([]) == [] and M.ghost_rows(None) == [] and M.ghost_rows("flow") == []
    assert M.ghost_rows([{"label": "Revenue", "value": "$1B"}]) == [False]
    # equal sizes: not STRICTLY smaller → no ghost; an unknown label or an unreadable figure → no ghost
    assert M.ghost_rows(_flow([("Revenue", "$1B", 1.0), ("Gross profit", "$1B", 1.0)])) == [False, False]
    assert M.ghost_rows(_flow([("Revenue", "$1B", 1.0), ("Mystery", "$0.5B", 0.5)])) == [False, False]
    assert M.ghost_rows(_flow([("Revenue", "bad", None), ("Gross profit", "$0.5B", None)])) == [False, False]
    assert M.ghost_rows([{"label": "Revenue"}, "not a row"]) == [False, False]


# ══ teaching-line eligibility (SPEC §8) ══════════════════════════════════════════════════════════════════════════════


def test_the_teach_tables_are_pinned():
    assert M.TEACH_ORDER == ("mm.l3.none", "mm.p.gross", "mm.teach.top", "mm.teach.cos", "mm.teach.opex",
                             "mm.teach.op", "mm.teach.net", "mm.teach.bottom", "mm.teach.margin", "mm.teach.fy",
                             "mm.teach.parts", "mm.teach.loss2", "mm.teach.costs")
    assert set(M.RING_TARGETS) == set(M.TEACH_ORDER)
    assert set(M.RING_TARGETS.values()) == set(M.RING_TARGET_NAMES)
    assert (M.TEACH_HISTORY_POSTS, M.TEACH_HISTORY_DAYS) == (3, 45)
    # every id fits the asset metadata's `mm_anim_teach` shape (AssetRegisterRequest)
    for t in M.TEACH_ORDER:
        assert len(t) <= sch.MM_ANIM_TEACH_MAX_CHARS and sch.MM_ANIM_TEACH_RE.fullmatch(t), t
    assert M.APP_LINE_ID == "mm.anim.app"
    # the two reused entries exist today, unchanged (the mm.teach.* entries land with news-v28)
    assert T.LEXICON["mm.l3.none"] == "Revenue is the total the company reported from sales over the year."
    assert T.LEXICON["mm.p.gross"] == "Gross profit is revenue minus the cost of sales."


def test_the_labels_read_here_are_the_lexicons():
    assert M._REVENUE == T._t("mm.flow.revenue")
    assert M._NET_PROFIT == T._t("mm.flow.net.profit")
    assert T._t("mm.flow.gross.profit").startswith(M._GROSS_PREFIX) and T._t("mm.flow.gross.loss").startswith(
        M._GROSS_PREFIX)
    assert T._t("mm.flow.op.profit").startswith(M._OP_PREFIX) and T._t("mm.flow.op.loss").startswith(M._OP_PREFIX)
    assert (M._BAR_OTHER, M._BAR_ELIM) == (T._t("mm.bar.other"), T._t("mm.bar.elim"))
    assert (M._COST_SALES, M._COST_OPEX, M._COST_TOTAL) == (T._t("mm.cost.sales"), T._t("mm.cost.opex"),
                                                              T._t("mm.cost.total"))
    assert M._COST_TOTAL != T._t("mm.cost.total.after")
    # every flow label the lexicon can draw has the sign its key says
    for key in ("mm.flow.revenue", "mm.flow.gross.profit", "mm.flow.op.profit", "mm.flow.net.profit"):
        assert M.step_sign(T._t(key)) == "profit", key
    for key in ("mm.flow.gross.loss", "mm.flow.op.loss", "mm.flow.net.loss"):
        assert M.step_sign(T._t(key)) == "loss", key
    assert M.words("a  b\tc ") == T._words("a  b\tc ") == 3


#: The mock's Dec-4 records (SPEC §8 "Picks on the Dec-4 records") and the Rivian fixture: (source_ref, flow,
#: segments, pool size, pick) — the production picker agrees with the approved mock on every one.
_DEC4 = [
    ("news:money_map:NKE:2026", [("Revenue", "$46.4B", 1.0), ("Gross profit", "$19.9B", 0.4291),
                                 ("Operating profit", "$3.8B", 0.0819), ("Net income", "$3.1B", 0.067)],
     (("Footwear", "$30.5B"), ("Apparel", "$15.7B"), ("Everything else", "$143M")), 11, "mm.teach.bottom"),
    ("news:money_map:MCD:2025", [("Revenue", "$26.9B", 1.0), ("Gross profit", "$15.4B", 0.5741),
                                 ("Operating profit", "$12.4B", 0.461), ("Net income", "$8.6B", 0.3185)],
     (("International Operated Markets", "$13.6B"), ("United States", "$10.8B"), ("Everything else", "$2.4B")),
     11, "mm.teach.top"),
    ("news:money_map:PEP:2025", [("Revenue", "$93.9B", 1.0), ("Gross profit", "$50.9B", 0.5415),
                                 ("Operating profit", "$11.5B", 0.1224), ("Net income", "$8.2B", 0.0877)],
     (("PepsiCo Beverages North America", "$28.2B"), ("Everything else", "$4.6B")), 11, "mm.p.gross"),
    ("news:money_map:KO:2025", [("Revenue", "$47.9B", 1.0), ("Gross profit", "$29.5B", 0.6163),
                                ("Operating profit", "$13.8B", 0.2871), ("Net income", "$13.1B", 0.2734)],
     (("Concentrate operations", "$28.5B"), ("Finished product operations", "$19.5B")), 11, "mm.teach.parts"),
    ("news:money_map:WMT:2026", [("Revenue", "$713.2B", 1.0), ("Gross profit", "$177.8B", 0.2493),
                                 ("Operating profit", "$29.8B", 0.0418), ("Net income", "$21.9B", 0.0307)],
     (("Walmart U.S.", "$483B"), ("Everything else", "$6.8B")), 11, "mm.teach.net"),
    ("news:money_map:COST:2026", [("Revenue", "$303.2B", 1.0), ("Gross profit", "$38.9B", 0.1282),
                                  ("Operating profit", "$11.7B", 0.0385), ("Net income", "$9.2B", 0.0304)],
     (("Food and Sundries", "$116.8B"), ("Everything else", "$67.3B")), 11, "mm.p.gross"),
]


@pytest.mark.parametrize("ref,flow,segs,size,pick", _DEC4, ids=[r[0] for r in _DEC4])
def test_the_picks_equal_the_approved_mocks(ref, flow, segs, size, pick):
    pool = M.eligible(M.teach_facts(_profit_spec(flow, segs)))
    assert len(pool) == size
    assert set(M.TEACH_ORDER) - set(pool) == {"mm.teach.loss2", "mm.teach.costs"}     # a profit year
    assert M.pick_teach(ref, pool) == pick


def test_the_rivian_fixture_pool_and_pick_equal_the_mocks():
    pool = M.eligible(M.teach_facts(RIVN))
    assert pool == ("mm.l3.none", "mm.teach.top", "mm.teach.cos", "mm.teach.opex", "mm.teach.fy", "mm.teach.parts",
                    "mm.teach.loss2")
    assert M.pick_teach("news:money_map:RIVN:2025", pool) == "mm.teach.opex"


def _loss(total_label, parts):
    spec = copy.deepcopy(RIVN)
    spec["costs"]["total"]["label"] = total_label
    spec["costs"]["parts"] = [{"label": lbl, "value": "$1B", "ratio": 0.3} for lbl in parts]
    spec["costs"].pop("note", None)
    return spec


def test_mm_teach_costs_only_on_a_plain_costs_card_with_both_parts():
    """"Costs and expenses include the cost of sales and operating expenses." — true only of the plain card with both
    parts; never "Costs, after other items" (other income netted in), never an undivided bar."""
    plain3 = _loss("Costs and expenses", ["Cost of sales", "Operating expenses", "Interest, tax and other items"])
    assert "mm.teach.costs" in M.eligible(M.teach_facts(plain3))
    assert M.teach_facts(plain3).costs_plain_parts is True
    assert "mm.teach.costs" not in M.eligible(M.teach_facts(RIVN))                         # "after other items"
    undivided = _loss("Costs and expenses", [])
    f = M.teach_facts(undivided)
    assert (f.cos, f.opex, f.costs_plain_parts) == (False, False, False)
    assert not {"mm.teach.cos", "mm.teach.opex", "mm.teach.costs"} & set(M.eligible(f))
    only_cos = _loss("Costs and expenses", ["Cost of sales"])
    assert "mm.teach.costs" not in M.eligible(M.teach_facts(only_cos))
    # a loss year never offers a profit line, whatever its flow labels say
    assert not {"mm.teach.bottom", "mm.teach.margin", "mm.teach.net", "mm.teach.op", "mm.p.gross"} & set(
        M.eligible(M.teach_facts(plain3)))


def test_named_parts_exclude_everything_else_and_eliminations():
    spec = _profit_spec(NKE_ONLY_NET, (("Everything else", "$1B"), ("Intersegment eliminations", "−$1B")))
    f = M.teach_facts(spec)
    assert f.named == 0 and "mm.teach.parts" not in M.eligible(f)
    assert (f.has_gp, f.has_op, f.cos, f.opex, f.net_le_op) == (False, False, False, False, False)
    # a flow of only revenue + net: the "any" lines and the profit lines
    assert M.eligible(f) == ("mm.l3.none", "mm.teach.top", "mm.teach.bottom", "mm.teach.margin", "mm.teach.fy")


def test_teach_facts_refuses_a_spec_it_cannot_read():
    for bad in (None, [], {}, {"flow": []}, {"flow": [{"label": "Revenue", "value": "$1B"}]},
                {"flow": ["Revenue", "Net income"]}):
        with pytest.raises(ValueError):
            M.teach_facts(bad)
    with pytest.raises(TypeError):
        M.eligible({"profit": True})


# ══ the pick ═════════════════════════════════════════════════════════════════════════════════════════════════════════


def test_pick_teach_hash_and_avoid_walk():
    ids = list(M.TEACH_ORDER[:5])
    ref = "news:money_map:NKE:2026"
    k = int(hashlib.sha256(("mm.teach|" + ref).encode()).hexdigest(), 16) % len(ids)
    assert M.pick_teach(ref, ids) == ids[k]
    # avoided → the next one forward, wrapping
    assert M.pick_teach(ref, ids, [ids[k]]) == ids[(k + 1) % 5]
    assert M.pick_teach(ref, ids, [ids[k], ids[(k + 1) % 5]]) == ids[(k + 2) % 5]
    assert M.pick_teach(ref, ids, [ids[(k + j) % 5] for j in range(4)]) == ids[(k + 4) % 5]
    # every eligible id avoided, or none eligible → no teaching line (never a repeat)
    assert M.pick_teach(ref, ids, ids) is None
    assert M.pick_teach(ref, []) is None
    # avoid ids that are not eligible change nothing; the pick is deterministic
    assert M.pick_teach(ref, ids, ["mm.teach.costs"]) == M.pick_teach(ref, ids) == ids[k]
    with pytest.raises(TypeError):
        M.pick_teach(None, ids)
    with pytest.raises(TypeError):
        M.pick_teach("", ids)


def test_input_problem_and_normalize_avoid():
    assert M.input_problem({"teach": True, "avoid": []}) is None
    assert M.input_problem({"teach": False, "avoid": ["mm.p.gross", "mm.teach.top"]}) is None
    for bad in (None, {}, {"teach": True}, {"teach": 1, "avoid": []}, {"teach": True, "avoid": ()},
                {"teach": True, "avoid": [], "x": 1}, {"teach": True, "avoid": ["mm.teach.top", "mm.p.gross"]},
                {"teach": True, "avoid": ["mm.p.gross", "mm.p.gross"]}, {"teach": True, "avoid": ["mm.bu.hook"]},
                {"teach": True, "avoid": ["mm.l3.none", "mm.p.gross", "mm.teach.cos", "mm.teach.fy"]}):
        assert M.input_problem(bad) is not None, bad
    assert M.normalize_avoid(["mm.teach.top", None, "mm.p.gross", "mm.teach.top", "junk", 3]) == [
        "mm.p.gross", "mm.teach.top"]
    assert M.normalize_avoid(None) == [] and M.normalize_avoid("mm.p.gross") == []
    assert M.input_problem({"teach": True, "avoid": M.normalize_avoid(["mm.teach.fy", "mm.l3.none"])}) is None


# ══ rows, rings ══════════════════════════════════════════════════════════════════════════════════════════════════════


def test_anim_rows():
    assert M.anim_rows(True) == (1, 2, 3, 3, 3) and M.anim_rows(False) == (1, 2, 3, 3)
    assert set(M.anim_rows(True)) == set(onscreen.MONEY_MAP_BUILD_UP_ROWS)


def test_ring_for_each_target():
    assert M.ring_for("mm.teach.top", NKE) == {"target": "revenue", "label": "Revenue"}
    assert M.ring_for("mm.p.gross", NKE) == {"target": "gross", "label": "Gross profit"}
    assert M.ring_for("mm.teach.cos", NKE) == {"target": "cos", "label": "Gross profit"}
    assert M.ring_for("mm.teach.opex", NKE) == {"target": "opex", "label": "Operating profit"}
    assert M.ring_for("mm.teach.op", NKE) == {"target": "op", "label": "Operating profit"}
    assert M.ring_for("mm.teach.net", NKE) == M.ring_for("mm.teach.bottom", NKE) == {"target": "net",
                                                                                      "label": "Net income"}
    assert M.ring_for("mm.teach.margin", NKE) == {"target": "callout", "label": NKE["callout"]}
    assert M.ring_for("mm.teach.fy", NKE) == {"target": "subtitle", "label": "Fiscal 2026 · annual results"}
    assert M.ring_for("mm.teach.parts", NKE) == {"target": "stack", "label": "Footwear"}
    assert M.ring_for("mm.teach.loss2", RIVN) == {"target": "net_loss", "label": "Net loss"}
    for t in ("mm.teach.costs", "mm.teach.cos", "mm.teach.opex"):
        assert M.ring_for(t, RIVN) == {"target": M.RING_TARGETS[t], "label": "Costs, after other items"}
    # fail closed: no line, an unknown id, a profit row on a loss year, a callout line on a loss year, no named part
    assert M.ring_for(None, NKE) is None and M.ring_for("mm.bu.hook", NKE) is None
    assert M.ring_for("mm.teach.net", RIVN) is None and M.ring_for("mm.teach.margin", RIVN) is None
    assert M.ring_for("mm.teach.loss2", NKE) is None
    assert M.ring_for("mm.teach.parts", _profit_spec(NKE_ONLY_NET, (("Everything else", "$1B"),))) is None
    assert M.ring_for("mm.teach.top", {"flow": "x"}) is None and M.ring_for("mm.teach.top", None) is None


# ══ real composed records (news_templates' own Money Map samples) ════════════════════════════════════════════════════

_FACTORIES = {"costco": costco, "coca_cola": coca_cola, "mcdonalds": mcdonalds, "amazon": amazon, "comcast": comcast,
              "rivian": rivian,
              # a loss year whose other items were a COST: the plain "Costs and expenses" card with three parts
              "rivian_plain": lambda: rivian(operating_profit_usd=-3_500_000_000.0)}


@pytest.mark.parametrize("name", sorted(_FACTORIES))
def test_every_eligible_line_rings_a_string_frame_3_draws(name):
    out = compose(_FACTORIES[name](), THU)
    spec = out["image_spec"]
    pool = M.eligible(M.teach_facts(spec))
    assert pool, name
    drawn = set(onscreen.money_map_frame_texts(spec, 3))
    for t in pool:
        ring = M.ring_for(t, spec)
        assert ring is not None and ring["label"] in drawn, (name, t, ring)
    pick = M.pick_teach(out["source_ref"], pool)
    assert pick in pool
    assert M.ghost_rows(spec["flow"])[0] is False and len(M.ghost_rows(spec["flow"])) == len(spec["flow"])


def test_real_records_loss_years_read_their_costs_card():
    after = compose(rivian(), THU)["image_spec"]
    plain = compose(rivian(operating_profit_usd=-3_500_000_000.0), THU)["image_spec"]
    assert after["costs"]["total"]["label"] == "Costs, after other items"
    assert plain["costs"]["total"]["label"] == "Costs and expenses" and len(plain["costs"]["parts"]) == 3
    assert "mm.teach.costs" in M.eligible(M.teach_facts(plain))
    assert "mm.teach.costs" not in M.eligible(M.teach_facts(after))
    assert "mm.teach.loss2" in M.eligible(M.teach_facts(after)) and "mm.teach.loss2" in M.eligible(
        M.teach_facts(plain))
    # comcast draws no gross step: no gross line, no cost-of-sales line, no operating-profit definition
    comcast_pool = M.eligible(M.teach_facts(compose(comcast(), THU)["image_spec"]))
    assert not {"mm.p.gross", "mm.teach.cos", "mm.teach.opex", "mm.teach.op"} & set(comcast_pool)


# ══ the word cap and the drop order ══════════════════════════════════════════════════════════════════════════════════

HOOK = "Do you know how Nike makes money?"                                                                     # 7
L2_ONE = "Nike reported revenue of $46.4 billion: Footwear brought in $30.5 billion."                       # 11
L2_NONE = "Nike reported revenue of $46.4 billion."                                                          # 6
BOTH = ("After costs, gross profit was $19.9 billion, operating profit $3.8 billion, and net income "
        "$3.1 billion.")                                                                                     # 16
SHORT = "Gross profit was $19.9 billion, operating profit $3.8 billion, net income $3.1 billion."            # 13
NONE = "After all its costs, net income was $3.1 billion."                                                   # 9
L4 = "So for every $100 of revenue, Nike kept $6.70 as net income."                                          # 12
BOTTOM = "Net income is often called the bottom line."                                                       # 8
MARGIN = "Net income per $100 of revenue is also called the net margin."                                    # 12
APP = "Look up how a company makes money, in the app."                                                       # 10


def test_the_word_cap_is_pinned():
    assert (M.MM_ANIM_HOOK_WORDS, M.MM_ANIM_LINE_WORDS, M.MM_ANIM_NARRATION_WORDS) == ((3, 14), (4, 24), (10, 64))
    assert M.MM_ANIM_NARRATION_WORDS[1] < T.MM_BU_NARRATION_WORDS[1]          # never longer than today's build-up
    assert [M.words(x) for x in (HOOK, L2_ONE, L2_NONE, BOTH, SHORT, NONE, L4, BOTTOM, MARGIN, APP)] == [
        7, 11, 6, 16, 13, 9, 12, 8, 12, 10]


def test_bound_problem():
    assert M.bound_problem(HOOK, [L2_ONE, BOTH, L4, BOTTOM, APP]) is None               # SPEC §3 Nike: 64
    assert "narration is 68" in M.bound_problem(HOOK, [L2_ONE, BOTH, L4, MARGIN, APP])
    assert "hook" in M.bound_problem("Hi there", [L2_ONE])
    assert "line 1" in M.bound_problem(HOOK, [L2_ONE, "too short", L4])
    assert "line 0" in M.bound_problem(HOOK, [" ".join(["w"] * 25)])
    assert "narration is 7" in M.bound_problem("one two three", ["four five six seven"])
    assert "characters" in M.bound_problem(HOOK, [L2_ONE, "a " * 3 + "x" * (sch.AUDIO_WORD_MAX_CHARS + 1)])
    assert M.bound_problem(None, []) == M.bound_problem(HOOK, "x") == M.bound_problem(HOOK, [1]) == (
        "not a hook and a list of lines")


def test_nike_keeps_its_teaching_line_at_64_words():
    choice, trace = M.choose_lines(HOOK, [L2_ONE, L2_NONE], [BOTH, SHORT, NONE], L4, APP, BOTTOM)
    assert choice.teach == M.LineFit(lines=(L2_ONE, BOTH, L4, BOTTOM, APP), l2=0, l3=0, teach=True, words=64)
    assert choice.plain == M.LineFit(lines=(L2_ONE, BOTH, L4, APP), l2=0, l3=0, teach=False, words=56)
    assert trace[0] == ("teach", 0, 0, 64, None)


def test_mm_anim_drop_order_l3_shortens_before_the_teaching_line_drops():
    """Decision (e): flow.both → flow.short → flow.none, all WITH the teaching line, before it drops; the teaching
    line never pushes L2 to its part-less variant."""
    # 68 with flow.both → 65 with flow.short (over) → 61 with flow.none: kept, with flow.none
    choice, trace = M.choose_lines(HOOK, [L2_ONE, L2_NONE], [BOTH, SHORT, NONE], L4, APP, MARGIN)
    assert [t[:4] for t in trace if t[0] == "teach"] == [("teach", 0, 0, 68), ("teach", 0, 1, 65),
                                                          ("teach", 0, 2, 61)]
    assert choice.teach.lines == (L2_ONE, NONE, L4, MARGIN, APP) and choice.teach.l3 == 2
    # a teaching line one word shorter fits with flow.short — flow.short is tried BEFORE flow.none
    eleven = "Net income per $100 of revenue is called the net margin."
    choice, _ = M.choose_lines(HOOK, [L2_ONE, L2_NONE], [BOTH, SHORT, NONE], L4, APP, eleven)
    assert (choice.teach.l2, choice.teach.l3, choice.teach.words) == (0, 1, 64)
    # the plain variant is chosen on its own: L2's part and flow.both both kept
    assert (choice.plain.l2, choice.plain.l3) == (0, 0)


def test_the_teaching_line_drops_before_l2_gives_way():
    """No [L2one, L3[j], T] fits → no teaching variant; the plain one keeps L2's part when it fits. The teaching line
    is never paired with L2's part-less variant."""
    long_teach = " ".join(["word"] * 20)
    choice, trace = M.choose_lines(HOOK, [L2_ONE, L2_NONE], [BOTH, SHORT, NONE], L4, APP, long_teach)
    assert choice.teach is None
    assert all(t[1] == 0 for t in trace if t[0] == "teach")
    assert len([t for t in trace if t[0] == "teach"]) == 3
    assert (choice.plain.l2, choice.plain.l3) == (0, 0)


def test_plain_drop_order_l2_part_then_l3_then_restore():
    long_l4 = " ".join(["word"] * 24)                                                          # 24 words
    # [one, both] 7+11+16+24+10 = 68 ✗; [none, both] 63 ✓ → L2's part drops, L3 kept
    choice, trace = M.choose_lines(HOOK, [L2_ONE, L2_NONE], [BOTH, SHORT, NONE], long_l4, APP)
    assert choice.teach is None and (choice.plain.l2, choice.plain.l3) == (1, 0)
    assert [t[:3] for t in trace] == [("plain", 0, 0), ("plain", 1, 0)]
    # a longer hook: [none, both] ✗ (64+2), [none, short] ✓ → RESTORE: [one, short] = 7+2+11+13+24+10 = 67 ✗ → keeps none
    hook9 = "Do you know how Nike really makes its money?"
    choice, trace = M.choose_lines(hook9, [L2_ONE, L2_NONE], [BOTH, SHORT, NONE], long_l4, APP)
    assert (choice.plain.l2, choice.plain.l3) == (1, 1)
    assert [t[:3] for t in trace] == [("plain", 0, 0), ("plain", 1, 0), ("plain", 1, 1), ("restore", 0, 1)]
    # where L3's shorter variant makes room for L2's part again, the restore pass puts it back
    choice, trace = M.choose_lines(hook9, [L2_ONE, L2_NONE], [BOTH, SHORT, NONE], " ".join(["word"] * 20), APP)
    # [one, both] 9+11+16+20+10 = 66 ✗; [none, both] 61 ✓ — no restore needed (L3 never gave way)
    assert (choice.plain.l2, choice.plain.l3) == (1, 0)
    l2_part_long = "Nike reported revenue of $46.4 billion: Footwear brought in $30.5 billion and Apparel $15.7 billion."
    choice, trace = M.choose_lines(hook9, [l2_part_long, L2_NONE], [BOTH, SHORT, NONE], " ".join(["word"] * 24),
                                   APP)
    # [long, both] 75 ✗; [none, both] 65 ✗; [none, short] 62 ✓; restore [long, short] 72 ✗ → (1, 1)
    assert (choice.plain.l2, choice.plain.l3) == (1, 1)
    choice, trace = M.choose_lines(hook9, [L2_ONE, L2_NONE], [BOTH, NONE], " ".join(["word"] * 24), APP)
    # [one, both] 70 ✗; [none, both] 65 ✗; [none, none] 58 ✓; restore [one, none] 63 ✓ → L2's part is back
    assert (choice.plain.l2, choice.plain.l3) == (0, 1)
    assert trace[-1] == ("restore", 0, 1, 63, None)


def test_nothing_fits_means_no_block():
    huge = " ".join(["word"] * 24)
    choice, trace = M.choose_lines(HOOK, [huge], [huge, huge], huge, APP, BOTTOM)
    assert choice is None
    assert trace and all(t[4] is not None for t in trace)
    with pytest.raises(ValueError):
        M.choose_lines(HOOK, [], [BOTH], L4, APP)
    with pytest.raises(ValueError):
        M.choose_lines(HOOK, [L2_ONE], [], L4, APP)


# ══ mirrors and purity ═══════════════════════════════════════════════════════════════════════════════════════════════


def test_the_mm_anim_mirrors_the_server():
    """The worker's APP scene constants (marketing/cards.py) equal the server's, byte for byte."""
    from marketing import cards
    assert cards.APP_BEAT_TEXT == M.APP_BEAT_TEXT
    assert cards.APP_SAMPLE_VALUES == M.APP_SAMPLE_VALUES
    assert len(set(M.APP_BEAT_TEXT + M.APP_SAMPLE_VALUES)) == 16


def test_the_module_is_pure():
    """No I/O, no FMP, no settings, no clock, no randomness: the imports are the stdlib's pure modules and the
    schema's constants (AST over the import statements — a comment or docstring cannot satisfy or break it)."""
    tree = ast.parse(_MODULE.read_text())
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            mods.add(node.module)
    assert mods == {"__future__", "hashlib", "re", "dataclasses", "decimal", "typing", "app.schemas.marketing"}, mods
    called = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert not called & {"open", "print", "eval", "exec", "__import__"}
    assert "news_templates" not in {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert inspect.getsource(M).count("hashlib.sha256(") == 1
