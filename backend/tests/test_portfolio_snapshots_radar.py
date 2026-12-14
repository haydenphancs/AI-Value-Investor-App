"""The portfolio Snapshots radar's Price and Insiders & Ownership axes never reach a model's
OWN words (owner 2026-12-11: "Keep all 5 axes" — Price stays on the card, kept out of AI chat).

`PortfolioInsightsService._quality_peekers()` answers all five radar axes, and portfolio Cay AI
chat (`portfolio_chat_context._quality_mix`) calls it. Chat must read ONLY the three
`QUALITY_DIMENSIONS` (Financial Health / Growth / Profitability): a portfolio-level valuation
band ("Price: Solid") or insider-trading blend in a chat prompt is exactly what the portfolio
AI compliance rules ban.

The weekly digest is the ONE exception (owner 2026-12-12, "All 5, fixed wording"): it shows all
five points, but only as code-rendered rows and code-written sentences the model picks by id
(`portfolio_digest_sentences`); `tests/test_portfolio_digest_service.py` pins that no model
text reaches the card.

1. Behaviour: with peekers that answer all five axes (Price and Ownership rated 5 and spied),
   the chat block carries no Price / Insiders & Ownership rating, and the two extra peekers are
   never even called.
2. Source scan (AST-bounded to chat's `_quality_tools` / `_quality_mix`, comments and
   docstrings gone), with a mutation list the test itself runs so the guard is proven
   non-vacuous.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Callable, List

import pytest

from app.services import portfolio_chat_context as pcc
from app.services import portfolio_digest_facts as facts_mod
from app.services import portfolio_insights_service as pis

_BACKEND = Path(__file__).resolve().parents[1]
_CHAT = _BACKEND / "app/services/portfolio_chat_context.py"

_BANNED_LABELS = ("Price", "Insiders & Ownership", "Insiders", "Ownership")
_TICKERS = ["AAPL", "MSFT", "XOM"]


class _Snap:
    def __init__(self, rating):
        self.rating = rating


def _five_axis_peekers(asked: List[str]):
    """Every radar axis answered; Price and Ownership rated 5 and recorded when called."""
    async def health(t):
        return _Snap(4)

    async def growth(t):
        return _Snap(2)

    async def profitability(t):
        return _Snap(3)

    async def price(t):
        asked.append(f"price:{t}")
        return _Snap(5)

    async def ownership(t):
        asked.append(f"ownership:{t}")
        return _Snap(5)

    peekers = {"health": health, "growth": growth, "profitability": profitability,
               "price": price, "ownership": ownership}
    assert set(peekers) == {k for k, _ in pis.RADAR_AXES}, "a radar axis is not answered"
    return peekers


def _assert_no_banned_label(text: str) -> None:
    for word in _BANNED_LABELS:
        assert word not in text, f"{word!r} reached an AI surface: {text[:400]}"


@pytest.mark.asyncio
async def test_the_chat_block_never_carries_a_price_or_ownership_rating(monkeypatch):
    asked: List[str] = []
    peekers = _five_axis_peekers(asked)
    monkeypatch.setattr(pis.PortfolioInsightsService, "_quality_peekers",
                        staticmethod(lambda: peekers))
    out, rated, missed = await pcc._quality_mix(_TICKERS, 2.0)
    assert out is not None and missed == 0
    assert [label for label, _ in out] == ["Financial Health", "Growth", "Profitability"]
    assert rated == 3 * len(_TICKERS)
    assert asked == [], f"chat read a radar-only axis: {asked}"

    facts = pcc.PortfolioFacts(as_of="2026-12-11 10:00", status="ok", entered_count=3,
                               quality=out, quality_considered=len(_TICKERS))
    for with_lists in (True, False):
        line = pcc._quality_line(facts, with_lists)
        assert line and line.startswith("Caydex quality ratings")
        _assert_no_banned_label(line)


def test_the_ai_dimension_list_is_three_and_the_radar_list_is_five():
    assert pis.QUALITY_DIMENSIONS == [
        ("health", "Financial Health"),
        ("growth", "Growth"),
        ("profitability", "Profitability"),
    ]
    # The digest's five points are the radar's, labelled as the stock screen prints them.
    assert list(facts_mod.SNAPSHOT_AXES) == list(pis.RADAR_AXES)
    assert pis.RADAR_AXES == [
        ("profitability", "Profitability"),
        ("growth", "Growth"),
        ("price", "Price"),
        ("health", "Financial Health"),
        ("ownership", "Insiders & Ownership"),
    ]


# ── Source scan: chat's quality read takes the three dimensions, never the radar list ──


def _function_source(raw: str, name: str) -> str:
    """The body of module-level ``name`` with comments and its docstring gone (AST round
    trip), so a revert kept as a comment or prose about the radar never satisfies or trips
    the check."""
    tree = ast.parse(raw)
    nodes = [n for n in tree.body
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    assert len(nodes) == 1, f"{name} moved or is defined {len(nodes)} times — update this guard"
    node = nodes[0]
    if (node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(getattr(node.body[0], "value", None), ast.Constant)
            and isinstance(node.body[0].value.value, str)):
        node.body = node.body[1:]
    return ast.unparse(node)


def _walks_the_peekers(code: str) -> bool:
    """True when a `for` (statement or comprehension) iterates the peekers mapping itself —
    `peekers`, `peekers.items()` / `.keys()` / `.values()` — which holds all five axes. A
    membership test (`if dim in peekers`) is fine."""
    for node in ast.walk(ast.parse(code)):
        if not isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            continue
        it = node.iter
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute):
            it = it.func.value
        if isinstance(it, ast.Name) and it.id == "peekers":
            return True
    return False


def _check_reads_only_the_dimensions(raw: str, func: str) -> None:
    code = _function_source(raw, func)
    assert "QUALITY_DIMENSIONS" in code, f"{func} no longer reads QUALITY_DIMENSIONS"
    assert "RADAR_AXES" not in code, f"{func} reads the radar's axes"
    for banned in ("'price'", "'ownership'"):
        assert banned not in code, f"{func} names a radar-only axis {banned}"
    assert not _walks_the_peekers(code), f"{func} iterates the peekers mapping"


def _check_chat(raw: str) -> None:
    # `_quality_tools` hands `_quality_mix` the dimension list it walks.
    _check_reads_only_the_dimensions(raw, "_quality_tools")
    code = _function_source(raw, "_quality_mix")
    assert "RADAR_AXES" not in code, "chat's quality peeks read the radar's axes"
    assert not _walks_the_peekers(code), "chat's quality peeks iterate the peekers mapping"
    assert "for dim, _ in dimensions" in code, "chat's peeks no longer walk the dimensions"


def test_the_chat_path_reads_only_the_three_dimensions():
    _check_chat(_CHAT.read_text(encoding="utf-8"))


_MUTATIONS: List[tuple] = [
    ("chat-reads-radar", _CHAT, _check_chat,
     "list(pis.QUALITY_DIMENSIONS)", "list(pis.RADAR_AXES)"),
    ("chat-walks-peekers", _CHAT, _check_chat,
     "for dim, _ in dimensions for sym in tickers]",
     "for dim in peekers.keys() for sym in tickers]"),
    # A revert kept as a trailing comment: the AST round trip drops it.
    ("chat-revert-as-comment", _CHAT, _check_chat,
     "list(pis.QUALITY_DIMENSIONS),",
     "list(pis.RADAR_AXES),  # was: list(pis.QUALITY_DIMENSIONS),"),
]


@pytest.mark.parametrize("label, path, check, old, new", _MUTATIONS,
                         ids=[m[0] for m in _MUTATIONS])
def test_each_guard_fails_on_its_mutation(label, path, check: Callable[[str], None], old, new):
    raw = path.read_text(encoding="utf-8")
    assert raw.count(old) == 1, f"[{label}] the mutation anchor moved — update the mutation"
    check(raw)   # the real source passes
    mutated = raw.replace(old, new, 1)
    assert mutated != raw
    with pytest.raises(AssertionError):
        check(mutated)
