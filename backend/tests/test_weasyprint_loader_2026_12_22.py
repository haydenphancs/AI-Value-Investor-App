"""WeasyPrint's import must never leave Pillow accepting truncated images (2026-12-22).

`import weasyprint` runs `weasyprint.images`, which sets Pillow's process-wide
`ImageFile.LOAD_TRUNCATED_IMAGES = True`. The web process imports WeasyPrint on every deploy
(`/health/pdf`) and on every report PDF; from then on the Learn weekly cover art (through the
Money Moves art code, while LEARN_ART_ENABLED is on) accepted a cut-off picture, its missing rows
filled grey, instead of refusing it, and the marketing post art would have too (its art is off). Found by the full suite once WeasyPrint could load on a Mac: every image
test that runs after a PDF render test failed.

`app.utils.weasyprint_loader.load_weasyprint` is the one import, and it puts the refusal back.
Pinned here: the loader (stubbed, so it runs on every host), both production callers, the three
image checks with the flag off and on (every host: the flag, not something else, is what refuses a
cut file), a real load followed by those checks, and a scan that fails on any other import under
backend/.
"""

from __future__ import annotations

import ast
import io
import sys
import types
from pathlib import Path

import pytest
from PIL import ImageFile

from app.utils import weasyprint_loader
from app.utils.weasyprint_loader import load_weasyprint

_BACKEND = Path(__file__).resolve().parents[1]
_LOADER = _BACKEND / "app" / "utils" / "weasyprint_loader.py"


class _FakeWeasy(types.ModuleType):
    """A `weasyprint` stand-in whose `HTML(...).write_pdf()` returns a PDF header."""

    def __init__(self) -> None:
        super().__init__("weasyprint")
        self.__version__ = "66.0"
        self.renders: list[str] = []

    def HTML(self, string: str = "", base_url: str | None = None):  # noqa: N802 — WeasyPrint's name
        outer = self

        class _Doc:
            def write_pdf(self, target=None):
                outer.renders.append(string)
                if target is None:
                    return b"%PDF-1.7 fake"
                target.write(b"%PDF-1.7 fake")
                return None

        return _Doc()


@pytest.fixture
def fake_weasy(monkeypatch):
    """The stub in place, and the flag as WeasyPrint's real import leaves it (on)."""
    fake = _FakeWeasy()
    monkeypatch.setitem(sys.modules, "weasyprint", fake)
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", True)
    return fake


# ── 1. the loader ───────────────────────────────────────────────────────────────────────────


def test_the_loader_turns_the_truncated_image_flag_back_off(fake_weasy, caplog):
    caplog.set_level("INFO", logger=weasyprint_loader.__name__)
    assert load_weasyprint() is fake_weasy
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False
    assert "LOAD_TRUNCATED_IMAGES" in caplog.text          # the one-time reset is logged


def test_an_off_flag_stays_off_and_logs_nothing(fake_weasy, monkeypatch, caplog):
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", False)
    caplog.set_level("INFO", logger=weasyprint_loader.__name__)
    assert load_weasyprint() is fake_weasy
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False
    assert caplog.text == ""


@pytest.mark.parametrize("flag_before", [False, True])
def test_a_failed_import_raises_and_never_leaves_the_flag_on(monkeypatch, flag_before):
    """The import error reaches the caller (its own caught failure: the 503 health answer, the
    failed PDF), never a silent None. flag_before=True is an import that failed AFTER
    `weasyprint.images` had set the flag (a broken submodule further down): the reset is in
    `finally`, so the flag is off either way. (A missing cairo/pango fails before images runs.)"""
    monkeypatch.setitem(sys.modules, "weasyprint", None)        # `import weasyprint` → ImportError
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", flag_before)
    with pytest.raises(ImportError):
        load_weasyprint()
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False


# ── 2. both production imports go through it ──────────────────────────────────────────────


def test_the_report_pdf_render_resets_the_flag(fake_weasy):
    from app.services import pdf_report_service as svc

    assert svc.render_pdf_bytes("<p>x</p>") == b"%PDF-1.7 fake"
    assert fake_weasy.renders == ["<p>x</p>"]
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False


def test_the_deploy_healthcheck_resets_the_flag(fake_weasy, monkeypatch):
    from fastapi.testclient import TestClient

    import app.main as main_mod

    monkeypatch.setitem(sys.modules, "pydyf", types.SimpleNamespace(__version__="0.11.0"))
    monkeypatch.setattr(main_mod, "_PDF_HEALTH_OK", None)
    monkeypatch.setattr(main_mod, "_HOME_WARM_GATE", None)
    r = TestClient(main_mod.app).get("/health/pdf")              # no lifespan: no context manager
    assert r.status_code == 200 and r.json()["status"] == "healthy"
    assert fake_weasy.renders == ["<p>ok</p>"]
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False


# ── 3. the three image checks: the flag is what refuses a cut file (every host) ─────────────


