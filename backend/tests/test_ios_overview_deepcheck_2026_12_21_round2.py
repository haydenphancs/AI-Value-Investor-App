"""Detail Overview deep check, 2026-12-21, round 2 (iOS gaps + the Performance basis).

Each rule here was a wrong or misleading figure on screen:

* D1 — the Performance card's CAGRs are PRICE-ONLY (split-adjusted closes, no dividends; the
  owner's delegate kept that basis), yet the card called them "Average annual return". A
  dividend payer's price CAGR is not its return. The server now says what it measured
  (`return_basis`, "price" | "total") and may add one `basis_note`; the app then reads
  "Average annual price change" and draws the note once at the foot of the card. An older
  server sends neither key: the app must still decode and keep today's wording. A row with
  no window label reads a neutral "Average annual" on every basis: the caption directly
  above it already names the basis, and repeating it printed the same words twice.
* G15 — the ETF, index and commodity headers printed their day change at 2 places whatever
  the price, so a $0.85 fund down $0.0045 read "-0.00" beside "$0.8500": the change now
  takes the price's places, as the stock header does (`HeaderMoney.places(forPrice:)`).
* G14 — the gold preview showed six tiles while the server sends eight, so the preview never
  showed the 3 + 3 + 2 layout the live card has.

No XCTest target exists, so each rule is pinned in the Swift source (comments stripped, each
declaration brace- or paren-bounded) and the arithmetic is modelled here. Every source guard
is mutation-checked by `test_each_mutation_is_killed`: the source is broken IN MEMORY and the
guard must fail with its own message. Nothing here compiles Swift.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Callable, Dict, List, Optional

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_IOS = _ROOT / "frontend/ios/ios"
_SECTION = _IOS / "Views/Organisms/TickerDetailPerformanceSection.swift"
_SHARED_DTO = _IOS / "Models/CryptoAPIModels.swift"
_INDEX_DTO = _IOS / "Models/IndexDetailResponseModels.swift"
_ETF_DTO = _IOS / "Models/ETFDetailResponseModels.swift"
_COMMODITY_DTO = _IOS / "Models/CommodityDetailResponseModels.swift"
_STOCK_DTO = _IOS / "Models/StockOverviewResponseModels.swift"
_ETF = _IOS / "Models/ETFDetailModels.swift"
_INDEX = _IOS / "Models/IndexDetailModels.swift"
_COMMODITY = _IOS / "Models/CommodityDetailModels.swift"
_COMMODITY_SERVICE = _ROOT / "backend/app/services/commodity_service.py"

_PRICE_CAPTION = "Average annual price change"
_OLD_CAPTION = "Average annual return"

# A mutation swaps a file's text here; every guard reads through `_raw`.
_OVERRIDES: Dict[Path, str] = {}


def _raw(path: Path) -> str:
    return _OVERRIDES.get(path) or path.read_text(encoding="utf-8")


def _strip(src: str) -> str:
    """Drop `//` and `/* */` comments, leaving string literals (which hold "//" in URLs) whole."""
    out, i, n, in_str = [], 0, len(src), False
    while i < n:
        c = src[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if c in '"\n':
                in_str = False
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j == -1 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        if src.startswith('"""', i):
            j = src.find('"""', i + 3)
            j = n if j == -1 else j + 3
            out.append(src[i:j])
            i = j
            continue
        if c == '"':
            in_str = True
        out.append(c)
        i += 1
    return "".join(out)


def _code(path: Path) -> str:
    """The file without comments and without its previews (sample views, never shipped)."""
    src = _strip(_raw(path))
    cut = src.find("#Preview")
    return src if cut == -1 else src[:cut]


