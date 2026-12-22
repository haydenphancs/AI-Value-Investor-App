"""The full-screen player's text stays readable over every cover tint (Books deep check, 2026-12-21).

The player washes the page with the narrated item's first artwork colour, strongest at the top
(`FullScreenAudioPlayer.backgroundGradient`, strength `coverTintTop`). At 0.6 in LIGHT a deep book
cover put "CORE n" and the category label under 3:1 and the author line under 4.5:1. This replays
the app's own colour path and measures every ink where it is drawn:

    artwork hex →  `Color(themedHex:role: .fill)`  (the 24-step brightness walk until white ink
                   reads 4.5:1, `UIColor.clampedAsFill`)
                →  the gradient's stops, READ FROM THE SOURCE, blended at height y both ways a
                   renderer may blend (premultiplied, and straight), whichever is worse
                →  WCAG contrast of each ink over the result.

The colours are every book cover, every bundled Money Moves article's first hero colour, and the two
extremes the clamp can return for a server colour (black, and white walked down to grey).

Hermetic: reads Swift and the bundled article JSON only.
"""
import colorsys
import json
import re
from pathlib import Path

import pytest

IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
PLAYER = IOS / "Views/Screens/FullScreenAudioPlayer.swift"
THEME = IOS / "Theme/AppTheme.swift"
LEARN_MODELS = IOS / "Models/LearnModels.swift"
EPISODE_MODEL = IOS / "Models/AudioPlayerModels.swift"
COLOR_ADAPTIVE = IOS / "Theme/ColorAdaptive.swift"
ARTICLE_DETAIL = IOS / "Views/Screens/MoneyMoveArticleDetailView.swift"
ARTICLES_JSON = IOS / "Resources/MoneyMoves/money_moves.json"

# Heights as a share of the screen (0 top, 1 bottom). The column is header → core label (books) →
# artwork → title + author → progress → controls → secondary row → `insets.bottom + xl`, and only the
# artwork shrinks.
#  · The author line is under the window's top inset, the 61-pt header (drag handle 9 + 8 + the 44-pt
#    row) and the track title (titleCompact, ≥ 24 pt): 20 + 61 + 8 + 8 + 24 + 8 = 129 pt of the
#    667-pt iPhone SE (the shortest iPhone on iOS 18) even with the artwork collapsed to nothing,
#    0.19. A book adds its core label above it. The time labels and the secondary row's captions,
#    the other `textSecondary` on the tint, are all lower still.
AUTHOR_LINE_MIN_Y = 0.18
#  · The sleep icon (`primaryBlue` while a timer is set) tops a ~35-pt label (an 18-pt glyph over a 9-pt
#    caption) centred in its 44-pt target (`HitSlop.minimumTarget`, 2026-12-22), on a row standing on the
#    column's bottom spacer: 4.5 pt under the row's top, 0.890 of an 844-pt iPhone, 0.911 of the SE.
SLEEP_ICON_MIN_Y = 0.88


def _strip(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(line for line in src.splitlines() if not line.lstrip().startswith("//"))


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src)


def _hex(h: str) -> tuple[float, float, float]:
    h = h.strip().lstrip("#")
    assert re.fullmatch(r"[0-9A-Fa-f]{6}", h), h
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _lum(rgb) -> float:
    def lin(v: float) -> float:
        v = max(0.0, min(1.0, v))
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = rgb
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast(a, b) -> float:
    la, lb = _lum(a), _lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _clamp_as_fill(rgb, ink=(1.0, 1.0, 1.0), target=4.5):
    """`UIColor.clamped(toContrast:against:darken: true)`, as `clampedAsFill` calls it."""
    if _contrast(rgb, ink) >= target:
        return rgb
    h, s, v = colorsys.rgb_to_hsv(*rgb)
    for step in range(1, 25):
        cand = colorsys.hsv_to_rgb(h, s, max(0.0, v - step * 0.04))
        if _contrast(cand, ink) >= target:
            return cand
    exhausted = max(0.0, v - 24 * 0.04)
    for step in range(1, 11):
        cand = colorsys.hsv_to_rgb(h, max(0.0, s - step * 0.1), exhausted)
        if _contrast(cand, ink) >= target:
            return cand
    return (0.0, 0.0, 0.0)


