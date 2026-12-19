"""Home Market Pulse: the ☾ / ☀ chip left of a right-aligned day change (owner, 2026-12-10).

*"you can move the current % to the right side, and the after-hour % right on the left side
of this current %. just like how we did for the assets portfolio."* The backend half is in
`test_home_pulse_extended_hours.py`; this pins the iOS half from the Swift source (no XCTest
target exists). Comment-stripped and brace-bounded, so an explanatory comment beside a
reverted fix cannot keep a guard green; each guard has a hand-applied mutation below.

  * the six DTO keys are Optional — `HomeDashboardSnapshotStore` re-decodes saved raw bytes
    (up to 96 h old) and an older backend omits them; a required key blanks the whole Home;
  * `mapPulse` carries them only beside a MEASURED change, and `mapWatchlistTile` (which
    rebuilds the item by hand) forwards them;
  * the card gates the chip AND the tail on New York's clock (a saved snapshot must not paint
    this morning's print after the bell) and on a known change;
  * the chip slot reports `idealWidth: 0` — `EqualWidthHStack` sizes every tile from the
    widest tile's IDEAL width, so without it a wide chip would widen the whole strip
    instead of dropping out the way the Assets row's does;
  * the chip sits BEFORE the day change, and the line is trailing-aligned.
"""
import re
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
IOS = BACKEND.parent / "frontend/ios/ios"
FILES = {
    "models": IOS / "Models/HomeDashboardModels.swift",
    "repo": IOS / "Core/Repositories/HomeRepository.swift",
    "card": IOS / "Views/Molecules/MarketPulseCard.swift",
}
_DTO_KEYS = {
    "extendedPrice": ("Double?", "extended_price"),
    "extendedChangePercent": ("Double?", "extended_change_percent"),
    "extendedSession": ("String?", "extended_session"),
    "extendedSparkline": ("[Double]?", "extended_sparkline"),
    "extendedRegularShare": ("Double?", "extended_regular_share"),
    "extendedSpanTo": ("Double?", "extended_span_to"),
}
_FORWARDED = ("extendedSession", "extendedChangePercent", "extendedSparkline",
              "extendedRegularShare", "extendedSpanTo")


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        if line.lstrip().startswith("//"):
            continue
        m = re.search(r"\s//", line)
        if m and line[: m.start()].count('"') % 2 == 0:
            line = line[: m.start()]
        out.append(line)
    return "\n".join(out)


def _sources() -> dict:
    out = {}
    for key, path in FILES.items():
        assert path.exists(), f"{path} is missing — every assertion below would be vacuous"
        out[key] = path.read_text()
    return out