def _bounded(src: str, header: str, open_ch: str, close_ch: str) -> str:
    """The `open_ch`…`close_ch`-balanced span that `header` opens (its own last `open_ch`)."""
    assert src.count(header) == 1, f"guard is stale: {header!r} found {src.count(header)}x"
    start = src.index(header)
    own = header.rfind(open_ch)
    at = start + own if own != -1 else src.index(open_ch, start + len(header))
    depth = 0
    for i in range(at, len(src)):
        depth += {open_ch: 1, close_ch: -1}.get(src[i], 0)
        if depth == 0:
            return src[at:i + 1]
    pytest.fail(f"unbalanced {open_ch}{close_ch} after {header!r}")


def _block(src: str, header: str) -> str:
    return _bounded(src, header, "{", "}")


def _call(src: str, header: str) -> str:
    return _bounded(src, header, "(", ")")


def _flat(src: str) -> str:
    return " ".join(src.split())


# ── Python models of the Swift arithmetic (HeaderMoney, as test_..._i1a models it) ──


def _swift_rounded(x: float) -> float:
    """`Double.rounded()`: to nearest, ties away from zero."""
    return math.copysign(math.floor(abs(x) + 0.5), x)


def _hm_places(price: float) -> int:
    return 4 if math.isfinite(price) and abs(price) < 1 else 2


def _hm_signed(value: float, places: int) -> str:
    if not math.isfinite(value):
        return "—"
    scaled = _swift_rounded(value * 10 ** places)
    shown = value if not math.isfinite(scaled) else scaled / 10 ** places
    shown = 0.0 if shown == 0 else shown
    integer, _, frac = f"{abs(shown):.{places}f}".partition(".")
    return ("-" if value < 0 else "+") + f"{int(integer):,}" + ("." + frac if frac else "")


def _fund_change(value: float, price: float) -> str:
    """`ETF/Index/CommodityHeaderFormat.change(_:price:)`."""
    return _hm_signed(value, _hm_places(price))


def _caption(return_basis: Optional[str]) -> str:
    """`PerformanceBenchmarkSummary.captionText`."""
    price_only = return_basis is not None and return_basis.strip().lower() == "price"
    return _PRICE_CAPTION if price_only else _OLD_CAPTION


def _row_label(window_label: Optional[str], return_basis: Optional[str]) -> str:
    """The primary row's label (`PerformanceBenchmarkSummary.rows`). The basis lives in the
    caption over the table, so the fallback is neutral whatever `return_basis` says."""
    del return_basis
    return window_label if window_label is not None else "Average annual"


def _note(basis_note: Optional[str]) -> Optional[str]:
    """`PerformanceBenchmarkSummary.displayBasisNote`."""
    if basis_note is None or not basis_note.strip():
        return None
    return basis_note.strip()


# ── G15: the fund headers' change takes the price's places ───────────────────

_FUND_ENUMS = ((_ETF, "enum ETFHeaderFormat {"), (_INDEX, "enum IndexHeaderFormat {"),
               (_COMMODITY, "enum CommodityHeaderFormat {"))

_FUND_MODELS = (
    (_ETF, "struct ETFDetailData: Identifiable {", "ETFHeaderFormat"),
    (_ETF_DTO, "struct ETFCoreData {", "ETFHeaderFormat"),
    (_INDEX, "struct IndexDetailData: Identifiable {", "IndexHeaderFormat"),
    (_INDEX_DTO, "struct IndexCoreData {", "IndexHeaderFormat"),
    (_COMMODITY, "struct CommodityDetailData: Identifiable {", "CommodityHeaderFormat"),
    (_COMMODITY_DTO, "struct CommodityCoreData {", "CommodityHeaderFormat"),
)


def _check_fund_change_places() -> None:
    for path, enum in _FUND_ENUMS:
        body = _block(_code(path), enum)
        assert "static func change(_ value: Double) -> String" not in body, (
            f"{enum} keeps a price-blind change: a sub-$1 move prints at 2 places")
        change = _flat(_block(body, "static func change(_ value: Double, price: Double) -> String {"))
        assert "HeaderMoney.signed(value, places: HeaderMoney.places(forPrice: price))" in change, (
            f"{enum}.change ignores the price's places: a sub-$1 move reads +0.00")
    for path, struct, fmt in _FUND_MODELS:
        shown = _flat(_block(_block(_code(path), struct), "var formattedChange: String {"))
        assert f'changeKnown ? {fmt}.change(priceChange, price: currentPrice) : "—"' in shown, (
            f"{struct} formats its change without the price it sits beside")