def _token(theme: str, name: str) -> tuple[str, str]:
    m = re.search(rf'static (?:let|var) {name}\b[^\n]*?Color\(lightHex: "([0-9A-Fa-f]{{6}})", darkHex: "([0-9A-Fa-f]{{6}})"', theme)
    if m:
        return m.group(1), m.group(2)
    alias = re.search(rf"static var {name}: Color \{{ (\w+) \}}", theme)
    assert alias, f"token `{name}` is not a literal pair nor an alias in AppTheme.swift"
    return _token(theme, alias.group(1))


def _theme() -> str:
    return _strip(THEME.read_text(encoding="utf-8"))


def _tint_top() -> tuple[float, float]:
    code = _strip(PLAYER.read_text(encoding="utf-8"))
    m = re.search(r"static let coverTintTop: \(light: Double, dark: Double\) = \(light: ([0-9.]+), dark: ([0-9.]+)\)", code)
    assert m, "coverTintTop is gone: the tint strength is no longer one measured constant"
    return float(m.group(1)), float(m.group(2))


def _gradient_body() -> str:
    code = _strip(PLAYER.read_text(encoding="utf-8"))
    at = code.index("private var backgroundGradient: some View")
    return _flat(code[at: code.index("private var headerSection: some View", at)])


def _stops() -> list[tuple[str, str]]:
    """The gradient's colour stops as (kind, value): ("cover", opacity expression) or ("token", name)."""
    body = _gradient_body()
    m = re.search(r"LinearGradient\( colors: \[ (.*?) \], startPoint: \.top, endPoint: \.bottom \)", body)
    assert m, "the cover gradient changed shape: re-derive this file's blend model before trusting it"
    stops = []
    for item in m.group(1).split(", "):
        cover = re.fullmatch(r"episode\.artworkColors\.first\?\.opacity\(([^()]*)\) \?\? \.clear", item)
        token = re.fullmatch(r"AppColors\.(\w+)", item)
        assert cover or token, f"unrecognised gradient stop `{item}`"
        stops.append(("cover", cover.group(1)) if cover else ("token", token.group(1)))
    assert len(stops) >= 2, stops
    return stops


def _opacity(expr: str, top: float) -> float:
    expr = expr.strip()
    if re.fullmatch(r"\d+(\.\d+)?", expr):
        return float(expr)
    if expr == "top":
        return top
    m = re.fullmatch(r"top / (\d+(?:\.\d+)?)", expr)
    if m:
        return top / float(m.group(1))
    m = re.fullmatch(r"top \* (\d+(?:\.\d+)?)", expr)
    if m:
        return top * float(m.group(1))
    raise AssertionError(f"opacity `{expr}` is not one this test can evaluate")


def _blend_at(stops, y: float, top: float, fill, page, theme: str, pick: int):
    """The page colour at height y under the gradient, for BOTH blend models, as a list of RGBs."""
    resolved = []
    for kind, value in stops:
        if kind == "cover":
            resolved.append((fill, _opacity(value, top)))
        else:
            resolved.append((_hex(_token(theme, value)[pick]), 1.0))
    n = len(resolved) - 1
    seg = min(int(y * n), n - 1)
    t = y * n - seg
    (c0, a0), (c1, a1) = resolved[seg], resolved[seg + 1]
    alpha = a0 + (a1 - a0) * t
    pre = tuple(p0 * a0 + (p1 * a1 - p0 * a0) * t for p0, p1 in zip(c0, c1))
    premultiplied = tuple(p + (1 - alpha) * g for p, g in zip(pre, page))
    straight_rgb = tuple(p0 + (p1 - p0) * t for p0, p1 in zip(c0, c1))
    straight = tuple(alpha * s + (1 - alpha) * g for s, g in zip(straight_rgb, page))
    return [premultiplied, straight]


def _book_covers() -> list[str]:
    code = _strip(LEARN_MODELS.read_text(encoding="utf-8"))
    hexes = re.findall(r'coverGradientStart: "([0-9A-Fa-f]{6})"', code)
    assert len(hexes) >= 10, f"found {len(hexes)} book covers: the scan lost the library"
    return hexes


def _article_colours() -> list[str]:
    data = json.loads(ARTICLES_JSON.read_text(encoding="utf-8"))
    articles = data if isinstance(data, list) else next(v for v in data.values() if isinstance(v, list))
    firsts = sorted({a["heroGradientColors"][0] for a in articles if a.get("heroGradientColors")})
    assert len(firsts) >= 10, f"found {len(firsts)} article colours: the scan lost the catalog"
    return firsts


def _known() -> dict[str, tuple]:
    out = {f"book {c}": _clamp_as_fill(_hex(c)) for c in _book_covers()}
    out.update({f"article {c}": _clamp_as_fill(_hex(c)) for c in _article_colours()})
    return out