def _jpeg(w: int, h: int) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (w, h), (90, 120, 160)).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _cut_plates() -> dict:
    """Both cover-art derivatives at their shipping sizes, the hero cut to a third."""
    from app.services import money_moves_art_style as style

    plates = {name: _jpeg(w, h) for name, (w, h) in style.DERIVATIVES.items()}
    plates["hero"] = plates["hero"][: len(plates["hero"]) // 3]
    return plates


def _post_art_refuses(blob: bytes) -> bool:
    from app.services.marketing import post_art as pa

    try:
        pa.normalise_art(blob)
    except pa._Halt.Stop:
        return True
    return False


def _cover_master_refuses(blob: bytes) -> bool:
    from app.services import money_moves_art_style as style

    try:
        style.encode_master(blob)
    except Exception:  # noqa: BLE001 — any refusal (Pillow's OSError) is the refusal
        return True
    return False


def _plates_refused(plates: dict) -> bool:
    from app.services.learn_weekly import cover_art

    return any("not a readable image" in p for p in cover_art.plate_problems(plates))


_CHECKS = {
    "marketing post art": lambda: _post_art_refuses(_png(1376, 768)[: len(_png(1376, 768)) // 3]),
    "Learn cover master (Money Moves art)": lambda: _cover_master_refuses(
        _png(1600, 900)[: len(_png(1600, 900)) // 3]),
    "Learn cover plates": lambda: _plates_refused(_cut_plates()),
}


@pytest.mark.parametrize("check", sorted(_CHECKS))
def test_each_image_check_refuses_a_cut_picture_only_while_the_flag_is_off(monkeypatch, check):
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", False)
    assert _CHECKS[check]() is True, f"{check}: a cut picture was accepted with the flag off"
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", True)
    assert _CHECKS[check]() is False, f"{check}: refused with the flag on — this test no longer proves the flag matters"


# ── 4. a REAL load: the three image checks still refuse a truncated picture ────────────────


def _real_weasyprint() -> bool:
    try:
        load_weasyprint()
        return True
    except Exception:  # noqa: BLE001 — no cairo/pango on this host: the stubbed tests above still run
        return False


def _png(w: int, h: int) -> bytes:
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (w, h), (40, 60, 90))
    ImageDraw.Draw(im).ellipse((w // 4, h // 4, 3 * w // 4, 3 * h // 4), fill=(200, 150, 60))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


@pytest.mark.skipif(not _real_weasyprint(), reason="WeasyPrint native libs unavailable on this host")
def test_after_a_real_load_every_image_check_refuses_a_truncated_picture():
    """Runs where WeasyPrint loads (a Mac only with DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib,
    the Docker image); the stubbed tests above cover every other host."""
    assert "weasyprint.images" in sys.modules                    # the flag's setter really ran
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False
    for name, check in _CHECKS.items():
        assert check() is True, f"{name}: a cut picture was accepted after a real WeasyPrint load"


# ── 5. no other import of WeasyPrint anywhere under backend/ ───────────────────────────────

_IMPORTER_CALLS = frozenset({"importorskip", "import_module", "__import__"})


def _direct_imports(src: str) -> list[int]:
    """Lines that import `weasyprint` (or a submodule): `import`, `from … import`, and
    `pytest.importorskip` / `importlib.import_module` / `__import__` with a literal name.
    Comments and strings are not imports (the AST has none)."""

    def _is_weasy(name: str | None) -> bool:
        return bool(name) and (name == "weasyprint" or name.startswith("weasyprint."))

    hits = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import) and any(_is_weasy(a.name) for a in node.names):
            hits.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and _is_weasy(node.module):
            hits.append(node.lineno)
        elif isinstance(node, ast.Call) and node.args:
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
            arg = node.args[0]
            if name in _IMPORTER_CALLS and isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                    and _is_weasy(arg.value):
                hits.append(node.lineno)
    return hits


@pytest.mark.parametrize("src", [
    "import weasyprint", "import weasyprint.images", "import os, weasyprint as w",
    "from weasyprint import HTML", "from weasyprint.text import ffi",
    "def f():\n    from weasyprint import HTML\n    return HTML",
    "pytest.importorskip('weasyprint')", "importlib.import_module('weasyprint.images')",
    "__import__('weasyprint')",
])
def test_the_scan_catches_every_form_of_import(src):
    assert _direct_imports(src)


@pytest.mark.parametrize("src", [
    "# import weasyprint", '"""from weasyprint import HTML"""', "x = 'import weasyprint'",
    "monkeypatch.setitem(sys.modules, 'weasyprint', fake)",
    "importlib.util.find_spec('weasyprint')",                   # finds, never runs the module
    "from .weasyprint import x", "import weasyprinted",
])
def test_the_scan_passes_what_is_not_an_import(src):
    assert _direct_imports(src) == []


def test_only_the_loader_imports_weasyprint():
    offenders, scanned = [], 0
    for top in ("app", "marketing", "learn_narrator", "scripts", "tests"):
        for path in sorted((_BACKEND / top).rglob("*.py")):
            if path == _LOADER:
                continue
            scanned += 1
            lines = _direct_imports(path.read_text(encoding="utf-8"))
            offenders += [f"{path.relative_to(_BACKEND)}:{n}" for n in lines]
    assert scanned > 500, scanned                                      # the walk really ran
    assert _direct_imports(_LOADER.read_text(encoding="utf-8")), "the loader must import it"
    assert offenders == [], (
        "import WeasyPrint only through app.utils.weasyprint_loader.load_weasyprint — a bare "
        f"import leaves Pillow accepting truncated images process-wide: {offenders}")