def test_the_fund_headers_change_takes_the_price_places():
    _check_fund_change_places()


@pytest.mark.parametrize("change,price,shown", [
    (-0.0045, 0.85, "-0.0045"),        # the finding: was "-0.00" beside "$0.8500"
    (0.00004, 0.85, "+0.0000"),        # under the 4th place: flat, signed from the raw value
    (-0.0, 0.5, "+0.0000"),            # IEEE -0.0 is not a loss
    (0.001, 0.999, "+0.0010"),
    (0.004, 1.0, "+0.00"),             # $1 and up: 2 places, as before
    (1.234, 412.3, "+1.23"),
    (-55.9, -37.63, "-55.90"),         # a negative oil print is sized by magnitude: 2 places
    (12.5, 6012.34, "+12.50"),
    (0.0045, float("nan"), "+0.00"),   # an unknown price falls back to 2 places, never a crash
    (float("nan"), 0.85, "—"),
    (float("inf"), 412.3, "—"),
])
def test_fund_change_text(change, price, shown):
    assert _fund_change(change, price) == shown


# ── D1: the Performance card says what its figures measure ───────────────────


def _check_basis_dtos() -> None:
    for path, struct in ((_SHARED_DTO, "struct BenchmarkSummaryDTO: nonisolated Codable {"),
                         (_INDEX_DTO, "struct IndexBenchmarkSummaryDTO: nonisolated Decodable {")):
        body = _block(_code(path), struct)
        for prop, key in (("returnBasis", "return_basis"), ("basisNote", "basis_note")):
            assert f"let {prop}: String?" in body, (
                f"{struct}.{prop} is missing or required: an older server's summary fails to decode")
            assert f'case {prop} = "{key}"' in body, f"{struct} reads {prop} from another key"
            if "init(from decoder" in body:   # a hand-written decoder must not require it
                assert f"decodeIfPresent(String.self, forKey: .{prop})" in body, (
                    f"{struct}.{prop} is missing or required: an older server's summary fails to decode")
    # The five screens decode their summary through those two DTOs and no other.
    for path, struct, dto in (
        (_STOCK_DTO, "struct StockOverviewResponseDTO: nonisolated Decodable {", "BenchmarkSummaryDTO"),
        (_ETF_DTO, "struct ETFDetailResponseDTO: nonisolated Decodable {", "BenchmarkSummaryDTO"),
        (_COMMODITY_DTO, "struct CommodityDetailResponseDTO: nonisolated Decodable {", "BenchmarkSummaryDTO"),
        (_SHARED_DTO, "struct CryptoDetailResponse: nonisolated Decodable {", "BenchmarkSummaryDTO"),
        (_INDEX_DTO, "struct IndexDetailResponse: nonisolated Decodable {", "IndexBenchmarkSummaryDTO"),
    ):
        assert f"let benchmarkSummary: {dto}?" in _block(_code(path), struct), (
            f"{struct} decodes its summary through a DTO with no basis keys")