def _extremes() -> dict[str, tuple]:
    """The darkest and the brightest colour `Color(themedHex:role: .fill)` can hand the player."""
    return {"server 000000": _clamp_as_fill((0.0, 0.0, 0.0)), "server FFFFFF": _clamp_as_fill((1.0, 1.0, 1.0))}


def _worst(ink_token: str, colours: dict, y_from: float, y_to: float, mode: str, stops=None, top=None):
    theme = _theme()
    pick = 0 if mode == "light" else 1
    page = _hex(_token(theme, "background")[pick])
    ink = _hex(_token(theme, ink_token)[pick])
    stops = stops if stops is not None else _stops()
    top = top if top is not None else _tint_top()[pick]
    worst = (99.0, "", 0.0)
    steps = max(1, round((y_to - y_from) * 100))
    for name, fill in colours.items():
        for i in range(steps + 1):
            y = y_from + (y_to - y_from) * i / steps
            for under in _blend_at(stops, y, top, fill, page, theme, pick):
                ratio = _contrast(ink, under)
                if ratio < worst[0]:
                    worst = (ratio, name, y)
    return worst


# ── The colour path this file replays ────────────────────────────────────────────────────────────

def test_the_colour_path_is_the_one_replayed_here():
    model = _strip(EPISODE_MODEL.read_text(encoding="utf-8"))
    assert "Color(themedHex: $0, role: .fill, fallback: AppColors.primaryFill)" in model
    adaptive = _strip(COLOR_ADAPTIVE.read_text(encoding="utf-8"))
    assert "for step in 1...24 {" in adaptive and "CGFloat(step) * 0.04" in adaptive, "the clamp's walk changed"
    assert "return base.clampedAsFill(carrying: ink, toContrast: role.floor)" in adaptive
    learn = _strip(LEARN_MODELS.read_text(encoding="utf-8"))
    assert "artworkGradientColors: [coverGradientStart, coverGradientEnd]" in learn
    article = _strip(ARTICLE_DETAIL.read_text(encoding="utf-8"))
    assert "artworkGradientColors: shown.heroGradientColors" in article
    body = _gradient_body()
    assert "let top = colorScheme == .dark ? Self.coverTintTop.dark : Self.coverTintTop.light" in body
    assert body.index("AppColors.background") < body.index("LinearGradient("), "the page no longer sits under the tint"


def test_the_fade_is_a_straight_line_however_it_is_blended():
    """The last stop is the cover colour at opacity 0, never the opaque page: blended straight, a
    fade into an opaque colour puts a ~25% wash below the middle whatever the top is."""
    stops = _stops()
    assert all(kind == "cover" for kind, _ in stops), stops
    assert [v for _, v in stops] == ["top", "top / 2", "0"], stops


# ── Every ink on the tint ────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["light", "dark"])
def test_the_top_row_reads_for_any_colour(mode):
    """Chevron, ellipsis, "CORE n", the core title: `textPrimary` from the very top."""
    ratio, name, y = _worst("textPrimary", {**_known(), **_extremes()}, 0.0, 1.0, mode)
    assert ratio >= 4.5, f"{mode}: textPrimary over {name} at y={y:.2f} measures {ratio:.2f}:1"


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_the_author_line_and_time_labels_read_for_any_colour(mode):
    ratio, name, y = _worst("textSecondary", {**_known(), **_extremes()}, AUTHOR_LINE_MIN_Y, 1.0, mode)
    assert ratio >= 4.5, f"{mode}: textSecondary over {name} at y={y:.2f} measures {ratio:.2f}:1"


def test_in_light_the_author_line_reads_anywhere_for_every_book_and_article():
    ratio, name, y = _worst("textSecondary", _known(), 0.0, 1.0, "light")
    assert ratio >= 4.5, f"light: textSecondary over {name} at y={y:.2f} measures {ratio:.2f}:1"


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_a_set_sleep_timer_reads_for_any_colour(mode):
    ratio, name, y = _worst("primaryBlue", {**_known(), **_extremes()}, SLEEP_ICON_MIN_Y, 1.0, mode)
    assert ratio >= 4.5, f"{mode}: the sleep icon over {name} at y={y:.2f} measures {ratio:.2f}:1"