def _braced(src: str, anchor: str) -> str:
    m = re.search(anchor, src)
    assert m, f"`{anchor}` not found"
    open_at = src.index("{", m.end() - 1 if src[m.end() - 1] == "{" else m.end())
    depth = 0
    for i in range(open_at, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[open_at: i + 1]
    pytest.fail(f"unbalanced braces after `{anchor}`")


def _flat(s: str) -> str:
    return re.sub(r"\s+", " ", s)


# ── The guards (each takes the raw sources, so a mutation can be fed through it) ───────

def _check_dto_keys_are_optional(src: dict) -> None:
    dto = _braced(_strip_comments(src["models"]), r"struct MarketPulseItemDTO: nonisolated Decodable \{")
    for name, (swift_type, wire) in _DTO_KEYS.items():
        assert re.search(rf"\blet {name}: {re.escape(swift_type)}(?=\s)", dto), \
            f"MarketPulseItemDTO.{name} must be `{swift_type}` (Optional)"
        assert f'case {name} = "{wire}"' in dto, f"CodingKeys: {name} ↔ {wire}"


def _check_map_pulse_gates_on_a_known_change(src: dict) -> None:
    body = _flat(_braced(_strip_comments(src["repo"]),
                         r"private static func mapPulse\(_ dto: MarketPulseItemDTO\) -> MarketPulseItem \{"))
    assert re.search(r"let showsExtended = changeKnown && extendedSession != nil && extendedPercent != nil", body), \
        "mapPulse: the chip ships only beside a measured change"
    for name in _FORWARDED:
        assert re.search(rf"{name}: showsExtended \?", body), f"mapPulse: {name} not gated on showsExtended"
    assert "dto.extendedChangePercent.flatMap { $0.isFinite ? $0 : nil }" in body, \
        "mapPulse: a non-finite move must be dropped"


def _check_watchlist_tile_forwards(src: dict) -> None:
    body = _braced(_strip_comments(src["repo"]),
                   r"private static func mapWatchlistTile\(_ dto: MarketPulseItemDTO\) -> MarketPulseItem \{")
    for name in _FORWARDED:
        assert f"{name}: tile.{name}" in body, f"mapWatchlistTile drops {name}"


def _check_card_gates_on_the_clock(src: dict) -> None:
    card = _strip_comments(src["card"])
    move = _flat(_braced(card, r"private var extendedMove: \(session: ExtendedSession, percent: Double\)\? \{"))
    assert "item.changeKnown" in move, "extendedMove: no chip beside an unknown change"
    assert "percent.isFinite" in move
    assert "if case .open? = MarketHoursUtil.liveSessionStatus() { return nil }" in move, \
        "extendedMove: the chip must follow New York's regular session"
    tail = _flat(_braced(card, r"private var afterHoursTail: SparklineTail\? \{"))
    assert "guard extendedMove != nil else { return nil }" in tail, \
        "afterHoursTail: the gray tail only beside a chip, outside the regular session"
    assert "tail: afterHoursTail" in card, "the sparkline never receives the tail"


def _check_chip_slot_never_widens_the_strip(src: dict) -> None:
    chip = _flat(_braced(_strip_comments(src["card"]), r"private var extendedMoveChip: some View \{"))
    assert "ViewThatFits(in: .horizontal)" in chip, "the chip must drop whole, never truncate"
    assert ".frame(minWidth: 0, idealWidth: 0, maxWidth: .infinity, alignment: .trailing)" in chip, \
        "the chip slot must report idealWidth 0 or EqualWidthHStack widens every tile"
    assert ".layoutPriority(-1)" in chip, "the day change must take its width first"
    assert "leadingSymbol: move.session.symbolName" in chip


def _check_day_change_trails_the_chip(src: dict) -> None:
    card = _flat(_strip_comments(src["card"]))
    m = re.search(r"if !item\.isDelisted \{ HStack\(spacing: 0\) \{ extendedMoveChip Text\(item\.changeText\)"
                  r"(?P<mods>.*?)\} \.frame\(maxWidth: \.infinity, alignment: \.trailing\)", card)
    assert m, "the bottom line must be HStack { chip; day change } aligned trailing"


GUARDS = {
    "dto_optional": _check_dto_keys_are_optional,
    "map_pulse": _check_map_pulse_gates_on_a_known_change,
    "watchlist_forward": _check_watchlist_tile_forwards,
    "card_clock": _check_card_gates_on_the_clock,
    "chip_ideal_width": _check_chip_slot_never_widens_the_strip,
    "trailing_line": _check_day_change_trails_the_chip,
}


@pytest.mark.parametrize("name", sorted(GUARDS))
def test_the_guard_holds_on_the_real_source(name):
    GUARDS[name](_sources())


# Each mutation is the regression its guard exists for; the anchor must match exactly once.
MUTATIONS = [
    ("dto_optional", "models", "    let extendedSession: String?\n", "    let extendedSession: String\n"),
    ("map_pulse", "repo", "let showsExtended = changeKnown && ", "let showsExtended = "),
    ("watchlist_forward", "repo", "            extendedSpanTo: tile.extendedSpanTo,\n", ""),
    ("card_clock", "card",
     "        if case .open? = MarketHoursUtil.liveSessionStatus() { return nil }\n        return (session, percent)",
     "        return (session, percent)"),
    ("card_clock", "card", "        guard extendedMove != nil else { return nil }\n", ""),
    ("chip_ideal_width", "card",
     ".frame(minWidth: 0, idealWidth: 0, maxWidth: .infinity, alignment: .trailing)",
     ".frame(maxWidth: .infinity, alignment: .trailing)"),
    ("trailing_line", "card",
     "                        extendedMoveChip\n                        Text(item.changeText)",
     "                        Text(item.changeText)"),
]


@pytest.mark.parametrize("guard, key, old, new", MUTATIONS,
                         ids=[f"{m[0]}-{i}" for i, m in enumerate(MUTATIONS)])
def test_each_guard_fails_on_its_mutation(guard, key, old, new):
    src = _sources()
    assert src[key].count(old) == 1, f"mutation anchor drifted ({src[key].count(old)} matches): {old!r}"
    src[key] = src[key].replace(old, new)
    with pytest.raises(AssertionError):
        GUARDS[guard](src)


def test_a_comment_cannot_keep_a_guard_green():
    """The explanatory comments name every token; with the code gone they must not pass."""
    src = _sources()
    src["card"] = src["card"].replace(
        ".frame(minWidth: 0, idealWidth: 0, maxWidth: .infinity, alignment: .trailing)",
        ".frame(maxWidth: .infinity, alignment: .trailing)\n"
        "            // .frame(minWidth: 0, idealWidth: 0, maxWidth: .infinity, alignment: .trailing)",
    )
    with pytest.raises(AssertionError):
        _check_chip_slot_never_widens_the_strip(src)