def _check_basis_mapping() -> None:
    to_model = _flat(_call(_block(_code(_SHARED_DTO), "func toModel() -> PerformanceBenchmarkSummary {"),
                           "PerformanceBenchmarkSummary("))
    sites = [("BenchmarkSummaryDTO.toModel", to_model, "")]
    for path, label in ((_ETF_DTO, "ETF"), (_INDEX_DTO, "index")):
        sites.append((label, _flat(_call(_code(path), "benchmark = PerformanceBenchmarkSummary(")), "bs."))
    stock = _block(_code(_STOCK_DTO), "let benchmark: PerformanceBenchmarkSummary? = benchmarkSummary.map {")
    sites.append(("stock", _flat(_call(stock, "PerformanceBenchmarkSummary(")), "$0."))
    for label, call, prefix in sites:
        for prop in ("returnBasis", "basisNote"):
            assert f"{prop}: {prefix}{prop}" in call, (
                f"the {label} mapping drops {prop}: the card keeps calling a price change a return")
    for path in (_COMMODITY_DTO, _SHARED_DTO):
        assert "benchmarkSummary: benchmarkSummary?.toModel()" in _code(path), (
            f"{path.name} maps its summary without toModel(): the basis is dropped")


def _check_basis_model() -> None:
    summary = _block(_code(_SECTION), "struct PerformanceBenchmarkSummary {")
    assert "let returnBasis: String?" in summary and "let basisNote: String?" in summary
    init = _flat(_call(summary, "init("))
    assert "returnBasis: String? = nil" in init and "basisNote: String? = nil" in init, (
        "the basis is required: every summary built without one stops compiling")
    price_only = _flat(_block(summary, "var isPriceOnly: Bool {"))
    assert '.lowercased() == "price"' in price_only, "the caption no longer switches on \"price\""
    caption = _flat(_block(summary, "var captionText: String {"))
    assert f'isPriceOnly ? "{_PRICE_CAPTION}" : "{_OLD_CAPTION}"' in caption, (
        "the caption no longer switches on \"price\"")
    rows = _flat(_block(summary, "var rows: [BenchmarkComparisonRow] {"))
    assert _OLD_CAPTION not in rows, "the fallback row label calls a price change a return"
    assert _PRICE_CAPTION not in rows and "captionText" not in rows, (
        "the fallback row label repeats the caption printed directly above it")
    assert 'label: windowLabel ?? "Average annual",' in rows, (
        "the fallback row label is no longer the neutral \"Average annual\"")
    note = _flat(_block(summary, "var displayBasisNote: String? {"))
    assert "guard let note = basisNote?.trimmingCharacters(in: .whitespacesAndNewlines), !note.isEmpty" in note, (
        "an empty note is drawn as a blank caption")


def _check_basis_view() -> None:
    code = _code(_SECTION)
    row = _block(code, "struct PerformanceBenchmarkRow: View {")
    assert "Text(summary.captionText)" in row, "the caption no longer switches on \"price\""
    assert f'Text("{_OLD_CAPTION}")' not in row, "the caption no longer switches on \"price\""
    assert "basisNote" not in row and "displayBasisNote" not in row, "the basis note is drawn twice"
    section = _block(code, "struct TickerDetailPerformanceSection: View {")
    body = _block(section, "var body: some View {")
    # Only through `displayBasisNote` (nil for an absent, empty or blank note).
    assert "basisNote" not in body, "the basis note is drawn without its nil / empty check"
    shown = _flat(_block(body, "if let note = benchmarkSummary?.displayBasisNote {"))
    assert "Text(note)" in shown, "the basis note is never drawn"
    assert ".font(AppTypography.caption)" in shown and ".foregroundColor(AppColors.textMuted)" in shown, (
        "the basis note is not a small muted caption")
    assert code.count("Text(note)") == 1, "the basis note is drawn twice"
    previews = _strip(_raw(_SECTION))[_strip(_raw(_SECTION)).find("#Preview"):]
    assert 'returnBasis: "price"' in previews and "basisNote:" in previews, (
        "no preview shows the price-only basis and its note")


def test_every_benchmark_dto_decodes_the_basis_as_optional():
    _check_basis_dtos()


def test_every_screen_carries_the_basis_into_the_card():
    _check_basis_mapping()


def test_the_card_model_words_the_basis():
    _check_basis_model()


def test_the_card_draws_the_caption_and_the_note_once():
    _check_basis_view()