def test_the_inks_measured_are_the_inks_drawn():
    code = _strip(PLAYER.read_text(encoding="utf-8"))
    at = code.index("struct FullScreenAudioPlayer: View {")
    player = code[at: code.index("struct AudioProgressSlider: View {", at)]
    inks = set(re.findall(r"\.foregroundColor\(AppColors\.(\w+)\)", player))
    for pair in re.findall(r"\? AppColors\.(\w+) : AppColors\.(\w+)\)", player):
        inks |= set(pair)
    # `background` inks the play glyph on its own textPrimary disc, never the tint.
    on_tint = inks - {"background"}
    assert on_tint <= {"textPrimary", "textSecondary", "primaryBlue"}, (
        f"a new ink on the tint is unmeasured: {sorted(on_tint)}")
    flat = _flat(player)
    assert ".foregroundColor(audioManager.sleepTimer == .off ? AppColors.textPrimary : AppColors.primaryBlue)" in flat
    assert ".accessibilityValue(audioManager.sleepTimer.label)" in flat, "VoiceOver cannot tell a timer is set"


def test_the_category_label_sits_on_an_opaque_chip_in_an_ink_that_reads_on_it():
    code = _strip(PLAYER.read_text(encoding="utf-8"))
    at = code.index("private var headerSection: some View")
    header = _flat(code[at: code.index("private var moreOptionsMenu", at)])
    assert (".foregroundColor(episode.category.accentColor) .padding(.horizontal, AppSpacing.sm) "
            ".padding(.vertical, AppSpacing.xxs) .background(Capsule().cardFill())") in header, (
        "the category label is back on the tint: 1.6-3.1:1 there")
    theme = _theme()
    accents = _strip(EPISODE_MODEL.read_text(encoding="utf-8"))
    block = accents[accents.index("var accentColor: Color {"):]
    block = block[: block.index("\n    }\n")]
    tokens = re.findall(r"case \.\w+: return AppColors\.(\w+)", block)
    assert len(tokens) >= 4, tokens
    for pick, mode in ((0, "light"), (1, "dark")):
        card = _hex(_token(theme, "cardBackground")[pick])
        for name in tokens:
            ratio = _contrast(_hex(_token(theme, name)[pick]), card)
            assert ratio >= 4.5, f"{mode}: the {name} category label measures {ratio:.2f}:1 on its chip"


def test_the_core_number_is_inked_for_the_tint():
    code = _strip(PLAYER.read_text(encoding="utf-8"))
    at = code.index("private func currentCoreLabel(number: Int, title: String)")
    label = _flat(code[at: at + 900])
    m = re.search(r'Text\("CORE \\\(number\)"\)(.*?)\.tracking', label)
    assert m, "the CORE label moved"
    assert ".foregroundColor(AppColors.textPrimary)" in m.group(1), "CORE n is no longer textPrimary on the tint"
    assert ".opacity(" not in m.group(1), "a faded CORE n is back on the tint"


# ── Controls: the replay catches the bugs it exists for ─────────────────────────────────────────

def test_the_replay_reproduces_the_bugs():
    known = _known()
    # 1. The 0.6 light tint of 2026-12-21: the top row fails for a deep cover.
    ratio, _, _ = _worst("textPrimary", known, 0.0, 0.0, "light", top=0.6)
    assert ratio < 4.5, f"the 0.6 light tint measures {ratio:.2f}:1: the replay no longer reproduces it"
    # 2. A fade into the opaque page, blended straight: the time labels fail even at today's top.
    opaque_end = [("cover", "top"), ("cover", "top / 2"), ("token", "background")]
    ratio, _, y = _worst("textSecondary", known, AUTHOR_LINE_MIN_Y, 1.0, "light", stops=opaque_end)
    assert ratio < 4.5 and y > 0.5, f"the opaque last stop measures {ratio:.2f}:1 at y={y:.2f}"
    # 3. The clamp moves a colour it must move (book 9's #10B981 under white ink).
    green = _hex("10B981")
    assert _contrast(green, (1, 1, 1)) < 4.5 <= _contrast(_clamp_as_fill(green), (1, 1, 1))
    # 4. Both blend models agree on a same-colour fade and differ on a fade into the page.
    theme = _theme()
    page = _hex(_token(theme, "background")[0])
    same = _blend_at(_stops(), 0.75, 0.2, known["book 4A1E1E"], page, theme, 0)
    assert all(abs(a - b) < 1e-9 for a, b in zip(*same))
    differ = _blend_at(opaque_end, 0.75, 0.2, known["book 4A1E1E"], page, theme, 0)
    assert any(abs(a - b) > 0.05 for a, b in zip(*differ))
