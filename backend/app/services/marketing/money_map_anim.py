"""
The ANIMATED Money Map's pure picker (VIDEO_FEATURE_MM_ANIMATED, owner 2026-12-06: "Yes, as recommended").

What this module decides, from a composed Money Map picture (`image_spec`) alone — no I/O, no FMP, no settings, no
clock, no randomness:

* the WORD CAP of the animated narration (MM_ANIM_*: the hook and L2..L6 — the store line is never counted) and the
  ORDER in which the narration gives way when it is over the cap (`choose_lines`);
* which TEACHING LINE (L5) a record may speak (`teach_facts` → `eligible`): each line is true of THIS record, read
  SIGN-AWARE — a flow figure is stored UNSIGNED (`news_templates` draws `money_image(abs(value))`), so only a step's
  LABEL says profit or loss (`step_sign`), and every comparison of two steps goes through ONE helper (`compare`:
  the unrounded ratios first, the drawn amounts only when a ratio is missing);
* which teaching line is spoken (`pick_teach`): sha256 of the record's `source_ref`, skipping the ids spoken in the
  last TEACH_HISTORY_POSTS Money Map posts (the history is READ by `run_service`, never here);
* which flow rows play the cost "ghost" (`ghost_rows`) and which drawn row a teaching line rings (`ring_for`);
* the frame each spoken line plays over (`anim_rows`).

Ported from the approved mock (scratchpad `series_a/sign_rules.py`, `series_a/r2/pick_lines.py`, SPEC §2 and §8) with
two owner decisions of 2026-12-06 applied: (e) a shorter L3 (`mm.bu.flow.short`, then `mm.bu.flow.none`) is tried
BEFORE the teaching line drops; and the teaching line never pushes L2 to its part-less variant.

`news_templates` composes the actual strings (its lexicon) and calls this module; nothing here imports
`news_templates` (it imports this module). The Money Map labels this module reads are pinned equal to the lexicon's
by `tests/test_marketing_money_map_anim.py`. The worker mirrors APP_BEAT_TEXT / APP_SAMPLE_VALUES
(`marketing/cards.py`, pinned equal).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from app.schemas.marketing import AUDIO_WORD_MAX_CHARS, MM_ANIM_TEACH_MAX_CHARS, MM_ANIM_TEACH_RE

# ── word cap (SPEC §2: measured on real Kokoro renders — (64 + 6 store words) × 0.469 s ≤ 33.0 s) ──────────────────
#: The hook (L1), each line (L2..L6) and the whole L1..L6 narration; the store line ("Download Caydex on the App
#: Store.") is never counted and never dropped. 64 < MM_BU_NARRATION_WORDS' 75: never longer than today's build-up.
MM_ANIM_HOOK_WORDS: Tuple[int, int] = (3, 14)
MM_ANIM_LINE_WORDS: Tuple[int, int] = (4, 24)
MM_ANIM_NARRATION_WORDS: Tuple[int, int] = (10, 64)

# ── teaching lines (SPEC §8) ─────────────────────────────────────────────────────────────────────────────────────────
#: Every teaching-line lexicon id, in pool order (the hash indexes the ELIGIBLE subsequence of this order). Two are
#: existing entries reused unchanged (`mm.l3.none`, `mm.p.gross`); the rest are news-v28's `mm.teach.*`.
TEACH_ORDER: Tuple[str, ...] = (
    "mm.l3.none", "mm.p.gross", "mm.teach.top", "mm.teach.cos", "mm.teach.opex", "mm.teach.op", "mm.teach.net",
    "mm.teach.bottom", "mm.teach.margin", "mm.teach.fy", "mm.teach.parts", "mm.teach.loss2", "mm.teach.costs")
#: What each teaching line's ring circles on frame 3 (SPEC §8 "Ring"; the worker maps a target to a box).
RING_TARGETS: Dict[str, str] = {
    "mm.l3.none": "revenue", "mm.p.gross": "gross", "mm.teach.top": "revenue", "mm.teach.cos": "cos",
    "mm.teach.opex": "opex", "mm.teach.op": "op", "mm.teach.net": "net", "mm.teach.bottom": "net",
    "mm.teach.margin": "callout", "mm.teach.fy": "subtitle", "mm.teach.parts": "stack",
    "mm.teach.loss2": "net_loss", "mm.teach.costs": "costs"}
RING_TARGET_NAMES: Tuple[str, ...] = ("revenue", "gross", "cos", "opex", "op", "net", "callout", "subtitle", "stack",
                                      "net_loss", "costs")
#: A teaching line spoken in any of the last TEACH_HISTORY_POSTS Money Map posts is skipped (SPEC §8); the history
#: reader looks back at most TEACH_HISTORY_DAYS days (`run_service.mm_anim_spoken_teach`).
TEACH_HISTORY_POSTS = 3
TEACH_HISTORY_DAYS = 45
#: The app line (L6, news-v28 `mm.anim.app`) — an availability claim, frozen only on a LIVE store day.
APP_LINE_ID = "mm.anim.app"

# ── the APP scene (owner 2026-12-06): a phone mock of the app's card, SAMPLE data only ──────────────────────────────
#: Its ten labels (SPEC N6) and six sample figures (SPEC N7) — never a company's figures; `run_service` grants them on
#: an animated video only, the figures by POSITION (the build-up's figure scan skips exactly these six literals).
#: Mirrored byte for byte by `marketing/cards.py` APP_BEAT_TEXT / APP_SAMPLE_VALUES (pinned equal).
APP_BEAT_TEXT: Tuple[str, ...] = ("Sample data", "How SAMPLE Makes Money", "Revenue Sources", "Costs & Profit",
                                  "Product A", "Product B", "Cost of Sales", "Op. Expense", "Tax", "Net Profit")
APP_SAMPLE_VALUES: Tuple[str, ...] = ("$6.0B", "$4.0B", "$5.5B", "$2.9B", "$0.4B", "$1.2B")
#: The label every sample figure is declared beside (`run_service._check_onscreen_text` holds the pairing).
APP_SAMPLE_LABEL = APP_BEAT_TEXT[0]

# ── the Money Map labels read here (pinned equal to news_templates' lexicon by the tests) ───────────────────────────
_REVENUE = "Revenue"                       # mm.flow.revenue
_NET_PROFIT = "Net income"                 # mm.flow.net.profit
_GROSS_PREFIX = "Gross "                   # mm.flow.gross.profit / .loss
_OP_PREFIX = "Operating "                  # mm.flow.op.profit / .loss
_BAR_OTHER = "Everything else"             # mm.bar.other
_BAR_ELIM = "Intersegment eliminations"    # mm.bar.elim
_COST_SALES = "Cost of sales"              # mm.cost.sales
_COST_OPEX = "Operating expenses"          # mm.cost.opex
_COST_TOTAL = "Costs and expenses"         # mm.cost.total (never "Costs, after other items")
_LOSS_RE = re.compile(r"\bloss$")
_PROFIT_RE = re.compile(r"\bprofit$")
_DRAWN_RE = re.compile(r"\$([0-9][0-9,]*(?:\.[0-9]+)?)([KMBT]?)")
_UNIT = {"": 1, "K": 10 ** 3, "M": 10 ** 6, "B": 10 ** 9, "T": 10 ** 12}


# ── signs and the one compare ───────────────────────────────────────────────────────────────────────────────────────


def step_sign(label: Any) -> Optional[str]:
    """"profit" or "loss" of a Money Map flow step, from its LABEL (the value is stored unsigned): "… loss" → loss;
    "Revenue", "… profit", "Net income" → profit; anything else (not a string, an unknown label) → None, which no rule
    reads as a profit (fail closed). Pure."""
    if not isinstance(label, str):
        return None
    text = label.strip()
    if _LOSS_RE.search(text):
        return "loss"
    if text in (_REVENUE, _NET_PROFIT) or _PROFIT_RE.search(text):
        return "profit"
    return None


def _amount(drawn: Any) -> Optional[Decimal]:
    """A DRAWN unsigned figure ("$46.4B", "$5.84B", "$850") as a Decimal, or None (a signed, malformed or non-string
    figure is not compared)."""
    if not isinstance(drawn, str):
        return None
    m = _DRAWN_RE.fullmatch(drawn.strip())
    if m is None:
        return None
    return Decimal(m.group(1).replace(",", "")) * _UNIT[m.group(2)]


def _ratio(step: Mapping[str, Any]) -> Optional[Decimal]:
    r = step.get("ratio")
    if isinstance(r, bool) or not isinstance(r, (int, float)):
        return None
    try:
        d = Decimal(str(r))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def compare(b: Any, a: Any) -> Optional[int]:
    """−1 / 0 / +1 as step `b` is smaller than / equal to / larger than step `a` — the ONE comparison every rule here
    uses (`ghost_rows`, `teach_facts`). The UNROUNDED ratios (each step's share of revenue, `Decimal(str(ratio))`) when
    both carry one — two steps drawn as the same "$3.1B" still compare on 0.0664 vs 0.0672 —, else the drawn amounts.
    None when the two cannot be compared (a step that is not a mapping, an unreadable figure). Pure."""
    if not isinstance(a, Mapping) or not isinstance(b, Mapping):
        return None
    x, y = _ratio(b), _ratio(a)
    if x is None or y is None:
        x, y = _amount(b.get("value")), _amount(a.get("value"))
        if x is None or y is None:
            return None
    return (x > y) - (x < y)


def ghost_rows(flow: Any) -> List[bool]:
    """Per flow row: does it play the cost "ghost" (and the leaving bills)? Only when a cost really came off the row
    above — both rows profit-labelled and this one STRICTLY smaller (`compare`), or a profit-labelled row followed by
    a loss-labelled one. Never row 0; never a loss row followed by a profit row (other items ADDED money), a loss by a
    loss, an unknown label or an incomparable pair. [] for a flow that is not a list. Pure."""
    if not isinstance(flow, list):
        return []
    out: List[bool] = []
    for i, row in enumerate(flow):
        if i == 0:
            out.append(False)
            continue
        above = flow[i - 1]
        sa = step_sign(above.get("label")) if isinstance(above, Mapping) else None
        sb = step_sign(row.get("label")) if isinstance(row, Mapping) else None
        if sa == "profit" and sb == "profit":
            c = compare(row, above)
            out.append(c is not None and c < 0)
        else:
            out.append(sa == "profit" and sb == "loss")
    return out


# ── teaching-line eligibility (SPEC §8) ─────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class TeachFacts:
    """The sign-aware facts of one Money Map picture that decide which teaching lines are TRUE of it.

    profit / loss — a profit year (no costs card) / a loss year (the costs card is drawn);
    has_gp / has_op — the flow draws a gross / an operating step (either sign);
    p_gross — a profit year whose gross step is profit-LABELLED ("Gross profit is revenue minus the cost of sales.");
    p_gross_op — a profit year whose gross AND operating steps are both profit-labelled (`mm.teach.op` names both);
    net_le_op — a profit year, the operating step a profit, net a profit, and net ≤ operating by `compare`
                (otherwise "after all costs" is false: other items added income);
    named — the number of NAMED revenue parts drawn ("Everything else" and the eliminations are not named);
    cos / opex — a cost of sales / operating expenses is drawn (a profit year's gross / gross+operating steps, or a
                 loss year's costs-card part);
    costs_plain_parts — a loss year whose card is the plain "Costs and expenses" (never "Costs, after other items")
                        with both a cost of sales and an operating expenses part."""
    profit: bool
    loss: bool
    has_gp: bool
    has_op: bool
    p_gross: bool
    p_gross_op: bool
    net_le_op: bool
    named: int
    cos: bool
    opex: bool
    costs_plain_parts: bool


def _step(flow: Sequence[Any], prefix: str) -> Optional[Mapping[str, Any]]:
    for row in flow[1:-1]:
        if isinstance(row, Mapping) and isinstance(row.get("label"), str) and row["label"].startswith(prefix):
            return row
    return None


def teach_facts(image_spec: Any) -> TeachFacts:
    """The TeachFacts of a composed Money Map `image_spec` (`news_templates`' `bars` picture: `flow`, `segments`,
    optional `costs`). Read from the LABELS (signs) and `compare` (sizes) only. ValueError for a spec without a
    non-empty flow list (a Money Map always has one: never guessed). Pure."""
    if not isinstance(image_spec, Mapping):
        raise ValueError("teach_facts: the image spec is not a mapping")
    flow = image_spec.get("flow")
    if not isinstance(flow, list) or len(flow) < 2 or not all(isinstance(r, Mapping) for r in flow):
        raise ValueError("teach_facts: the image spec has no flow of at least two steps")
    costs = image_spec.get("costs")
    loss = isinstance(costs, Mapping)
    profit = not loss
    gross, op, net = _step(flow, _GROSS_PREFIX), _step(flow, _OP_PREFIX), flow[-1]
    gross_profit = gross is not None and step_sign(gross.get("label")) == "profit"
    op_profit = op is not None and step_sign(op.get("label")) == "profit"
    net_profit = step_sign(net.get("label")) == "profit"
    c = compare(net, op) if op is not None else None
    net_le_op = profit and op_profit and net_profit and c is not None and c <= 0
    segments = image_spec.get("segments")
    named = sum(1 for s in (segments if isinstance(segments, list) else [])
                if isinstance(s, Mapping) and isinstance(s.get("label"), str)
                and s["label"] not in (_BAR_OTHER, _BAR_ELIM))
    parts = costs.get("parts") if loss else None
    part_labels = [p.get("label") for p in (parts if isinstance(parts, list) else []) if isinstance(p, Mapping)]
    total = costs.get("total") if loss else None
    total_label = total.get("label") if isinstance(total, Mapping) else None
    l_cos, l_opex = _COST_SALES in part_labels, _COST_OPEX in part_labels
    return TeachFacts(
        profit=profit, loss=loss, has_gp=gross is not None, has_op=op is not None,
        p_gross=profit and gross_profit, p_gross_op=profit and gross_profit and op_profit,
        net_le_op=bool(net_le_op), named=named,
        cos=(profit and gross is not None) or (loss and l_cos),
        opex=(profit and gross is not None and op is not None) or (loss and l_opex),
        costs_plain_parts=loss and total_label == _COST_TOTAL and l_cos and l_opex)


def _true_of(teach_id: str, f: TeachFacts) -> bool:
    return {
        "mm.l3.none": True,
        "mm.p.gross": f.p_gross,
        "mm.teach.top": True,
        "mm.teach.cos": f.cos,
        "mm.teach.opex": f.opex,
        "mm.teach.op": f.p_gross_op,
        "mm.teach.net": f.net_le_op,
        "mm.teach.bottom": f.profit,
        "mm.teach.margin": f.profit,
        "mm.teach.fy": True,
        "mm.teach.parts": f.named >= 1,
        "mm.teach.loss2": f.loss,
        "mm.teach.costs": f.costs_plain_parts,
    }[teach_id]


def eligible(facts: TeachFacts) -> Tuple[str, ...]:
    """TEACH_ORDER filtered to the lines true of the record `facts` describes (SPEC §8's table). Pure."""
    if not isinstance(facts, TeachFacts):
        raise TypeError("eligible: expected TeachFacts")
    return tuple(t for t in TEACH_ORDER if _true_of(t, facts))


def pick_teach(source_ref: Any, eligible_ids: Sequence[str], avoid: Sequence[str] = ()) -> Optional[str]:
    """The teaching line to speak: index `int(sha256("mm.teach|" + source_ref), 16) % len(eligible_ids)`, then the
    first id from there (wrapping) that is not in `avoid` (the lines spoken in the last TEACH_HISTORY_POSTS Money Map
    posts). None when `eligible_ids` is empty or every eligible id is avoided — no teaching line, never a repeat.
    Deterministic. TypeError for a non-string `source_ref`. Pure."""
    if not isinstance(source_ref, str) or not source_ref:
        raise TypeError("pick_teach: source_ref must be a non-empty string")
    ids = list(eligible_ids)
    if not ids:
        return None
    skip = set(avoid)
    k = int(hashlib.sha256(("mm.teach|" + source_ref).encode("utf-8")).hexdigest(), 16) % len(ids)
    for step in range(len(ids)):
        cand = ids[(k + step) % len(ids)]
        if cand not in skip:
            return cand
    return None


def ring_for(teach_id: Optional[str], image_spec: Any) -> Optional[Dict[str, str]]:
    """{"target": RING_TARGETS[teach_id], "label": the drawn string the ring circles} for a teaching line on THIS
    picture, or None (no teaching line, an unknown id, or a label the picture does not draw — fail closed). Labels:
    revenue → the revenue total's label (panel 1); stack → the first revenue part's label; gross / op / net → that flow
    row's label (a profit year; cos rings the gross row, opex the operating row); callout → the callout line;
    subtitle → the year line; a loss year's net_loss → the costs card's net label; its costs / cos / opex → the costs
    bar's label (the mock rings the whole bar). Pure."""
    if teach_id is None or teach_id not in RING_TARGETS or not isinstance(image_spec, Mapping):
        return None
    target = RING_TARGETS[teach_id]
    flow = image_spec.get("flow")
    if not isinstance(flow, list) or not flow or not all(isinstance(r, Mapping) for r in flow):
        return None
    costs = image_spec.get("costs")
    label: Any = None
    if target == "revenue":
        label = flow[0].get("label")
    elif target == "stack":
        segs = image_spec.get("segments")
        named = [s.get("label") for s in (segs if isinstance(segs, list) else [])
                 if isinstance(s, Mapping) and s.get("label") not in (_BAR_OTHER, _BAR_ELIM)]
        label = named[0] if named else None
    elif target == "callout":
        label = image_spec.get("callout") if costs is None else None
    elif target == "subtitle":
        label = image_spec.get("subtitle")
    elif isinstance(costs, Mapping):
        if target == "net_loss":
            net = costs.get("net")
            label = net.get("label") if isinstance(net, Mapping) else None
        elif target in ("costs", "cos", "opex"):
            total = costs.get("total")
            label = total.get("label") if isinstance(total, Mapping) else None
    else:
        row: Optional[Mapping[str, Any]] = None
        if target in ("gross", "cos"):
            row = _step(flow, _GROSS_PREFIX)
        elif target in ("op", "opex"):
            row = _step(flow, _OP_PREFIX)
        elif target == "net" and len(flow) >= 2:
            row = flow[-1]
        label = row.get("label") if row is not None else None
    if not isinstance(label, str) or not label:
        return None
    return {"target": target, "label": label}


def anim_rows(teach: bool) -> Tuple[int, ...]:
    """The frame each spoken line L2..L6 plays over: L2 frame 1, L3 frame 2, L4 frame 3, then the teaching line (when
    spoken) and the app line on frame 3. Pure."""
    return (1, 2, 3, 3, 3) if teach else (1, 2, 3, 3)


# ── the word cap and the drop order ─────────────────────────────────────────────────────────────────────────────────


def words(text: str) -> int:
    """Words as the narration bounds count them (`news_templates._words`: whitespace-split)."""
    return len(text.split())


def bound_problem(hook: Any, lines: Any) -> Optional[str]:
    """Why an animated narration — the hook (L1) and its lines L2..L6, the store line excluded — is outside MM_ANIM_*,
    or carries a word the timing table cannot hold (AUDIO_WORD_MAX_CHARS), or None. Pure."""
    if not isinstance(hook, str) or not isinstance(lines, (list, tuple)) or not all(isinstance(x, str) for x in lines):
        return "not a hook and a list of lines"
    if not MM_ANIM_HOOK_WORDS[0] <= words(hook) <= MM_ANIM_HOOK_WORDS[1]:
        return f"the hook is {words(hook)} words (range {MM_ANIM_HOOK_WORDS})"
    for i, line in enumerate(lines):
        if not MM_ANIM_LINE_WORDS[0] <= words(line) <= MM_ANIM_LINE_WORDS[1]:
            return f"line {i} is {words(line)} words (range {MM_ANIM_LINE_WORDS})"
    total = words(hook) + sum(words(x) for x in lines)
    if not MM_ANIM_NARRATION_WORDS[0] <= total <= MM_ANIM_NARRATION_WORDS[1]:
        return f"the narration is {total} words (range {MM_ANIM_NARRATION_WORDS})"
    if any(len(tok) > AUDIO_WORD_MAX_CHARS for text in [hook, *lines] for tok in text.split()):
        return f"a word over {AUDIO_WORD_MAX_CHARS} characters"
    return None


@dataclass(frozen=True)
class LineFit:
    """One fitting narration: `lines` = L2..L6 (L5, the teaching line, only when `teach`), the indexes of the L2 and
    L3 options it used, and its L1..L6 word count."""
    lines: Tuple[str, ...]
    l2: int
    l3: int
    teach: bool
    words: int


@dataclass(frozen=True)
class LineChoice:
    """The two narrations `choose_lines` found: `teach` (None when no teaching line was given or none fits) and
    `plain` (always)."""
    teach: Optional[LineFit]
    plain: LineFit


#: One candidate `choose_lines` tried: (variant "teach" / "plain" / "restore", L2 index, L3 index, L1..L6 words,
#: the bound problem or None) — for the INFO line of a refusal.
Trace = Tuple[Tuple[str, int, int, int, Optional[str]], ...]


def choose_lines(hook: str, l2_options: Sequence[str], l3_options: Sequence[str], l4: str, app_line: str,
                 teach_line: Optional[str] = None) -> Tuple[Optional[LineChoice], Trace]:
    """The animated narration's line choice under MM_ANIM_* (`bound_problem`), first fit wins:

    * `l2_options` — L2, most complete first (`mm.bu.rev.one.nofy`, then `mm.bu.rev.none.nofy`); `l3_options` — L3,
      most complete first, the builder's own fallbacks (a profit year with both steps: `mm.bu.flow.both`,
      `mm.bu.flow.short`, `mm.bu.flow.none`; else `mm.bu.flow.gross` / `.operating` → `.flow.none`, or a loss year's
      cost lines → `cost(.after).total`). L4 (the callout) and L6 (`app_line`) are never dropped.
    * WITH the teaching line (owner decision (e), 2026-12-06): L3 shortens first — [L2[0], L3[j], L4, T, L6] for every
      j in order — BEFORE the teaching line drops. The teaching line never pushes L2 to a later option.
    * PLAIN (no teaching line): [L2[0], L3[0]] → [L2[1..], L3[0]] (L2's part drops) → [L2[last], L3[j]] for j = 1..
      (L3 shortens); then a RESTORE pass: once L3 had to give way, the earliest L2 option that now fits with that same
      L3 is put back (the drop order decides what goes, never more than needed). The teaching line is never restored
      here: every [L2[0], L3[j], T] was already tried above.

    Returns (choice, trace); choice is None when no PLAIN narration fits (no animated block: the day keeps today's
    build-up). ValueError on empty option lists. Pure."""
    l2s, l3s = list(l2_options), list(l3_options)
    if not l2s or not l3s:
        raise ValueError("choose_lines: L2 and L3 each need at least one option")
    trace: List[Tuple[str, int, int, int, Optional[str]]] = []

    def attempt(variant: str, i: int, j: int, with_teach: bool) -> Optional[LineFit]:
        lines = [l2s[i], l3s[j], l4] + ([teach_line] if with_teach and teach_line is not None else []) + [app_line]
        n = words(hook) + sum(words(x) for x in lines) if all(isinstance(x, str) for x in lines) else -1
        problem = bound_problem(hook, lines)
        trace.append((variant, i, j, n, problem))
        if problem is not None:
            return None
        return LineFit(lines=tuple(lines), l2=i, l3=j, teach=with_teach, words=n)

    teach_fit: Optional[LineFit] = None
    if teach_line is not None:
        for j in range(len(l3s)):
            teach_fit = attempt("teach", 0, j, True)
            if teach_fit is not None:
                break
    plain: Optional[LineFit] = None
    order = [(i, 0) for i in range(len(l2s))] + [(len(l2s) - 1, j) for j in range(1, len(l3s))]
    for i, j in order:
        plain = attempt("plain", i, j, False)
        if plain is not None:
            break
    if plain is not None and plain.l3 > 0:
        for i in range(plain.l2):
            restored = attempt("restore", i, plain.l3, False)
            if restored is not None:
                plain = restored
                break
    if plain is None:
        return None, tuple(trace)
    return LineChoice(teach=teach_fit, plain=plain), tuple(trace)


# ── the frozen INPUT compose is given ───────────────────────────────────────────────────────────────────────────────


def normalize_avoid(spoken: Any) -> List[str]:
    """The `avoid` list of a teach history: the teaching ids among `spoken` (any order, duplicates, None for a post
    that spoke none), sorted and unique; anything that is not a TEACH_ORDER id is dropped. Pure."""
    if not isinstance(spoken, (list, tuple)):
        return []
    return sorted({s for s in spoken if isinstance(s, str) and s in TEACH_ORDER})


def input_problem(value: Any) -> Optional[str]:
    """Why `value` is not a valid `mm_anim_input` — exactly {"teach": bool, "avoid": a sorted, unique list of at most
    TEACH_HISTORY_POSTS TEACH_ORDER ids} — or None. Pure."""
    if not isinstance(value, Mapping) or set(value) != {"teach", "avoid"}:
        return "mm_anim_input is not exactly {teach, avoid}"
    if not isinstance(value["teach"], bool):
        return "mm_anim_input.teach is not a bool"
    avoid = value["avoid"]
    if not isinstance(avoid, list) or len(avoid) > TEACH_HISTORY_POSTS:
        return f"mm_anim_input.avoid is not a list of at most {TEACH_HISTORY_POSTS}"
    if not all(isinstance(a, str) and a in TEACH_ORDER for a in avoid):
        return "mm_anim_input.avoid holds an id that is not a teaching line"
    if avoid != sorted(set(avoid)):
        return "mm_anim_input.avoid is not sorted and unique"
    return None


def _check_tables() -> None:
    """Import-time consistency of the tables (a mismatch is a programming error, never data)."""
    if set(RING_TARGETS) != set(TEACH_ORDER) or len(set(TEACH_ORDER)) != len(TEACH_ORDER):
        raise RuntimeError("money_map_anim: RING_TARGETS and TEACH_ORDER disagree")
    if not set(RING_TARGETS.values()) <= set(RING_TARGET_NAMES):
        raise RuntimeError("money_map_anim: a ring target outside RING_TARGET_NAMES")
    for t in TEACH_ORDER:
        if len(t) > MM_ANIM_TEACH_MAX_CHARS or not MM_ANIM_TEACH_RE.fullmatch(t):
            raise RuntimeError(f"money_map_anim: teaching id {t!r} outside the asset metadata's shape")


_check_tables()