@pytest.mark.parametrize("basis,caption", [
    ("price", _PRICE_CAPTION), (" Price\n", _PRICE_CAPTION), ("PRICE", _PRICE_CAPTION),
    (None, _OLD_CAPTION),          # an older server: today's wording
    ("total", _OLD_CAPTION),       # a total return IS a return
    ("", _OLD_CAPTION), ("prices", _OLD_CAPTION), ("dividends", _OLD_CAPTION),
])
def test_caption_text(basis, caption):
    assert _caption(basis) == caption


@pytest.mark.parametrize("window,basis,label", [
    ("5-year", "price", "5-year"), ("All-time", None, "All-time"),
    # No window: neutral on every basis (the caption above already names it).
    (None, "price", "Average annual"), (None, None, "Average annual"), (None, "total", "Average annual"),
])
def test_row_label(window, basis, label):
    assert _row_label(window, basis) == label


@pytest.mark.parametrize("raw,shown", [
    ("Price change only. Excludes dividends.", "Price change only. Excludes dividends."),
    ("  Price change only. Excludes dividends.\n", "Price change only. Excludes dividends."),
    (None, None), ("", None), ("   \n", None),
])
def test_basis_note_text(raw, shown):
    assert _note(raw) == shown


# ── G14: the gold preview shows the server's eight windows ───────────────────


def _server_commodity_labels() -> List[str]:
    src = _COMMODITY_SERVICE.read_text(encoding="utf-8")
    fn = src[src.index("def _build_performance("):]
    periods = fn[fn.index("periods = ["):]
    periods = periods[:periods.index("]") + 1]
    return re.findall(r'\("([^"]+)",', periods)


def _check_gold_sample() -> None:
    sample = _block(_code(_COMMODITY), "enum CommodityPerformance {")
    gold = sample[sample.index("static let sampleGold"):sample.index("static let sampleCrudeOil")]
    labels = re.findall(r'PerformancePeriod\(label: "([^"]+)"', gold)
    server = _server_commodity_labels()
    assert len(server) == 8, f"guard is stale: the server's period list now reads {server}"
    assert labels == server, f"the gold preview's tiles {labels} are not the server's {server}"


def test_the_gold_preview_shows_the_server_windows():
    _check_gold_sample()


# ── mutation check: each guard must fail on the bug it names ─────────────────

_MUTATIONS = (
    ("etf-change-two-places", _ETF,
     ("    static func change(_ value: Double, price: Double) -> String {\n"
      "        HeaderMoney.signed(value, places: HeaderMoney.places(forPrice: price))",
      "    static func change(_ value: Double, price: Double) -> String {\n"
      "        HeaderMoney.signed(value, places: 2)"),
     _check_fund_change_places, "a sub-$1 move reads +0.00"),
    ("commodity-price-blind-overload", _COMMODITY,
     ("    static func change(_ value: Double, price: Double) -> String {",
      "    static func change(_ value: Double) -> String { HeaderMoney.signed(value, places: 2) }\n\n"
      "    static func change(_ value: Double, price: Double) -> String {"),
     _check_fund_change_places, "keeps a price-blind change"),
    ("index-core-call-site", _INDEX_DTO,
     ("IndexHeaderFormat.change(priceChange, price: currentPrice)", "IndexHeaderFormat.change(priceChange, price: 2)"),
     _check_fund_change_places, "without the price it sits beside"),
    ("dto-basis-required", _SHARED_DTO, ("    let returnBasis: String?\n", "    let returnBasis: String\n"),
     _check_basis_dtos, "fails to decode"),
    ("index-dto-no-note", _INDEX_DTO, ("    let basisNote: String?\n", ""),
     _check_basis_dtos, "fails to decode"),
    ("dto-wrong-key", _SHARED_DTO, ('case basisNote = "basis_note"', 'case basisNote = "basisNote"'),
     _check_basis_dtos, "from another key"),
    ("to-model-drops-basis", _SHARED_DTO, ("            returnBasis: returnBasis,\n", ""),
     _check_basis_mapping, "drops returnBasis"),
    ("etf-drops-note", _ETF_DTO, ("                basisNote: bs.basisNote\n", "                basisNote: nil\n"),
     _check_basis_mapping, "drops basisNote"),
    ("stock-drops-basis", _STOCK_DTO, ("                returnBasis: $0.returnBasis,\n", ""),
     _check_basis_mapping, "drops returnBasis"),
    ("caption-ignores-basis", _SECTION,
     (f'isPriceOnly ? "{_PRICE_CAPTION}" : "{_OLD_CAPTION}"', f'"{_OLD_CAPTION}"'),
     _check_basis_model, "switches on"),
    ("price-test-gone", _SECTION, ('.lowercased() == "price"', '.lowercased() == "total"'),
     _check_basis_model, "switches on"),
    ("row-label-says-return", _SECTION,
     ('label: windowLabel ?? "Average annual",', f'label: windowLabel ?? "{_OLD_CAPTION}",'),
     _check_basis_model, "calls a price change a return"),
    # The first round-2 form: the caption's words again, one line under the caption.
    ("row-label-repeats-caption", _SECTION,
     ('label: windowLabel ?? "Average annual",',
      f'label: windowLabel ?? (isPriceOnly ? "{_PRICE_CAPTION}" : "Average annual"),'),
     _check_basis_model, "repeats the caption"),
    ("row-label-is-caption", _SECTION,
     ('label: windowLabel ?? "Average annual",', "label: windowLabel ?? captionText,"),
     _check_basis_model, "repeats the caption"),
    ("row-label-renamed", _SECTION,
     ('label: windowLabel ?? "Average annual",', 'label: windowLabel ?? "Annual",'),
     _check_basis_model, "neutral"),
    ("empty-note-drawn", _SECTION,
     ("guard let note = basisNote?.trimmingCharacters(in: .whitespacesAndNewlines), !note.isEmpty else {",
      "guard let note = basisNote else {"),
     _check_basis_model, "blank caption"),
    ("row-hardcodes-caption", _SECTION, ("Text(summary.captionText)", f'Text("{_OLD_CAPTION}")'),
     _check_basis_view, "switches on"),
    ("note-never-drawn", _SECTION,
     ("                if let note = benchmarkSummary?.displayBasisNote {\n                    Text(note)",
      "                if let note = benchmarkSummary?.displayBasisNote {\n                    EmptyView()"),
     _check_basis_view, "never drawn"),
    ("note-unchecked", _SECTION,
     ("if let note = benchmarkSummary?.displayBasisNote {", "if let note = benchmarkSummary?.basisNote {"),
     _check_basis_view, "without its nil / empty check"),
    ("note-loud", _SECTION,
     ("                    Text(note)\n                        .font(AppTypography.caption)",
      "                    Text(note)\n                        .font(AppTypography.heading)"),
     _check_basis_view, "small muted caption"),
    ("gold-six-tiles", _COMMODITY,
     ('        PerformancePeriod(label: "3 Months", changePercent: 6.85, vsMarketPercent: 2.4, benchmarkLabel: "S&P"),\n',
      ""),
     _check_gold_sample, "not the server's"),
)


@pytest.mark.parametrize("name,path,edit,guard,message", _MUTATIONS, ids=[m[0] for m in _MUTATIONS])
def test_each_mutation_is_killed(name: str, path: Path, edit: tuple, guard: Callable[[], None], message: str):
    old, new = edit
    src = path.read_text(encoding="utf-8")
    assert src.count(old) == 1, f"mutation `{name}`: anchor found {src.count(old)}x — re-derive it"
    guard()  # green on the real source first
    _OVERRIDES[path] = src.replace(old, new, 1)
    try:
        with pytest.raises(AssertionError) as err:
            guard()
        assert message in str(err.value), f"mutation `{name}` failed for another reason: {err.value}"
    finally:
        _OVERRIDES.pop(path, None)
