"""
`marketing/main.py` — the media worker: the ET gate, the manifest, and the whole
claim → register → signed PUT → complete → checkpoint conversation against a fake backend.

The worker package `backend/marketing/` is STANDALONE (imports nothing from app.*); this
test loads the entrypoint by path (a fresh module per test, so import-time side effects such
as logging setup are exercised) and scans EVERY file in the package for that property,
because importing app.config in that container would fail (no SUPABASE_URL) and importing
app.main would double-start every lifespan loop.
"""

from __future__ import annotations

import ast
import functools
import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import httpx
import pytest

_PKG = Path(__file__).resolve().parents[1] / "marketing"
_SCRIPT = _PKG / "main.py"
ET = ZoneInfo("America/New_York")


def _load():
    spec = importlib.util.spec_from_file_location("marketing_daily_under_test", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


@pytest.fixture
def m():
    return _load()


# ── standalone-ness ───────────────────────────────────────────────────────────


#: gitignored, never deployed (Railway builds from git) — and a model/pip cache may hold
#: third-party .py files that are not ours to police. Mirrors .gitignore EXACTLY: `out/`,
#: `models/` and `.cache/` are anchored at the package root (`backend/marketing/models/`), while
#: `__pycache__` and `.cache` are ignored at every depth. A NESTED `voice/models/` is tracked and
#: ships in the image, so it must be scanned — skipping the name at any depth hid it.
_ROOT_UNTRACKED = {"out", "models", ".cache"}
_ANY_DEPTH_UNTRACKED = {"__pycache__", ".cache"}
#: Calls that import by NAME: a literal target is checked like an import statement, anything
#: else fails closed (it could not be checked).
_NAME_IMPORTERS = {"import_module", "__import__", "run_module", "resolve_name"}
#: Calls that load code by PATH or from source text: the worker has no reason to, and a path
#: can point straight at app/config.py — always a problem.
_CODE_LOADERS = {"run_path", "spec_from_file_location", "spec_from_loader", "SourceFileLoader",
                 "SourcelessFileLoader", "module_from_spec", "exec_module", "load_module"}
_EVAL_BUILTINS = {"exec", "eval", "compile"}  # bare-name only: `re.compile` is fine
#: A string that IS a dotted app module name (`"app.config"`) — belt-and-braces for a name
#: handed to an importer indirectly. Bare `"app"` is not flagged: `Path("/") / "app"` is a path.
_APP_DOTTED = re.compile(r"app(?:\.[A-Za-z_]\w*)+")


def _untracked_dir(rel_dirs: tuple) -> bool:
    """`rel_dirs`: the directory parts of a path relative to the package root."""
    return bool(rel_dirs) and (rel_dirs[0] in _ROOT_UNTRACKED
                               or bool(_ANY_DEPTH_UNTRACKED & set(rel_dirs)))


def _worker_files(root: Path = _PKG) -> List[Path]:
    return sorted(p for p in root.rglob("*.py")
                  if not _untracked_dir(p.relative_to(root).parts[:-1]))


def _copy_ignore(root: Path):
    """`shutil.copytree` ignore callable with the same anchored rule (plus the root `assets/`,
    which holds fonts, no code) — the copy must be what `COPY . marketing/` ships."""
    def ignore(src: str, names: List[str]) -> set:
        rel = Path(src).relative_to(root).parts
        return {n for n in names if _untracked_dir(rel + (n,)) or (not rel and n == "assets")}
    return ignore


def _worker_module_of(path: Path, root: Path = _PKG):
    parts = ["marketing", *path.relative_to(root).with_suffix("").parts]
    is_pkg = parts[-1] == "__init__"
    if is_pkg:
        parts.pop()
    return ".".join(parts), is_pkg


def _terminal_name(func: ast.expr) -> str:
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _literal(node: ast.Call, pos: int, kw: str):
    if len(node.args) > pos:
        a = node.args[pos]
        return a.value if isinstance(a, ast.Constant) and isinstance(a.value, str) else None
    for k in node.keywords:
        if k.arg == kw:
            return k.value.value if isinstance(k.value, ast.Constant) and isinstance(k.value.value, str) else None
    return None


def worker_imports(src: str, module: str, is_pkg: bool = False):
    """(imported dotted names, problems) for one worker source file — an AST scan, so a
    comment or docstring can neither satisfy nor trip it, and an import nested in a function
    (the package's lazy-import idiom) is seen like a top-level one. Self-contained on purpose:
    the FMP boundary scanner in test_marketing_import_boundary.py enforces a different policy,
    and a change there must not silently change this guard.

    It replaced a line regex (`^\\s*(from|import)\\s+app[.\\s]`) that `importlib.import_module`,
    `__import__`, `import os, app.x` and `import json; import app.x` all walked past.
    Mutation-tested by hand (2026-09-23) on a scratch copy of main.py: each of those forms, the
    same inside a stage function, a non-literal `import_module(n)` and a plain static import
    turned the real-tree test red; the module-level ones also turn the fresh-interpreter test
    below red."""
    tree = ast.parse(src)
    pkg = module.split(".") if is_pkg else module.split(".")[:-1]
    imported: List[tuple] = []
    problems: List[tuple] = []
    aliases: Dict[str, str] = {}  # `from importlib import import_module as im` → im
    call_funcs = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}

    def resolve(level: int, target: str, base_pkg: List[str], line: int):
        if level - 1 >= len(base_pkg):
            problems.append((line, f"relative import (level {level}) beyond the top-level package"))
            return None
        base = base_pkg[: len(base_pkg) - (level - 1)]
        return ".".join(base + ([target] if target else []))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [(node.lineno, a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = resolve(node.level, node.module or "", pkg, node.lineno) if node.level else node.module
            if base is None:
                continue
            imported.append((node.lineno, base))
            for a in node.names:
                if a.name != "*":
                    imported.append((node.lineno, f"{base}.{a.name}"))
                if a.name in _NAME_IMPORTERS | _CODE_LOADERS:
                    aliases[a.asname or a.name] = a.name
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _APP_DOTTED.fullmatch(node.value):
                problems.append((node.lineno, f"string {node.value!r} names an app module"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            raw = _terminal_name(node.func)
            name = aliases.get(raw, raw)
            if isinstance(node.func, ast.Name) and raw in _EVAL_BUILTINS:
                problems.append((node.lineno, f"{raw}() runs source text"))
            elif name in _CODE_LOADERS:
                problems.append((node.lineno, f"{name}() loads code by path"))
            elif name in _NAME_IMPORTERS:
                target = _literal(node, 0, "name" if name != "run_module" else "mod_name")
                if target is None:
                    problems.append((node.lineno, f"dynamic {name}() with a non-literal target"))
                    continue
                if target.startswith("."):
                    level = len(target) - len(target.lstrip("."))
                    package = (_literal(node, 1, "package") or "").split(".")
                    target = resolve(level, target.lstrip("."), [p for p in package if p], node.lineno)
                    if target is None:
                        continue
                imported.append((node.lineno, target))
            elif raw == "getattr" and (_literal(node, 1, "name") or "") in _NAME_IMPORTERS | _CODE_LOADERS:
                problems.append((node.lineno, "an importer fetched by getattr"))
        elif isinstance(node, (ast.Name, ast.Attribute)) and id(node) not in call_funcs:
            ref = _terminal_name(node)
            if (ref in _NAME_IMPORTERS | _CODE_LOADERS or ref in aliases
                    or (isinstance(node, ast.Name) and ref in _EVAL_BUILTINS)):
                problems.append((node.lineno, f"{ref} referenced without a direct, checkable call"))
    return imported, problems


def _app_violations(imported, problems) -> List[str]:
    bad = [f"{line}: imports {n}" for line, n in imported if n == "app" or n.startswith("app.")]
    return bad + [f"{line}: {what}" for line, what in problems]


def test_worker_package_imports_nothing_from_app():
    files = _worker_files()
    assert _SCRIPT in files and len(files) >= 2, files
    seen_httpx = False
    for py in files:
        module, is_pkg = _worker_module_of(py)
        imported, problems = worker_imports(py.read_text(encoding="utf-8"), module, is_pkg)
        assert _app_violations(imported, problems) == [], (
            f"{py.relative_to(_PKG)}: the worker must stay importable without app.config "
            "(no SUPABASE_* in its container)"
        )
        seen_httpx |= py == _SCRIPT and "httpx" in {n for _, n in imported}
    assert seen_httpx  # anti-vacuity: the scan really parsed main.py's imports


@pytest.mark.parametrize("src", [
    "from app.schemas.marketing import RUN_STAGES",
    "import app.config",
    "import app",
    "import app.config as cfg",
    "import os, app.schemas.marketing",
    "import json; import app.schemas.marketing",
    "def stage():\n    from app.config import Settings\n",
    "import importlib\n_cfg = importlib.import_module('app.schemas.marketing')",
    "__import__('app.schemas.marketing')",
    "def _h():\n    import importlib\n    return importlib.import_module('app.config')",
    "from importlib import import_module as im\nim('app.config')",
    "from importlib import import_module\nimport_module(name='app.main')",
    "import importlib\nimportlib.import_module(some_name)",
    "import importlib\nimportlib.import_module('.config', package='app')",
    "import importlib\nf = importlib.import_module\nf('x')",
    "import importlib\ngetattr(importlib, 'import_module')('x')",
    "exec('import app.config')",
    "eval(\"__import__('ap' + 'p')\")",
    "run = exec\nrun('x = 1')",
    "import runpy\nrunpy.run_module('app.main')",
    "import runpy\nrunpy.run_path('/srv/backend/app/main.py')",
    "import importlib.util\nimportlib.util.spec_from_file_location('c', '/srv/app/config.py')",
    "from .. import app",
    "target = 'app.config'",
])
def test_the_worker_scanner_flags(src):
    imported, problems = worker_imports(src, "marketing.main")
    assert _app_violations(imported, problems), src


@pytest.mark.parametrize("src", [
    "import httpx\nimport json",
    "from . import helpers\nfrom .stages import voice",
    '"""Never import app.config here; app.main would double-start the lifespan."""\n',
    "# from app.config import Settings\nx = 1",
    "import re\nP = re.compile(r'x')",
    "FONTS = '/app/marketing/assets/fonts'",
    "import importlib\nimportlib.import_module('marketing.helpers')",
    "import apple\nimport application_helpers",
    "import subprocess\nsubprocess.run(['ffmpeg', '-version'])",
    "from pathlib import Path\nROOT = Path('/') / 'app'",
])
def test_the_worker_scanner_passes(src):
    imported, problems = worker_imports(src, "marketing.main")
    assert _app_violations(imported, problems) == [], (src, imported, problems)


@pytest.mark.parametrize("src, name", [
    ("import importlib\nimportlib.import_module(NAME)".replace("NAME", repr("app.config")), "app.config"),
    ("__import__(NAME)".replace("NAME", repr("app.main")), "app.main"),
    ("from importlib import import_module as im\nim(name=NAME)".replace("NAME", repr("app.x")), "app.x"),
    ("import importlib\nimportlib.import_module('.config', package='app')", "app.config"),
    ("import runpy\nrunpy.run_module(NAME)".replace("NAME", repr("app.main")), "app.main"),
])
def test_a_literal_dynamic_import_is_resolved_like_an_import_statement(src, name):
    """Each form on its own branch — not only caught by the string belt."""
    imported, _ = worker_imports(src, "marketing.main")
    assert name in {n for _, n in imported}


def test_the_worker_scanner_resolves_relative_imports_inside_the_package():
    imported, problems = worker_imports("from . import a\nfrom .b import c", "marketing.main")
    assert {"marketing.a", "marketing.b", "marketing.b.c"} <= {n for _, n in imported} and not problems
    imported, _ = worker_imports("from . import a", "marketing", is_pkg=True)
    assert "marketing.a" in {n for _, n in imported}


def test_the_worker_package_imports_in_a_tree_without_app(tmp_path):
    """The Docker layout: only `marketing/` exists. Importing the entrypoint in a fresh
    interpreter there must work and load no `app` module, by any route — including one the
    AST scan cannot see (a helper that imports app at module level)."""
    shutil.copytree(_PKG, tmp_path / "marketing", ignore=_copy_ignore(_PKG))
    code = (
        "import importlib.util, json, sys\n"
        "assert importlib.util.find_spec('app') is None, 'app is importable: the check is vacuous'\n"
        "import marketing.main\n"
        # EVERY module of the package, not just the entrypoint: main imports the voice stage
        # lazily, and `python -m marketing.voice child` is the image's second entrypoint.
        "import pkgutil, importlib, marketing\n"
        "mods = [m.name for m in pkgutil.iter_modules(marketing.__path__)]\n"
        "assert {'main', 'voice', 'timings', 'captions', 'preview'} <= set(mods), mods\n"
        "[importlib.import_module('marketing.' + m) for m in mods]\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "MARKETING_LOG_LEVEL": "WARNING"})
    proc = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True,
                          text=True, timeout=120, env=env)
    assert proc.returncode == 0, proc.stderr[-2000:]
    loaded = json.loads(proc.stdout.strip().splitlines()[-1])
    assert {"marketing.main", "marketing.voice", "marketing.timings", "marketing.captions",
            "marketing.preview"} <= set(loaded)
    assert [n for n in loaded if n == "app" or n.startswith("app.")] == []


def test_the_untracked_rule_is_anchored_like_the_gitignore(tmp_path):
    """A nested `models/` or `out/` package is tracked and deployed, so both guards must see it;
    only the ROOT ones (and `__pycache__` / `.cache` anywhere) are skipped."""
    root = tmp_path / "marketing"
    files = {
        "voice/models/kokoro_loader.py": True,   # nested: tracked, shipped, scanned
        "render/out/helpers.py": True,
        "models/hf_cache_module.py": False,      # root: gitignored model cache
        "out/scratch.py": False,
        ".cache/pip/x.py": False,
        "voice/.cache/y.py": False,               # `.cache` is ignored at every depth
        "voice/__pycache__/z.py": False,
        "main.py": True,
    }
    for rel in files:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x = 1\n")
    scanned = {p.relative_to(root).as_posix() for p in _worker_files(root)}
    assert scanned == {rel for rel, keep in files.items() if keep}
    copy = tmp_path / "copy"
    shutil.copytree(root, copy, ignore=_copy_ignore(root))
    copied = {p.relative_to(copy).as_posix() for p in copy.rglob("*.py")}
    assert copied == scanned


#: The folders a git worktree under .claude/worktrees/ links back to the main checkout as SYMLINKS (final review,
#: 2026-11-20): `backend/marketing/out` holds the approved FINAL_REFERENCE mocks, gitignored and kept nowhere else.
_WORKTREE_LINKS = ("backend/venv", "backend/marketing/out", "backend/data/money_moves_audio")


@pytest.mark.skipif(shutil.which("git") is None, reason="needs the git binary")
def test_a_worktrees_symlinked_folders_are_ignored_so_add_all_never_commits_them(tmp_path):
    """Final review 2026-11-20: a trailing-slash pattern (`venv/`, `backend/marketing/out/`) matches only a directory,
    never a symlink — so in a worktree the three links read `??` (untracked, not ignored) and `git add -A` committed
    them; merging that commit into the main checkout replaced the real ignored folders with self-pointing links,
    deleting the mocks, the clips and the venv (reproduced on git 2.43). A scratch repository with this repo's
    .gitignore, each path a SYMLINK: git must call every one ignored. Mutation-checked by hand (2026-11-20): with the
    three slash-less lines removed from .gitignore, this test went red."""
    repo = tmp_path / "repo"
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "kept.txt").write_text("x\n")
    repo.mkdir()
    shutil.copyfile(_PKG.parents[1] / ".gitignore", repo / ".gitignore")
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(tmp_path), "GIT_CONFIG_GLOBAL": os.devnull}
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=env, timeout=60)
    for rel in _WORKTREE_LINKS:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).symlink_to(target, target_is_directory=True)
    status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all", "--ignored"],
                            check=True, capture_output=True, text=True, env=env, timeout=60).stdout.splitlines()
    for rel in _WORKTREE_LINKS:
        assert f"!! {rel}" in status, (rel, status)                     # ignored — never `?? <link>`
        assert f"?? {rel}" not in status
    # anti-vacuity: an unrelated new file next to them is still untracked (the ignore list is not blanket)
    (repo / "backend" / "marketing" / "new_module.py").write_text("x = 1\n")
    status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
                            check=True, capture_output=True, text=True, env=env, timeout=60).stdout.splitlines()
    assert "?? backend/marketing/new_module.py" in status


def test_a_nested_models_package_importing_app_is_flagged(tmp_path):
    root = tmp_path / "marketing"
    (root / "voice" / "models").mkdir(parents=True)
    (root / "voice" / "models" / "loader.py").write_text(
        "def load():\n    from app.config import settings\n    return settings\n")
    problems = []
    for path in _worker_files(root):
        module, is_pkg = _worker_module_of(path, root)
        imported, found = worker_imports(path.read_text(), module, is_pkg)
        problems += _app_violations(imported, found)
    assert problems, "a nested models/ package importing app.* went unseen"


def test_worker_package_is_self_contained_for_docker():
    """The Dockerfile COPYs only `marketing/`; the run command and the fonts path must agree."""
    docker = (_PKG / "Dockerfile").read_text()
    # The build context is the package itself (Root Directory /backend/marketing), so every COPY
    # lands under /app/marketing and nothing outside the package can be copied in.
    assert 'COPY . marketing/' in docker and '"-m", "marketing.main"' in docker
    copies = [l for l in docker.splitlines() if l.startswith("COPY ")]
    assert copies and all(l.split()[-1] == "marketing/" for l in copies), copies
    assert not any(".." in part for l in copies for part in l.split()[1:]), copies
    ignore = (_PKG / ".dockerignore").read_text().split()
    assert {"out/", "models/", ".cache/"} <= set(ignore), ignore
    toml = (_PKG / "railway.toml").read_text()
    assert 'dockerfilePath = "Dockerfile"' in toml and "RAILWAY DOES NOT READ THIS FILE" in toml
    assert 'startCommand = "python -m marketing.main"' in toml


def _pins(text: str) -> Dict[str, str]:
    """`name==version` lines (comments and blanks skipped), names normalised like pip does."""
    out: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or "@" in line:          # the hash-pinned spaCy model URL
            continue
        name, sep, version = line.partition("==")
        assert sep and version and not any(c in version for c in "<>=!~*, "), f"not an exact pin: {raw!r}"
        name = re.sub(r"[-_.]+", "-", name.split("[", 1)[0]).lower()
        out[name] = version
    return out


def test_every_worker_package_is_pinned_and_the_dockerfile_applies_the_pins():
    """The first Railway build is the image's first build anywhere: every transitive package must
    resolve to the version the 2026-09-26 spike measured, not whatever PyPI serves that day.
    kokoro/misaki/spaCy leave transformers, huggingface_hub, thinc, … unpinned themselves."""
    reqs = _pins((_PKG / "requirements.txt").read_text())
    cons = _pins((_PKG / "constraints.txt").read_text())
    # The packages whose drift would change what the image does, named so a regenerated file
    # cannot quietly lose them.
    for name in ("transformers", "huggingface-hub", "spacy", "thinc", "loguru", "curated-transformers",
                 "phonemizer-fork", "espeakng-loader", "tokenizers", "safetensors", "numpy", "torch",
                 "kokoro", "misaki", "pillow", "fonttools", "httpx"):
        assert name in cons, f"{name} is not pinned in marketing/constraints.txt"
    for name, version in reqs.items():
        assert cons.get(name) == version, f"requirements.txt pins {name}=={version}, constraints {cons.get(name)}"
    docker = (_PKG / "Dockerfile").read_text()
    install = next(l for l in docker.splitlines() if "-r marketing/requirements.txt" in l)
    assert "-c marketing/constraints.txt" in install, install
    assert re.search(r"^COPY requirements\.txt constraints\.txt marketing/$", docker, re.M)
    # torch comes from the CPU index at the SAME version the constraints pin.
    assert f"torch=={cons['torch']}" in docker


def test_run_stages_mirror_the_schema(m):
    from app.schemas.marketing import RUN_STAGES

    assert m.RUN_STAGES == RUN_STAGES


# ── pure helpers ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "hour, run_hour, expected",
    [(15, 16, False), (16, 16, True), (23, 16, True), (0, 16, False), (0, 0, True), (7, 8, False)],
)
def test_should_run_now_gates_on_the_et_hour(m, hour, run_hour, expected):
    now = datetime(2026, 9, 17, hour, 30, tzinfo=ET)
    assert m.should_run_now(now, run_hour) is expected


def test_should_run_now_force_bypasses_and_bad_hour_raises(m):
    assert m.should_run_now(datetime(2026, 9, 17, 1, 0, tzinfo=ET), 16, force=True) is True
    with pytest.raises(ValueError):
        m.should_run_now(datetime(2026, 9, 17, 1, 0, tzinfo=ET), 24)


@pytest.mark.parametrize("raw, default, expected", [
    (None, True, True), ("", False, False), ("1", False, True), ("true", False, True),
    ("YES", False, True), ("0", True, False), ("false", True, False), ("nah", True, False),
])
def test_env_flag(m, monkeypatch, raw, default, expected):
    if raw is None:
        monkeypatch.delenv("MK_TEST_FLAG", raising=False)
    else:
        monkeypatch.setenv("MK_TEST_FLAG", raw)
    assert m.env_flag("MK_TEST_FLAG", default) is expected


def test_build_manifest_lists_fonts_and_tolerates_a_missing_dir(m, tmp_path):
    (tmp_path / "Inter-Bold.ttf").write_bytes(b"x")
    (tmp_path / "notes.md").write_bytes(b"x")
    (tmp_path / "Inter-Regular.TTF").write_bytes(b"x")
    man = m.build_manifest(worker_version="v", run_date=datetime(2026, 9, 17).date(), dry_run=True,
                           ffmpeg="ffmpeg version 5.1.9", fonts_dir=str(tmp_path))
    assert man["fonts"] == ["Inter-Bold.ttf", "Inter-Regular.TTF"]
    assert man["run_date"] == "2026-09-17" and man["ffmpeg"].startswith("ffmpeg")
    assert "platform" not in man  # the manifest lands in a PUBLIC bucket: no kernel/glibc fingerprint
    missing = m.build_manifest(worker_version="v", run_date=datetime(2026, 9, 17).date(), dry_run=True,
                               ffmpeg=None, fonts_dir=str(tmp_path / "nope"))
    assert missing["fonts"] == [] and missing["ffmpeg"] is None
    assert missing["fonts_error"] and "FileNotFoundError" in missing["fonts_error"]


class _TickingDT(datetime):
    """`datetime.now()` that moves an hour on every call — a clock read that leaks into the
    manifest can then never hide inside one microsecond."""

    calls = 0

    @classmethod
    def now(cls, tz=None):
        cls.calls += 1
        return datetime(2026, 9, 17, 16, 0, tzinfo=ET) + timedelta(hours=cls.calls)


def test_build_manifest_is_a_pure_function_of_image_and_run(m, monkeypatch, tmp_path):
    """The manifest bytes are content-addressed into a PUBLIC, immutable path: anything
    volatile in them mints a new object + asset row on every re-claimed attempt."""
    monkeypatch.setattr(m, "datetime", type("DT", (_TickingDT,), {"calls": 0}))
    kw = dict(worker_version="v", run_date=datetime(2026, 9, 17).date(), dry_run=True,
              ffmpeg="ffmpeg version 5.1.9", fonts_dir=str(tmp_path))
    a, b = m.build_manifest(**kw), m.build_manifest(**kw)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    assert "generated_at" not in a


def test_sha256_hex(m):
    assert m.sha256_hex(b"") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


# ── the conversation with the backend ─────────────────────────────────────────


_CONTENT_TYPES = {"json": "application/json", "m4a": "audio/mp4", "mp3": "audio/mpeg",
                  "mp4": "video/mp4", "png": "image/png", "jpg": "image/jpeg"}


def _fake_narration_runner(lines, *, voice, speed, out_dir, heartbeat=None, timeout=None):
    """Stands in for the Kokoro child: timed words for exactly the narrated lines."""
    from marketing import timings as tm
    from marketing import voice as vc

    per_line = [(tm.proportional(line.split(), 0.0, 1.0), 1.0) for line in lines]
    words = tm.as_table(tm.assemble(lines, per_line))
    import wave

    # the child's WAV (silent, 1 s a line + the pauses): what a frozen voice shape (2026-12-05) reads and rewrites
    with wave.open(str(Path(out_dir) / "narration.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(tm.SAMPLE_RATE)
        w.writeframes(bytes(2 * int(round((len(lines) + tm.LINE_PAUSE_SECONDS * (len(lines) - 1)) * tm.SAMPLE_RATE))))
    return vc.Narration(Path(out_dir) / "narration.wav", words, 1.0 * len(lines), speed, len(lines))


_FAKE_M4A = b"fake-m4a:narration.wav"
_FAKE_MP4 = b"fake-mp4-bytes"


def _fake_produce_video(*, workdir, specs, words, narration_seconds, audio_file, fonts_dir, logo_path,
                        threads, heartbeat, run_id, max_seconds, layout_engine):
    """Stands in for cards + captions + ffmpeg (their own tests: test_marketing_cards.py,
    test_marketing_video.py): every card shown, the full narration + disclaimer duration."""
    from marketing import voice as vc

    assert (Path(workdir) / audio_file).read_bytes() == _FAKE_M4A
    return _FAKE_MP4, narration_seconds + vc.DISCLAIMER_CARD_SECONDS, list(range(len(specs)))


@pytest.fixture(autouse=True)
def _no_real_voice(monkeypatch):
    """No test here loads torch or runs ffmpeg: the voice stage's synthesis child and encode, and
    the render's download and ffmpeg call, are faked (their own tests live in
    tests/test_marketing_voice.py, test_marketing_cards.py and test_marketing_video.py)."""
    from marketing import render as rd
    from marketing import voice as vc

    monkeypatch.setattr(vc, "run_child", _fake_narration_runner)
    monkeypatch.setattr(vc, "encode_m4a", lambda wav, out: (_FAKE_M4A, 2.0))
    monkeypatch.setattr(rd, "download", lambda url, **k: _FAKE_M4A)
    monkeypatch.setattr(rd, "produce_video", _fake_produce_video)


#: The answer a FastAPI app gives a route it does not serve (an older web and `/lanes/spotlight/claim`).
_ROUTE_NOT_FOUND = {"detail": "Not Found"}


class FakeBackend:
    """Answers the internal API and the Storage signed-upload PUT; records every call.

    Two claim routes (migration 210): `/runs/claim` (the main lane) answers `claim_reason`;
    `/lanes/spotlight/claim` answers `spotlight_reason` — `not_scheduled` by default, like the real web while
    MARKETING_SPOTLIGHT_ENABLED is off — with no run unless it claims; then it hands over `self.run` stamped with
    `spotlight_lane` (None: the row carries no lane at all). `spotlight_status_codes` are answered first, one per
    call (404 with FastAPI's own body: an older web that does not serve the route). `claims` records every claim
    in order as (route tail, body)."""

    _SCRIPT = {"hook": "h", "video_script": ["a line."], "cards": [], "carousel_slides": [],
               "disclaimer_card": "Educational only. Caydex", "outlets": ["x"]}

    def __init__(self, *, claim_reason="claimed", claim_status_codes=None, complete_status=200,
                 script_states=None, script_http_status=None,
                 script_error_code="MARKETING_SCRIPT_NOT_READY", posts_status=200,
                 posts_error_code="MARKETING_REQUEST_INVALID", spotlight_reason="not_scheduled",
                 spotlight_status_codes=None, spotlight_lane="spotlight", main_lane="main"):
        # The day's-script kick-and-poll answers, in order; the last one repeats.
        self.script_states: List[Dict[str, Any]] = list(script_states or [
            {"status": "generating", "source_ref": "journey:mr_market", "template_id": "checklist"},
            {"status": "accepted", "source_ref": "journey:mr_market", "template_id": "checklist",
             "script": self._SCRIPT},
        ])
        self.patches: List[Dict[str, Any]] = []
        self.calls: List[tuple] = []
        self.claim_reason = claim_reason
        self.claim_status_codes = list(claim_status_codes or [])
        self.complete_status = complete_status
        # A non-200 answered to EVERY script kick (a 4xx must not be retried).
        self.script_http_status = script_http_status
        self.script_error_code = script_error_code
        self.uploaded: Dict[str, bytes] = {}
        # Asset rows by content-addressed path, like the real ledger: re-registering the bytes
        # of a `ready` row returns it with upload=None (no second object, no second PUT).
        self.assets: Dict[str, Dict[str, Any]] = {}
        self.registered: List[Dict[str, Any]] = []
        self.claim_bodies: List[Dict[str, Any]] = []
        self.claim_headers: List[Any] = []
        self.posts_bodies: List[Dict[str, Any]] = []
        self.posts_status = posts_status
        self.posts_error_code = posts_error_code
        self.spotlight_reason = spotlight_reason
        self.spotlight_status_codes = list(spotlight_status_codes or [])
        self.spotlight_lane = spotlight_lane
        #: the lane the MAIN claim's run carries (None: no lane key, like a web older than migration 210)
        self.main_lane = main_lane
        self.claims: List[tuple] = []
        self.run = {"id": "run-1", "run_date": "2026-09-17", "status": "in_progress", "stage": "planned",
                    "content_class": "A", "attempts": 1, "dry_run": True, "timings": {}, "metadata": {}}

    def _spotlight_claim(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.claims.append(("lanes/spotlight/claim", body))
        if self.spotlight_status_codes:
            status = self.spotlight_status_codes.pop(0)
            return httpx.Response(status, json=_ROUTE_NOT_FOUND if status == 404 else
                                  {"error_code": "X", "message": "boom"})
        claimed = self.spotlight_reason == "claimed"
        if not claimed:
            return httpx.Response(200, json={"claimed": False, "reason": self.spotlight_reason, "run": None})
        self.run["metadata"] = {**self.run.get("metadata", {}), "claim_nonce": body.get("claim_nonce")}
        self.run.pop("lane", None)
        if self.spotlight_lane is not None:
            self.run["lane"] = self.spotlight_lane
        return httpx.Response(200, json={"claimed": True, "reason": "claimed", "run": self.run})

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        if request.method == "POST" and path.endswith("/runs/claim"):
            self.claim_bodies.append(json.loads(request.content))
            self.claims.append(("runs/claim", self.claim_bodies[-1]))
        if request.url.host == "sb.example":
            assert request.method == "PUT"
            assert request.headers.get("x-upsert") == "false"
            body = request.read()
            (asset,) = [a for a in self.assets.values() if path.endswith(a["storage_path"])]
            assert b'name="file"' in body and f"Content-Type: {asset['content_type']}".encode() in body
            self.uploaded[path] = body
            return httpx.Response(200, json={"Key": path})
        assert request.headers.get("x-marketing-worker-token") == "tok"
        if request.method == "POST" and path.endswith("/lanes/spotlight/claim"):
            return self._spotlight_claim(request)
        if path.endswith("/runs/claim"):
            if self.claim_status_codes:
                return httpx.Response(self.claim_status_codes.pop(0), json={"error_code": "X", "message": "boom"})
            nonce = self.claim_bodies[-1].get("claim_nonce")
            if self.claim_reason == "claimed":
                self.run["metadata"] = {**self.run.get("metadata", {}), "claim_nonce": nonce}
                self.run.pop("lane", None)
                if self.main_lane is not None:
                    self.run["lane"] = self.main_lane
            return httpx.Response(200, json={"claimed": self.claim_reason == "claimed",
                                             "reason": self.claim_reason, "run": self.run})
        # Like the real router (`require_caller_claim`): every call after the claim presents it.
        expected = f"{self.run.get('attempts')}.{(self.run.get('metadata') or {}).get('claim_nonce')}"
        self.claim_headers.append(request.headers.get("x-marketing-claim"))
        if request.headers.get("x-marketing-claim") != expected:
            return httpx.Response(422, json={"error_code": "MARKETING_REQUEST_INVALID",
                                             "message": "X-Marketing-Claim: missing or not the run's"})
        if path.endswith("/assets") and request.method == "POST":
            body = json.loads(request.content)
            self.registered.append(body)
            storage_path = f"{self.run['run_date']}/{body['kind']}-{body['sha256'][:16]}.{body['ext']}"
            asset = self.assets.get(storage_path)
            if asset is None:  # first registration wins, metadata included
                asset = {"id": f"asset-{len(self.assets) + 1}", "run_id": "run-1", "kind": body["kind"],
                         "content_type": _CONTENT_TYPES[body["ext"]], "storage_path": storage_path,
                         "sha256": body["sha256"], "status": "pending_upload",
                         "duration_seconds": body.get("duration_seconds"),
                         "metadata": body.get("metadata") or {}}
                self.assets[storage_path] = asset
            if asset["status"] == "ready":
                return httpx.Response(200, json={"asset": asset, "upload": None})
            return httpx.Response(200, json={"asset": asset, "upload": {
                "method": "PUT", "url": f"https://sb.example/object/upload/sign/marketing-media/{asset['storage_path']}?token=t",
                "token": "t", "bucket": "marketing-media", "path": asset["storage_path"],
                "content_type": asset["content_type"]}})
        if path.endswith("/assets") and request.method == "GET":
            ready = [dict(a, public_url=f"https://sb.example/object/public/marketing-media/{a['storage_path']}")
                     for a in self.assets.values() if a["status"] == "ready"]

            def verified(key, kind, role=None):
                pointer = (self.run.get("metadata") or {}).get(key)
                return pointer if any(a["id"] == pointer and a["kind"] == kind
                                      and (role is None or (a.get("metadata") or {}).get("image_role") == role)
                                      for a in ready) else None

            # Like the real read-back (run_service.read_back): the post image is a ready `card` whose
            # image_role is the post image.
            return httpx.Response(200, json={"voice_asset_id": verified("voice_asset_id", "audio"),
                                             "video_asset_id": verified("video_asset_id", "video"),
                                             "image_asset_id": verified("image_asset_id", "card", "post_image"),
                                             "assets": ready})
        if path.endswith("/posts") and request.method == "POST":
            if self.posts_status != 200:
                return httpx.Response(self.posts_status, json={"error_code": self.posts_error_code,
                                                               "message": "no posts"})
            body = json.loads(request.content)
            self.posts_bodies.append(body)
            return httpx.Response(200, json={"posts": [
                {"id": f"post-{i}", "run_id": "run-1", "platform": sp["platform"], "format": sp["format"],
                 "status": "pending_review", "caption": "server copy", "asset_ids": sp.get("asset_ids", []),
                 "idempotency_key": f"2026-09-17:{sp['platform']}:{sp['format']}", "metadata": {}}
                for i, sp in enumerate(body["posts"])]})
        if path.endswith("/complete"):
            if self.complete_status != 200:
                return httpx.Response(self.complete_status, json={"error_code": "MARKETING", "message": "not in bucket"})
            asset_id = path.rsplit("/", 2)[-2]
            (asset,) = [a for a in self.assets.values() if a["id"] == asset_id]
            asset["status"] = "ready"
            return httpx.Response(200, json={"asset": asset})
        if path.endswith("/script") and request.method == "POST":
            if self.script_http_status is not None:
                return httpx.Response(self.script_http_status,
                                      json={"error_code": self.script_error_code, "message": "no"})
            state = self.script_states.pop(0) if len(self.script_states) > 1 else self.script_states[0]
            return httpx.Response(200, json=state)
        if request.method == "PATCH":
            body = json.loads(request.content)
            self.patches.append(body)
            self.run.update({k: v for k, v in body.items() if k in ("status", "stage", "last_error")})
            if body.get("metadata"):
                self.run["metadata"] = {**self.run.get("metadata", {}), **body["metadata"]}
            return httpx.Response(200, json=self.run)
        return httpx.Response(404, json={"error_code": "NOT_FOUND", "message": path})


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("MARKETING_API_BASE_URL", "https://backend.example")
    monkeypatch.setenv("MARKETING_WORKER_TOKEN", "tok")
    monkeypatch.setenv("MARKETING_FORCE", "1")
    monkeypatch.setenv("MARKETING_RUN_DATE", "2026-09-17")
    monkeypatch.setenv("MARKETING_FONTS_DIR", str(_PKG / "assets" / "fonts"))
    monkeypatch.delenv("SUPABASE_PUBLISHABLE_KEY", raising=False)
    monkeypatch.delenv("MARKETING_RENDER_THREADS", raising=False)
    # The lane variables (2026-11-15) at their defaults, whatever the developer's shell exports: the README tells the
    # owner to set MARKETING_RUN_LANE for a manual run, and an exported one turned 27 lane tests red. The tests that
    # need one set it themselves.
    for name in ("MARKETING_RUN_LANE", "MARKETING_SPOTLIGHT_HOUR_ET", "MARKETING_RUN_HOUR_ET"):
        monkeypatch.delenv(name, raising=False)


def _wire(m, monkeypatch, backend: FakeBackend):
    transport = httpx.MockTransport(backend.handler)

    class Shim:
        Client = functools.partial(httpx.Client, transport=transport)
        TransportError = httpx.TransportError

    monkeypatch.setattr(m, "httpx", Shim)
    monkeypatch.setattr(m, "ffmpeg_version", lambda: "ffmpeg version 5.1.9 (fake)")
    # This venv has no torch/kokoro: report the image as voice-ready (the check itself is
    # tested in test_the_voice_readiness_check_names_every_missing_piece).
    monkeypatch.setattr(m, "voice_readiness", lambda fonts_dir: {"ready": True, "problems": []})
    monkeypatch.setattr(m, "render_readiness", lambda fonts_dir: {"ready": True, "problems": [], "raqm": True})
    monkeypatch.setattr(m, "time", _FastTime())


class _FastTime:
    """No real sleeping in the retry backoff."""
    monotonic = staticmethod(__import__("time").monotonic)

    @staticmethod
    def sleep(_):
        return None


def test_happy_path_on_a_text_only_day_records_posts_without_any_media(m, monkeypatch, env):
    be = FakeBackend()
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    tails = [(meth, p.rsplit("/", 1)[-1]) for meth, p in be.calls]
    assert tails[:2] == [("POST", "claim"), ("POST", "assets")]
    assert tails[2][0] == "PUT" and tails[2][1].startswith("manifest-") and tails[2][1].endswith(".json")
    assert tails[3:9] == [
        ("POST", "complete"), ("PATCH", "run-1"),          # preflight
        ("POST", "script"), ("PATCH", "run-1"),            # stage `selected` (the first kick)
        ("POST", "script"), ("PATCH", "run-1"),            # stage `scripted` (poll → accepted)
    ]
    # The script's only outlet is X (text): no narration, no render (both stages checkpoint with
    # nothing to do), one text post, and the run closes media_ready — the publisher's from here.
    assert tails[9:] == [("PATCH", "run-1"),                              # voiced (no media needed)
                         ("PATCH", "run-1"),                              # rendered (no video outlet)
                         ("POST", "posts"), ("PATCH", "run-1"),           # posts, assets_ready
                         ("PATCH", "run-1")]                              # close
    assert [p.get("stage") for p in be.patches if p.get("stage")] == [
        "selected", "scripted", "voiced", "rendered", "assets_ready"]
    assert be.posts_bodies == [{"posts": [{"platform": "x", "format": "text"}]}]
    assert not [b for b in be.registered if b["kind"] in ("audio", "video")]
    # Every media checkpoint carries its peak-memory reading (the 4 GB sizing is checked on it).
    voiced = next(p for p in be.patches if p.get("stage") == "voiced")
    assert "metadata" not in voiced and voiced["timings"]["voiced_self_maxrss_mb"] > 0
    assert be.run["status"] == "media_ready" and "skip_reason" not in be.run["metadata"]
    # The manifest that went up is real JSON describing the image.
    (body,) = [b for p, b in be.uploaded.items() if "/manifest-" in p]
    start, end = body.find(b"{"), body.rfind(b"}") + 1
    manifest = json.loads(body[start:end])
    assert manifest["worker_version"] == "phase4" and manifest["run_date"] == "2026-09-17"
    assert manifest["stages_implemented"] == ["selected", "scripted", "voiced", "rendered", "assets_ready"]
    assert manifest["ffmpeg"].startswith("ffmpeg")


def _claim_tails(be: "FakeBackend") -> List[str]:
    return [p.split("/internal/marketing/", 1)[1] for meth, p in be.calls if p.endswith("/claim")]


def test_not_claimed_exits_zero_without_touching_anything_else(m, monkeypatch, env):
    """Main not claimed → the tick asks the spotlight lane (not_scheduled, the web's answer while the lane is off)
    and exits 0 having made exactly those two claims and nothing else."""
    for reason in ("already_done", "in_progress", "media_ready"):
        be = FakeBackend(claim_reason=reason)
        _wire(m, monkeypatch, be)
        assert m.main() == 0
        assert [meth for meth, _ in be.calls] == ["POST", "POST"], reason
        assert _claim_tails(be) == ["runs/claim", "lanes/spotlight/claim"], reason


def test_before_the_window_only_tries_to_resume_yesterday_and_never_creates(m, monkeypatch, env):
    """09:00 ET is before BOTH lanes' hours (10 and 16): the tick asks only for yesterday's resumes, main
    then spotlight, and creates nothing."""
    monkeypatch.delenv("MARKETING_FORCE")
    monkeypatch.delenv("MARKETING_RUN_DATE")
    monkeypatch.setenv("MARKETING_RUN_HOUR_ET", "16")

    class FrozenDT(m.datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 9, 17, 9, 0, tzinfo=ET)

    monkeypatch.setattr(m, "datetime", FrozenDT)
    be = FakeBackend(claim_reason="no_run", spotlight_reason="no_run")
    be.run = None  # type: ignore[assignment]
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert [meth for meth, _ in be.calls] == ["POST", "POST"]
    assert [tail for tail, _b in be.claims] == ["runs/claim", "lanes/spotlight/claim"]
    for _tail, body in be.claims:
        assert body["resume_only"] is True and body["run_date"] == "2026-09-16"
        assert len(body["claim_nonce"]) == 32


def test_every_claim_carries_a_fresh_nonce(m, monkeypatch, env):
    """One nonce per CANDIDATE claim (it replaced the per-process nonce): the lane claims of one tick never share
    a claim pair. The in-request retry still reuses its claim's body (test_a_lost_claim_response_… in the e2e)."""
    be = FakeBackend()
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    (body,) = be.claim_bodies
    assert body["resume_only"] is False and len(body["claim_nonce"]) == 32
    be = FakeBackend(claim_reason="media_ready")
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    nonces = [b["claim_nonce"] for _t, b in be.claims]
    assert len(nonces) == 2 and len(set(nonces)) == 2 and all(len(n) == 32 for n in nonces)


def test_a_retried_claim_resends_its_own_nonce(m, monkeypatch, env):
    """A 503 on the claim is retried with the SAME body — the nonce is per claim, not per HTTP attempt — so a
    claim whose response was lost is recognised as ours."""
    be = FakeBackend(claim_status_codes=[503, 502])
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert len(be.claim_bodies) == 3 and len({json.dumps(b, sort_keys=True) for b in be.claim_bodies}) == 1


def test_httpx_request_lines_with_the_signed_token_are_not_logged(m, monkeypatch, env, caplog):
    """httpx logs every request URL at INFO; the signed-upload URL carries ?token=."""
    import logging as _logging

    be = FakeBackend()
    _wire(m, monkeypatch, be)
    with caplog.at_level(_logging.DEBUG):
        assert m.main() == 0
    assert not any("token=" in rec.getMessage() for rec in caplog.records)
    assert _logging.getLogger("httpx").level == _logging.WARNING


def test_lowercase_log_level_does_not_crash_the_worker(monkeypatch):
    monkeypatch.setenv("MARKETING_LOG_LEVEL", "debug")
    _load()  # module import applies basicConfig


def test_transient_5xx_on_claim_is_retried_then_succeeds(m, monkeypatch, env):
    be = FakeBackend(claim_status_codes=[503, 502])
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert [p.rsplit("/", 1)[-1] for meth, p in be.calls][:3] == ["claim", "claim", "claim"]


def test_persistent_5xx_gives_up_with_exit_1(m, monkeypatch, env):
    """The main claim gives up after _HTTP_ATTEMPTS; the spotlight lane is still asked (lanes are independent),
    and the tick exits 1 because a claim failed."""
    be = FakeBackend(claim_status_codes=[503, 503, 503, 503])
    _wire(m, monkeypatch, be)
    assert m.main() == 1
    assert _claim_tails(be) == ["runs/claim"] * 3 + ["lanes/spotlight/claim"]   # _HTTP_ATTEMPTS, then stop
    assert len(be.calls) == 4


@pytest.mark.parametrize("status", [409, 422])
def test_a_stage_failure_is_recorded_on_the_run_and_exits_1(m, monkeypatch, env, status):
    """A 4xx is terminal for the stage — 409 (MARKETING_ASSET_MISSING / SCRIPT_NOT_READY) is
    documented as "the worker must NOT retry the same call". The fake answers the SAME 4xx
    every time, so a retrying client would show up as three `complete` calls."""
    be = FakeBackend(complete_status=status)
    _wire(m, monkeypatch, be)
    assert m.main() == 1
    assert be.run["status"] == "failed"
    tails = [(meth, p.rsplit("/", 1)[-1]) for meth, p in be.calls]
    assert [t for t in tails if t[0] != "PUT"] == [
        ("POST", "claim"), ("POST", "assets"), ("POST", "complete"), ("PATCH", "run-1"),
    ], tails
    assert sum(p.endswith("/complete") for _, p in be.calls) == 1
    # the failure PATCH carried the error text — the status, not a retry-exhaustion message
    last_error = be.patches[-1]["last_error"]
    assert f"-> {status}" in last_error and "attempts" not in last_error


@pytest.mark.parametrize("status", [401, 403, 409, 422])
def test_a_4xx_on_claim_is_not_retried(m, monkeypatch, env, status):
    be = FakeBackend(claim_status_codes=[status] * (m._HTTP_ATTEMPTS + 1))
    _wire(m, monkeypatch, be)
    assert m.main() == 1
    assert _claim_tails(be) == ["runs/claim", "lanes/spotlight/claim"], be.calls   # one main claim, no retry
    assert len(be.calls) == 2, be.calls


def test_a_4xx_on_the_script_kick_is_not_retried(m, monkeypatch, env):
    be = FakeBackend(script_http_status=409)
    _wire(m, monkeypatch, be)
    assert m.main() == 1
    assert sum(p.endswith("/script") for _, p in be.calls) == 1
    assert be.run["status"] == "failed" and "-> 409" in be.patches[-1]["last_error"]


def test_a_run_no_longer_held_exits_0_without_a_failure_write(m, monkeypatch, env, caplog):
    """409 MARKETING_RUN_NOT_HELD: the run was closed or re-claimed under this tick. A failure
    PATCH would be refused with the same 409 (and log a misleading "could not record failure"),
    so the tick stops quietly — but loudly enough to be seen: one WARNING naming the run."""
    be = FakeBackend(script_http_status=409, script_error_code="MARKETING_RUN_NOT_HELD")
    _wire(m, monkeypatch, be)
    with caplog.at_level(logging.WARNING, logger=m.logger.name):
        assert m.main() == 0
    assert sum(p.endswith("/script") for _, p in be.calls) == 1
    assert not [p for p in be.patches if p.get("status") == "failed"], be.patches
    assert any("no longer held" in r.getMessage() and "run-1" in r.getMessage()
               for r in caplog.records if r.levelno == logging.WARNING)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_worker_api_error_carries_the_structured_code(m, monkeypatch, env):
    be = FakeBackend(script_http_status=409, script_error_code="MARKETING_SCRIPT_NOT_READY")
    _wire(m, monkeypatch, be)
    client = m.BackendClient("https://backend.example", "tok")
    be.run["metadata"] = {"claim_nonce": "ab" * 16}
    client.hold(be.run, "ab" * 16)          # as main() does after its claim
    try:
        with pytest.raises(m.WorkerAPIError) as info:
            client.kick_script("run-1")
    finally:
        client.close()
    assert info.value.status == 409 and info.value.error_code == "MARKETING_SCRIPT_NOT_READY"


def test_missing_env_is_exit_1_before_any_call(m, monkeypatch):
    monkeypatch.delenv("MARKETING_API_BASE_URL", raising=False)
    monkeypatch.delenv("MARKETING_WORKER_TOKEN", raising=False)
    assert m.main() == 1


def test_signed_upload_sends_apikey_only_when_configured(m, monkeypatch, env):
    seen: Dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["apikey"] = request.headers.get("apikey")
        seen["upsert"] = request.headers.get("x-upsert")
        return httpx.Response(200, json={"Key": "k"})

    class Shim:
        Client = functools.partial(httpx.Client, transport=httpx.MockTransport(handler))
        TransportError = httpx.TransportError

    monkeypatch.setattr(m, "httpx", Shim)
    up = {"url": "https://sb.example/object/upload/sign/marketing-media/x.json?token=t",
          "path": "x.json", "content_type": "application/json"}
    m.upload_signed(up, b"{}")
    assert seen == {"apikey": None, "upsert": "false"}
    m.upload_signed(up, b"{}", apikey="pk")
    assert seen["apikey"] == "pk"


def test_signed_upload_409_means_already_there_and_is_not_an_error(m, monkeypatch, env):
    class Shim:
        Client = functools.partial(httpx.Client, transport=httpx.MockTransport(
            lambda r: httpx.Response(409, json={"statusCode": "409", "error": "Duplicate"})))
        TransportError = httpx.TransportError

    monkeypatch.setattr(m, "httpx", Shim)
    m.upload_signed({"url": "https://sb.example/u?token=t", "path": "x.json",
                     "content_type": "application/json"}, b"{}")  # no raise


def test_signed_upload_failure_is_loud(m, monkeypatch, env):
    class Shim:
        Client = functools.partial(httpx.Client, transport=httpx.MockTransport(
            lambda r: httpx.Response(413, text="Payload too large")))
        TransportError = httpx.TransportError

    monkeypatch.setattr(m, "httpx", Shim)
    with pytest.raises(m.WorkerAPIError, match="413"):
        m.upload_signed({"url": "https://sb.example/u?token=t", "path": "x.json",
                         "content_type": "application/json"}, b"{}")


def test_railway_watch_patterns_are_repo_rooted():
    """Railway evaluates watchPatterns from the REPO root even with a Root Directory set, so
    an un-prefixed pattern never matches and every push is skipped as 'no changes'."""
    toml = (_PKG / "railway.toml").read_text()
    body = "\n".join(l for l in toml.splitlines() if not l.strip().startswith("#"))
    m_ = re.search(r"watchPatterns\s*=\s*\[(.*?)\]", body, re.S)
    assert m_, "watchPatterns missing"
    patterns = re.findall(r'"([^"]+)"', m_.group(1))
    assert patterns and all(p.startswith("/backend/") for p in patterns), patterns
    assert "cronSchedule" in body and "healthcheckPath" not in body


# ── the run lanes (migration 210, 2026-11-15): one pipeline per tick, per-lane claims ──────────────


def test_the_lanes_and_their_claim_routes_mirror_the_web(m):
    """LANES is RUN_LANES (duplicated on purpose, like RUN_STAGES), and each lane claims through a POST route the
    REAL router serves AND exempts from the caller-claim header — the spotlight lane through its own literal route,
    never a body field an older web would ignore."""
    from app.api.v1.endpoints import marketing_internal as mi
    from app.schemas.marketing import RUN_LANES

    assert m.LANES == RUN_LANES and (m.LANE_MAIN, m.LANE_SPOTLIGHT) == ("main", "spotlight")
    assert tuple(m.CLAIM_PATHS) == m.LANES
    assert m.CLAIM_PATHS["main"] == "/runs/claim"
    assert set(m.CLAIM_PATHS.values()) == set(mi._CLAIM_ROUTE_PATHS)
    served = {(meth, route.path) for route in mi.router.routes for meth in getattr(route, "methods", ())}
    for path in m.CLAIM_PATHS.values():
        assert ("POST", mi.router.prefix + path) in served, (path, sorted(served))


def _plan(m, hour: int, **kw):
    now = datetime(2026, 9, 17, hour, 15, tzinfo=ET)
    args = {"day": now.date(), "run_hour": 16, "spotlight_hour": 10, **kw}
    return [(lane, d.isoformat(), resume) for lane, d, resume in m.tick_plan(now, **args)]


_D, _Y = "2026-09-17", "2026-09-16"


@pytest.mark.parametrize("hour, expected", [
    # before both hours: yesterday's resumes only, main first
    (0, [("main", _Y, True), ("spotlight", _Y, True)]),
    (8, [("main", _Y, True), ("spotlight", _Y, True)]),
    (9, [("main", _Y, True), ("spotlight", _Y, True)]),
    # from the spotlight hour: main still resumes yesterday (it expires at 16), and it comes FIRST
    (10, [("main", _Y, True), ("spotlight", _D, False)]),
    (15, [("main", _Y, True), ("spotlight", _D, False)]),
    # from the main hour to midnight: today's two runs, main before spotlight
    (16, [("main", _D, False), ("spotlight", _D, False)]),
    (23, [("main", _D, False), ("spotlight", _D, False)]),
])
def test_the_tick_plan_tries_yesterdays_resumes_first_then_todays_lanes(m, hour, expected):
    assert _plan(m, hour) == expected


def test_the_tick_plan_honours_force_one_lane_an_unusable_hour_and_the_run_date(m):
    assert _plan(m, 8, force=True) == [("main", _D, False), ("spotlight", _D, False)]
    assert _plan(m, 10, only_lane="main") == [("main", _Y, True)]
    assert _plan(m, 16, only_lane="main") == [("main", _D, False)]
    assert _plan(m, 8, only_lane="spotlight") == [("spotlight", _Y, True)]
    assert _plan(m, 8, only_lane="spotlight", force=True) == [("spotlight", _D, False)]
    # an unusable spotlight hour (None) leaves the lane out, whatever the clock or force says
    assert _plan(m, 12, spotlight_hour=None) == [("main", _Y, True)]
    assert _plan(m, 12, spotlight_hour=None, force=True) == [("main", _D, False)]
    assert _plan(m, 12, spotlight_hour=None, only_lane="spotlight") == []
    # MARKETING_RUN_DATE: the day comes from the caller, never from the clock
    now = datetime(2026, 9, 17, 12, 15, tzinfo=ET)
    assert m.tick_plan(now, day=datetime(2026, 9, 1).date(), run_hour=16, spotlight_hour=10) == [
        ("main", datetime(2026, 8, 31).date(), True), ("spotlight", datetime(2026, 9, 1).date(), False)]
    with pytest.raises(ValueError):
        _plan(m, 12, only_lane="both")
    with pytest.raises(ValueError):                 # a bad MAIN hour still fails loudly, as it always did
        _plan(m, 12, run_hour=24)


@pytest.mark.parametrize("raw, expected", [
    (None, ""), ("", ""), ("   ", ""), ("main", "main"), (" Spotlight ", "spotlight"), ("MAIN", "main"),
    ("both", None), ("main,spotlight", None), ("mainx", None), ("spot", None), ("0", None),
])
def test_the_run_lane_switch_reads_one_lane_or_every_lane_and_refuses_the_rest(m, raw, expected):
    assert m.parse_run_lane(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("10", 10), (" 9 ", 9), ("0", 0), ("00", 0), ("15", 15),
    ("16", None), ("23", None),            # not before the main hour (16): the web would close the lane too
    ("24", None), ("99", None), ("-1", None), ("+5", None), ("10.0", None), ("1e1", None), ("", None),
    ("abc", None), ("１０", None), ("100", None), (None, None), (10, None),
])
def test_the_spotlight_hour_must_be_a_whole_hour_before_the_main_one(m, caplog, raw, expected):
    with caplog.at_level(logging.ERROR, logger=m.logger.name):
        assert m.spotlight_hour_et(raw, run_hour=16) == expected
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    if expected is None:
        (err,) = errors
        assert "MARKETING_SPOTLIGHT_HOUR_ET" in err.getMessage() and "skipped this tick" in err.getMessage()
        assert len(err.getMessage()) < 400
    else:
        assert errors == []


def _at(m, monkeypatch, hour: int, minute: int = 15) -> None:
    """An unforced tick at `hour:minute` ET on 2026-09-17 (the fake run's date), with no MARKETING_RUN_DATE."""
    monkeypatch.delenv("MARKETING_FORCE", raising=False)
    monkeypatch.delenv("MARKETING_RUN_DATE", raising=False)

    class FrozenDT(m.datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 9, 17, hour, minute, tzinfo=ET)

    monkeypatch.setattr(m, "datetime", FrozenDT)


def _manifest(be: "FakeBackend") -> Dict[str, Any]:
    (body,) = [b for p, b in be.uploaded.items() if "/manifest-" in p]
    return json.loads(body[body.find(b"{"):body.rfind(b"}") + 1])


def test_at_the_spotlight_hour_the_tick_resumes_nothing_then_runs_todays_spotlight(m, monkeypatch, env, caplog):
    """10:15 ET: yesterday's MAIN run has nothing to resume (no_run), so today's spotlight run is claimed through
    its own route and run to media_ready — with ITS claim on every later call, and a manifest that names the lane."""
    _at(m, monkeypatch, 10)
    be = FakeBackend(claim_reason="no_run", spotlight_reason="claimed")
    _wire(m, monkeypatch, be)
    with caplog.at_level(logging.INFO, logger=m.logger.name):
        assert m.main() == 0
    assert [(t, b["run_date"], b["resume_only"]) for t, b in be.claims] == [
        ("runs/claim", _Y, True), ("lanes/spotlight/claim", _D, False)]
    assert be.run["status"] == "media_ready" and be.run["lane"] == "spotlight"
    nonce = be.claims[1][1]["claim_nonce"]
    assert be.claim_headers and set(be.claim_headers) == {f"1.{nonce}"}
    assert be.claims[0][1]["claim_nonce"] != nonce
    assert _manifest(be)["lane"] == "spotlight"
    claimed = [r.getMessage() for r in caplog.records if "CLAIMED" in r.getMessage()]
    assert len(claimed) == 1 and "lane=spotlight" in claimed[0]


def test_a_resume_of_yesterday_comes_first_and_is_the_ticks_only_pipeline(m, monkeypatch, env):
    """10:15 ET with yesterday's MAIN run left failed: it is resumed, and today's spotlight run waits for the next
    tick — one pipeline per tick keeps the tick inside WORKER_DEADLINE_SECONDS."""
    _at(m, monkeypatch, 10)
    be = FakeBackend(spotlight_reason="claimed")
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert [(t, b["resume_only"]) for t, b in be.claims] == [("runs/claim", True)]
    assert be.run["status"] == "media_ready" and be.run["lane"] == "main"
    assert "lane" not in _manifest(be)


def test_at_the_main_hour_todays_main_run_is_the_ticks_pipeline(m, monkeypatch, env):
    _at(m, monkeypatch, 16)
    be = FakeBackend(spotlight_reason="claimed")
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert [(t, b["run_date"], b["resume_only"]) for t, b in be.claims] == [("runs/claim", _D, False)]
    assert be.run["status"] == "media_ready"


def test_a_spotlight_retry_after_the_main_hour_runs_when_main_is_done(m, monkeypatch, env):
    """17:15 ET: today's main run is media_ready; the spotlight run (say, deferred at 15:15) is still claimable
    until midnight and is this tick's pipeline."""
    _at(m, monkeypatch, 17)
    be = FakeBackend(claim_reason="media_ready", spotlight_reason="claimed")
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert [(t, b["resume_only"]) for t, b in be.claims] == [("runs/claim", False), ("lanes/spotlight/claim", False)]
    assert be.run["status"] == "media_ready" and be.run["lane"] == "spotlight"


def test_both_claim_bodies_are_the_main_lanes_body_and_only_the_route_names_the_lane(m, monkeypatch, env):
    """The main claim is byte-for-byte the body it always was — no `lane` field on either route (an older web
    would drop one and claim MAIN); the two bodies differ only in their nonce."""
    be = FakeBackend(claim_reason="already_done")
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    (main_tail, main_body), (lane_tail, lane_body) = be.claims
    assert (main_tail, lane_tail) == ("runs/claim", "lanes/spotlight/claim")
    keys = {"run_date", "worker_version", "dry_run", "resume_only", "capabilities", "claim_nonce"}
    assert set(main_body) == set(lane_body) == keys
    assert {k: v for k, v in main_body.items() if k != "claim_nonce"} == \
        {k: v for k, v in lane_body.items() if k != "claim_nonce"}


@pytest.mark.parametrize("status", [404, 405])
def test_an_older_web_without_the_spotlight_route_is_a_warning_and_the_lane_is_skipped(m, monkeypatch, env, caplog,
                                                                                      status):
    """Worker before web (the deploy order): the lane route answers 404 (FastAPI's own body, no error code) —
    WARNING, the lane is skipped, exit 0. Not an error, and never retried."""
    be = FakeBackend(claim_reason="already_done", spotlight_status_codes=[status])
    _wire(m, monkeypatch, be)
    with caplog.at_level(logging.INFO, logger=m.logger.name):
        assert m.main() == 0
    assert _claim_tails(be) == ["runs/claim", "lanes/spotlight/claim"]
    (warn,) = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "does not serve the spotlight lane" in warn.getMessage()
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_an_older_web_leaves_the_main_lane_exactly_as_it_was(m, monkeypatch, env):
    """Main claimed on a web that echoes no lane (older than migration 210): the run reads as main and runs."""
    be = FakeBackend(main_lane=None, spotlight_status_codes=[404])
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert "lane" not in be.run and be.run["status"] == "media_ready"
    assert _claim_tails(be) == ["runs/claim"]


def test_a_404_on_the_main_route_is_an_error_not_a_skipped_lane(m, monkeypatch, env, caplog):
    be = FakeBackend(claim_status_codes=[404])
    _wire(m, monkeypatch, be)
    with caplog.at_level(logging.INFO, logger=m.logger.name):
        assert m.main() == 1
    assert _claim_tails(be) == ["runs/claim", "lanes/spotlight/claim"]
    assert any(r.levelno == logging.ERROR and "lane=main" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("codes", [[422], [503, 503, 503]])
def test_a_failing_spotlight_claim_is_an_error_and_exit_1(m, monkeypatch, env, caplog, codes):
    be = FakeBackend(claim_reason="media_ready", spotlight_status_codes=codes)
    _wire(m, monkeypatch, be)
    with caplog.at_level(logging.INFO, logger=m.logger.name):
        assert m.main() == 1
    assert _claim_tails(be) == ["runs/claim"] + ["lanes/spotlight/claim"] * len(codes)
    assert any(r.levelno == logging.ERROR and "lane=spotlight" in r.getMessage() for r in caplog.records)


def test_a_failed_main_claim_does_not_stop_the_spotlight_pipeline_but_still_fails_the_tick(m, monkeypatch, env):
    """Lanes are independent: a main claim refused 422 is logged, the spotlight run still runs — and the tick exits 1
    so the cron shows the failed claim."""
    be = FakeBackend(claim_status_codes=[422], spotlight_reason="claimed")
    _wire(m, monkeypatch, be)
    assert m.main() == 1
    assert be.run["status"] == "media_ready" and be.run["lane"] == "spotlight"


@pytest.mark.parametrize("main_reason, spotlight_lane, main_lane", [
    ("media_ready", "main", "main"),       # the spotlight route handed over a MAIN run
    ("media_ready", None, "main"),         # …or a run with no lane at all
    ("media_ready", "sideline", "main"),   # …or a lane this worker does not know
    ("claimed", "spotlight", "spotlight"),  # the MAIN route handed over a spotlight run
])
def test_a_claimed_run_of_another_lane_is_never_run(m, monkeypatch, env, caplog, main_reason, spotlight_lane,
                                                    main_lane):
    """The run handed over must be of the lane asked for: else ERROR, exit 1, and NOTHING after the claim — no
    preflight, no stage, no failure write (the row is not provably ours to close)."""
    be = FakeBackend(claim_reason=main_reason, spotlight_reason="claimed", spotlight_lane=spotlight_lane,
                     main_lane=main_lane)
    _wire(m, monkeypatch, be)
    with caplog.at_level(logging.ERROR, logger=m.logger.name):
        assert m.main() == 1
    assert [c for c in be.calls if not c[1].endswith("/claim")] == []
    assert be.patches == [] and be.registered == []
    assert any("running nothing" in r.getMessage() for r in caplog.records)


def test_a_claim_without_a_run_row_runs_nothing(m, monkeypatch, env):
    be = FakeBackend(claim_reason="media_ready", spotlight_reason="claimed")
    be.run.pop("id")
    _wire(m, monkeypatch, be)
    assert m.main() == 1
    assert [c for c in be.calls if not c[1].endswith("/claim")] == [] and be.patches == []


def test_a_deferred_pipeline_ends_the_tick_without_another_claim(m, monkeypatch, env):
    be = FakeBackend(script_states=[{"status": "generating"}, {"status": "deferred", "retry_after_seconds": 5}],
                     spotlight_reason="claimed")
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert _claim_tails(be) == ["runs/claim"] and be.run["status"] == "failed"


@pytest.mark.parametrize("lane, tails", [
    ("main", ["runs/claim"]),
    (" spotlight ", ["lanes/spotlight/claim"]),
])
def test_the_run_lane_switch_restricts_a_forced_tick_to_one_lane(m, monkeypatch, env, lane, tails):
    monkeypatch.setenv("MARKETING_RUN_LANE", lane)
    be = FakeBackend(claim_reason="already_done", spotlight_reason="already_done")
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert _claim_tails(be) == tails
    assert all(b["resume_only"] is False and b["run_date"] == _D for _t, b in be.claims)


@pytest.mark.parametrize("bad", ["both", "spot", "main,spotlight"])
def test_an_unknown_run_lane_is_exit_1_before_any_call(m, monkeypatch, env, caplog, bad):
    monkeypatch.setenv("MARKETING_RUN_LANE", bad)
    be = FakeBackend()
    _wire(m, monkeypatch, be)
    with caplog.at_level(logging.ERROR, logger=m.logger.name):
        assert m.main() == 1
    assert be.calls == []
    assert any("MARKETING_RUN_LANE" in r.getMessage() and "nothing claimed" in r.getMessage()
               for r in caplog.records)


@pytest.mark.parametrize("bad", ["abc", "24", "16", "", "9.5"])
def test_an_unusable_spotlight_hour_skips_only_the_spotlight_lane(m, monkeypatch, env, caplog, bad):
    """Fail closed: the spotlight lane is skipped this tick at ERROR; the main lane is claimed as always (here not
    claimed, so the tick ends after the ONE main claim, exit 0)."""
    monkeypatch.setenv("MARKETING_SPOTLIGHT_HOUR_ET", bad)
    be = FakeBackend(claim_reason="media_ready", spotlight_reason="claimed")
    _wire(m, monkeypatch, be)
    with caplog.at_level(logging.ERROR, logger=m.logger.name):
        assert m.main() == 0
    assert _claim_tails(be) == ["runs/claim"]
    assert any("MARKETING_SPOTLIGHT_HOUR_ET" in r.getMessage() for r in caplog.records)
    # and with the main run claimable, it runs exactly as before
    be = FakeBackend(spotlight_reason="claimed")
    _wire(m, monkeypatch, be)
    assert m.main() == 0 and be.run["status"] == "media_ready" and be.run["lane"] == "main"


def test_the_spotlight_lane_alone_with_an_unusable_hour_claims_nothing_and_fails(m, monkeypatch, env):
    monkeypatch.setenv("MARKETING_RUN_LANE", "spotlight")
    monkeypatch.setenv("MARKETING_SPOTLIGHT_HOUR_ET", "nine")
    be = FakeBackend()
    _wire(m, monkeypatch, be)
    assert m.main() == 1 and be.calls == []


def test_the_main_lane_alone_never_reads_the_spotlight_hour(m, monkeypatch, env, caplog):
    monkeypatch.setenv("MARKETING_RUN_LANE", "main")
    monkeypatch.setenv("MARKETING_SPOTLIGHT_HOUR_ET", "nine")
    be = FakeBackend()
    _wire(m, monkeypatch, be)
    with caplog.at_level(logging.ERROR, logger=m.logger.name):
        assert m.main() == 0
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_spotlight_hour_set_on_the_worker_moves_the_spotlight_window(m, monkeypatch, env):
    """MARKETING_SPOTLIGHT_HOUR_ET=12: at 11:15 ET the spotlight lane only resumes yesterday's run; at 12:15 it
    claims today's."""
    monkeypatch.setenv("MARKETING_SPOTLIGHT_HOUR_ET", "12")
    for hour, expected in ((11, (_Y, True)), (12, (_D, False))):
        _at(m, monkeypatch, hour)
        be = FakeBackend(claim_reason="no_run", spotlight_reason="no_run")
        _wire(m, monkeypatch, be)
        assert m.main() == 0
        assert [(t, (b["run_date"], b["resume_only"])) for t, b in be.claims] == [
            ("runs/claim", (_Y, True)), ("lanes/spotlight/claim", expected)], hour


def test_the_main_manifest_bytes_are_unchanged_and_a_spotlight_manifest_names_its_lane(m, tmp_path):
    kw = dict(worker_version="v", run_date=datetime(2026, 9, 17).date(), dry_run=True,
              ffmpeg="ffmpeg version 5.1.9", fonts_dir=str(tmp_path))
    plain = m.build_manifest(**kw)
    assert "lane" not in plain
    assert json.dumps(m.build_manifest(**kw, lane="main"), sort_keys=True) == json.dumps(plain, sort_keys=True)
    spot = m.build_manifest(**kw, lane="spotlight")
    assert spot == {**plain, "lane": "spotlight"}
    with pytest.raises(ValueError):
        m.build_manifest(**kw, lane="sideline")


def test_the_client_refuses_an_unknown_lane_before_any_call(m, monkeypatch, env):
    be = FakeBackend()
    _wire(m, monkeypatch, be)
    client = m.BackendClient("https://backend.example", "tok")
    try:
        with pytest.raises(ValueError):
            client.claim_run(datetime(2026, 9, 17).date(), "v", True, lane="sideline")
    finally:
        client.close()
    assert be.calls == []


@pytest.mark.parametrize("doc", ["main.py", "railway.toml", "README.md"])
def test_the_worker_docs_name_both_lane_settings(doc):
    """The two new worker variables are recorded where the owner reads the worker's environment (Railway does not
    read railway.toml — it is the record of what to type into the dashboard)."""
    text = (_PKG / doc).read_text(encoding="utf-8")
    assert "MARKETING_SPOTLIGHT_HOUR_ET" in text and "MARKETING_RUN_LANE" in text, doc


def test_the_worker_readme_maps_every_module_and_names_every_capability(m):
    """The README is the worker's file map, and OWNER_TASKS calls the new worker live once a run lists EVERY capability
    (final double-check of 2026-11-26: its main.py row named six of the eight and look.py, card_layouts.py and
    theme_art.py had no row). The main.py row names the claim's capabilities in the claim's order, and every module of
    the package has a row of its own."""
    text = (_PKG / "README.md").read_text(encoding="utf-8")
    rows = {match.group(1): match.group(2) for match in re.finditer(r"^\| `([^`|]+)` \| (.*) \|$", text, flags=re.M)}
    assert "main.py" in rows and "cards.py" in rows                     # anti-vacuity: the table parses
    declared = ", ".join(f"`{cap}`" for cap in m.BackendClient.WORKER_CAPABILITIES)
    # news-v26 (2026-11-28): nine — `video_v3` appended last; news-v27 (2026-12-04): ten — `build_up_bars` last;
    # 2026-12-05: eleven — `video_v4` (the entrance and the SFX); then twelve — `video_v5` (the series badge);
    # 2026-12-06: thirteen — `video_v6` (the animated Money Map); 2026-12-08: fourteen — `build_up_lists`;
    # 2026-12-10: fifteen — `safe_zone_v1` last (news-v30)
    assert len(m.BackendClient.WORKER_CAPABILITIES) == 16 and f"({declared}" in rows["main.py"]
    modules = sorted(p.name for p in _PKG.glob("*.py") if p.name != "__init__.py")
    assert {"look.py", "card_layouts.py", "theme_art.py"} <= set(modules)
    assert [name for name in modules if name not in rows] == []


# ── Phase 2: the day's script ─────────────────────────────────────────────────


class _Clock:
    """A clock that advances only when the worker sleeps, so a poll budget is testable."""

    def __init__(self):
        self.t = 1000.0
        self.slept: List[float] = []

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def _closing_patch(be: FakeBackend) -> Dict[str, Any]:
    return be.patches[-1]


def test_rest_day_is_skipped_before_any_stage_checkpoint(m, monkeypatch, env):
    be = FakeBackend(script_states=[{"status": "rest_day"}])
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert be.run["status"] == "skipped" and be.run["metadata"]["skip_reason"] == "rest_day"
    assert not [p for p in be.patches if p.get("stage")]  # a skip is not a finished stage
    assert sum(1 for _, p in be.calls if p.endswith("/script")) == 1


def test_rejected_script_skips_the_day_with_a_reason(m, monkeypatch, env):
    be = FakeBackend(script_states=[
        {"status": "generating", "source_ref": "journey:x"},
        {"status": "rejected", "source_ref": "journey:x", "reason": "content",
         "violations": ["person_named"]},
    ])
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert be.run["status"] == "skipped" and be.run["metadata"]["skip_reason"] == "content_rejected"
    assert [p.get("stage") for p in be.patches if p.get("stage")] == ["selected"]


def test_deferred_writer_ends_the_tick_failed_for_the_next_one_to_resume(m, monkeypatch, env):
    be = FakeBackend(script_states=[
        {"status": "generating"}, {"status": "deferred", "retry_after_seconds": 1800},
    ])
    _wire(m, monkeypatch, be)
    assert m.main() == 0  # a deferral is not an error of this tick
    closing = _closing_patch(be)
    assert closing["status"] == "failed" and closing["last_error"].startswith("deferred:")


def test_poll_budget_is_bounded_and_ends_deferred(m, monkeypatch, env):
    be = FakeBackend(script_states=[{"status": "generating"}])
    _wire(m, monkeypatch, be)
    clock = _Clock()
    monkeypatch.setattr(m, "time", clock)
    assert m.main() == 0
    polls = sum(1 for _, p in be.calls if p.endswith("/script"))
    assert 2 <= polls <= m.SCRIPT_POLL_BUDGET_SECONDS // m.SCRIPT_POLL_SECONDS + 2
    assert all(s == m.SCRIPT_POLL_SECONDS for s in clock.slept)
    assert _closing_patch(be)["status"] == "failed"


def test_resume_after_selected_goes_straight_to_polling(m, monkeypatch, env):
    be = FakeBackend(script_states=[{"status": "accepted", "script": FakeBackend._SCRIPT}])
    be.run["stage"] = "selected"
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert [p.get("stage") for p in be.patches if p.get("stage")] == [
        "scripted", "voiced", "rendered", "assets_ready"]
    assert be.run["status"] == "media_ready"


def test_resume_after_scripted_re_derives_the_script_once_and_voices_it(m, monkeypatch, env):
    """A resume past `scripted` skips the stage that filled ctx["script"]: `run_pipeline`
    re-derives it with ONE idempotent kick (never a poll) before the voice stage runs."""
    be = FakeBackend(script_states=[{"status": "accepted", "script": FakeBackend._SCRIPT}])
    be.run["stage"] = "scripted"
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert sum(p.endswith("/script") for _, p in be.calls) == 1
    assert [p.get("stage") for p in be.patches if p.get("stage")] == ["voiced", "rendered", "assets_ready"]
    assert be.run["status"] == "media_ready"


def test_resume_after_voiced_renders_and_posts_without_voicing_again(m, monkeypatch, env):
    """Past `voiced`, the script is re-derived with ONE kick (the render and the posts need it);
    the narration is never synthesised again."""
    be = FakeBackend(script_states=[{"status": "accepted", "script": FakeBackend._SCRIPT}])
    be.run["stage"] = "voiced"
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert sum(p.endswith("/script") for _, p in be.calls) == 1
    assert not [b for b in be.registered if b["kind"] == "audio"]
    assert [p.get("stage") for p in be.patches if p.get("stage")] == ["rendered", "assets_ready"]
    assert be.run["status"] == "media_ready"


def test_resume_after_assets_ready_only_closes(m, monkeypatch, env):
    be = FakeBackend()
    be.run["stage"] = "assets_ready"
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert not any(p.endswith(("/script", "/posts")) for _, p in be.calls)
    assert be.run["status"] == "media_ready"


def test_unexpected_script_status_fails_the_run_loudly(m, monkeypatch, env):
    be = FakeBackend(script_states=[{"status": "selected"}, {"status": "banana"}])
    _wire(m, monkeypatch, be)
    assert m.main() == 1
    assert _closing_patch(be)["status"] == "failed"


# ── a `rejected` day carries WHY (contract: the kick's `reason`) ───────────────


@pytest.mark.parametrize("reason, skip_reason", [
    ("content", "content_rejected"),
    ("writer_unavailable", "writer_unavailable"),
    ("empty_pool", "empty_pool"),
    ("source_ineligible", "source_ineligible"),
    ("nothing_qualified", "nothing_qualified"),      # a spotlight day with no record (migration 210)
])
@pytest.mark.parametrize("after_polling", [False, True])
def test_the_rejection_reason_becomes_the_skip_reason(m, monkeypatch, env, caplog, reason,
                                                       skip_reason, after_polling):
    """A writer outage exhausts the generation cap too; recording that as `content_rejected`
    pointed an operator at the prompts instead of the key or the model."""
    import logging as _logging

    rejected = {"status": "rejected", "source_ref": "money_moves:x", "reason": reason, "violations": []}
    states = [{"status": "generating", "source_ref": "money_moves:x"}, rejected] if after_polling else [rejected]
    be = FakeBackend(script_states=states)
    _wire(m, monkeypatch, be)
    with caplog.at_level(_logging.INFO, logger="marketing_worker"):
        assert m.main() == 0
    assert be.run["status"] == "skipped" and be.run["metadata"]["skip_reason"] == skip_reason
    assert [p.get("stage") for p in be.patches if p.get("stage")] == (["selected"] if after_polling else [])
    recs = [r for r in caplog.records if "REJECTED" in r.getMessage()]
    assert len(recs) == 1 and f"skip_reason={skip_reason}" in recs[0].getMessage()
    # an operator's problem at ERROR; a spotlight day the calendar found nothing for at INFO (routine — the digest
    # reports it); every other content verdict at WARNING
    expected = (_logging.ERROR if reason in ("writer_unavailable", "empty_pool")
                else _logging.INFO if reason == "nothing_qualified" else _logging.WARNING)
    assert recs[0].levelno == expected
    assert not any("rejection reason" in r.getMessage() for r in caplog.records)


def test_the_worker_maps_exactly_the_server_rejection_reasons(m):
    """Duplicated on purpose (the worker imports nothing from app.*), like RUN_STAGES: a reason
    the server adds must get a skip_reason here, or it is recorded as `content_rejected`."""
    from app.schemas.marketing import SCRIPT_REJECT_REASONS

    assert set(m.REJECTION_SKIP_REASONS) == set(SCRIPT_REJECT_REASONS)
    assert m.REJECTION_SKIP_REASONS["content"] == m.DEFAULT_REJECTION_SKIP_REASON


@pytest.mark.parametrize("reason, skip_reason", [
    ("content", "content_rejected"), ("writer_unavailable", "writer_unavailable"),
    ("empty_pool", "empty_pool"), ("source_ineligible", "source_ineligible"),
    ("nothing_qualified", "nothing_qualified"),
])
def test_the_reason_survives_the_real_wire_schema(m, monkeypatch, env, reason, skip_reason):
    """The endpoint answers `ScriptKickResponse.model_validate(state)` under a response_model,
    and pydantic DROPS an undeclared key — so a server that computes `reason` but whose schema
    does not declare it would label every outage `content_rejected` again, silently."""
    from app.schemas.marketing import ScriptKickResponse

    body = ScriptKickResponse.model_validate(
        {"status": "rejected", "source_ref": "money_moves:x", "reason": reason, "violations": []}
    ).model_dump(mode="json")
    be = FakeBackend(script_states=[body])
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert be.run["metadata"]["skip_reason"] == skip_reason


_MISSING = object()


@pytest.mark.parametrize("reason", [_MISSING, None, "banana", "CONTENT", "", 7, {"x": 1}, ["content"],
                                    "x" * 5000])
def test_a_missing_or_unknown_rejection_reason_is_content_rejected_and_warned(m, monkeypatch, env,
                                                                              caplog, reason):
    """Backward compatible with a web service that sends no `reason`, never silent about it —
    and a server string is never written to the ledger verbatim."""
    import logging as _logging

    rejected = {"status": "rejected", "source_ref": "journey:x", "violations": ["person_named"]}
    if reason is not _MISSING:
        rejected["reason"] = reason
    be = FakeBackend(script_states=[rejected])
    _wire(m, monkeypatch, be)
    with caplog.at_level(_logging.INFO, logger="marketing_worker"):
        assert m.main() == 0
    assert be.run["status"] == "skipped" and be.run["metadata"]["skip_reason"] == "content_rejected"
    (warn,) = [r for r in caplog.records if "rejection reason" in r.getMessage()]
    assert warn.levelno == _logging.WARNING
    shown = None if reason is _MISSING else reason
    assert repr(shown)[:60] in warn.getMessage() and len(warn.getMessage()) < 400


# ── a resumed run re-derives what the stages it skipped produced ──────────────


def _with_a_later_stage(m, monkeypatch) -> List[Any]:
    """Append the Phase-3 `voiced` stage the way it will naturally be written: reading the
    script the `scripted` stage produced out of ctx."""
    seen: List[Any] = []

    def stage_voice(api, run, ctx):
        seen.append(ctx["script"])

    monkeypatch.setattr(m, "MEDIA_STAGES",
                        [(name, stage_voice if name == "voiced" else fn) for name, fn in m.MEDIA_STAGES])
    return seen


@pytest.mark.parametrize("checkpoint, kicks", [("planned", 2), ("selected", 2), ("scripted", 1)])
def test_a_stage_after_scripted_gets_the_script_on_a_fresh_run_and_on_every_resume(
        m, monkeypatch, env, checkpoint, kicks):
    """`ctx` is per-process and a resume SKIPS the stage that filled it: without re-deriving,
    a resume from `scripted` KeyErrors in voice on every re-claim until the attempts run out,
    with an accepted script sitting on the server."""
    seen = _with_a_later_stage(m, monkeypatch)
    be = FakeBackend()
    be.run["stage"] = checkpoint
    if checkpoint == "scripted":  # the kick is idempotent: an ACCEPTED row returns its script
        be.script_states = [{"status": "accepted", "script": FakeBackend._SCRIPT}]
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert seen == [FakeBackend._SCRIPT]
    assert sum(p.endswith("/script") for _, p in be.calls) == kicks
    assert "voiced" in [p.get("stage") for p in be.patches if p.get("stage")]
    assert be.run["status"] == "media_ready"


@pytest.mark.parametrize("state", [
    {"status": "generating"},
    {"status": "deferred", "retry_after_seconds": 60},
    {"status": "rejected", "reason": "content"},
    {"status": "rest_day"},
    {"status": "accepted"},
    {"status": "accepted", "script": {}},
])
def test_past_the_checkpoint_anything_but_an_accepted_script_fails_loudly(m, monkeypatch, env, state):
    """After `scripted` the script is accepted and immutable: another answer is an
    inconsistency. Fail the tick — never re-enter the poll loop, never close the day skipped."""
    seen = _with_a_later_stage(m, monkeypatch)
    be = FakeBackend(script_states=[state])
    be.run["stage"] = "scripted"
    _wire(m, monkeypatch, be)
    assert m.main() == 1
    assert seen == []
    assert sum(p.endswith("/script") for _, p in be.calls) == 1  # no polling
    closing = _closing_patch(be)
    assert closing["status"] == "failed" and "past the `scripted` checkpoint" in closing["last_error"]
    assert "skip_reason" not in be.run["metadata"]


# ── the preflight manifest is content-addressed ───────────────────────────────


def test_a_reclaimed_run_reuses_its_manifest_instead_of_minting_a_new_object(m, monkeypatch, env):
    """Two ticks of one day (the first deferred, the second re-claimed) must register ONE
    manifest path and PUT it ONCE — the public bucket is immutable and never pruned."""
    monkeypatch.setattr(m, "datetime", type("DT", (_TickingDT,), {"calls": 0}))
    be = FakeBackend(script_states=[{"status": "generating"}, {"status": "deferred", "retry_after_seconds": 1}])
    _wire(m, monkeypatch, be)
    assert m.main() == 0 and be.run["status"] == "failed"
    be.run["status"] = "in_progress"  # the next hourly tick re-claims it
    be.script_states = [{"status": "accepted", "script": FakeBackend._SCRIPT}]
    assert m.main() == 0

    manifests = [b for b in be.registered if b["kind"] == "manifest"]
    assert len(manifests) == 2 and manifests[0]["sha256"] == manifests[1]["sha256"]
    manifest_assets = [a for a in be.assets.values() if a["kind"] == "manifest"]
    assert len(manifest_assets) == 1
    assert sum("/manifest-" in p for p in be.uploaded) == 1
    manifest_completes = [p for _, p in be.calls if p.endswith("/complete")
                          and p.rsplit("/", 2)[-2] == manifest_assets[0]["id"]]
    assert len(manifest_completes) == 1  # tick 2 took the "already ready" branch
    # the time is not lost — it rides in the (unhashed) asset metadata, first registration wins
    (asset,) = manifest_assets
    assert asset["status"] == "ready" and asset["metadata"]["generated_at"].startswith("2026-09-17T")
    assert manifests[0]["metadata"]["generated_at"] != manifests[1]["metadata"]["generated_at"]
    assert be.run["status"] == "media_ready"


def test_worker_deadlines_fit_inside_the_backend_stale_window(m):
    """A live tick must never look abandoned to `decide_claim` (liveness = updated_at), and one
    poll session must outlast a crashed generation's lease so the next kick can take over."""
    from app.config import Settings
    from app.services.marketing import script_service

    stale = Settings.model_fields["MARKETING_RUN_STALE_SECONDS"].default
    assert m.WORKER_DEADLINE_SECONDS < stale
    assert m.SCRIPT_POLL_BUDGET_SECONDS <= m.WORKER_DEADLINE_SECONDS
    assert m.SCRIPT_POLL_BUDGET_SECONDS > script_service.LEASE_SECONDS
    assert m.SCRIPT_POLL_SECONDS < script_service.LEASE_SECONDS


def _stale_default() -> int:
    from app.config import Settings

    return Settings.model_fields["MARKETING_RUN_STALE_SECONDS"].default


def test_every_media_stage_fits_its_worst_case_inside_the_start_margin(m):
    """A stage starts only with STAGE_START_MARGIN_SECONDS of the tick left, so its WORST CASE must
    fit in it — or a started stage runs past WORKER_DEADLINE_SECONDS. The voice stage's did not
    (2×480 s synthesis + a 120 s encode against a 600 s margin) until both attempts shared one
    budget (review 2026-09-29)."""
    from marketing import render, voice

    call = m.BACKEND_CALL_WORST_SECONDS
    assert call == m._HTTP_ATTEMPTS * m.BACKEND_TIMEOUT_SECONDS + 2 + 4 + 6
    # Per stage: its own work, its backend calls (each can take the full retry chain), one
    # heartbeat that blocks as long, and the checkpoint PATCH after it — starting at the LATEST
    # moment the stage may start — must end inside the stale window (review 2026-09-29: the old
    # pin counted neither the calls nor the heartbeat, and promised the 30-min deadline).
    worst = {
        # list, register, complete + (2026-12-06, the animated Money Map) the ladder's attempt marker PATCH before it
        # and its done marker PATCH after it (voice.RUN_META_MM_ANIM_VOICE_TRY / _DONE)
        "voiced": voice.worst_case_seconds(m.UPLOAD_TIMEOUT_SECONDS) + 5 * call,
        # list + (register, complete) for the video AND the post image (drop 1) + (2026-12-06) the animation's attempt
        # marker PATCH before it and its drawn marker PATCH after it (render.RUN_META_MM_ANIM_RENDER_TRY / _DRAWN)
        "rendered": render.worst_case_seconds(m.UPLOAD_TIMEOUT_SECONDS) + 7 * call,
        "assets_ready": 2 * call,                                                 # read-back, create_posts
        "selected": call,
        # stage_script polls until min(start + SCRIPT_POLL_BUDGET, t0 + DEADLINE - 60), so at the
        # latest start its polling is bounded by its margin, plus the last kick in flight.
        "scripted": min(m.SCRIPT_POLL_BUDGET_SECONDS, m.STAGE_START_MARGINS["scripted"] - 60) + call,
    }
    assert set(worst) == set(m.STAGE_START_MARGINS) == {name for name, _fn in m.MEDIA_STAGES}
    stale = _stale_default()
    for name, work in worst.items():
        latest_start = m.WORKER_DEADLINE_SECONDS - m.STAGE_START_MARGINS[name]
        end = latest_start + work + call + call        # + one stuck heartbeat + the checkpoint
        assert end < stale, (name, end, stale)
    # The media stages still keep the full margin their own work needs.
    assert voice.worst_case_seconds(m.UPLOAD_TIMEOUT_SECONDS) <= m.STAGE_START_MARGINS["voiced"]
    assert render.worst_case_seconds(m.UPLOAD_TIMEOUT_SECONDS) <= m.STAGE_START_MARGINS["rendered"]


def test_a_one_call_stage_is_not_deferred_by_the_media_stages_margin(m, monkeypatch, env):
    """19 minutes into the tick the posts stage (one read-back, one create_posts) still runs: gating
    it on the media stages' 12 minutes closed a finished day `failed` for a one-second stage."""
    be = _video_backend()
    be.run["stage"] = "rendered"
    video = {"id": "asset-v", "run_id": "run-1", "kind": "video", "status": "ready",
             "storage_path": "2026-09-17/video-x.mp4", "sha256": "0" * 64, "content_type": "video/mp4",
             "metadata": {}}
    be.assets[video["storage_path"]] = video
    be.run["metadata"] = {"video_asset_id": "asset-v"}
    _wire(m, monkeypatch, be)
    clock = {"t": 0.0}

    class Late(_FastTime):
        @staticmethod
        def monotonic():
            clock["t"] += 19 * 60 / 4                      # every reading moves ~5 min on
            return clock["t"]

    monkeypatch.setattr(m, "time", Late())
    assert m.main() == 0
    assert be.run["status"] == "media_ready" and len(be.posts_bodies) == 1
    assert m.stage_start_margin("assets_ready", {}) < m.STAGE_START_MARGIN_SECONDS
    assert m.stage_start_margin("rendered", {"script": {"outlets": ["x"]}}) == m.QUICK_STAGE_MARGIN_SECONDS
    assert m.stage_start_margin("rendered", {"script": {"outlets": ["tiktok"]}}) == m.STAGE_START_MARGIN_SECONDS



# ── the caller-claim header and the stage deadline (rules marketing.md §2) ─────


def test_every_call_after_the_claim_presents_it(m, monkeypatch, env):
    be = FakeBackend()
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    nonce = be.claim_bodies[0]["claim_nonce"]
    assert len(nonce) == 32 and all(c in "0123456789abcdef" for c in nonce)
    assert be.claim_headers and set(be.claim_headers) == {f"1.{nonce}"}
    # …and the claim itself carried none (it is how one is obtained).
    assert len(be.claim_headers) == len([c for c in be.calls
                                         if c[0] != "PUT" and not c[1].endswith("/runs/claim")])


def test_a_zombie_refused_by_the_claim_fence_exits_zero_without_a_failure_write(m, monkeypatch, env):
    """The server fences every write on the caller's claim; a 409 MARKETING_RUN_NOT_HELD means
    another tick holds the run now. Nothing is ours to record — no failure PATCH."""
    be = FakeBackend(script_http_status=409, script_error_code="MARKETING_RUN_NOT_HELD")
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert not [p for p in be.patches if p.get("status") == "failed"]


def test_a_stage_never_starts_too_late_in_the_tick(m, monkeypatch, env):
    """A stage may start only with STAGE_START_MARGIN_SECONDS of the tick left, so no stage can
    outlive MARKETING_RUN_STALE_SECONDS and meet a re-claimer mid-write."""
    be = FakeBackend()
    _wire(m, monkeypatch, be)
    clock = {"t": 1000.0}

    class LateTime(_FastTime):
        @staticmethod
        def monotonic():
            clock["t"] += m.WORKER_DEADLINE_SECONDS  # every reading is far past the budget
            return clock["t"]

    monkeypatch.setattr(m, "time", LateTime())
    assert m.main() == 0
    assert not [p for p in be.patches if p.get("stage")], "a stage started past the deadline"
    assert any(p.get("status") == "failed" and "too late to start" in (p.get("last_error") or "")
               for p in be.patches)
    assert m.STAGE_START_MARGIN_SECONDS < m.WORKER_DEADLINE_SECONDS



def test_the_voice_readiness_check_names_every_missing_piece(m, monkeypatch, tmp_path):
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    out = m.voice_readiness(str(tmp_path / "nofonts"))
    assert out["ready"] is False
    assert any("Kokoro weights" in p for p in out["problems"])
    assert any("Inter-Bold.ttf" in p for p in out["problems"])
    snap = tmp_path / "hf" / "hub" / "models--hexgrad--Kokoro-82M" / "snapshots" / "abc123" / "voices"
    snap.mkdir(parents=True)
    fonts = _PKG / "assets" / "fonts"
    out = m.voice_readiness(str(fonts))
    assert any("af_heart" in p and "not baked" in p for p in out["problems"])   # no voice file yet
    (snap / "af_heart.pt").write_bytes(b"x")
    out = m.voice_readiness(str(fonts))
    assert not any("Kokoro weights" in p or "Inter-Bold" in p or "not baked" in p for p in out["problems"])
    monkeypatch.setenv("MARKETING_TTS_VOICE", "am_michael")       # configured but never baked
    out = m.voice_readiness(str(fonts))
    assert any("am_michael" in p for p in out["problems"])



# ── Phase 4: the render and the posts (2026-09-29) ────────────────────────────


_VIDEO_SCRIPT = {
    "hook": "Meet your moody business partner.",
    "video_script": ["Every day he names a price.", "His price follows his mood."],
    "cards": [{"title": "The partner", "body": "He names a price every day."},
              {"title": "The lesson", "body": "His mood is not the business."}],
    "carousel_slides": [],
    "disclaimer_card": "Educational, impersonal information — not investment advice. Caydex · Sep 17, 2026",
    "outlets": ["tiktok", "x"],
}


def _video_backend(**kw) -> FakeBackend:
    return FakeBackend(script_states=[{"status": "accepted", "source_ref": "journey:mr_market",
                                       "template_id": "case_story", "script": _VIDEO_SCRIPT}], **kw)


def test_a_video_day_renders_registers_what_it_drew_and_records_the_posts(m, monkeypatch, env):
    be = _video_backend()
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    audio = next(a for a in be.assets.values() if a["kind"] == "audio")
    md = video["metadata"]
    # Every string the cards drew — the script's own card text, its disclaimer card, the end card —
    # and the narration its captions burn (the server checks both, run_service._check_onscreen_text).
    for text in ("The partner", "He names a price every day.", "The lesson",
                 "His mood is not the business.", _VIDEO_SCRIPT["disclaimer_card"], "caydexinvest.com"):
        assert text in md["onscreen_text"], text
    assert "Meet your moody business partner." not in md["onscreen_text"]  # the hook is caption-only
    assert md["voice_asset_id"] == audio["id"] and len(md["render_key"]) == 64
    assert md["template_id"] == "case_story"
    assert video["status"] == "ready" and any("/video-" in p for p in be.uploaded)
    rendered = next(p for p in be.patches if p.get("stage") == "rendered")
    assert rendered["metadata"] == {"video_asset_id": video["id"]}      # pointer in the SAME PATCH
    assert be.posts_bodies == [{"posts": [
        {"platform": "tiktok", "format": "video", "asset_ids": [video["id"]]},
        {"platform": "x", "format": "text"}]}]
    assert be.run["status"] == "media_ready"
    # the registered duration is narration + the disclaimer card (never cut by -shortest)
    from marketing import voice as vc

    reg = next(b for b in be.registered if b["kind"] == "video")
    assert reg["duration_seconds"] == round(audio["duration_seconds"] + vc.DISCLAIMER_CARD_SECONDS, 3)


def test_a_matching_ready_video_is_reused_without_rendering_again(m, monkeypatch, env):
    be = _video_backend()
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    from marketing import render as rd

    calls = []
    monkeypatch.setattr(rd, "produce_video", lambda **k: calls.append(k) or (_ for _ in ()).throw(AssertionError))
    # the next day's tick re-claims the SAME run after a lost close (resume from `voiced`)
    be.run.update({"status": "in_progress", "stage": "voiced"})
    be.run["metadata"].pop("video_asset_id")
    be.script_states = [{"status": "accepted", "script": _VIDEO_SCRIPT}]
    assert m.main() == 0
    assert calls == [] and len([a for a in be.assets.values() if a["kind"] == "video"]) == 1
    assert be.run["status"] == "media_ready"


def test_narration_bytes_that_do_not_match_their_row_fail_the_run(m, monkeypatch, env):
    from marketing import render as rd

    be = _video_backend()
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "download", lambda url, **k: b"someone else's audio")
    assert m.main() == 1
    closing = _closing_patch(be)
    assert closing["status"] == "failed" and "sha256" in closing["last_error"]
    assert not [a for a in be.assets.values() if a["kind"] == "video"] and be.posts_bodies == []


def test_a_glyph_the_font_cannot_draw_skips_the_day_instead_of_burning_attempts(m, monkeypatch, env):
    script = dict(_VIDEO_SCRIPT, cards=[{"title": "Growth 🚀", "body": "Plain body."}])
    be = FakeBackend(script_states=[{"status": "accepted", "script": script}])
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert be.run["status"] == "skipped" and be.run["metadata"]["skip_reason"] == "unrenderable_text"
    assert be.posts_bodies == []


def test_a_card_that_cannot_fit_skips_the_day(m, monkeypatch, env):
    from marketing import cards
    from marketing import render as rd

    def overflow(**_k):
        raise cards.CardOverflow("one word wider than the zone")

    be = _video_backend()
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "produce_video", overflow)
    assert m.main() == 0
    assert be.run["status"] == "skipped" and be.run["metadata"]["skip_reason"] == "unrenderable_text"


def test_a_script_the_judge_did_not_enforce_skips_the_day_at_the_posts(m, monkeypatch, env):
    be = FakeBackend(posts_status=409, posts_error_code="MARKETING_JUDGE_NOT_ENFORCED")
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert be.run["status"] == "skipped" and be.run["metadata"]["skip_reason"] == "judge_not_enforced"


def test_any_other_posts_refusal_fails_the_run(m, monkeypatch, env):
    be = FakeBackend(posts_status=422, posts_error_code="MARKETING_REQUEST_INVALID")
    _wire(m, monkeypatch, be)
    assert m.main() == 1
    assert _closing_patch(be)["status"] == "failed"


def test_a_video_outlet_without_a_verified_video_fails_loudly(m, monkeypatch, env):
    """A resume past `rendered` whose video pointer does not verify must never post the video
    outlets without their video (or silently drop them)."""
    be = _video_backend()
    be.run["stage"] = "rendered"
    _wire(m, monkeypatch, be)
    assert m.main() == 1
    assert "no verified video" in _closing_patch(be)["last_error"] and be.posts_bodies == []


def test_the_post_format_map_is_one_the_server_records_for_every_composed_outlet():
    from app.api.error_response import ErrorCode
    from app.schemas.marketing import POST_FORMATS_BY_PLATFORM
    from app.services.marketing import post_copy
    from marketing import render as rd

    assert set(rd.POST_FORMAT) == set(post_copy.PLATFORMS) == set(POST_FORMATS_BY_PLATFORM)
    for platform, fmt in rd.POST_FORMAT.items():
        assert fmt in POST_FORMATS_BY_PLATFORM[platform], (platform, fmt)
    # Until news-v25 the caption disclaimer said "narration" exactly on the video outlets; since news-v26 (owner
    # 2026-11-28: one sentence and the date on every caption) every outlet's is the same, and a narrated video's AI
    # disclosure is its platform flag (`made_with_ai`, True on every video post).
    from datetime import date

    field = {"youtube": "youtube_description"}
    for platform, fmt in rd.POST_FORMAT.items():
        text = post_copy.disclaimer_for(field.get(platform, platform), date(2026, 9, 17)) or ""
        assert text == post_copy.disclaimer_text(date(2026, 9, 17)), platform
        if fmt == "video":
            assert post_copy.made_with_ai("ai", fmt) and post_copy.made_with_ai("template", fmt), platform
    assert rd.JUDGE_NOT_ENFORCED == ErrorCode.MARKETING_JUDGE_NOT_ENFORCED.value


def test_post_specs_edges():
    from marketing import render as rd

    assert rd.post_specs([], None) == []
    assert rd.post_specs(["x", "pinterest"], None) == [{"platform": "x", "format": "text"}]
    with pytest.raises(rd.RenderInputError):
        rd.post_specs(["tiktok"], None)
    assert rd.post_specs(["tiktok", "tiktok"], "v")[0] == {"platform": "tiktok", "format": "video", "asset_ids": ["v"]}


# ── drop 1 (2026-10-09): the post image and the run's frozen formats (contract C5) ─────────────


_IMAGE_POST = {"title": "Mr. Market's mood is not the business",
               "paragraphs": ["Every day he names a price for your share of the business.",
                              "His price follows his mood, not the business itself."]}


def _footer() -> str:
    from datetime import date

    from app.services.marketing import post_copy

    return post_copy.image_footer(date(2026, 9, 17))


def _server_script(platforms, *, image_posts=True, x_images=False, image_post=_IMAGE_POST) -> Dict[str, Any]:
    """The worker script EXACTLY as the server builds it: the writer's package frozen at write time
    (script_service.freeze_post_formats) and cut down for the worker (script_service.worker_script),
    validated against the wire schema the endpoint answers with."""
    from datetime import date

    from app.schemas.marketing import WorkerScript
    from app.services.marketing import script_service

    package = {k: v for k, v in _VIDEO_SCRIPT.items() if k != "outlets"}
    package["posts"] = {p: {"caption": f"server {p} copy"} for p in platforms}
    package["image_post"] = image_post
    output = script_service.freeze_post_formats(package, date(2026, 9, 17), image_posts=image_posts,
                                                x_images=x_images, run_id="run-1")
    return WorkerScript.model_validate(script_service.worker_script(output)).model_dump()


def _accepted(script: Dict[str, Any]) -> FakeBackend:
    return FakeBackend(script_states=[{"status": "accepted", "source_ref": "journey:mr_market",
                                       "template_id": "case_story", "script": script}])


def _image_script(**over) -> Dict[str, Any]:
    s = dict(_VIDEO_SCRIPT, outlets=["bluesky", "facebook", "tiktok", "x"],
             post_formats={"bluesky": "image", "facebook": "text", "tiktok": "video", "x": "image"},
             image_post=_IMAGE_POST, image_footer=_footer())
    s.update(over)
    return s


def _cards(be: FakeBackend) -> List[Dict[str, Any]]:
    return [a for a in be.assets.values() if a["kind"] == "card"]


def test_an_image_and_video_day_records_each_outlet_in_its_frozen_format(m, monkeypatch, env):
    pytest.importorskip("PIL")
    from app.schemas.marketing import AssetRegisterRequest, normalize_image_post
    from marketing import cards

    script = _server_script(["bluesky", "facebook", "instagram", "linkedin", "threads", "tiktok", "x", "youtube"])
    assert script["post_formats"] == {"bluesky": "image", "facebook": "image", "instagram": "video",
                                      "linkedin": "image", "threads": "image", "tiktok": "video",
                                      "x": "text", "youtube": "video"}       # X images off by default
    be = _accepted(script)
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    (card,) = _cards(be)
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    md = card["metadata"]
    footer = script["image_footer"]
    assert md["onscreen_text"] == [_IMAGE_POST["title"], *_IMAGE_POST["paragraphs"], footer, cards.LESSON_KICKER,
                                   cards.BRAND_ROW_WORD]                    # news-v23: + the brand row
    assert md["image_role"] == cards.IMAGE_ROLE_POST == "post_image" and len(md["render_key"]) == 64
    assert md["card_version"] == cards.CARD_RENDER_VERSION and md["template_id"] == "case_story"
    assert card["content_type"] == "image/jpeg" and card["status"] == "ready"
    # What went over the wire passes the server's own request schema and its allow-list.
    reg = next(b for b in be.registered if b["kind"] == "card")
    AssetRegisterRequest.model_validate(reg)
    assert reg["ext"] == "jpg" and 0 < reg["bytes"] <= cards.POST_IMAGE_MAX_BYTES
    stored = normalize_image_post(_IMAGE_POST)
    assert (set(md["onscreen_text"]) <= {stored["title"], *stored["paragraphs"], footer, cards.LESSON_KICKER,
                                         cards.BRAND_ROW_WORD}       # news-v23: the server's LESSON_BRAND_TEXT
            and footer in md["onscreen_text"])
    (body,) = [b for p, b in be.uploaded.items() if "/card-" in p]
    assert b"Content-Type: image/jpeg" in body and b"\xff\xd8\xff" in body       # a real JPEG went up
    # The image is registered BEFORE the video, and both pointers ride in the ONE checkpoint PATCH.
    kinds = [b["kind"] for b in be.registered]
    assert kinds.index("card") < kinds.index("video")
    rendered = next(p for p in be.patches if p.get("stage") == "rendered")
    assert rendered["metadata"] == {"image_asset_id": card["id"], "video_asset_id": video["id"]}
    ((posts,),) = [list(b.values()) for b in be.posts_bodies]
    by_platform = {p["platform"]: p for p in posts}
    assert {p: s["format"] for p, s in by_platform.items()} == script["post_formats"]
    for p, spec in by_platform.items():
        assert spec.get("asset_ids") == {"image": [card["id"]], "video": [video["id"]]}.get(spec["format"]), p
    assert be.run["status"] == "media_ready"


def test_an_image_only_day_draws_the_image_and_never_narrates(m, monkeypatch, env):
    pytest.importorskip("PIL")
    from marketing import voice as vc

    def never(lines, **k):
        raise AssertionError("an image-only day must never be narrated")

    script = _server_script(["bluesky", "x"], x_images=True)
    assert script["post_formats"] == {"bluesky": "image", "x": "image"}
    be = _accepted(script)
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(vc, "run_child", never)
    assert m.main() == 0
    (card,) = _cards(be)
    assert not [a for a in be.assets.values() if a["kind"] in ("audio", "video")]
    voiced = next(p for p in be.patches if p.get("stage") == "voiced")
    rendered = next(p for p in be.patches if p.get("stage") == "rendered")
    assert "metadata" not in voiced and rendered["metadata"] == {"image_asset_id": card["id"]}
    assert be.posts_bodies == [{"posts": [{"platform": "bluesky", "format": "image", "asset_ids": [card["id"]]},
                                          {"platform": "x", "format": "image", "asset_ids": [card["id"]]}]}]
    # The render is a real stage on such a day (render + upload): it keeps the full start margin,
    # while the voice stage, with nothing to narrate, takes the quick one.
    assert m.stage_start_margin("rendered", {"script": script}) == m.STAGE_START_MARGIN_SECONDS
    assert m.stage_start_margin("voiced", {"script": script}) == m.QUICK_STAGE_MARGIN_SECONDS


def test_image_switches_off_records_text_posts_and_draws_no_image(m, monkeypatch, env):
    script = _server_script(["bluesky", "tiktok", "x"], image_posts=False)
    assert script["post_formats"] == {"bluesky": "text", "tiktok": "video", "x": "text"}
    # The server still hands over the stored image_post (no footer): the FORMATS decide, never its
    # mere presence — an image nobody posts would be an unchecked public object.
    assert script["image_post"] == _IMAGE_POST and script["image_footer"] is None
    be = _accepted(script)
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert _cards(be) == []
    rendered = next(p for p in be.patches if p.get("stage") == "rendered")
    assert set(rendered["metadata"]) == {"video_asset_id"}
    assert [(p["platform"], p["format"]) for p in be.posts_bodies[0]["posts"]] == [
        ("bluesky", "text"), ("tiktok", "video"), ("x", "text")]


def test_a_matching_ready_post_image_is_reused_without_drawing_again(m, monkeypatch, env):
    pytest.importorskip("PIL")
    from marketing import cards
    from marketing import render as rd

    be = _accepted(_image_script())
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    (card,) = _cards(be)

    def boom(*a, **k):
        raise AssertionError("a reused render must not be drawn again")

    monkeypatch.setattr(cards, "render_image", boom)
    monkeypatch.setattr(rd, "produce_video", boom)
    # a later tick re-claims the SAME run after a lost close (resume from `voiced`)
    be.run.update({"status": "in_progress", "stage": "voiced"})
    for key in ("image_asset_id", "video_asset_id"):
        be.run["metadata"].pop(key)
    n_registered = len(be.registered)
    assert m.main() == 0
    assert _cards(be) == [card] and be.run["metadata"]["image_asset_id"] == card["id"]
    assert not [b for b in be.registered[n_registered:] if b["kind"] in ("card", "video")]
    assert be.run["status"] == "media_ready"


@pytest.mark.parametrize("over", [
    {"image_post": {"title": "Growth 🚀", "paragraphs": ["Plain one.", "Plain two."]}},
    {"cards": [{"title": "Growth 🚀", "body": "Plain body."}]},       # the VIDEO's card: no image left behind
])
def test_a_glyph_the_font_cannot_draw_skips_the_day_before_anything_is_uploaded(m, monkeypatch, env, over):
    pytest.importorskip("PIL")
    be = _accepted(_image_script(**over))
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert be.run["status"] == "skipped" and be.run["metadata"]["skip_reason"] == "unrenderable_text"
    assert not [b for b in be.registered if b["kind"] in ("card", "video")] and be.posts_bodies == []


def test_a_video_card_that_cannot_fit_leaves_no_post_image_behind(m, monkeypatch, env):
    pytest.importorskip("PIL")
    from marketing import cards
    from marketing import render as rd

    def overflow(**_k):
        raise cards.CardOverflow("one word wider than the zone")

    be = _accepted(_image_script())
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "produce_video", overflow)
    assert m.main() == 0
    assert be.run["metadata"]["skip_reason"] == "unrenderable_text"
    assert _cards(be) == [] and be.posts_bodies == []


def test_image_text_that_cannot_fit_whole_skips_the_day(m, monkeypatch, env):
    pytest.importorskip("PIL")
    long = " ".join(["Diversification"] * 37)[:600]
    be = _accepted(_image_script(image_post={"title": "t", "paragraphs": [long] * 4}))
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    assert be.run["metadata"]["skip_reason"] == "unrenderable_text"
    assert not [b for b in be.registered if b["kind"] in ("card", "video")]


def test_an_image_over_the_cap_at_every_quality_skips_the_day_and_is_never_sent(m, monkeypatch, env):
    pytest.importorskip("PIL")
    from marketing import cards

    be = _accepted(_image_script())
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(cards, "POST_IMAGE_MAX_BYTES", 1000)
    assert m.main() == 0
    assert be.run["status"] == "skipped" and be.run["metadata"]["skip_reason"] == "image_too_large"
    assert not [b for b in be.registered if b["kind"] in ("card", "video")]


def test_the_byte_assert_refuses_an_oversize_image_even_if_the_ladder_let_it_through(m, monkeypatch, env):
    pytest.importorskip("PIL")
    from marketing import cards

    real = cards.render_image

    def lying(*a, **k):
        out = real(*a, **k)
        return cards.RenderedImage(data=out.data + b"\0" * cards.POST_IMAGE_MAX_BYTES, quality=out.quality,
                                   layout=out.layout)

    be = _accepted(_image_script())
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(cards, "render_image", lying)
    assert m.main() == 1
    assert "over" in _closing_patch(be)["last_error"] and _cards(be) == []


@pytest.mark.parametrize("over, needle", [
    ({"image_post": None}, "no image_post"),
    ({"image_footer": None}, "image_footer"),
    ({"image_post": {"title": "t", "paragraphs": ["only one"]}}, "paragraphs"),
    ({"post_formats": {"x": "carousel"}}, "post_formats"),
    ({"post_formats": ["x", "image"]}, "post_formats"),
])
def test_an_image_contract_breach_fails_the_run_loudly(m, monkeypatch, env, over, needle):
    be = _accepted(_image_script(**over))
    _wire(m, monkeypatch, be)
    assert m.main() == 1
    closing = _closing_patch(be)
    assert closing["status"] == "failed" and needle in closing["last_error"], closing
    assert be.posts_bodies == []


def test_a_resume_past_rendered_without_a_verified_post_image_fails_loudly(m, monkeypatch, env):
    """Never post an image outlet without its image (or silently as text)."""
    be = _accepted(_image_script(post_formats={"bluesky": "image", "facebook": "text", "tiktok": "text",
                                               "x": "text"}))
    be.run["stage"] = "rendered"
    be.run["metadata"] = {"image_asset_id": "asset-not-there"}
    _wire(m, monkeypatch, be)
    assert m.main() == 1
    assert "no verified post image" in _closing_patch(be)["last_error"] and be.posts_bodies == []


def test_frozen_and_outlet_formats():
    from marketing import render as rd

    old = {"outlets": ["tiktok", "x", "pinterest"]}
    assert rd.frozen_formats(old) is None and rd.frozen_formats({"post_formats": None}) is None
    assert rd.outlet_formats(old) == {"tiktok": "video", "x": "text"}           # POST_FORMAT fallback
    assert rd.video_needed(old) and not rd.image_needed(old)
    new = {"outlets": ["x", "bluesky", "tiktok"], "post_formats": {"x": "image", "bluesky": "text"}}
    assert rd.outlet_formats(new) == {"x": "image", "bluesky": "text"}         # the frozen map wins
    assert rd.image_needed(new) and not rd.video_needed(new)
    assert rd.frozen_formats(new) == new["post_formats"] and rd.frozen_formats(new) is not new["post_formats"]
    assert rd.outlet_formats({"outlets": None}) == {} and rd.outlet_formats({}) == {}
    for bad in ("image", ["x"], {"x": "carousel"}, {"x": None}, {"x": 1}, {3: "text"}):
        with pytest.raises(rd.RenderInputError):
            rd.frozen_formats({"post_formats": bad})
        with pytest.raises(rd.RenderInputError):
            rd.outlet_formats({"outlets": ["x"], "post_formats": bad})


def test_post_specs_follow_the_frozen_formats(caplog):
    from marketing import render as rd

    formats = {"bluesky": "image", "facebook": "text", "tiktok": "video"}
    assert rd.post_specs(["bluesky", "facebook", "tiktok"], "v", "i", formats=formats) == [
        {"platform": "bluesky", "format": "image", "asset_ids": ["i"]},
        {"platform": "facebook", "format": "text"},
        {"platform": "tiktok", "format": "video", "asset_ids": ["v"]}]
    with pytest.raises(rd.RenderInputError, match="post image"):
        rd.post_specs(["bluesky"], "v", None, formats=formats)
    with pytest.raises(rd.RenderInputError, match="video"):
        rd.post_specs(["tiktok"], None, "i", formats=formats)
    with pytest.raises(rd.RenderInputError, match="frozen format"):
        rd.post_specs(["x"], None, None, formats={"x": "carousel"})
    # An outlet with copy but no frozen format: no post, logged at ERROR (never a guess the server
    # would refuse — which would fail every other post of the day with it).
    caplog.set_level(logging.ERROR, logger="marketing.render")
    assert rd.post_specs(["x", "facebook"], None, None, formats={"facebook": "text"}) == [
        {"platform": "facebook", "format": "text"}]
    assert any("'x'" in r.getMessage() and r.levelno == logging.ERROR for r in caplog.records)
    # The image id is never used for a text or video post, nor the video id for an image post.
    assert rd.post_specs(["facebook"], "v", "i", formats=formats) == [{"platform": "facebook", "format": "text"}]


def test_the_worker_mirrors_the_servers_image_contract():
    from app.schemas import marketing as sch
    from marketing import render as rd
    from marketing import video

    assert rd.FROZEN_FORMATS == sch.FROZEN_POST_FORMATS
    assert sch.POST_MEDIA_KINDS["image"] == ("card",)
    # Every format the server can freeze for a platform is one the worker records.
    for platform, allowed in sch.POST_FORMATS_BY_PLATFORM.items():
        assert set(allowed) <= set(rd.FROZEN_FORMATS), platform
    # v3: drop 2a (template scripts); v4: Batch 2 (video features); v5: its fix round (caption figures, the
    # data card's slot, the push-in fallback); v6 (2026-11-15): the `feature` image + the per-post art, bumped once;
    # v7 (news-v23, 2026-11-19): the approved look (cards/v6), the series in the template keys; v8 (news-v26,
    # 2026-11-28): the narration fence, the 13F build-up's frames and timeline, the short end card at the store line
    assert rd.RENDER_STAGE_VERSION == "render/v13"
    from marketing import logos

    from marketing import art

    # workstream C: the per-post art's ONE download joins the stage's worst case
    assert rd.worst_case_seconds(120.0) == (video.worst_case_seconds(120.0) + rd.IMAGE_RENDER_SECONDS + 120.0
                                            + logos.LOGOS_WORST_CASE_SECONDS + art.ART_WORST_CASE_SECONDS)


def test_the_image_render_key_changes_with_every_input_that_changes_the_bytes():
    from marketing import render as rd

    base = dict(texts=["T", "P1", "P2", "F"], card_version="c1", layout_engine="raqm", max_bytes=950_000)
    k = rd.image_render_key(**base)
    assert k == rd.image_render_key(**base) and len(k) == 64
    for change in ({"texts": ["T", "P1", "P2", "F!"]}, {"texts": ["T", "P2", "P1", "F"]}, {"card_version": "c2"},
                   {"layout_engine": "basic"}, {"max_bytes": 900_000},
                   # news-v23: the series picks the figures' colours; the read-back's look draws the brand word
                   {"series": "ceo_buys"}, {"look": True}):
        assert rd.image_render_key(**{**base, **change}) != k, change
    assert rd.image_render_key(**base, series="ceo_buys") != rd.image_render_key(**base, series="thirteen_f")
    assert rd.image_render_key(**base, series=7) == k                      # a non-string series: none
    # never the video's key for the same strings
    assert k != rd.render_key(audio_sha256="a" * 64, words=[], card_texts=[base["texts"]], threads=2,
                              card_version="c1", video_version="v1", max_seconds=75.0, layout_engine="raqm")


def test_the_render_readiness_check_names_every_missing_piece(m, monkeypatch, tmp_path):
    out = m.render_readiness(str(tmp_path / "fonts"))
    assert not out["ready"]
    assert any("Inter-Bold" in p for p in out["problems"]) and any("logo" in p for p in out["problems"])
    fonts = _PKG / "assets" / "fonts"
    monkeypatch.setattr(m.shutil, "which", lambda name: None)
    out = m.render_readiness(str(fonts))
    assert "ffmpeg/ffprobe missing" in out["problems"]
    assert not any("logo" in p or "Inter" in p for p in out["problems"])   # the vendored assets exist


def _filter_names(argv: List[str]) -> set:
    """Every filter NAME in a render argv's filtergraph: chains split on ';', labels stripped, filters split
    on ',' (no expression holds one — video.push_in_filters' own contract), the name before '='."""
    graph = argv[argv.index("-filter_complex") + 1]
    names = set()
    for chain in graph.split(";"):
        body = re.sub(r"(\[[^\]]*\])+$", "", re.sub(r"^(\[[^\]]*\])+", "", chain))
        names |= {f.split("=", 1)[0] for f in body.split(",") if f}
    return names


@pytest.mark.parametrize("push_in", [False, True])
def test_the_preflight_checks_every_filter_the_render_can_use(m, push_in):
    """VR-1 (2026-10-20): RENDER_FILTERS is what the preflight asks `ffmpeg -filters` for. The push-in added
    zoompan and tpad to the render argv but not to the list, so an image whose ffmpeg lacked them still
    reported ready and lost its first push-in day inside ffmpeg. Every name the argv can carry is listed."""
    from marketing import video as vid

    segs = vid.timeline([{"w": "a", "s": 0.1, "e": 0.5, "line": 0}, {"w": "b", "s": 1.6, "e": 2.0, "line": 1},
                         {"w": "c", "s": 3.2, "e": 3.6, "line": 2}], 4, 4.0, 2.0, hook_card=True)
    argv = vid.build_argv(ffmpeg="ffmpeg", card_files=[f"c{s.card}.png" for s in segs], segments=segs,
                          audio_file="a.m4a", ass_file="c.ass", fonts_dir="fonts", out_file="o.mp4", threads=2,
                          push_in=push_in)
    names = _filter_names(argv)
    assert {"setsar", "scale", "format", "loop", "setpts", "fps", "xfade", "ass", "apad"} <= names   # not vacuous
    assert ({"zoompan", "tpad"} <= names) == push_in
    assert names <= set(m.RENDER_FILTERS), sorted(names - set(m.RENDER_FILTERS))


def test_an_ffmpeg_without_the_push_in_filters_is_not_ready(m, monkeypatch):
    """The degraded image the check exists for: `-filters` lists everything but zoompan and tpad → not ready,
    and the problem names them (the worker's preflight alarm), never a silent pass."""
    listing = "\n".join(f" ... {name:<16} V->V       filter" for name in m.RENDER_FILTERS
                        if name not in ("zoompan", "tpad"))
    monkeypatch.setattr(m.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=listing))
    out = m.render_readiness(str(_PKG / "assets" / "fonts"))
    problems = [p for p in out["problems"] if "lacks filter" in p]
    assert not out["ready"] and problems and "zoompan" in problems[0] and "tpad" in problems[0], out
    full = "\n".join(f" ... {name:<16} V->V       filter" for name in m.RENDER_FILTERS)
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=full))
    assert not any("lacks filter" in p for p in m.render_readiness(str(_PKG / "assets" / "fonts"))["problems"])


def test_an_ffmpeg_without_the_animation_filters_is_ready_and_says_so_apart(m, monkeypatch):
    """2026-12-06: the filters only the ANIMATED Money Map runs (ANIM_FILTERS) are reported in `anim_problems`, never
    in `problems` — today's render does not need them, and an animation that cannot run falls back to it."""
    fonts = str(_PKG / "assets" / "fonts")
    monkeypatch.setattr(m.shutil, "which", lambda name: f"/usr/bin/{name}")
    static_only = "\n".join(f" ... {name:<16} V->V       filter" for name in m.RENDER_FILTERS)
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=static_only))
    out = m.render_readiness(fonts)
    assert not any("lacks filter" in p for p in out["problems"])
    (anim,) = out["anim_problems"]
    assert all(f in anim for f in m.ANIM_FILTERS), anim
    full = "\n".join(f" ... {name:<16} V->V       filter" for name in (*m.RENDER_FILTERS, *m.ANIM_FILTERS))
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=full))
    assert m.render_readiness(fonts)["anim_problems"] == []


def test_the_render_threads_follow_the_override_then_the_cgroup(monkeypatch):
    from marketing import render as rd

    monkeypatch.setenv("MARKETING_RENDER_THREADS", "3")
    assert rd.render_threads() == 3
    monkeypatch.setenv("MARKETING_RENDER_THREADS", "64")
    assert rd.render_threads() == rd.RENDER_THREADS_MAX
    monkeypatch.setenv("MARKETING_RENDER_THREADS", "zero")
    assert 1 <= rd.render_threads() <= rd.RENDER_THREADS_MAX


def test_the_render_key_changes_with_every_input_that_changes_the_bytes():
    from marketing import render as rd

    base = dict(audio_sha256="a" * 64, words=[{"w": "hi", "s": 0.0, "e": 0.4, "line": 0}],
                card_texts=[["Caydex"], ["T", "B"]], threads=2, card_version="c1", video_version="v1",
                max_seconds=75.0, layout_engine="raqm")
    k = rd.render_key(**base)
    assert k == rd.render_key(**base) and len(k) == 64
    for change in ({"audio_sha256": "b" * 64}, {"threads": 3}, {"card_version": "c2"},
                   {"video_version": "v2"}, {"card_texts": [["Caydex"], ["T", "B!"]]},
                   {"words": [{"w": "hi", "s": 0.0, "e": 0.5, "line": 0}]}, {"max_seconds": 60.0},
                   {"layout_engine": "basic"},
                   # Batch 2: the frozen features (the push-in moves card 0) and the card KINDS (a hook card
                   # and a text card can draw the same string, and only the hook card hides its captions)
                   {"video_features": ["push_in"]}, {"video_features": ["hook_card"]},
                   {"card_kinds": ["brand", "text"]}, {"card_kinds": ["hook", "text"]},
                   # the fix round: which text card the data card replaced (CARDS-B2-1) — on its own
                   {"data_card_slot": 0}, {"data_card_slot": 1},
                   # news-v23: the series picks the figures' colours; the read-back's look draws its strings
                   {"series": "ceo_buys"}, {"look": True}):
        assert rd.render_key(**{**base, **change}) != k, change
    assert rd.render_key(**base, series="ceo_buys") != rd.render_key(**base, series="thirteen_f")
    assert rd.render_key(**base, data_card_slot=0) != rd.render_key(**base, data_card_slot=1)
    assert rd.render_key(**base, data_card_slot=None) == k                # no data card: today's key
    # the features are a SET (sorted), and a bare string is refused rather than read as letters
    assert (rd.render_key(**base, video_features=["push_in", "hook_card"])
            == rd.render_key(**base, video_features=("hook_card", "push_in")))
    with pytest.raises(ValueError, match="not one string"):
        rd.render_key(**base, video_features="push_in")
    for bad in (True, "1", 1.0):
        with pytest.raises(ValueError, match="data_card_slot"):
            rd.render_key(**base, data_card_slot=bad)


# ── no social secret reaches the worker (Phase 5, rules/marketing.md §2) ──────────────────────
# The media worker holds NO social secret: only the publisher (web process) calls a platform and
# only the web process runs the Telegram bot. A worker that NAMES one of those settings has been
# given (or is about to be given) a credential it must never hold.

_SOCIAL_SETTING = re.compile(r"MARKETING_(?:X|BLUESKY|UPLOAD_POST|TELEGRAM)_[A-Z0-9_]*")
#: A setting name built at run time (`f"MARKETING_{p}_TOKEN"`, `"MARKETING_" + p`) cannot be
#: checked, so it fails closed. `"MARKETING_"` on its own (a prefix test) is fine: it reads the
#: worker's own environment, which holds none of these.
_DYNAMIC_PREFIX = "MARKETING_"


def _docstring_ids(tree: ast.AST) -> set:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                out.add(id(body[0].value))
    return out


def social_setting_names(src: str) -> List[tuple]:
    """(line, name) for every social-outlet setting the CODE of one worker file names: string
    literals (f-string parts and bytes included) and identifiers (names, attributes, keywords,
    arguments, definitions, import aliases). Comments are not code — the AST drops them — and a
    docstring is prose, so the explanatory text next to a rule can neither trip nor satisfy it."""
    tree = ast.parse(src)
    docs = _docstring_ids(tree)
    found: List[tuple] = []
    for node in ast.walk(tree):
        texts: List[str] = []
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)) and id(node) not in docs:
            texts.append(node.value.decode("latin-1") if isinstance(node.value, bytes) else node.value)
        elif isinstance(node, ast.Name):
            texts.append(node.id)
        elif isinstance(node, ast.Attribute):
            texts.append(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            texts.append(node.arg)
        elif isinstance(node, ast.arg):
            texts.append(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            texts.append(node.name)
        elif isinstance(node, ast.alias):
            texts.append(node.asname or node.name)
        elif isinstance(node, ast.JoinedStr):
            head = node.values[0] if node.values else None
            if (isinstance(head, ast.Constant) and isinstance(head.value, str)
                    and head.value.endswith(_DYNAMIC_PREFIX) and len(node.values) > 1):
                found.append((node.lineno, f"{head.value}<dynamic>"))
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
            left = node.left
            if (isinstance(left, ast.Constant) and isinstance(left.value, str)
                    and (left.value.endswith(_DYNAMIC_PREFIX) or left.value.startswith(_DYNAMIC_PREFIX + "%"))):
                found.append((node.lineno, f"{left.value}<dynamic>"))
        for text in texts:
            found.extend((getattr(node, "lineno", 0), m.group(0)) for m in _SOCIAL_SETTING.finditer(text))
    return found


def _non_comment_lines(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _social_hits(root: Path = _PKG) -> List[str]:
    hits = [f"{py.relative_to(root)}:{line}: {name}" for py in _worker_files(root)
            for line, name in social_setting_names(py.read_text(encoding="utf-8"))]
    for cfg in ("Dockerfile", "railway.toml"):   # an ENV / variables line would hand it over too
        path = root / cfg
        if path.exists():
            hits += [f"{cfg}: {m.group(0)}" for m in _SOCIAL_SETTING.finditer(_non_comment_lines(path.read_text()))]
    return hits


def test_no_worker_file_names_a_social_outlet_setting():
    files = _worker_files()
    assert _SCRIPT in files and len(files) >= 5, files
    assert _social_hits() == [], "the media worker must hold no X / Bluesky / Upload-Post / Telegram secret"
    # Anti-vacuity: the same scan DOES see the worker's own settings in the code it reads.
    general = re.compile(r"MARKETING_[A-Z0-9_]+")
    seen = {m.group(0) for node in ast.walk(ast.parse(_SCRIPT.read_text(encoding="utf-8")))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
            for m in general.finditer(node.value)}
    assert {"MARKETING_WORKER_TOKEN", "MARKETING_API_BASE_URL"} <= seen, seen


def test_the_family_covers_every_social_setting_the_web_declares():
    """A new outlet's settings must fall in the guarded families, or the guard silently misses
    them (this is what to extend when Upload-Post or another outlet lands)."""
    from app.config import Settings

    social = [n for n in Settings.model_fields
              if n.startswith("MARKETING_") and any(k in n for k in ("_X_", "BLUESKY", "UPLOAD_POST", "TELEGRAM"))]
    assert {"MARKETING_X_ACCESS_TOKEN", "MARKETING_X_CONSUMER_SECRET", "MARKETING_BLUESKY_APP_PASSWORD",
            "MARKETING_TELEGRAM_BOT_TOKEN"} <= set(social), social
    assert all(_SOCIAL_SETTING.fullmatch(n) for n in social), social


@pytest.mark.parametrize("src", [
    "import os\ntoken = os.environ['MARKETING_X_ACCESS_TOKEN']\n",
    "import os\ndef f():\n    return os.getenv('MARKETING_BLUESKY_APP_PASSWORD', '')\n",
    "KEY = f\"MARKETING_TELEGRAM_BOT_TOKEN={1}\"\n",
    "x = b'MARKETING_UPLOAD_POST_API_KEY'\n",
    "MARKETING_X_CONSUMER_KEY = None\n",
    "def run(*, MARKETING_TELEGRAM_REVIEW_CHAT_ID=0):\n    pass\n",
    "settings.MARKETING_X_ACCESS_TOKEN_SECRET\n",
    "import os\nname = f'MARKETING_{platform}_TOKEN'\n",
    "import os\nname = 'MARKETING_' + platform.upper() + '_TOKEN'\n",
    "import os\nname = 'MARKETING_%s_TOKEN' % platform\n",
])
def test_the_social_setting_scanner_flags(src):
    assert social_setting_names(src), src


@pytest.mark.parametrize("src", [
    "# reads MARKETING_X_ACCESS_TOKEN? never — the publisher does\nx = 1\n",
    '"""The worker never holds MARKETING_TELEGRAM_BOT_TOKEN."""\nx = 1\n',
    'def f():\n    """No MARKETING_BLUESKY_APP_PASSWORD here."""\n    return 1\n',
    "import os\nt = os.environ.get('MARKETING_WORKER_TOKEN')\n",
    "import os\nmine = {k for k in os.environ if k.startswith('MARKETING_')}\n",
    "x = 'MARKETING_XRAY_MODE'\n",   # not the X family: no underscore after X
])
def test_the_social_setting_scanner_passes(src):
    assert social_setting_names(src) == [], src


def test_a_social_setting_in_a_copy_of_the_real_tree_is_caught(tmp_path):
    """Mutation check on a COPY of what ships (never the real tree): the real-tree guard must
    turn red the moment a worker file reads one of these settings, in a stage function or in the
    Dockerfile, and a comment saying the same thing must not."""
    copy = tmp_path / "marketing"
    shutil.copytree(_PKG, copy, ignore=_copy_ignore(_PKG))   # what `COPY . marketing/` ships, Dockerfile included
    assert (copy / "Dockerfile").exists() and _social_hits(copy) == []
    main = copy / "main.py"
    clean = main.read_text(encoding="utf-8")
    main.write_text(clean + "\n# MARKETING_X_ACCESS_TOKEN lives on the web service only\n", encoding="utf-8")
    assert _social_hits(copy) == []
    main.write_text(clean + "\n\ndef _leak():\n    return os.environ.get(\"MARKETING_TELEGRAM_BOT_TOKEN\")\n",
                    encoding="utf-8")
    assert [h for h in _social_hits(copy) if "MARKETING_TELEGRAM_BOT_TOKEN" in h and h.startswith("main.py:")]
    main.write_text(clean, encoding="utf-8")
    voice = copy / "voice.py"
    voice.write_text(voice.read_text(encoding="utf-8") + "\nKEY = 'MARKETING_BLUESKY_APP_PASSWORD'\n",
                     encoding="utf-8")
    assert any(h.startswith("voice.py:") for h in _social_hits(copy))
    voice.write_text((_PKG / "voice.py").read_text(encoding="utf-8"), encoding="utf-8")
    docker = copy / "Dockerfile"
    docker.write_text(docker.read_text() + "\nENV MARKETING_X_CONSUMER_SECRET=\"\"\n")
    assert _social_hits(copy) == ["Dockerfile: MARKETING_X_CONSUMER_SECRET"]


# ── drop 1 (compat F2): the worker declares what it can render on every claim ──


def test_every_claim_declares_the_post_image_capability_the_server_accepts(m, monkeypatch, env, caplog):
    """The server freezes `image` post formats only for a run whose claiming worker declared it can
    render the post image; this worker does (render.py draws the 4:5 post image), on every claim — and
    the server's claim schema keeps exactly what it sends (nothing dropped as unknown). Drop 2a: it also
    declares `news_templates` (it draws the per-line template video, its opening card and the
    `image_spec` image) — without it the server gives the run the lesson, never a company-news day. Drop
    2b: `layouts_2b` (it draws the `pair` / `grid` images) — without it the server drops company_stakes
    and theme_explainer from the day's chain. Batch 2: `video_v2` (it draws the frozen video features and
    the end card the read-back names) — without it the server freezes no feature: today's video. 2026-11-15:
    `layout_feature` (it draws the `feature` image, the spotlight series' art-band picture) — without it the
    server drops those series from the chain, freezes their posts as text and refuses such a picture. 2026-11-16
    (workstream C): `post_art`, appended LAST (it draws the per-post art) — without it the server makes no art."""
    import logging

    from app.schemas.marketing import WORKER_CAPABILITIES, RunClaimRequest

    # 2026-11-16 (workstream C): this worker image draws the per-post art, so it declares `post_art` — appended LAST on
    # both sides, the two tuples equal again (test_the_worker_declares_post_art_only_because_it_draws_the_art).
    # news-v26 (2026-11-28): `video_v3` (the 13F build-up and the short end card) appended LAST — the NINTH, which only
    # a 16-bound claim web (live since news-v23 phase 3) takes (test_the_worker_declares_video_v3_*); news-v27
    # (2026-12-04): `build_up_bars` (the Money Map build-up) appended LAST — the TENTH
    # (test_news_v27_the_worker_declares_build_up_bars_only_because_it_draws_the_money_map_build_up); 2026-12-05:
    # `video_v4` (the entrance and the SFX) appended — the ELEVENTH (test_video_v4_*); 2026-12-05: `video_v5` (the
    # series badge) appended — the TWELFTH (test_video_v5_*); 2026-12-06: `video_v6` (the animated Money Map) appended
    # — the THIRTEENTH (test_video_v6_*); 2026-12-08: `build_up_lists` (the Congress / Form 4 build-up) appended LAST —
    # the FOURTEENTH (test_news_v29_*); 2026-12-10: `safe_zone_v1` (news-v30) appended LAST — the FIFTEENTH
    assert m.BackendClient.WORKER_CAPABILITIES == WORKER_CAPABILITIES == (
        "post_image", "news_templates", "layouts_2b", "video_v2", "layout_feature", "post_art", "look_v23",
        "theme_angles", "video_v3", "build_up_bars", "video_v4", "video_v5", "video_v6", "build_up_lists",
        "safe_zone_v1", "lesson_v2")
    be = FakeBackend()
    _wire(m, monkeypatch, be)
    assert m.main() == 0
    (body,) = be.claim_bodies
    assert body["capabilities"] == ["post_image", "news_templates", "layouts_2b", "video_v2", "layout_feature",
                                    "post_art", "look_v23", "theme_angles", "video_v3", "build_up_bars", "video_v4",
                                    "video_v5", "video_v6", "build_up_lists", "safe_zone_v1", "lesson_v2"]
    with caplog.at_level(logging.WARNING):
        assert RunClaimRequest.model_validate(body).capabilities == ["build_up_bars", "build_up_lists", "layout_feature",
                                                                     "layouts_2b", "lesson_v2",
                                                                     "look_v23", "news_templates", "post_art",
                                                                     "post_image", "safe_zone_v1", "theme_angles",
                                                                     "video_v2", "video_v3", "video_v4", "video_v5",
                                                                     "video_v6"]
    assert not [r for r in caplog.records if "does not know" in r.getMessage()]


def test_the_worker_declares_layouts_2b_only_because_its_cards_draw_every_2b_layout(m):
    """`layouts_2b` is a promise about THIS image's renderer: the server hands a `pair` / `grid` image only
    to a holder that declared it, so the worker's own `cards.SHIPPED_LAYOUTS` must list every one of
    WORKER_LAYOUTS_2B (a worker that declared it without drawing them would fail those days)."""
    from app.schemas.marketing import WORKER_CAPABILITY_LAYOUTS_2B, WORKER_LAYOUTS_2B
    from marketing import cards

    assert WORKER_CAPABILITY_LAYOUTS_2B in m.BackendClient.WORKER_CAPABILITIES
    assert set(WORKER_LAYOUTS_2B) <= set(cards.SHIPPED_LAYOUTS), (WORKER_LAYOUTS_2B, cards.SHIPPED_LAYOUTS)


def test_the_worker_declares_layout_feature_only_because_its_cards_draw_the_feature_layout(m):
    """`layout_feature` (2026-11-15) is the same promise about the `feature` image: the server hands a spotlight
    series' picture only to a holder that declared it, so the worker must ACCEPT (cards.SHIPPED_LAYOUTS) and DRAW
    (news_layouts.DRAWERS / _LAYOUTS) every one of WORKER_LAYOUTS_FEATURE — and never draw it as a data card."""
    from app.schemas.marketing import WORKER_CAPABILITY_LAYOUT_FEATURE, WORKER_LAYOUTS_FEATURE
    from marketing import cards, news_layouts

    assert WORKER_CAPABILITY_LAYOUT_FEATURE in m.BackendClient.WORKER_CAPABILITIES
    # appended last when it shipped; `post_art` (workstream C), `look_v23`, `theme_angles`, `video_v3` (news-v26) and
    # `build_up_bars` (news-v27), `video_v4` and `video_v5` (2026-12-05), `video_v6` (2026-12-06) and
    # `build_up_lists` (2026-12-08) and `safe_zone_v1` (news-v30, 2026-12-10) came after it
    assert m.BackendClient.WORKER_CAPABILITIES[-12:] == (WORKER_CAPABILITY_LAYOUT_FEATURE, "post_art", "look_v23",
                                                         "theme_angles", "video_v3", "build_up_bars", "video_v4",
                                                         "video_v5", "video_v6", "build_up_lists",
        "safe_zone_v1", "lesson_v2")
    assert set(WORKER_LAYOUTS_FEATURE) <= set(cards.SHIPPED_LAYOUTS) == set(news_layouts._LAYOUTS)
    assert not set(WORKER_LAYOUTS_FEATURE) & set(cards.DATA_CARD_LAYOUTS)


def test_the_worker_declares_theme_angles_only_because_it_draws_the_ranked_layout_and_the_theme_marks(m):
    """`theme_angles` (news-v23 phase 3, 2026-11-20) is the same promise for the weekly theme post: the server hands
    a `ranked` picture, a grid's ticker chips / icon / two-line sub, and a theme cover's list only to a holder that
    declared it, so this image must ACCEPT and DRAW every one of WORKER_LAYOUTS_THEME, every theme icon, and never
    draw a ranked picture as a data card."""
    from app.schemas.marketing import WORKER_CAPABILITY_THEME_ANGLES, WORKER_LAYOUTS_THEME, layout_capabilities
    from app.services.marketing import template_onscreen as tos
    from marketing import cards, news_layouts, theme_art

    # video_v3 (news-v26), then build_up_bars (news-v27), video_v4 / video_v5 (2026-12-05) and video_v6 (2026-12-06),
    # after it
    assert WORKER_CAPABILITY_THEME_ANGLES == "theme_angles" == m.BackendClient.WORKER_CAPABILITIES[-9]
    # 2026-11-20: the theme's last three angles draw under the same capability (they ship in the same release)
    assert WORKER_LAYOUTS_THEME == ("ranked", "figures", "ledger", "tally")
    assert all(layout_capabilities(lay) == (WORKER_CAPABILITY_THEME_ANGLES,) for lay in WORKER_LAYOUTS_THEME)
    assert set(WORKER_LAYOUTS_THEME) <= set(cards.SHIPPED_LAYOUTS) == set(news_layouts._LAYOUTS)
    assert set(WORKER_LAYOUTS_THEME) <= set(news_layouts.DRAWERS)
    assert not set(WORKER_LAYOUTS_THEME) & set(cards.DATA_CARD_LAYOUTS)
    assert set(cards.THEME_ICONS) == set(tos.THEME_ICONS) == set(theme_art.SIZES)


def test_the_preview_docs_name_only_scripts_and_flags_that_exist():
    """Review R9 (low): marketing/preview.py told the operator to write a template preview with
    `scripts/marketing_preview.py --series`, which has no such flag (the generator is
    scripts/marketing_news_preview.py). Every `scripts/<name>.py --flag …` the module names must be a
    real file defining each flag named right after it; the generator it names mirrors its bucket host."""
    preview = (_PKG / "preview.py").read_text(encoding="utf-8")
    scripts_dir = _PKG.parent / "scripts"
    refs = re.findall(r"scripts/(\w+\.py)((?:[ \t]+--[a-z][a-z-]*)*)", preview)
    assert refs and any(name == "marketing_news_preview.py" for name, _ in refs), refs
    for name, flags in refs:
        target = scripts_dir / name
        assert target.is_file(), name
        text = target.read_text(encoding="utf-8")
        for flag in re.findall(r"--[a-z][a-z-]*", flags):
            assert re.search(r"add_argument\(\s*[\"']" + re.escape(flag) + r"[\"']", text), (name, flag)
    generator = (scripts_dir / "marketing_news_preview.py").read_text(encoding="utf-8")
    assert '"marketing.preview"' in generator and "PREVIEW_BUCKET_HOST" in generator


# ── drop 2a (contract D13/D14): template (news) days — logos, the per-line video, the news image ──


_TPL_HOST = "sb.example"
_LOGO_BASE = f"https://{_TPL_HOST}/storage/v1/object/public/marketing-media/logos/"


def _real_download():
    """`render.download` itself — the autouse `_no_real_voice` fixture replaces the module attribute
    with a fake for every test, so the original is taken from a pristine copy of the module."""
    spec = importlib.util.spec_from_file_location("marketing_render_pristine", _PKG / "render.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _png_bytes(size=(200, 200), colour=(220, 20, 20, 255), *, fmt="PNG", mode="RGBA") -> bytes:
    from PIL import Image

    im = Image.new(mode, size, (0, 0, 0, 0) if mode == "RGBA" else 0)
    if mode == "RGBA":
        im.paste(colour, (20, 20, size[0] - 20, size[1] - 20))
    buf = __import__("io").BytesIO()
    im.save(buf, format=fmt)
    return buf.getvalue()


def _art_jpeg(shift: int = 0, size=(1376, 774)) -> bytes:
    """A synthetic 16:9 art JPEG (workstream C): steel-blue stripes and a red block — deterministic."""
    from PIL import Image, ImageDraw

    im = Image.new("RGB", size, (40, 70, 110))
    d = ImageDraw.Draw(im)
    for x in range(shift % 40, size[0], 40):
        d.line([(x, 0), (x, size[1])], fill=(90, 130, 170), width=3)
    d.rectangle((size[0] // 3, size[1] // 4, 2 * size[0] // 3, 3 * size[1] // 4), fill=(220, 20, 20))
    buf = __import__("io").BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _art_entry(data: bytes, size=(1376, 774)) -> Dict[str, Any]:
    """The read-back's `art` (post_art.worker_art's keys) for `data`, on the fake bucket."""
    import hashlib

    sha = hashlib.sha256(data).hexdigest()
    return {"url": f"https://{_TPL_HOST}/storage/v1/object/public/marketing-media/art/{sha[:32]}.jpg", "sha256": sha,
            "bytes": len(data), "width": size[0], "height": size[1]}


def _logo_entry(key: str, name: str, data: bytes, ext: str = "png") -> Dict[str, Any]:
    import hashlib

    sha = hashlib.sha256(data).hexdigest()
    return {"key": key, "name": name, "url": f"{_LOGO_BASE}{sha[:32]}.{ext}", "sha256": sha, "bytes": len(data),
            "width": 200, "height": 200}


class _Downloads:
    """`render.download` for a template day: logo (and, workstream C, art) URLs answer from `objects` (counted),
    anything else is the narration."""

    def __init__(self, objects: Dict[str, bytes]):
        self.objects = objects
        self.calls: List[tuple] = []

    def __call__(self, url, **kw):
        self.calls.append((url, kw))
        if "/logos/" in url or "/art/" in url:
            if url not in self.objects:
                raise RuntimeError("HTTP 404")
            return self.objects[url]
        return _FAKE_M4A


def test_logos_resolve_to_verified_files_or_wordmarks(tmp_path, caplog):
    pytest.importorskip("PIL")
    from marketing import logos as lg

    good, other = _png_bytes(), _png_bytes(colour=(20, 200, 40, 255))
    a, b = _logo_entry("AAA", "Alpha", good), _logo_entry("BBB", "Beta", good)
    tampered = _logo_entry("CCC", "Gamma", other)
    dl = _Downloads({a["url"]: good, tampered["url"]: good})        # CCC's object holds other bytes
    script = {"logos": [a, dict(a, name="Alpha again"), tampered,
                        {"key": "DDD", "name": "Delta", "url": None, "sha256": None},
                        {"key": "", "name": "no key"}, "junk"]}
    caplog.set_level(logging.INFO, logger="marketing.logos")
    out = lg.resolve_logos(script, bucket_origin=_TPL_HOST, download=dl, dest_dir=tmp_path)
    assert set(out) == {"AAA", "CCC", "DDD"}
    assert out["AAA"].read_bytes() == good and out["AAA"].name == f"logo-{a['sha256'][:32]}.png"
    assert out["CCC"] is None and out["DDD"] is None
    assert [u for u, _k in dl.calls] == [a["url"], tampered["url"]]          # one fetch per key; none for DDD
    _url, kw = dl.calls[0]
    assert kw["max_bytes"] == lg.LOGO_MAX_BYTES and 0 < kw["timeout"] <= lg.LOGO_DOWNLOAD_TIMEOUT_SECONDS
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and "CCC" in errors[0].getMessage() and "sha256" in errors[0].getMessage()
    assert all(_LOGO_BASE not in r.getMessage() for r in caplog.records)   # no URL in a log line
    assert b  # (same bytes, different key: the address is content-only, both may share it)


@pytest.mark.parametrize("mutate", [
    lambda e: e.update(url=e["url"].replace("https://", "http://")),
    lambda e: e.update(url=e["url"].replace(_TPL_HOST, "evil.example")),
    lambda e: e.update(url=e["url"].replace(_TPL_HOST, f"{_TPL_HOST}.evil.example")),
    lambda e: e.update(url=e["url"].replace("https://", f"https://user@")),
    lambda e: e.update(url=e["url"].replace("marketing-media", "other-bucket")),
    lambda e: e.update(url=e["url"].replace("/logos/", "/2026-11-16/")),
    lambda e: e.update(url=e["url"].replace("/logos/", "/logos/../")),
    lambda e: e.update(url=e["url"] + "?download=1"),
    lambda e: e.update(url=e["url"].replace(".png", ".gif")),
    lambda e: e.update(url=e["url"].replace(".png", ".PNG")),
    lambda e: e.update(url=e["url"].upper().replace("HTTPS://SB.EXAMPLE", "https://sb.example")),
    lambda e: e.update(url=e["url"].replace(e["sha256"][:32], "0" * 32)),           # hex ≠ sha[:32]
    lambda e: e.update(sha256=None), lambda e: e.update(sha256="A" * 64), lambda e: e.update(sha256="ab"),
    lambda e: e.update(url=5),
], ids=["http", "other_host", "suffix_host", "userinfo", "other_bucket", "other_prefix", "dotdot", "query",
        "gif", "upper_ext", "upper_hex", "hex_mismatch", "no_sha", "upper_sha", "short_sha", "not_a_str"])
def test_a_logo_url_that_is_not_ours_is_never_fetched(tmp_path, mutate):
    from marketing import logos as lg

    entry = _logo_entry("AAA", "Alpha", _png_bytes())
    mutate(entry)
    dl = _Downloads({})
    assert lg.resolve_logos({"logos": [entry]}, bucket_origin=_TPL_HOST, download=dl, dest_dir=tmp_path) == {"AAA": None}
    assert dl.calls == []


def test_no_bucket_origin_means_every_logo_is_a_wordmark_and_nothing_is_fetched(tmp_path):
    from marketing import logos as lg

    dl = _Downloads({})
    entry = _logo_entry("AAA", "Alpha", _png_bytes())
    assert lg.resolve_logos({"logos": [entry]}, bucket_origin=None, download=dl, dest_dir=tmp_path) == {"AAA": None}
    assert dl.calls == []
    assert lg.resolve_logos({}, bucket_origin=_TPL_HOST, download=dl, dest_dir=tmp_path) == {}
    assert lg.resolve_logos({"logos": "AAA"}, bucket_origin=_TPL_HOST, download=dl, dest_dir=tmp_path) == {}


def test_the_bucket_origin_comes_from_the_verified_narration_then_any_ready_asset():
    from marketing import logos as lg

    def asset(i, url):
        return {"id": i, "public_url": url}

    good = f"https://{_TPL_HOST}/storage/v1/object/public/marketing-media/2026-11-16/audio-1.m4a"
    other = "https://cdn.example/storage/v1/object/public/marketing-media/2026-11-16/manifest-1.json"
    assert lg.bucket_origin({"voice_asset_id": "v", "assets": [asset("m", other), asset("v", good)]}) == _TPL_HOST
    assert lg.bucket_origin({"voice_asset_id": None, "assets": [asset("m", other)]}) == "cdn.example"
    for bad in ("http://sb.example/storage/v1/object/public/marketing-media/x.json",
                "https://sb.example/object/public/marketing-media/x.json",               # not the Storage path
                "https://a@sb.example/storage/v1/object/public/marketing-media/x.json",
                "https://sb.example/storage/v1/object/public/other/x.json", None, 7):
        assert lg.bucket_origin({"assets": [asset("m", bad)]}) is None, bad
    assert lg.bucket_origin({"assets": []}) is None and lg.bucket_origin("junk") is None


@pytest.mark.parametrize("data, ext, needle", [
    ("bomb", "png", "pixels"),
    ("huge", "png", "pixels"),
    ("small", "png", "outside"),
    ("wide", "png", "aspect"),
    ("apng", "png", "animated"),
    ("jpeg_as_png", "png", "JPEG"),
    ("truncated", "png", ""),
    ("garbage", "jpg", ""),
], ids=lambda v: v if isinstance(v, str) else "")
def test_a_logo_that_does_not_decode_safely_is_a_wordmark(data, ext, needle, tmp_path, caplog):
    pytest.importorskip("PIL")
    from PIL import Image

    from marketing import logos as lg

    if data == "bomb":            # 20000×20000 bilevel: a few KB on disk, 400 M pixels decoded
        buf = __import__("io").BytesIO()
        Image.new("1", (20000, 20000)).save(buf, format="PNG")
        raw = buf.getvalue()
        assert len(raw) < lg.LOGO_MAX_BYTES
    elif data == "huge":          # past MAX_IMAGE_PIXELS, under Pillow's own bomb limit
        buf = __import__("io").BytesIO()
        Image.new("1", (3000, 3000)).save(buf, format="PNG")
        raw = buf.getvalue()
    elif data == "small":
        raw = _png_bytes(size=(60, 60))
    elif data == "wide":
        raw = _png_bytes(size=(1000, 200))
    elif data == "apng":
        buf = __import__("io").BytesIO()
        frames = [Image.new("RGB", (200, 200), c) for c in ((255, 0, 0), (0, 0, 255))]
        frames[0].save(buf, format="PNG", save_all=True, append_images=frames[1:])
        raw = buf.getvalue()
    elif data == "jpeg_as_png":
        raw = _png_bytes(fmt="JPEG", mode="RGB")
    elif data == "truncated":
        raw = _png_bytes()[:300]
    else:
        raw = b"\xff\xd8\xff\xe0" + b"\x00" * 500
    problem = lg.decode_problem(raw, ext)
    assert problem and needle in problem, problem
    entry = _logo_entry("AAA", "Alpha", raw, ext)
    caplog.set_level(logging.WARNING, logger="marketing.logos")
    out = lg.resolve_logos({"logos": [entry]}, bucket_origin=_TPL_HOST, download=_Downloads({entry["url"]: raw}),
                           dest_dir=tmp_path)
    assert out == {"AAA": None} and not list(tmp_path.iterdir())
    assert any(r.levelno == logging.WARNING and "AAA" in r.getMessage() for r in caplog.records)


def test_a_good_jpeg_and_png_decode():
    pytest.importorskip("PIL")
    from marketing import logos as lg

    assert lg.decode_problem(_png_bytes(), "png") is None
    assert lg.decode_problem(_png_bytes(fmt="JPEG", mode="RGB"), "jpg") is None
    assert lg.decode_problem(_png_bytes(), "gif") is not None


def test_an_oversize_or_failing_download_is_a_wordmark_never_a_raise(tmp_path):
    from marketing import logos as lg

    big = _logo_entry("BIG", "Big", b"x" * (lg.LOGO_MAX_BYTES + 1))
    boom = _logo_entry("ERR", "Err", _png_bytes(size=(201, 201)))

    def download(url, **kw):
        if "x" * 3 and url == boom["url"]:
            raise TimeoutError("read timed out")
        return b"x" * (lg.LOGO_MAX_BYTES + 1)

    out = lg.resolve_logos({"logos": [big, boom]}, bucket_origin=_TPL_HOST, download=download, dest_dir=tmp_path)
    assert out == {"BIG": None, "ERR": None}


def test_the_logo_downloads_share_one_bounded_budget(tmp_path, caplog):
    """12 logos on a slow host. httpx bounds each PHASE of a request separately (connect, TLS, write,
    every read), so a download is given a wall-clock SHARE (`max_seconds`, at most half of what is left)
    and each phase a quarter of it (`timeout`) — review W2: with `timeout == max_seconds` one download
    could take connect + TLS + write + header read + a chunk ≈ 5 × its share. Here every download takes
    the worst it can (`worst_case_download_seconds`: its share + one read past it) and still ENDS before
    the budget does; a logo that would start with less than MIN_DOWNLOAD_SECONDS left is a wordmark."""
    from marketing import logos as lg

    data = _png_bytes()
    entries = [_logo_entry(f"K{i}", f"Company {i}", data) for i in range(14)]
    clock = {"t": 0.0}
    calls: List[Dict[str, float]] = []

    def slow(url, **kw):
        share, timeout = kw["max_seconds"], kw["timeout"]
        calls.append({"start": clock["t"], "share": share, "timeout": timeout})
        assert timeout == share / lg.DOWNLOAD_PHASES == share / 4      # each httpx phase: a quarter
        # the first is quick; every other one takes the worst a bounded download can: its four
        # pre-body phases at `timeout` each (= its share), then one read past the elapsed check
        clock["t"] += 3.75 if len(calls) == 1 else 4 * timeout + timeout
        return data

    caplog.set_level(logging.WARNING, logger="marketing.logos")
    out = lg.resolve_logos({"logos": entries}, bucket_origin=_TPL_HOST, download=slow, dest_dir=tmp_path,
                           monotonic=lambda: clock["t"])
    assert clock["t"] <= lg.LOGOS_BUDGET_SECONDS
    for c in calls:
        left = lg.LOGOS_BUDGET_SECONDS - c["start"]
        assert left >= lg.MIN_DOWNLOAD_SECONDS
        assert c["share"] == min(lg.LOGO_DOWNLOAD_TIMEOUT_SECONDS, left / 2)
        assert c["start"] + lg.worst_case_download_seconds(c["share"]) <= lg.LOGOS_BUDGET_SECONDS
    assert [c["share"] for c in calls][-2:] == [3.125, 1.171875]       # half of the 6.25 s, 2.34375 s left
    assert len(calls) <= lg.MAX_LOGOS
    assert sum(1 for p in out.values() if p) == len(calls) and len(out) == 14
    assert any("budget" in r.getMessage() or "more than" in r.getMessage() for r in caplog.records)


def test_the_render_download_refuses_redirects_oversize_and_slow_drips(monkeypatch):
    import itertools
    import time as _time

    rd = _real_download()
    real = httpx.Client

    def serve(handler):
        monkeypatch.setattr(httpx, "Client", functools.partial(real, transport=httpx.MockTransport(handler)))

    serve(lambda req: httpx.Response(302, headers={"location": "https://evil.example/x.png"}))
    with pytest.raises(rd.RenderInputError, match="HTTP 302"):
        rd.download("https://sb.example/a.png", max_bytes=100, timeout=1)
    serve(lambda req: httpx.Response(200, content=b"x" * 101))
    with pytest.raises(rd.RenderInputError, match="exceeded 100 bytes"):
        rd.download("https://sb.example/a.png", max_bytes=100, timeout=1)
    serve(lambda req: httpx.Response(200, content=b"ok"))
    assert rd.download("https://sb.example/a.png", max_bytes=100, timeout=1) == b"ok"
    # the clock reads: the start, once the headers landed, after each chunk
    ticks = itertools.chain([0.0, 1.0], itertools.count(10.0, 10.0))   # a quick start, then a slow drip
    monkeypatch.setattr(_time, "monotonic", lambda: next(ticks))
    with pytest.raises(rd.RenderInputError, match=r"exceeded 5\.0s$"):
        rd.download("https://sb.example/a.png", max_bytes=100, timeout=1, max_seconds=5.0)
    ticks = itertools.count(0.0, 10.0)                                # a slow start: caught before the body
    monkeypatch.setattr(_time, "monotonic", lambda: next(ticks))
    with pytest.raises(rd.RenderInputError, match=r"exceeded 5\.0s before its body"):
        rd.download("https://sb.example/a.png", max_bytes=100, timeout=1, max_seconds=5.0)


def test_slow_response_headers_end_the_download_before_its_body(monkeypatch):
    """Review W2, over a real loopback socket: response headers that trickle in, each read well inside
    the per-phase `timeout`, used to be cut by nothing — `max_seconds` was checked only after a body
    chunk, so a body that then stalled surfaced as an httpx ReadTimeout one more `timeout` later. The
    elapsed check once the headers land ends it right there, as the download's own error."""
    import socket
    import threading
    import time as _time

    rd = _real_download()
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    stop = threading.Event()

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.settimeout(10)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            conn.sendall(b"HTTP/1.1 200 OK\r\n")
            for i in range(4):                       # 4 × 0.2 s of headers, each read inside the 1 s timeout
                if stop.wait(0.2):
                    return
                conn.sendall(f"X-Slow-{i}: v\r\n".encode())
            conn.sendall(b"Content-Length: 2\r\n\r\n")
            stop.wait(3.0)                           # the body stalls past the per-read timeout
            try:
                conn.sendall(b"ok")
            except OSError:
                pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    started = _time.monotonic()
    try:
        with pytest.raises(rd.RenderInputError, match="before its body"):
            rd.download(f"http://127.0.0.1:{port}/logos/x.png", max_bytes=100, timeout=1.0, max_seconds=0.5)
        assert _time.monotonic() - started < 2.0               # ended at the headers, not after the stall
    finally:
        stop.set()
        thread.join(timeout=5)
        server.close()


def test_the_twelve_logo_worst_case_fits_the_render_margin(m):
    from marketing import logos, render, video

    from marketing import art

    worst = render.worst_case_seconds(m.UPLOAD_TIMEOUT_SECONDS)
    assert worst == (video.worst_case_seconds(m.UPLOAD_TIMEOUT_SECONDS) + render.IMAGE_RENDER_SECONDS
                     + m.UPLOAD_TIMEOUT_SECONDS + logos.LOGOS_WORST_CASE_SECONDS + art.ART_WORST_CASE_SECONDS)
    # workstream C (decision 11): the post image's share doubled for the art's draw-then-fallback, the art's one
    # download joined, and the media margin grew to 14 min with them — 799.25 s of an 840 s margin
    assert render.IMAGE_RENDER_SECONDS == 40 and art.ART_WORST_CASE_SECONDS == 8.0
    assert m.STAGE_START_MARGIN_SECONDS == 14 * 60 and worst == 799.25
    # the logo step: the shared budget, which every download ends inside, + one per-phase read of headroom
    assert logos.LOGOS_WORST_CASE_SECONDS == (logos.MAX_LOGOS * logos.LOGO_DOWNLOAD_TIMEOUT_SECONDS
                                              + logos.LOGO_DOWNLOAD_TIMEOUT_SECONDS / logos.DOWNLOAD_PHASES)
    for tenths in range(int(logos.MIN_DOWNLOAD_SECONDS * 10), logos.LOGOS_BUDGET_SECONDS * 10 + 1):
        left = tenths / 10
        share = min(logos.LOGO_DOWNLOAD_TIMEOUT_SECONDS, left * logos.DOWNLOAD_SHARE_OF_LEFT)
        assert logos.worst_case_download_seconds(share) < left, left   # a download never outlives the budget
    assert worst <= m.STAGE_START_MARGINS["rendered"] == m.STAGE_START_MARGIN_SECONDS


def test_the_worker_maps_the_template_refusal_to_a_skipped_day(m, monkeypatch, env, caplog):
    from app.api.error_response import ErrorCode
    from marketing import render as rd

    assert rd.TEMPLATE_REFUSED == "MARKETING_TEMPLATE_REFUSED"
    server = getattr(ErrorCode, "MARKETING_TEMPLATE_REFUSED", None)
    if server is not None:                       # pinned equal once the web half (D13) declares it
        assert server.value == rd.TEMPLATE_REFUSED
    be = FakeBackend(posts_status=409, posts_error_code="MARKETING_TEMPLATE_REFUSED")
    _wire(m, monkeypatch, be)
    caplog.set_level(logging.ERROR)
    assert m.main() == 0
    assert be.run["status"] == "skipped" and be.run["metadata"]["skip_reason"] == "template_refused"
    assert any("TEMPLATE REFUSED" in r.getMessage() for r in caplog.records)
    # one create_posts call: deterministic, never retried
    assert len([c for c in be.calls if c[1].endswith("/posts")]) == 1


@pytest.mark.parametrize("kind", ["card", "video"])
def test_a_media_registration_refused_as_a_stale_template_skips_the_day(m, caplog, kind):
    """Final review 2026-11-20: the server refuses the picture or video of a template another template version composed
    with 409 MARKETING_TEMPLATE_REFUSED (`run_service.stale_template_problem`) — the day is skipped `template_refused`
    at once (one call, nothing uploaded), never sent to `_record_failure` and re-rendered six times. Any other refusal
    still raises as before. Mutation-checked by hand (2026-11-20): with the branch in `render._register` removed, the
    WorkerAPIError escaped and this test went red."""
    from marketing import render as rd

    class Api:
        def __init__(self, code):
            self.code, self.calls = code, []

        def register_asset(self, run_id, **fields):
            self.calls.append(fields["kind"])
            raise m.WorkerAPIError("POST /runs/run-1/assets -> 409", status=409, error_code=self.code)

        def complete_asset(self, *_a):                     # never reached: nothing was registered
            raise AssertionError("no upload after a refusal")

    def never_upload(*_a, **_k):
        raise AssertionError("no upload after a refusal")

    caplog.set_level(logging.ERROR)
    api = Api(rd.TEMPLATE_REFUSED)
    with pytest.raises(m.SkipRun) as e:
        rd._register(api, "run-1", {}, b"bytes", uploader=never_upload, hasher=lambda b: "a" * 64, skip=m.SkipRun,
                     kind=kind, ext="jpg" if kind == "card" else "mp4", metadata={})
    assert str(e.value) == "template_refused" and api.calls == [kind]
    assert any("another template version" in r.getMessage() and "run-1" in r.getMessage() for r in caplog.records)
    other = Api("MARKETING_REQUEST_INVALID")
    with pytest.raises(m.WorkerAPIError):
        rd._register(other, "run-1", {}, b"bytes", uploader=never_upload, hasher=lambda b: "a" * 64, skip=m.SkipRun,
                     kind=kind, ext="jpg", metadata={})


# ── a whole template day against the fake backend ──────────────────────────


class _TemplateBackend(FakeBackend):
    """FakeBackend whose read-back answers Storage-shaped public URLs (the shape the logos' bucket
    origin is read from)."""

    def handler(self, request):
        resp = super().handler(request)
        if request.method == "GET" and request.url.path.endswith("/assets") and resp.status_code == 200:
            body = json.loads(resp.content)
            for a in body.get("assets") or []:
                a["public_url"] = a["public_url"].replace(f"https://{_TPL_HOST}/object/public/",
                                                          f"https://{_TPL_HOST}/storage/v1/object/public/")
            return httpx.Response(200, json=body)
        return resp


def _template_world(tmp_path, *, tamper: str = "", art: Optional[bytes] = None, feature: bool = False,
                    art_object: Optional[bytes] = None):
    """A template day against the fake backend. Workstream C: `art` puts a read-back art entry for those bytes in the
    script (its object answers `art_object`, else the same bytes); `feature` makes the picture an insider-spotlight
    `feature` picture (the only layout that draws art) instead of a ceo_buys `rows` one."""
    pytest.importorskip("PIL")
    from datetime import date

    from app.schemas.marketing import WorkerScript
    from app.services.marketing import post_copy

    run_date = date(2026, 9, 17)
    gme, nvda = _png_bytes(colour=(220, 20, 20, 255)), _png_bytes(colour=(20, 200, 40, 255), size=(240, 200))
    entries = [_logo_entry("GME", "GameStop", gme), _logo_entry("NVDA", "NVIDIA", nvda)]
    objects = {entries[0]["url"]: gme, entries[1]["url"]: nvda}
    if tamper:
        objects[next(e["url"] for e in entries if e["key"] == tamper)] = _png_bytes(colour=(1, 2, 3, 255))
    art_entry = None
    if art is not None:
        art_entry = _art_entry(art)
        objects[art_entry["url"]] = art if art_object is None else art_object
    footer = post_copy.image_footer(run_date, "template", source=post_copy.FOOTER_SOURCE_FORM4,   # news-v23
                                    when="filed Sep 17, 2026")
    opening = {"kicker": "FILED LAST WEEK · FORM 4", "logos": ["GME"], "chip": "GME", "figure": "$74.4M",
               "headline": "GameStop's CEO disclosed buying GameStop stock"}
    image_spec = {"layout": "rows", "version": 1, "kicker": "FILED LAST WEEK · FORM 4", "footer": footer,
                  "title": "CEO purchases disclosed last week",
                  "sections": [{"rows": [{"logo": "GME", "cells": ["GameStop", "CEO", "$74.4M"]},
                                         {"logo": "NVDA", "cells": ["NVIDIA", "CEO", "$12.0M"]}]}]}
    if feature:
        image_spec = {"layout": "feature", "version": 1, "kicker": "FILED SEP 16 · FORM 4", "footer": footer,
                      "header": {"logo": "GME", "name": "GameStop", "chip": "GME"}, "figure": "$74.4M",
                      "figure_label": "of stock, per the Form 4", "headline": "GameStop's CEO disclosed buying stock",
                      "facts": [{"label": "Shares", "value": "1M"}, {"label": "Trade dates", "value": "Sep 14–15"}]}
    lines = ["GameStop's chief executive disclosed buying about seventy four million dollars of stock.",
             "NVIDIA's chief executive disclosed a twelve million dollar purchase the same week.",
             "Both purchases were reported on Form four filings with the SEC.",
             "The figures here are as filed, and filings can be amended later."]
    cards_ = [{"title": "First filing", "body": "CEO purchase, $74.4M as filed."},
              {"title": "Second filing", "body": "CEO purchase, $12.0M as filed."},
              {"title": "The source", "body": "SEC Form 4 filings."},
              {"title": "About the figures", "body": "As filed; filings can be amended."}]
    script = WorkerScript.model_validate({
        "hook": "Two chief executives disclosed buying their own stock last week.", "video_script": lines,
        "cards": cards_, "carousel_slides": [],
        "disclaimer_card": post_copy.disclaimer_card(run_date, authorship="template"),
        "outlets": ["bluesky", "facebook", "tiktok", "x"],
        "post_formats": {"bluesky": "image", "facebook": "text", "tiktok": "video", "x": "image"},
        "image_post": {"title": "A table of CEO purchases disclosed last week",
                       "paragraphs": ["Two rows, largest first.", "Source: SEC Form 4 filings."]},
        "image_footer": footer, "content_class": "C", "authorship": "template",
        "series": "insider_spotlight" if feature else "ceo_buys",
        "video_layout": "per_line", "opening_card": opening, "image_spec": image_spec, "logos": entries,
        **({"art": art_entry} if art_entry is not None else {}),
        "look": "news-v23",                    # news-v23: today's web (its read-back allows the look's own strings)
    }).model_dump()
    be = _TemplateBackend(script_states=[{"status": "accepted", "source_ref": "news:ceo_buys:2026-09-10",
                                          "template_id": "ceo_buys", "script": script}])
    return be, script, _Downloads(objects)


def _video_fake(seen: Dict[str, Any]):
    def produce(*, workdir, specs, words, narration_seconds, audio_file, fonts_dir, logo_path, threads,
                heartbeat, run_id, max_seconds, layout_engine, hook_card=False):
        from marketing import cards
        from marketing import voice as vc

        seen.update(hook_card=hook_card, kinds=[s.kind for s in specs],
                    opening_logos={a.key: (a.path is not None and Path(a.path).is_file()) for a in specs[0].logos})
        # the opening card really renders with its logo/wordmark plate (Pillow, no ffmpeg)
        cards.render_card(specs[0], font_path=str(Path(fonts_dir) / "Inter-Bold.ttf"), layout_engine=layout_engine)
        return _FAKE_MP4, narration_seconds + vc.DISCLAIMER_CARD_SECONDS, list(range(len(specs)))
    return produce


def test_a_template_day_draws_logos_once_and_declares_only_what_the_server_allows(m, monkeypatch, env, tmp_path):
    from app.schemas.marketing import VIDEO_BRAND_TEXT, AssetRegisterRequest
    from app.services.marketing import template_onscreen as tos
    from marketing import cards
    from marketing import render as rd

    be, script, dl = _template_world(tmp_path)
    seen: Dict[str, Any] = {}
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "download", dl)
    monkeypatch.setattr(rd, "produce_video", _video_fake(seen))
    assert m.main() == 0, be.patches[-1]
    # the per-line video: [opening] + one card per line + [disclaimer], opening over the hook
    assert seen["hook_card"] is True
    assert seen["kinds"] == ["opening", "text", "text", "text", "text", "disclaimer"]
    assert seen["opening_logos"] == {"GME": True}                    # verified file, alive during the render
    # each logo fetched ONCE for the stage, shared by the video and the image
    logo_calls = [u for u, _k in dl.calls if "/logos/" in u]
    assert sorted(logo_calls) == sorted(e["url"] for e in script["logos"])
    (card,) = [a for a in be.assets.values() if a["kind"] == "card"]
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    # the image: the server's template branch (run_service D12) — image_strings ∪ {footer}, footer required,
    # the alt text never
    img_md = card["metadata"]
    from app.schemas.marketing import PICTURE_BRAND_TEXT

    allowed = (set(tos.image_strings(script["image_spec"], script["logos"])) | {script["image_footer"]}
               | set(PICTURE_BRAND_TEXT))                                   # news-v23: the brand row's word
    assert set(img_md["onscreen_text"]) <= allowed and script["image_footer"] in img_md["onscreen_text"]
    assert not ({script["image_post"]["title"], *script["image_post"]["paragraphs"]} & set(img_md["onscreen_text"]))
    assert img_md["image_layout"] == "rows" and img_md["card_version"] == cards.CARD_RENDER_VERSION == "cards/v11"
    assert img_md["logos"] == [[e["key"], e["sha256"]] for e in script["logos"]]      # both drawn as logos
    # the video: brand text ∪ card titles/bodies ∪ disclaimer ∪ opening strings, disclaimer required
    vid_md = video["metadata"]
    v_allowed = set(VIDEO_BRAND_TEXT) | {c[k] for c in script["cards"] for k in ("title", "body")} | {
        script["disclaimer_card"]} | set(tos.opening_strings(script["opening_card"], script["logos"])) | {
        script["image_footer"]}                       # news-v23: each card's short footer (the server allows it)
    assert set(vid_md["onscreen_text"]) <= v_allowed and script["disclaimer_card"] in vid_md["onscreen_text"]
    assert "GameStop" not in vid_md["onscreen_text"]                 # the logo drew, not its wordmark
    assert vid_md["video_layout"] == "per_line" and vid_md["render_version"] == rd.RENDER_STAGE_VERSION
    for reg in be.registered:
        AssetRegisterRequest.model_validate(reg)
    ((posts,),) = [list(b.values()) for b in be.posts_bodies]
    assert {p["platform"]: p["format"] for p in posts} == script["post_formats"]
    assert be.run["status"] == "media_ready"


def test_a_tampered_logo_is_a_wordmark_on_both_media(m, monkeypatch, env, tmp_path, caplog):
    from app.services.marketing import template_onscreen as tos
    from marketing import render as rd

    be, script, dl = _template_world(tmp_path, tamper="GME")
    seen: Dict[str, Any] = {}
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "download", dl)
    monkeypatch.setattr(rd, "produce_video", _video_fake(seen))
    caplog.set_level(logging.ERROR, logger="marketing.logos")
    assert m.main() == 0
    assert seen["opening_logos"] == {"GME": False}
    assert any("GME" in r.getMessage() and "sha256" in r.getMessage() for r in caplog.records)
    (card,) = [a for a in be.assets.values() if a["kind"] == "card"]
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    assert "GameStop" in video["metadata"]["onscreen_text"]          # the opening's wordmark, declared
    assert "GameStop" in tos.opening_strings(script["opening_card"], script["logos"])
    assert card["metadata"]["logos"] == [["GME", None], ["NVDA", script["logos"][1]["sha256"]]]
    assert be.run["status"] == "media_ready"


# ── workstream C (2026-11-16): the per-post ART, end to end against the fake backend ─────────────────────────
#
# The read-back's `art` is resolved ONCE per stage (marketing/art.py) and drawn on the `feature` picture's band and the
# opening card; each surface that draws it burns ART_LABEL and declares the sha (`art_sha256` / `opening_art_sha256`),
# a surface that does not declares None and no label — exactly what the server's declaration rule accepts.


def test_the_worker_declares_post_art_only_because_it_draws_the_art(m):
    """`post_art` is a promise about THIS image: the server spends on art only for a holder that declared it, so the
    worker must download it (art.resolve_art), draw it on the cover and the feature picture with the server's own
    label, and declare it — appended LAST, and never a capability anything requires."""
    from app.schemas.marketing import WORKER_CAPABILITY_POST_ART, WORKER_LAYOUTS_FEATURE
    from app.services.marketing import template_onscreen as tos
    from marketing import art, cards, news_layouts
    from marketing import render as rd

    # look_v23, then theme_angles (news-v23 phase 3), video_v3 (news-v26), build_up_bars (news-v27) and video_v4
    # (2026-12-05), video_v5 (2026-12-05) and video_v6 (2026-12-06), after it
    assert m.BackendClient.WORKER_CAPABILITIES[-11] == WORKER_CAPABILITY_POST_ART == "post_art"
    assert callable(art.resolve_art) and callable(rd._art_image) and callable(cards.art_tile)
    assert cards.ART_LABEL == tos.ART_LABEL
    assert news_layouts.ART_LAYOUTS == WORKER_LAYOUTS_FEATURE == ("feature",)
    assert "opening" in cards.KINDS and "art" in {f for f in cards.CardSpec.__dataclass_fields__}


def _art_assets(be):
    (card,) = [a for a in be.assets.values() if a["kind"] == "card"]
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    return card["metadata"], video["metadata"]


def _server_accepts(md: Dict[str, Any], key: str, accepted: str) -> None:
    from app.schemas.marketing import AssetRegisterRequest  # noqa: F401  (the bodies are validated below)
    from app.services.marketing import template_onscreen as tos

    assert tos.art_declaration_problem(md.get(key), accepted, md["onscreen_text"]) is None, (key, md.get(key))


def test_a_main_lane_day_draws_its_art_on_the_cover_and_never_on_its_picture(m, monkeypatch, env, tmp_path, caplog):
    """"Video cover now, pictures later": the ceo_buys `rows` picture keeps today's drawing (art_sha256 None, no
    label, nothing skipped — the art was never offered to it); the opening card draws the art (opening_art_sha256 =
    the sha, the label declared). The art is fetched ONCE."""
    import hashlib

    from app.schemas.marketing import AssetRegisterRequest
    from marketing import cards
    from marketing import render as rd

    data = _art_jpeg()
    sha = hashlib.sha256(data).hexdigest()
    be, script, dl = _template_world(tmp_path, art=data)
    seen: Dict[str, Any] = {}
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "download", dl)
    monkeypatch.setattr(rd, "produce_video", _video_fake(seen))
    caplog.set_level(logging.INFO, logger="marketing.render")
    assert m.main() == 0, be.patches[-1]
    assert be.run["status"] == "media_ready"
    assert [u for u, _k in dl.calls if "/art/" in u] == [script["art"]["url"]]          # once for the stage
    img_md, vid_md = _art_assets(be)
    assert img_md["art_sha256"] is None and "art_skipped" not in img_md
    assert cards.ART_LABEL not in img_md["onscreen_text"]
    assert vid_md["opening_art_sha256"] == sha and cards.ART_LABEL in vid_md["onscreen_text"]
    assert "opening_art_skipped" not in vid_md
    _server_accepts(img_md, "art_sha256", sha)
    _server_accepts(vid_md, "opening_art_sha256", sha)
    for reg in be.registered:
        AssetRegisterRequest.model_validate(reg)
    assert any("art run_id=" in r.getMessage() and "drawn_on=cover" in r.getMessage() for r in caplog.records)


def test_a_feature_day_draws_its_art_on_the_picture_and_the_cover(m, monkeypatch, env, tmp_path):
    import hashlib

    from app.schemas.marketing import AssetRegisterRequest
    from marketing import cards
    from marketing import render as rd

    data = _art_jpeg()
    sha = hashlib.sha256(data).hexdigest()
    be, script, dl = _template_world(tmp_path, art=data, feature=True)
    seen: Dict[str, Any] = {}
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "download", dl)
    monkeypatch.setattr(rd, "produce_video", _video_fake(seen))
    assert m.main() == 0, be.patches[-1]
    img_md, vid_md = _art_assets(be)
    assert img_md["image_layout"] == "feature"
    assert img_md["art_sha256"] == vid_md["opening_art_sha256"] == sha
    assert img_md["onscreen_text"][-2:] == [cards.ART_LABEL, cards.BRAND_ROW_WORD]       # news-v23: the brand last
    assert cards.ART_LABEL in vid_md["onscreen_text"]
    _server_accepts(img_md, "art_sha256", sha)
    _server_accepts(vid_md, "opening_art_sha256", sha)
    for reg in be.registered:
        AssetRegisterRequest.model_validate(reg)
    assert len([u for u, _k in dl.calls if "/art/" in u]) == 1


def test_art_that_does_not_verify_is_no_art_and_every_surface_declares_none(m, monkeypatch, env, tmp_path, caplog):
    """The object behind the content address is not the art (a sha mismatch): ERROR, and the day is TODAY'S media —
    both surfaces declare None and no label (what the server accepts: art is never required), media_ready."""
    from marketing import cards
    from marketing import render as rd

    be, script, dl = _template_world(tmp_path, art=_art_jpeg(), art_object=_art_jpeg(shift=9), feature=True)
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "download", dl)
    monkeypatch.setattr(rd, "produce_video", _video_fake({}))
    caplog.set_level(logging.WARNING, logger="marketing.art")
    assert m.main() == 0
    assert be.run["status"] == "media_ready"
    assert any(r.levelno == logging.ERROR and "sha256" in r.getMessage() for r in caplog.records)
    img_md, vid_md = _art_assets(be)
    assert img_md["art_sha256"] is None and vid_md["opening_art_sha256"] is None
    assert cards.ART_LABEL not in img_md["onscreen_text"] + vid_md["onscreen_text"]
    _server_accepts(img_md, "art_sha256", script["art"]["sha256"])
    _server_accepts(vid_md, "opening_art_sha256", script["art"]["sha256"])


def test_a_template_day_without_art_registers_todays_media_declaring_none(m, monkeypatch, env, tmp_path):
    """The switch off (no `art` in the read-back): nothing is fetched for art, both surfaces declare None."""
    from marketing import cards
    from marketing import render as rd

    be, script, dl = _template_world(tmp_path)
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "download", dl)
    monkeypatch.setattr(rd, "produce_video", _video_fake({}))
    assert m.main() == 0
    assert not [u for u, _k in dl.calls if "/art/" in u]
    img_md, vid_md = _art_assets(be)
    assert img_md["art_sha256"] is None and vid_md["opening_art_sha256"] is None
    assert "art_skipped" not in img_md and "opening_art_skipped" not in vid_md
    assert cards.ART_LABEL not in img_md["onscreen_text"] + vid_md["onscreen_text"]


def test_the_art_is_fetched_only_for_a_template_with_a_surface_that_can_draw_it(tmp_path, caplog, monkeypatch):
    """`render._art_image`: no art in the read-back → nothing; a LESSON carrying art → WARNING, ignored, never fetched;
    a template whose day has no video and no feature picture → not fetched; a template with a video → resolved."""
    from marketing import render as rd

    data = _art_jpeg()
    entry = _art_entry(data)
    dl = _Downloads({entry["url"]: data})
    listing = {"assets": [{"id": "a1", "public_url": f"https://{_TPL_HOST}/storage/v1/object/public/marketing-media/"
                                                     "2026-09-17/manifest.json"}]}
    caplog.set_level(logging.INFO, logger="marketing.render")
    common = dict(dest_dir=tmp_path, run_id="run-1")
    monkeypatch.setattr(rd, "download", dl)
    assert rd._art_image({"authorship": "template"}, listing, template=True, need_video=True, need_image=True,
                         **common) is None
    assert rd._art_image({"art": entry}, listing, template=False, need_video=True, need_image=True, **common) is None
    assert any("lesson script carries art" in r.getMessage() for r in caplog.records)
    rows = {"art": entry, "image_spec": {"layout": "rows"}}
    assert rd._art_image(rows, listing, template=True, need_video=False, need_image=True, **common) is None
    assert any("no medium of the day draws it" in r.getMessage() for r in caplog.records)
    assert not dl.calls
    feature = {"art": entry, "image_spec": {"layout": "feature"}}
    got = rd._art_image(feature, listing, template=True, need_video=False, need_image=True, **common)
    assert got is not None and got.sha256 == entry["sha256"]
    got = rd._art_image(rows, listing, template=True, need_video=True, need_image=True, **common)
    assert got is not None and len(dl.calls) == 2
    assert rd.picture_draws_art({"image_spec": {"layout": "feature"}}) is True
    for script in ({"image_spec": {"layout": "rows"}}, {"image_spec": None}, {}, None):
        assert rd.picture_draws_art(script) is False


def test_the_stage_keys_both_media_on_the_art_it_draws(m, monkeypatch, env, tmp_path):
    """The rendered stage's own keys (not just the key functions): the same feature day with no art, art A and art B
    registers three different picture keys and three different video keys — an earlier attempt's media is reused
    only for the same art."""
    from marketing import render as rd

    keys = []
    for art in (None, _art_jpeg(), _art_jpeg(shift=17)):
        work = tmp_path / str(len(keys))
        work.mkdir()
        be, _script, dl = _template_world(work, art=art, feature=True)
        _wire(m, monkeypatch, be)
        monkeypatch.setattr(rd, "download", dl)
        monkeypatch.setattr(rd, "produce_video", _video_fake({}))
        assert m.main() == 0
        img_md, vid_md = _art_assets(be)
        assert (img_md["art_sha256"] is None) is (art is None) and (vid_md["opening_art_sha256"] is None) is (art is None)
        keys.append((img_md["render_key"], vid_md["render_key"]))
    assert len({k[0] for k in keys}) == 3 and len({k[1] for k in keys}) == 3


def test_the_render_keys_carry_the_art():
    """A picture offered other art, or a cover drawing other art, is another object — never a stale reuse; no art
    keys the same every time."""
    from marketing import render as rd

    base = dict(texts=["K", "F"], card_version="c", layout_engine="basic", max_bytes=950_000)
    k0, ka, kb = (rd.image_render_key(**base, **({"art": a} if a else {})) for a in (None, "a" * 64, "b" * 64))
    assert len({k0, ka, kb}) == 3 and k0 == rd.image_render_key(**base, art=None) and ka == rd.image_render_key(
        **base, art="a" * 64)
    vbase = dict(audio_sha256="0" * 64, words=[], card_texts=[["x"]], threads=2, card_version="c", video_version="v",
                 max_seconds=75.0, layout_engine="basic")
    v0, va, vb = (rd.render_key(**vbase, opening_art=a) for a in (None, "a" * 64, "b" * 64))
    assert len({v0, va, vb}) == 3 and v0 == rd.render_key(**vbase)
    with pytest.raises(ValueError):
        rd.image_render_key(**base, art=7)
    with pytest.raises(ValueError):
        rd.render_key(**vbase, opening_art=b"a")


def test_a_template_script_with_a_contract_breach_fails_the_run_loudly(m, monkeypatch, env, tmp_path):
    from marketing import render as rd

    for over, needle in (({"image_spec": None}, "image_spec"), ({"video_layout": None}, "video_layout"),
                         ({"opening_card": None}, "opening_card"), ({"authorship": "robot"}, "authorship")):
        be, script, dl = _template_world(tmp_path)
        be.script_states[0]["script"] = dict(script, **over)
        _wire(m, monkeypatch, be)
        monkeypatch.setattr(rd, "download", dl)
        monkeypatch.setattr(rd, "produce_video", _video_fake({}))
        assert m.main() == 1, over
        closing = _closing_patch(be)
        assert closing["status"] == "failed" and needle in closing["last_error"], (over, closing)
        assert be.posts_bodies == [] and not [a for a in be.assets.values() if a["kind"] in ("card", "video")]


def test_a_lesson_day_calls_the_drop_1_render_keyword_for_keyword(m, monkeypatch, env):
    """A lesson never passes hook_card (the drop-1 fakes and callers keep working) and fetches no logo."""
    from marketing import render as rd

    calls: List[Dict[str, Any]] = []
    downloads: List[str] = []

    def spy(**kw):
        calls.append(kw)
        return _fake_produce_video(**kw)

    be = _video_backend()
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "produce_video", spy)
    monkeypatch.setattr(rd, "download", lambda url, **k: downloads.append(url) or _FAKE_M4A)
    assert m.main() == 0
    (kw,) = calls
    assert "hook_card" not in kw and [s.kind for s in kw["specs"]] == ["text", "text", "disclaimer"]
    assert len(downloads) == 1 and "/logos/" not in downloads[0]     # the narration only


def test_an_image_only_template_day_places_the_bucket_from_the_manifest_and_never_narrates(
        m, monkeypatch, env, tmp_path):
    """No video outlet → no narration; the bucket origin then comes from another ready asset of the
    run (the preflight manifest), so the logos still verify and draw."""
    from app.services.marketing import template_onscreen as tos
    from marketing import render as rd
    from marketing import voice as vc

    be, script, dl = _template_world(tmp_path)
    script = dict(script, outlets=["bluesky", "x"], post_formats={"bluesky": "image", "x": "image"})
    be.script_states[0]["script"] = script
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "download", dl)
    monkeypatch.setattr(vc, "run_child", lambda *a, **k: (_ for _ in ()).throw(AssertionError("narrated")))
    assert m.main() == 0
    assert not [a for a in be.assets.values() if a["kind"] in ("audio", "video")]
    (card,) = [a for a in be.assets.values() if a["kind"] == "card"]
    assert card["metadata"]["logos"] == [[e["key"], e["sha256"]] for e in script["logos"]]
    from app.schemas.marketing import PICTURE_BRAND_TEXT

    allowed = (set(tos.image_strings(script["image_spec"], script["logos"])) | {script["image_footer"]}
               | set(PICTURE_BRAND_TEXT))                                   # news-v23: the brand row's word
    assert set(card["metadata"]["onscreen_text"]) <= allowed
    assert sorted(u for u, _k in dl.calls) == sorted(e["url"] for e in script["logos"])
    assert be.run["status"] == "media_ready"


# ── review round 2: the logo download's phase caps, and the bytes counted are the wire's ────────────


def _serve_once(delay_headers: float, body: bytes):
    """A one-shot loopback HTTP server that waits `delay_headers` seconds after the request before it
    sends ANY response byte (a cold CDN fetching the object from its origin), then answers 200 with
    `body`. Returns (port, stop, thread, server)."""
    import socket
    import threading

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    stop = threading.Event()

    def serve():
        try:
            conn, _ = server.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(10)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            if stop.wait(delay_headers):
                return
            try:
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: "
                             + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
            except OSError:
                pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return server.getsockname()[1], stop, thread, server


def test_a_logo_whose_first_byte_takes_1_5_seconds_still_draws(tmp_path, caplog):
    """Review round 2 (low): every httpx phase used to get share / 4 = 1.25 s, so a cold CDN that took
    1.3 s to its first byte turned a real logo into a wordmark with ~59 s of the budget unused. Now
    connect / TLS / write keep the quarter and every read gets the rest of the share (3.75 s): the real
    `render.download`, over a loopback socket whose headers come after 1.5 s, returns the logo, which
    verifies and is drawn. Mutation-checked by hand (2026-10-09): with the old even split this is a
    wordmark (httpx ReadTimeout after 1.25 s) and the test fails."""
    pytest.importorskip("PIL")
    import time as _time

    from marketing import logos as lg

    rd = _real_download()
    data = _png_bytes()
    entry = _logo_entry("AAA", "Alpha", data)
    port, stop, thread, server = _serve_once(1.5, data)
    seen: List[Dict[str, Any]] = []

    def download(url, **kw):              # the URL resolve_logos verified, served from the loopback host
        assert url == entry["url"]
        seen.append(kw)
        return rd.download(f"http://127.0.0.1:{port}/logos/x.png", **kw)

    caplog.set_level(logging.INFO, logger="marketing.logos")
    started = _time.monotonic()
    try:
        out = lg.resolve_logos({"logos": [entry]}, bucket_origin=_TPL_HOST, download=download, dest_dir=tmp_path)
    finally:
        stop.set()
        thread.join(timeout=5)
        server.close()
    assert out["AAA"] is not None and out["AAA"].read_bytes() == data, [r.getMessage() for r in caplog.records]
    assert _time.monotonic() - started >= 1.5                              # it really waited for the headers
    (kw,) = seen
    assert kw["max_seconds"] == 5.0 and kw["timeout"] == 1.25 and kw["read_timeout"] == 3.75


def test_the_logo_phase_caps_split_each_share_and_every_download_still_ends_inside_the_budget(tmp_path):
    """Connect / TLS / write: share / DOWNLOAD_PHASES each (never above the share); every read: the
    rest of the share. Every download here takes the worst a bounded one can
    (`worst_case_download_seconds` = share + one read = 1.75 × share) and still ends before the shared
    budget does, and the step's worst case still fits the render stage's margin."""
    from marketing import logos as lg

    data = _png_bytes()
    entries = [_logo_entry(f"K{i}", f"Company {i}", data) for i in range(14)]
    clock = {"t": 0.0}
    calls: List[Dict[str, float]] = []

    def worst(url, **kw):
        share = kw["max_seconds"]
        calls.append({"start": clock["t"], "share": share})
        assert kw["timeout"] == lg.connect_seconds(share) == share / 4 <= share
        assert kw["read_timeout"] == lg.read_seconds(share) == share - share / 4
        clock["t"] += lg.worst_case_download_seconds(share)
        return data

    out = lg.resolve_logos({"logos": entries}, bucket_origin=_TPL_HOST, download=worst, dest_dir=tmp_path,
                           monotonic=lambda: clock["t"])
    assert clock["t"] < lg.LOGOS_BUDGET_SECONDS
    assert calls and calls[0]["share"] == lg.LOGO_DOWNLOAD_TIMEOUT_SECONDS
    assert lg.worst_case_download_seconds(5.0) == 5.0 + 3.75
    for c in calls:
        left = lg.LOGOS_BUDGET_SECONDS - c["start"]
        assert c["start"] + lg.worst_case_download_seconds(c["share"]) <= lg.LOGOS_BUDGET_SECONDS
        assert lg.worst_case_download_seconds(c["share"]) <= 0.875 * left + 1e-9
    assert sum(1 for p in out.values() if p) == len(calls)


def test_the_render_download_gives_reads_their_own_cap_and_keeps_the_old_one_by_default(monkeypatch):
    """`timeout` caps the pool wait, connect and the write; `read_timeout` (default: `timeout`, the
    narration download's call is unchanged) caps every read."""
    rd = _real_download()
    real = httpx.Client
    seen: List[Any] = []

    def client(**kw):
        seen.append(kw["timeout"])
        return real(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"ok")), **kw)

    monkeypatch.setattr(httpx, "Client", client)
    assert rd.download("https://sb.example/a.png", max_bytes=10, timeout=1.25, read_timeout=3.75,
                       max_seconds=5.0) == b"ok"
    assert rd.download("https://sb.example/a.m4a", max_bytes=10, timeout=60) == b"ok"
    first, second = seen
    assert (first.connect, first.write, first.pool, first.read) == (1.25, 1.25, 1.25, 3.75)
    assert (second.connect, second.write, second.pool, second.read) == (60, 60, 60, 60)


class _CountedBody(httpx.SyncByteStream):
    """A streamed response body that records how many of its parts were read."""

    def __init__(self, parts: List[bytes]):
        self.parts = parts
        self.read = 0

    def __iter__(self):
        for part in self.parts:
            self.read += 1
            yield part


@pytest.mark.parametrize("encoding", ["gzip", "GZIP", "br", "deflate", "zstd", "identity, gzip", " gzip "])
def test_the_render_download_asks_for_identity_and_refuses_an_encoded_body_unread(monkeypatch, encoding):
    """Round 1's note on LOGO-2: `render.download` counted DECODED bytes, so a small gzip body could
    inflate far past the cap before the cap saw it. It now asks for `Accept-Encoding: identity` and
    refuses a content-encoded answer before reading a byte of its body."""
    import gzip

    rd = _real_download()
    real = httpx.Client
    body = _CountedBody([gzip.compress(b"\0" * 2_000_000)])
    asked: List[str] = []

    def handler(req):
        asked.append(req.headers.get("accept-encoding", ""))
        return httpx.Response(200, headers={"content-encoding": encoding}, stream=body)

    monkeypatch.setattr(httpx, "Client", functools.partial(real, transport=httpx.MockTransport(handler)))
    with pytest.raises(rd.RenderInputError, match="encoded response, refused unread"):
        rd.download("https://sb.example/a.png", max_bytes=512_000, timeout=1.0, max_seconds=5.0)
    assert asked == ["identity"] and body.read == 0


@pytest.mark.parametrize("headers", [{}, {"content-encoding": "identity"}, {"content-encoding": " Identity "}])
def test_the_render_download_reads_an_identity_body_raw_and_caps_the_wire_bytes(monkeypatch, headers):
    """The body is read RAW (iter_raw): the bytes counted against the cap are the bytes on the wire.
    `iter_bytes` (the decoding reader) is made to fail here, so reading through it again turns this
    red; the cap still holds at one byte over."""
    rd = _real_download()
    real = httpx.Client

    def no_decoding(self, *a, **k):
        raise AssertionError("the body was read through the decoding iterator")

    monkeypatch.setattr(httpx.Response, "iter_bytes", no_decoding)
    parts = [b"ab", b"cd"]
    monkeypatch.setattr(httpx, "Client", functools.partial(real, transport=httpx.MockTransport(
        lambda req: httpx.Response(200, headers=headers, stream=_CountedBody(list(parts))))))
    assert rd.download("https://sb.example/a.png", max_bytes=4, timeout=1.0, max_seconds=5.0) == b"abcd"
    with pytest.raises(rd.RenderInputError, match="exceeded 3 bytes"):
        rd.download("https://sb.example/a.png", max_bytes=3, timeout=1.0, max_seconds=5.0)


# ── Batch 2 (2026-10-19, "first seconds"): the frozen video features at the render stage ──────────
# The web freezes `video_features` per run and sends them, with the end card's CTA, in the script
# read-back (`WorkerScript.video_features` / `end_card_cta`). The worker draws a feature ONLY when the
# read-back carries it, declares every string a feature card drew, and keeps today's video — drop 1's
# keyword-for-keyword render call — for any read-back without one (an older web, a run frozen without).


def _feature_spy(seen: List[Dict[str, Any]]):
    """produce_video's stand-in for a features day: records its keywords, really draws every FEATURE card
    (Pillow, no ffmpeg — a hook / data card that could not be drawn would fail here), and answers like
    _fake_produce_video."""
    def produce(**kw):
        from marketing import cards
        from marketing import voice as vc

        seen.append(kw)
        font = str(Path(kw["fonts_dir"]) / "Inter-Bold.ttf")
        for spec in kw["specs"]:
            if spec.kind in ("hook", "data"):
                cards.render_card(spec, font_path=font, layout_engine=kw["layout_engine"])
        assert (Path(kw["workdir"]) / kw["audio_file"]).read_bytes() == _FAKE_M4A
        return _FAKE_MP4, kw["narration_seconds"] + vc.DISCLAIMER_CARD_SECONDS, list(range(len(kw["specs"])))
    return produce


def _lesson_day(m, monkeypatch, script: Dict[str, Any]):
    from marketing import render as rd

    be = FakeBackend(script_states=[{"status": "accepted", "source_ref": "journey:mr_market",
                                     "template_id": "case_story", "script": script}])
    seen: List[Dict[str, Any]] = []
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "produce_video", _feature_spy(seen))
    assert m.main() == 0, be.patches[-1:]
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    return be, seen, video["metadata"]


def _lesson_allowed(script: Dict[str, Any]) -> set:
    """The SERVER's allow-list for a lesson video (run_service._check_onscreen_text), from its own helpers."""
    from app.schemas.marketing import VIDEO_BRAND_TEXT
    from app.services.marketing import run_service as mrs

    from app.schemas.marketing import LESSON_BRAND_TEXT
    from app.services.marketing import post_copy

    allowed = set(VIDEO_BRAND_TEXT) | {script["disclaimer_card"]}
    allowed |= set(LESSON_BRAND_TEXT) | {post_copy.IMAGE_FOOTER_HEAD}      # news-v23: the kicker pill, the footer
    allowed |= {c[k] for c in script["cards"] for k in ("title", "body") if c.get(k)}
    if "hook_card" in mrs.frozen_video_features(script, template=False):
        allowed.add(mrs.hook_card_text(script))
    return allowed


def test_a_lesson_day_draws_its_frozen_hook_card_and_push_in_and_declares_both(m, monkeypatch, env):
    from app.schemas.marketing import AssetRegisterRequest
    from marketing import cards

    script = dict(_VIDEO_SCRIPT, video_features=["hook_card", "push_in"], end_card_cta=cards.CTA)
    be, (kw,), md = _lesson_day(m, monkeypatch, script)
    # the video OPENS on the hook card — the accepted hook, verbatim — alone over the narrated hook
    assert [s.kind for s in kw["specs"]] == ["hook", "text", "text", "disclaimer"]
    assert kw["specs"][0].title == script["hook"] and kw["hook_card"] is True and kw["push_in"] is True
    # every string drawn is declared, and every declared string is one the server allows for THIS run
    assert script["hook"] in md["onscreen_text"] and cards.CTA in md["onscreen_text"]
    assert cards.LEGACY_CTA not in md["onscreen_text"]
    assert set(md["onscreen_text"]) <= _lesson_allowed(script)
    assert md["video_features"] == ["hook_card", "push_in"]
    assert md["card_kinds"] == ["hook", "text", "text", "disclaimer"] and md["render_version"] == "render/v13"
    assert md["push_in"] is True and "push_in_fallback" not in md and md["data_card_slot"] is None
    for reg in be.registered:
        AssetRegisterRequest.model_validate(reg)
    assert be.run["status"] == "media_ready"


@pytest.mark.parametrize("over, cta", [
    ({}, "caydexinvest.com"),                                                   # an older web: neither key
    ({"video_features": [], "end_card_cta": "caydexinvest.com"}, "caydexinvest.com"),     # frozen without
    ({"video_features": [], "end_card_cta": "Search Caydex on the App Store"}, "Search Caydex on the App Store"),
    ({"video_features": None}, "caydexinvest.com"),
])
def test_without_frozen_features_a_lesson_is_todays_video_with_drop_1s_call(m, monkeypatch, env, over, cta):
    """Nothing frozen → no hook card, no push-in, and produce_video is called with drop 1's keywords
    exactly (an older worker fake still fits); the end card is the CTA the read-back names, the legacy
    one when it names none (the only one an older web's allow-list holds)."""
    from marketing import cards

    script = dict(_VIDEO_SCRIPT, **over)
    _be, (kw,), md = _lesson_day(m, monkeypatch, script)
    assert [s.kind for s in kw["specs"]] == ["text", "text", "disclaimer"]
    assert "hook_card" not in kw and "push_in" not in kw
    assert script["hook"] not in md["onscreen_text"]                   # the hook is caption-only, as before
    assert cta in md["onscreen_text"] and set(md["onscreen_text"]) & set(cards.END_CARD_CTAS) == {cta}
    assert set(md["onscreen_text"]) <= _lesson_allowed(script)
    assert md["video_features"] == [] and md["card_kinds"] == ["text", "text", "disclaimer"]


@pytest.mark.parametrize("features", ["push_in", ["data_card"], ["hook_card", "hook_card"], ["sparkles"],
                                      [1], {"push_in": True}])
def test_a_feature_list_that_does_not_read_back_is_todays_video(m, monkeypatch, env, caplog, features):
    """A value the web would never send (a string, a template feature on a lesson, a duplicate, an unknown
    name) is read as NO feature — logged ERROR, never half-trusted: today's video, never a failed day."""
    caplog.set_level(logging.ERROR, logger="marketing.cards")
    script = dict(_VIDEO_SCRIPT, video_features=features)
    be, (kw,), md = _lesson_day(m, monkeypatch, script)
    assert [s.kind for s in kw["specs"]] == ["text", "text", "disclaimer"]
    assert "hook_card" not in kw and "push_in" not in kw and md["video_features"] == []
    assert any("do not read back" in r.getMessage() for r in caplog.records)
    assert be.run["status"] == "media_ready"


def test_a_push_in_alone_moves_card_0_and_draws_nothing_new(m, monkeypatch, env):
    script = dict(_VIDEO_SCRIPT, video_features=["push_in"])
    _be, (kw,), md = _lesson_day(m, monkeypatch, script)
    assert [s.kind for s in kw["specs"]] == ["text", "text", "disclaimer"]
    assert kw["push_in"] is True and "hook_card" not in kw
    assert script["hook"] not in md["onscreen_text"] and md["video_features"] == ["push_in"]


def test_a_hook_card_that_cannot_be_drawn_opens_on_the_first_card_and_never_skips_the_day(
        m, monkeypatch, env, caplog):
    """A frozen hook card whose hook does not fit at the floor size (one 41-letter word) is left out with a
    WARNING: the video opens on its first content card as before, the hook is not declared, the hook's
    captions stay (no hook card hides them) — and the day goes on (never `unrenderable_text`)."""
    caplog.set_level(logging.WARNING, logger="marketing.cards")
    hook = "Supercalifragilisticexpialidociousnesses!"
    script = dict(_VIDEO_SCRIPT, hook=hook, video_features=["hook_card", "push_in"])
    be, (kw,), md = _lesson_day(m, monkeypatch, script)
    assert [s.kind for s in kw["specs"]] == ["text", "text", "disclaimer"]
    assert "hook_card" not in kw and kw["push_in"] is True
    assert hook not in md["onscreen_text"] and md["video_features"] == ["hook_card", "push_in"]
    assert md["card_kinds"] == ["text", "text", "disclaimer"]           # frozen vs drawn, side by side
    assert any("no hook card" in r.getMessage() for r in caplog.records)
    assert be.run["status"] == "media_ready"


@pytest.mark.parametrize("features", [["push_in"], ["hook_card", "push_in"]])
def test_a_features_video_is_reused_by_its_key_and_never_reused_for_another_feature_set(m, monkeypatch, env,
                                                                                        features):
    """The reuse key carries the frozen features and the card kinds: the same run re-claimed renders
    nothing again, while a ready video drawn WITHOUT them is never mistaken for the features video — even
    a push-in alone, which draws the very same cards and strings (only the key's features tell them apart)."""
    script = dict(_VIDEO_SCRIPT, video_features=features)
    be, seen, md = _lesson_day(m, monkeypatch, script)
    assert len(seen) == 1
    be.run.update({"status": "in_progress", "stage": "voiced"})
    be.run["metadata"].pop("video_asset_id")
    be.script_states = [{"status": "accepted", "script": script}]
    assert m.main() == 0
    assert len(seen) == 1 and len([a for a in be.assets.values() if a["kind"] == "video"]) == 1
    # The same run read back WITHOUT the features: its ready video is another render — drawn again.
    be.run.update({"status": "in_progress", "stage": "voiced"})
    be.run["metadata"].pop("video_asset_id")
    be.script_states = [{"status": "accepted", "script": dict(_VIDEO_SCRIPT)}]
    assert m.main() == 0
    assert len(seen) == 2 and "push_in" not in seen[1]
    keys = [r["metadata"]["render_key"] for r in be.registered if r["kind"] == "video"]
    assert keys[0] == md["render_key"] and len(keys) == 2 and keys[1] != keys[0]


def _template_with(tmp_path, **over):
    be, script, dl = _template_world(tmp_path)
    script = dict(script, **over)
    be.script_states[0]["script"] = script
    return be, script, dl


def _template_allowed(script: Dict[str, Any]) -> set:
    """The SERVER's allow-list for a template video (run_service._check_onscreen_text), from its own helpers."""
    from app.schemas.marketing import VIDEO_BRAND_TEXT
    from app.services.marketing import run_service as mrs
    from app.services.marketing import template_onscreen as tos

    allowed = set(VIDEO_BRAND_TEXT) | {script["disclaimer_card"]}
    allowed |= {c[k] for c in script["cards"] for k in ("title", "body") if c.get(k)}
    allowed |= set(tos.opening_strings(script["opening_card"], script["logos"]))
    if script.get("image_footer") and mrs.picture_footer_problem(script, template=True) is None:
        allowed.add(script["image_footer"])                                # news-v23: every card's short footer
    if "data_card" in mrs.frozen_video_features(script, template=True):
        allowed |= set(mrs.data_card_strings(script) or [])
    return allowed


def test_a_template_day_draws_its_frozen_data_card_in_place_of_the_card_the_web_names(m, monkeypatch, env,
                                                                                      tmp_path):
    from marketing import cards
    from marketing import render as rd

    be, script, dl = _template_with(tmp_path, video_features=["data_card", "push_in"], end_card_cta=cards.CTA,
                                    data_card_slot=1)
    seen: List[Dict[str, Any]] = []
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "download", dl)
    monkeypatch.setattr(rd, "produce_video", _feature_spy(seen))
    assert m.main() == 0, be.patches[-1:]
    (kw,) = seen
    assert [s.kind for s in kw["specs"]] == ["opening", "text", "data", "text", "text", "disclaimer"]
    assert kw["hook_card"] is True and kw["push_in"] is True              # the opening card, alone over the hook
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    md = video["metadata"]
    data_strings = list(kw["specs"][2].image.strings)
    assert script["image_footer"] in data_strings and script["image_spec"]["title"] in data_strings
    assert set(data_strings) <= set(md["onscreen_text"])                  # the data card declares what it drew
    assert set(md["onscreen_text"]) <= _template_allowed(script)
    assert script["cards"][1]["title"] not in md["onscreen_text"]         # the card it replaced is gone…
    assert {script["cards"][i]["title"] for i in (0, 2, 3)} <= set(md["onscreen_text"])   # …the hedge stays
    assert cards.CTA in md["onscreen_text"] and md["video_features"] == ["data_card", "push_in"]
    assert md["card_kinds"] == ["opening", "text", "data", "text", "text", "disclaimer"]
    assert md["data_card_slot"] == 1 and md["push_in"] is True
    # the post image itself is unchanged by the video's features
    (card,) = [a for a in be.assets.values() if a["kind"] == "card"]
    assert card["metadata"]["image_layout"] == "rows" and be.run["status"] == "media_ready"


def test_a_template_day_without_frozen_features_keeps_its_last_text_card(m, monkeypatch, env, tmp_path):
    from marketing import render as rd

    be, script, dl = _template_with(tmp_path, video_features=[], end_card_cta=None)
    seen: List[Dict[str, Any]] = []
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "download", dl)
    monkeypatch.setattr(rd, "produce_video", _feature_spy(seen))
    assert m.main() == 0
    (kw,) = seen
    assert [s.kind for s in kw["specs"]] == ["opening", "text", "text", "text", "text", "disclaimer"]
    assert kw["hook_card"] is True and "push_in" not in kw
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    md = video["metadata"]
    assert script["image_spec"]["title"] not in md["onscreen_text"] and "caydexinvest.com" in md["onscreen_text"]
    assert set(md["onscreen_text"]) <= _template_allowed(script)


def test_a_template_day_whose_read_back_names_no_slot_keeps_every_text_card(m, monkeypatch, env, tmp_path, caplog):
    """CARDS-B2-1: a read-back with data_card frozen but no `data_card_slot` (a web that predates the slot)
    draws no data card — never the last card by default, which is often the template's hedge — logged,
    and the day goes on."""
    from marketing import render as rd

    caplog.set_level(logging.WARNING, logger="marketing.cards")
    be, script, dl = _template_with(tmp_path, video_features=["data_card", "push_in"], data_card_slot=None)
    seen: List[Dict[str, Any]] = []
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "download", dl)
    monkeypatch.setattr(rd, "produce_video", _feature_spy(seen))
    assert m.main() == 0
    (kw,) = seen
    assert [s.kind for s in kw["specs"]] == ["opening", "text", "text", "text", "text", "disclaimer"]
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    md = video["metadata"]
    assert md["data_card_slot"] is None and md["video_features"] == ["data_card", "push_in"]
    # news-v23: the short footer is every template card's own line; no string ONLY the picture holds is drawn (the
    # e2e twin's check — `image_spec["lines"]` was vacuous here: a rows picture has no "lines")
    from app.services.marketing import template_onscreen as tos

    picture_only = (set(tos.image_strings(script["image_spec"], script["logos"]))
                    - set(tos.opening_strings(script["opening_card"], script["logos"])) - {script["image_footer"]})
    assert picture_only and not picture_only & set(md["onscreen_text"])
    assert set(md["onscreen_text"]) <= _template_allowed(script)
    assert any("names no data_card_slot" in r.getMessage() for r in caplog.records)
    assert be.run["status"] == "media_ready"


def test_the_reuse_key_tells_one_data_card_slot_from_another(m, monkeypatch, env, tmp_path):
    """The same run read back with ANOTHER slot is another render (another card replaced): never reused."""
    from marketing import render as rd

    be, script, dl = _template_with(tmp_path, video_features=["data_card"], data_card_slot=1)
    seen: List[Dict[str, Any]] = []
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "download", dl)
    monkeypatch.setattr(rd, "produce_video", _feature_spy(seen))
    assert m.main() == 0 and len(seen) == 1
    for slot, renders in ((1, 1), (0, 2)):                     # the same slot is reused; another is drawn
        be.run.update({"status": "in_progress", "stage": "voiced"})
        be.run["metadata"].pop("video_asset_id")
        be.script_states = [{"status": "accepted", "script": dict(script, data_card_slot=slot)}]
        assert m.main() == 0 and len(seen) == renders, slot
    keys = [r["metadata"]["render_key"] for r in be.registered if r["kind"] == "video"]
    assert len(keys) == 2 and keys[0] != keys[1]
    assert [r["metadata"]["data_card_slot"] for r in be.registered if r["kind"] == "video"] == [1, 0]


# B2V-1 — the push-in follows push_in ITSELF, never "any feature frozen": a run frozen with the cards alone
# (MARKETING_VIDEO_FEATURES="hook_card,data_card") still draws its cards and keeps card 0 still.

def test_a_lesson_with_only_its_hook_card_frozen_never_pushes_in(m, monkeypatch, env):
    script = dict(_VIDEO_SCRIPT, video_features=["hook_card"], end_card_cta="Search Caydex on the App Store")
    _be, (kw,), md = _lesson_day(m, monkeypatch, script)
    assert [s.kind for s in kw["specs"]] == ["hook", "text", "text", "disclaimer"] and kw["hook_card"] is True
    assert "push_in" not in kw and md["push_in"] is False and md["video_features"] == ["hook_card"]


def test_a_template_with_only_its_data_card_frozen_never_pushes_in(m, monkeypatch, env, tmp_path):
    from marketing import render as rd

    be, _script, dl = _template_with(tmp_path, video_features=["data_card"], data_card_slot=0)
    seen: List[Dict[str, Any]] = []
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "download", dl)
    monkeypatch.setattr(rd, "produce_video", _feature_spy(seen))
    assert m.main() == 0
    (kw,) = seen
    assert [s.kind for s in kw["specs"]] == ["opening", "data", "text", "text", "text", "disclaimer"]
    assert kw["hook_card"] is True and "push_in" not in kw
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    assert video["metadata"]["push_in"] is False and video["metadata"]["data_card_slot"] == 0


# B2V-5 — the registered card kinds are the cards the video SHOWS: a short narration drops trailing text cards
# (video.timeline), and the metadata reads "frozen vs drawn" side by side only if it lists what was drawn.

def test_the_registered_card_kinds_and_strings_are_the_shown_cards_only(m, monkeypatch, env):
    from marketing import render as rd
    from marketing import voice as vc

    def produce(**kw):
        n = len(kw["specs"])
        shown = [0, 1, n - 1]                                   # the timeline dropped the trailing text card
        return _FAKE_MP4, kw["narration_seconds"] + vc.DISCLAIMER_CARD_SECONDS, shown

    script = dict(_VIDEO_SCRIPT, video_features=["hook_card"])
    be = FakeBackend(script_states=[{"status": "accepted", "source_ref": "journey:mr_market",
                                     "template_id": "case_story", "script": script}])
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "produce_video", produce)
    assert m.main() == 0
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    md = video["metadata"]
    assert md["card_kinds"] == ["hook", "text", "disclaimer"] and md["cards_shown"] == 3
    dropped = script["cards"][1]
    assert dropped["title"] not in md["onscreen_text"] and dropped["body"] not in md["onscreen_text"]
    assert script["hook"] in md["onscreen_text"] and script["cards"][0]["title"] in md["onscreen_text"]


# B2-PUSHIN-NO-FALLBACK — the push-in is frozen into the run at write time, so a push-in render that fails
# (ffmpeg exits non-zero, or its output fails the gate) is rendered ONCE more without it, inside the same
# ffmpeg budget: card 0 still, the same strings, its own key, the metadata saying so. A timeout or the memory
# limit is not retried (a still card 0 would hit it too), and a run that froze no push-in never falls back.


class _RenderClock:
    """`render._monotonic`: advanced by the fake renders, so the shared ffmpeg budget is exact."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _failing_push_in(seen: List[Dict[str, Any]], exc: BaseException, clock: _RenderClock, took: float = 7.0):
    """produce_video for a push-in day: a call WITH push_in takes `took` seconds and raises `exc`; a call
    without it renders (records its keywords, like _feature_spy)."""
    spy = _feature_spy(seen)

    def produce(**kw):
        if kw.get("push_in"):
            seen.append(kw)
            clock.t += took
            raise exc
        clock.t += 3.0
        return spy(**kw)
    return produce


def _push_in_day(m, monkeypatch, exc: BaseException, *, took: float = 7.0, features=("hook_card", "push_in")):
    from marketing import render as rd

    clock = _RenderClock()
    script = dict(_VIDEO_SCRIPT, video_features=list(features), end_card_cta="Search Caydex on the App Store")
    be = FakeBackend(script_states=[{"status": "accepted", "source_ref": "journey:mr_market",
                                     "template_id": "case_story", "script": script}])
    seen: List[Dict[str, Any]] = []
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "_monotonic", clock)
    monkeypatch.setattr(rd, "produce_video", _failing_push_in(seen, exc, clock, took))
    be.exit_code = m.main()                 # 0: the day rendered; 1: the pipeline failed (the run closed failed)
    return be, seen, script


@pytest.mark.parametrize("exc_name", ["RenderFailed", "RenderRejected"])
def test_a_failed_push_in_render_falls_back_once_to_a_still_card_0(m, monkeypatch, env, caplog, exc_name):
    from app.schemas.marketing import AssetRegisterRequest
    from marketing import video as vid

    caplog.set_level(logging.ERROR, logger="marketing.render")
    exc = getattr(vid, exc_name)("run run-1: No such filter: 'zoompan'")
    be, seen, script = _push_in_day(m, monkeypatch, exc, took=7.0)
    assert be.exit_code == 0
    first, second = seen
    assert first["push_in"] is True and "ffmpeg_timeout" not in first
    assert "push_in" not in second and second["hook_card"] is True and second["specs"] == first["specs"]
    # the fallback gets what is left of ONE ffmpeg budget: the stage's worst case still holds
    assert second["ffmpeg_timeout"] == pytest.approx(vid.RENDER_TIMEOUT_SECONDS - 7.0)
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    md = video["metadata"]
    assert md["push_in"] is False and md["video_features"] == ["hook_card", "push_in"]      # frozen vs applied
    assert md["push_in_fallback"].startswith(f"{exc_name}: ") and "zoompan" in md["push_in_fallback"]
    assert md["card_kinds"] == ["hook", "text", "text", "disclaimer"] and script["hook"] in md["onscreen_text"]
    assert set(md["onscreen_text"]) <= _lesson_allowed(script)          # the strings are the push-in's own
    for reg in be.registered:
        AssetRegisterRequest.model_validate(reg)
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any("FALLBACK" in e and "render with push_in failed" in e and "WITHOUT them" in e for e in errors), errors
    assert be.run["status"] == "media_ready"


def test_the_fallback_has_its_own_key_and_a_re_claim_reuses_it(m, monkeypatch, env):
    """The fallback video is keyed with the features it really rendered (minus push_in) — never the push-in
    key, so a later push-in that works is not mistaken for it — and a re-claimed run whose checkpoint was lost
    reuses it instead of failing the push-in again."""
    from marketing import video as vid

    from marketing import render as rd

    be, seen, script = _push_in_day(m, monkeypatch, vid.RenderFailed("run run-1: ffmpeg exited 1"))
    assert be.exit_code == 0
    (fallback,) = [r for r in be.registered if r["kind"] == "video"]
    ok_be = FakeBackend(script_states=[{"status": "accepted", "source_ref": "journey:mr_market",
                                        "template_id": "case_story", "script": script}])
    _wire(m, monkeypatch, ok_be)
    monkeypatch.setattr(rd, "produce_video", _feature_spy([]))
    assert m.main() == 0
    (pushed,) = [r for r in ok_be.registered if r["kind"] == "video"]
    assert pushed["metadata"]["push_in"] is True
    assert pushed["metadata"]["render_key"] != fallback["metadata"]["render_key"]
    # the failed run, re-claimed before its checkpoint: the fallback video IS the render — nothing is drawn
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "produce_video", _failing_push_in(seen, vid.RenderFailed("again"), _RenderClock()))
    be.run.update({"status": "in_progress", "stage": "voiced"})
    be.run["metadata"].pop("video_asset_id")
    be.script_states = [{"status": "accepted", "script": script}]
    assert m.main() == 0
    assert len(seen) == 2 and len([a for a in be.assets.values() if a["kind"] == "video"]) == 1
    assert be.run["status"] == "media_ready"


@pytest.mark.parametrize("exc_name", ["RenderTimeout", "RenderOOM"])
def test_a_push_in_render_that_timed_out_or_ran_out_of_memory_is_not_retried(m, monkeypatch, env, exc_name):
    from marketing import video as vid

    be, seen, _script = _push_in_day(m, monkeypatch, getattr(vid, exc_name)("run run-1: killed"))
    assert be.exit_code == 1 and len(seen) == 1 and seen[0]["push_in"] is True    # no second render
    assert not [a for a in be.assets.values() if a["kind"] == "video"]
    assert be.run["status"] == "failed" and "killed" in _closing_patch(be)["last_error"]


def test_a_card_that_cannot_fit_in_the_push_in_render_skips_the_day_without_a_fallback(m, monkeypatch, env, caplog):
    """Review VAC-3: only the push-in's own failures (RenderFailed / RenderRejected) fall back. A card that cannot
    fit (`cards.CardOverflow` → SkipRun `unrenderable_text`) is the day's content — the same on every render — so
    the day skips after ONE render, with no FALLBACK ERROR (a catch widened to Exception logged a false fallback
    and rendered twice, with every other test green)."""
    from marketing import cards

    caplog.set_level(logging.ERROR, logger="marketing.render")
    be, seen, _script = _push_in_day(m, monkeypatch, cards.CardOverflow("one word wider than the zone"))
    assert be.exit_code == 0 and len(seen) == 1 and seen[0]["push_in"] is True    # no second render
    assert be.run["status"] == "skipped" and be.run["metadata"]["skip_reason"] == "unrenderable_text"
    assert not [a for a in be.assets.values() if a["kind"] == "video"] and be.posts_bodies == []
    assert not [r.getMessage() for r in caplog.records if "FALLBACK" in r.getMessage()]


def test_a_run_that_froze_no_push_in_never_falls_back(m, monkeypatch, env):
    """Only the push-in is insured: a still render that fails fails as before (the next tick retries)."""
    from marketing import render as rd
    from marketing import video as vid

    calls: List[Dict[str, Any]] = []

    def produce(**kw):
        calls.append(kw)
        raise vid.RenderFailed("run run-1: ffmpeg exited 1")

    script = dict(_VIDEO_SCRIPT, video_features=["hook_card"])
    be = FakeBackend(script_states=[{"status": "accepted", "source_ref": "journey:mr_market",
                                     "template_id": "case_story", "script": script}])
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "produce_video", produce)
    assert m.main() == 1
    assert len(calls) == 1 and be.run["status"] == "failed" and "exited 1" in _closing_patch(be)["last_error"]


def test_no_fallback_without_enough_of_the_ffmpeg_budget_left(m, monkeypatch, env, caplog):
    """A push-in render that failed late leaves less than PUSH_IN_FALLBACK_MIN_SECONDS of the shared budget:
    the first failure stands (ERROR), never a second render past the stage's worst case."""
    from marketing import render as rd
    from marketing import video as vid

    caplog.set_level(logging.ERROR, logger="marketing.render")
    took = vid.RENDER_TIMEOUT_SECONDS - rd.PUSH_IN_FALLBACK_MIN_SECONDS + 1.0
    be, seen, _script = _push_in_day(m, monkeypatch, vid.RenderRejected("run run-1: duration 0.0s"), took=took)
    assert be.exit_code == 1 and len(seen) == 1 and be.run["status"] == "failed"
    assert any("NO fallback" in r.getMessage() for r in caplog.records)
    # …and exactly at the minimum, it still falls back
    be, seen, _script = _push_in_day(m, monkeypatch, vid.RenderRejected("run run-1: duration 0.0s"),
                                     took=vid.RENDER_TIMEOUT_SECONDS - rd.PUSH_IN_FALLBACK_MIN_SECONDS)
    assert len(seen) == 2 and seen[1]["ffmpeg_timeout"] == pytest.approx(rd.PUSH_IN_FALLBACK_MIN_SECONDS)
    assert be.exit_code == 0 and be.run["status"] == "media_ready"


def test_a_fallback_that_fails_too_fails_the_render(m, monkeypatch, env):
    from marketing import render as rd
    from marketing import video as vid

    calls: List[Dict[str, Any]] = []

    def produce(**kw):
        calls.append(kw)
        raise vid.RenderFailed(f"run run-1: attempt {len(calls)} exited 1")

    script = dict(_VIDEO_SCRIPT, video_features=["push_in"])
    be = FakeBackend(script_states=[{"status": "accepted", "source_ref": "journey:mr_market",
                                     "template_id": "case_story", "script": script}])
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "produce_video", produce)
    assert m.main() == 1
    assert len(calls) == 2 and calls[0]["push_in"] is True and "push_in" not in calls[1]
    assert be.run["status"] == "failed" and "attempt 2" in _closing_patch(be)["last_error"]
    assert not [a for a in be.assets.values() if a["kind"] == "video"]


def test_the_shared_ffmpeg_budget_keeps_the_stage_inside_its_worst_case():
    """The fallback's ffmpeg gets RENDER_TIMEOUT_SECONDS minus everything the failed attempt took, so the two
    renders together never outlast ONE render's share of video.worst_case_seconds (cards + 2 probes + ffmpeg)."""
    from marketing import render as rd
    from marketing import video as vid

    one_render = vid.RENDER_TIMEOUT_SECONDS + 2 * vid.PROBE_TIMEOUT_SECONDS + vid.CARD_RENDER_SECONDS
    for took in (0.5, 30.0, 120.0, vid.RENDER_TIMEOUT_SECONDS - rd.PUSH_IN_FALLBACK_MIN_SECONDS):
        left = vid.RENDER_TIMEOUT_SECONDS - took
        fallback_worst = vid.CARD_RENDER_SECONDS + 2 * vid.PROBE_TIMEOUT_SECONDS + left
        assert took + fallback_worst <= one_render
    assert 0 < rd.PUSH_IN_FALLBACK_MIN_SECONDS < vid.RENDER_TIMEOUT_SECONDS
    # 2026-12-06 (DESIGN §3.4): the ANIMATED Money Map runs on the SAME clock, first — at most ANIM_BUDGET_SECONDS of
    # it (its plan, probes and encodes inside one absolute deadline); today's static build-up video after a failed
    # animation gets what it left, and that render's effects fallback what both left: never a second 300 s.
    assert 0 < rd.ANIM_BUDGET_SECONDS <= vid.RENDER_TIMEOUT_SECONDS / 2
    # after an animation that used its whole share, the static render's effects fallback still fits its minimum
    assert vid.RENDER_TIMEOUT_SECONDS - rd.ANIM_BUDGET_SECONDS >= rd.PUSH_IN_FALLBACK_MIN_SECONDS
    for anim_took in (0.5, 75.0, rd.ANIM_BUDGET_SECONDS):
        static_left = vid.RENDER_TIMEOUT_SECONDS - anim_took
        for static_took in (0.5, 30.0, static_left - rd.PUSH_IN_FALLBACK_MIN_SECONDS):
            static_worst = vid.CARD_RENDER_SECONDS + 2 * vid.PROBE_TIMEOUT_SECONDS + static_took
            fallback_left = vid.RENDER_TIMEOUT_SECONDS - (anim_took + static_worst)
            fallback_worst = vid.CARD_RENDER_SECONDS + 2 * vid.PROBE_TIMEOUT_SECONDS + fallback_left
            assert anim_took + static_worst + fallback_worst <= one_render
            assert anim_took + static_worst <= one_render     # no effects fallback: the static render alone


# ── news-v26 (owner decisions 2026-11-28): `video_v3` — the 13F build-up and the short end card, through the stages ──
#
# The voice stage narrates what `cards.narration_plan` plans (the build-up block's lines when its cover can be drawn,
# then the store line LAST); the render FENCES its narration against the read-back (`render.plan_video`), draws the
# cards that follow it — the build-up's frames timed one per line, the short end card started at the store line — and
# DECLARES both (`metadata.build_up` / `end_line`), which the SERVER's own fence then accepts
# (`run_service._check_declared_timeline`).


def _v26_spy(seen: List[Dict[str, Any]]):
    """produce_video's stand-in for a news-v26 day: records its keywords, really lays out and draws EVERY card (Pillow,
    no ffmpeg — a frame or an end card that could not be drawn would fail here) and runs the REAL timeline the stage's
    keywords ask for (a timeline that refuses would fail here)."""
    def produce(**kw):
        from marketing import cards
        from marketing import render as rd
        from marketing import video as vd
        from marketing import voice as vc

        seen.append(kw)
        font = str(Path(kw["fonts_dir"]) / "Inter-Bold.ttf")
        for spec in kw["specs"]:
            cards.render_card(spec, font_path=font, layout_engine=kw["layout_engine"])
        end_line = kw.get("end_line")
        tail = (vc.DISCLAIMER_CARD_SECONDS if end_line is None
                else rd.end_line_tail(kw["words"], kw["narration_seconds"], end_line))
        if kw.get("build_up_rows") is not None:
            segs = vd.build_up_timeline(kw["words"], kw["build_up_rows"], kw["narration_seconds"], tail,
                                        end_line=end_line)
        else:
            segs = vd.timeline(kw["words"], len(kw["specs"]), kw["narration_seconds"], tail,
                               hook_card=cards.opens_on_hook_card(kw["specs"]),
                               **({} if end_line is None else {"end_line": end_line}))
        kw["segments"] = segs
        return _FAKE_MP4, segs[-1].end, sorted({s.card for s in segs})
    return produce


def _v26_runner(line_seconds: float = 2.5):
    """The Kokoro child's stand-in for a news-v26 day: a REAL 24 kHz WAV of `line_seconds` per line (pauses between),
    the per-line timings the child reports, the timed words — so the stage's store-line fit and the render's
    timelines run on a narration whose lines last as long as real ones."""
    import wave

    from marketing import timings as tm
    from marketing import voice as vc

    def run(lines, *, voice, speed, out_dir, heartbeat=None, timeout=None):
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        n = int(round(line_seconds * tm.SAMPLE_RATE))
        pause = b"\x00\x00" * int(tm.LINE_PAUSE_SECONDS * tm.SAMPLE_RATE)
        pcm = pause.join(b"\x01\x00" * n for _ in lines)
        with wave.open(str(out_dir / "narration.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(tm.SAMPLE_RATE)
            w.writeframes(pcm)
        per_line = tuple((tuple(tm.proportional(line.split(), 0.0, line_seconds)), line_seconds) for line in lines)
        words = tm.as_table(tm.assemble(list(lines), [(list(t), d) for t, d in per_line]))
        return vc.Narration(out_dir / "narration.wav", words, len(pcm) / 2 / tm.SAMPLE_RATE, speed, len(lines),
                            lines=tuple(lines), per_line=per_line)

    def encode(wav, out):
        with wave.open(str(wav), "rb") as w:
            return _FAKE_M4A, w.getnframes() / w.getframerate()

    return run, encode


def _v26_day(m, monkeypatch, script: Dict[str, Any], *, source_ref: str = "news:thirteen_f_spotlight:GOOGL",
             template_id: str = "thirteen_f_spotlight", line_seconds: float = 2.5):
    """A day of `script` through the worker's stages (claim → voiced → rendered → posts) on `_v26_runner`'s narration:
    (backend, produce_video's keywords, the video's metadata, the audio's metadata)."""
    from marketing import render as rd
    from marketing import voice as vc

    be = FakeBackend(script_states=[{"status": "accepted", "source_ref": source_ref,
                                     "template_id": template_id, "script": script}])
    seen: List[Dict[str, Any]] = []
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "produce_video", _v26_spy(seen))
    run, encode = _v26_runner(line_seconds)
    monkeypatch.setattr(vc, "run_child", run)
    monkeypatch.setattr(vc, "encode_m4a", encode)
    assert m.main() == 0, be.patches[-1:]
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    (audio,) = [a for a in be.assets.values() if a["kind"] == "audio"]
    return be, seen, video["metadata"], audio["metadata"]


def _v26_output(script: Dict[str, Any], state: str = "live") -> Dict[str, Any]:
    """The accepted OUTPUT behind a test read-back (what run_service checks the video against)."""
    import test_marketing_cards as TC
    from app.services.marketing import news_templates as T
    from app.services.marketing import post_copy

    out = T.compose(TC._alphabet_record(), run_date=TC._V26_DAY, store_state=state, allow_x_url=False)
    out["logos"] = script["logos"]
    out["video_features"] = list(script["video_features"])
    if "short_end" in script["video_features"]:
        out["end_card"] = post_copy.end_card(TC._V26_DAY, state)
    return out


def _v26_server_accepts(script, out, video_md, audio_md, state="live"):
    """The SERVER's own fence over what the worker registered: the declared timeline against the narration
    (`_check_declared_timeline`) and the drawn strings against its allow-list (opening strings, the cover footer, the
    end card's note and date, the brand text) — raising MarketingRequestInvalid on any mismatch."""
    import test_marketing_cards as TC
    from app.schemas.marketing import VIDEO_BRAND_TEXT
    from app.services.marketing import run_service as mrs
    from app.services.marketing import template_onscreen as tos

    run = {"id": "r-v26", "run_date": TC._V26_DAY.isoformat()}
    mrs.MarketingRunService._check_declared_timeline("r-v26", run, out, video_md, audio_md, video_md["onscreen_text"],
                                                     out["opening_card"])
    allowed = (set(VIDEO_BRAND_TEXT) | {c[k] for c in out["cards"] for k in ("title", "body")}
               | {out["disclaimer_card"], out["image_footer"]}
               | set(tos.opening_strings(out["opening_card"], out["logos"])))
    end = mrs.end_card_block(out, TC._V26_DAY)
    if end is not None:
        allowed |= {end["note"], end["date"]}
    assert set(video_md["onscreen_text"]) <= allowed, set(video_md["onscreen_text"]) - allowed
    drew_end = end is not None and {end["note"], end["date"]} <= set(video_md["onscreen_text"])
    assert drew_end or out["disclaimer_card"] in video_md["onscreen_text"]


@pytest.mark.parametrize("state", ["live", "preorder", "prelaunch"])
def test_news_v26_a_13f_build_up_day_narrates_and_draws_its_frames_and_declares_them(m, monkeypatch, env, state):
    """Alphabet's 13F spotlight with build_up + short_end frozen: the title and one line per row, then (live /
    pre-order) the store line; one frame per row step timed EXACTLY on its line, the end card from the store line; the
    video declares both — and the server's own fence accepts every byte of it."""
    import test_marketing_cards as TC
    from app.schemas.marketing import AssetRegisterRequest
    from marketing import cards

    script = dict(TC._f13_readback(state=state), outlets=["tiktok", "x"])
    be, (kw,), md, audio_md = _v26_day(m, monkeypatch, script)
    block = script["build_up"]
    voice = {"live": "Download Caydex on the App Store.", "preorder": "Pre-order Caydex on the App Store."}.get(state)
    lines = [block["hook"], *block["video_script"], *([voice] if voice else [])]
    assert [w["w"] for w in audio_md["words"]] == [w for line in lines for w in line.split()]
    assert audio_md["narrated_build_up"] is True and audio_md["narrated_store_line"] is (voice is not None)
    assert [s.kind for s in kw["specs"]] == ["frame", "frame", "frame", "end"]
    assert kw["build_up_rows"] == [1, 2, 3] and "hook_card" not in kw and "push_in" not in kw
    assert (kw.get("end_line") == 4) if voice else ("end_line" not in kw)
    segs = kw["segments"]
    starts = {ln: min(w["s"] for w in audio_md["words"] if w["line"] == ln) for ln in range(len(lines))}
    assert [s.start for s in segs[1:3]] == [starts[2], starts[3]]          # frame k + 1 from row k + 1's own line
    assert segs[-1].start == (starts[4] if voice else kw["narration_seconds"])
    end = kw["specs"][-1]
    assert end.icon is (state == "live") and end.end_cta == TC._V26_CTA[state]     # "Download …" live (2026-12-03)
    assert end.end_cta == (cards.DOWNLOAD_CTA if state == "live" else cards.CTA if voice else cards.LEGACY_CTA)
    assert md["build_up"] is True and "build_up_fallback" not in md and md["end_line"] is (voice is not None)
    assert md["card_kinds"] == ["frame", "frame", "frame", "end"] and md["video_features"] == ["build_up", "short_end"]
    assert "Change in shares" in md["onscreen_text"] and "+1 more change in the caption" in md["onscreen_text"]
    for reg in be.registered:
        AssetRegisterRequest.model_validate(reg)
    _v26_server_accepts(script, _v26_output(script, state), md, audio_md, state)
    assert be.run["status"] == "media_ready"


def test_news_v26_a_lesson_day_ends_on_the_short_end_card_with_its_store_line(m, monkeypatch, env):
    import test_marketing_cards as TC
    from app.services.marketing import post_copy
    from marketing import cards

    script = dict(_VIDEO_SCRIPT, video_features=["short_end"], end_card_cta=cards.CTA, look=cards.LOOK,
                  end_card=post_copy.end_card(TC._V26_DAY, "live"), disclaimer_card=post_copy.disclaimer_card(
                      TC._V26_DAY))
    be, (kw,), md, audio_md = _v26_day(m, monkeypatch, script)
    assert [s.kind for s in kw["specs"]] == ["text", "text", "end"] and kw["end_line"] == 3
    assert "build_up_rows" not in kw and "hook_card" not in kw
    assert audio_md["words"][-1]["w"] == "Store." and audio_md["narrated_store_line"] is True
    assert md["end_line"] is True and "build_up" not in md
    assert {post_copy.END_CARD_NOTE, "Nov 28, 2026", cards.CTA} <= set(md["onscreen_text"])
    assert script["disclaimer_card"] not in md["onscreen_text"]
    assert kw["segments"][-1].start == min(w["s"] for w in audio_md["words"] if w["line"] == 3)


def test_news_v26_push_in_is_never_drawn_on_a_build_up(m, monkeypatch, env, caplog):
    import test_marketing_cards as TC

    script = dict(TC._f13_readback(features=("build_up", "push_in", "short_end")), outlets=["tiktok"])
    with caplog.at_level(logging.WARNING, logger="marketing.render"):
        _be, (kw,), md, _a = _v26_day(m, monkeypatch, script)
    assert "push_in" not in kw and md["push_in"] is False and md["build_up"] is True
    assert md["video_features"] == ["build_up", "push_in", "short_end"]            # frozen, as the read-back said
    assert any("push_in is frozen beside the build-up" in r.getMessage() for r in caplog.records)


def test_news_v26_an_older_web_read_back_is_todays_video_with_no_declaration(m, monkeypatch, env):
    """A web before news-v26 (or one that stripped the features for this holder): no build_up / end_card blocks, no
    new tokens — today's 13F video (the cover, one text card per line, the disclaimer card), today's keywords, and the
    video declares nothing new."""
    import test_marketing_cards as TC

    script = dict(TC._f13_readback(features=()), outlets=["tiktok"])
    for key in ("build_up", "end_card"):
        script.pop(key)
    _be, (kw,), md, audio_md = _v26_day(m, monkeypatch, script)
    assert [s.kind for s in kw["specs"]] == ["opening", "text", "text", "text", "text", "disclaimer"]
    assert kw["hook_card"] is True and not {"build_up_rows", "end_line", "push_in"} & set(kw)
    assert not {"build_up", "build_up_fallback", "end_line"} & set(md)
    assert not {"narrated_build_up", "narrated_store_line"} & set(audio_md)


def test_news_v26_the_narration_fence_refuses_a_narration_the_read_back_does_not_allow(monkeypatch):
    """A run voiced with the build-up's lines and the store line, rendered against a read-back without them (a web
    rolled back, a re-claim mid-run): a loud RenderInputError — never today's cards over the build-up's words."""
    import test_marketing_cards as TC
    from marketing import cards, timings
    from marketing import render as rd

    script = TC._f13_readback()
    plan = cards.narration_plan(script, font_path=TC.FONT, layout_engine="basic")
    words = timings.as_table(timings.assemble(list(plan.lines), [(timings.proportional(line.split(), 0.0, 2.5), 2.5)
                                                                 for line in plan.lines]))
    table = cards.logo_table(script)
    kw = dict(narration_seconds=5 * 2.5 + 4 * timings.LINE_PAUSE_SECONDS, table=table, font=TC.FONT, engine="basic")
    rd.plan_video(script, words, **kw)                                            # anti-vacuity: it matches
    stripped = dict(script, video_features=[], build_up=None, end_card=None)
    with pytest.raises(rd.RenderInputError, match="the narration is not the read-back's"):
        rd.plan_video(stripped, words, **kw)
    with pytest.raises(rd.RenderInputError, match="not the read-back's"):        # the store line dropped by the web
        rd.plan_video(dict(script, video_features=["build_up"], end_card=None), words, **kw)
    content = words[:-len(plan.end_voice.split())]
    assert rd.plan_video(dict(script, video_features=["build_up"], end_card=None), content,
                         **dict(kw, narration_seconds=4 * 2.5 + 3 * timings.LINE_PAUSE_SECONDS)).build_up is True


def test_news_v26_frames_that_cannot_be_timed_fall_back_to_the_plain_opening_card(caplog):
    """A row line too short for its frame (under MIN_SEGMENT_SECONDS): never regrouped — the plain opening card under
    every line, declared `build_up_fallback` "no_fit", and the server's fence still accepts it."""
    import test_marketing_cards as TC
    from marketing import cards, timings
    from marketing import render as rd

    script = TC._f13_readback()
    plan = cards.narration_plan(script, font_path=TC.FONT, layout_engine="basic")
    seconds = [2.5, 2.5, 0.5, 2.5, 2.0]                                         # row 2's line: 0.5 s
    words = timings.as_table(timings.assemble(list(plan.lines), [(timings.proportional(line.split(), 0.0, d), d)
                                                                 for line, d in zip(plan.lines, seconds)]))
    d = sum(seconds) + 4 * timings.LINE_PAUSE_SECONDS
    report: Dict[str, Any] = {}
    with caplog.at_level(logging.ERROR):
        vp = rd.plan_video(script, words, narration_seconds=d, table=cards.logo_table(script), font=TC.FONT,
                           engine="basic", report=report)
    assert [s.kind for s in vp.specs] == ["frame", "end"] and vp.specs[0].image is None
    assert vp.declarations() == {"build_up": True, "build_up_fallback": "no_fit", "end_line": True}
    assert vp.opening == {"end_line": 4} and vp.timeline == {"build_up_rows": None, "end_line": 4}
    assert any("cannot be timed one row per line" in r.getMessage() for r in caplog.records)
    audio_md = {"words": words}
    drawn = list(dict.fromkeys(t for s in vp.specs for t in cards.onscreen_strings(s)))
    _v26_server_accepts(script, _v26_output(script), {**vp.declarations(), "onscreen_text": drawn}, audio_md)


def test_news_v26_the_server_refuses_what_the_worker_never_declares(monkeypatch):
    """Mutation of the contract from the worker's side: a video declaring build_up False over the build-up's words, or
    end_line False over a spoken store line, is refused by the server's fence (the worker never registers it)."""
    import test_marketing_cards as TC
    from app.services.marketing import run_service as mrs
    from marketing import cards, timings

    script = TC._f13_readback()
    plan = cards.narration_plan(script, font_path=TC.FONT, layout_engine="basic")
    words = timings.as_table(timings.assemble(list(plan.lines), [(timings.proportional(line.split(), 0.0, 2.5), 2.5)
                                                                 for line in plan.lines]))
    out = _v26_output(script)
    run = {"id": "r", "run_date": TC._V26_DAY.isoformat()}
    for md in ({"build_up": False, "end_line": True}, {"build_up": True, "end_line": False}, {}):
        with pytest.raises(mrs.MarketingRequestInvalid):
            mrs.MarketingRunService._check_declared_timeline("r", run, out, md, {"words": words}, [],
                                                             out["opening_card"])
    mrs.MarketingRunService._check_declared_timeline("r", run, out, {"build_up": True, "end_line": True},
                                                     {"words": words}, [], out["opening_card"])


def test_the_worker_declares_video_v3_only_because_it_draws_both(m):
    """`video_v3` (news-v26) is a promise about THIS image: the web freezes `build_up` / `short_end` only for a holder that
    declared it, so the worker must read both blocks (`cards.build_up` / `cards.end_card`), draw the frames and the end
    card, time them (`video.build_up_timeline`, `timeline(end_line=)`), narrate the store line and declare the
    timeline — appended LAST (the ninth: a 16-bound web), never required."""
    from app.schemas.marketing import BUILD_UP_SERIES, VIDEO_V3_FEATURES, WORKER_CAPABILITY_VIDEO_V3
    from marketing import cards, video, voice
    from marketing import render as rd

    # the ninth; news-v27's build_up_bars (the tenth), 2026-12-05's video_v4 / video_v5 (the eleventh / twelfth) and
    # 2026-12-06's video_v6 (the thirteenth) after it
    assert m.BackendClient.WORKER_CAPABILITIES[-8] == WORKER_CAPABILITY_VIDEO_V3 == "video_v3"
    assert len(m.BackendClient.WORKER_CAPABILITIES) == 16
    assert set(VIDEO_V3_FEATURES) <= set(cards.VIDEO_FEATURES) and cards.BUILD_UP_SERIES == BUILD_UP_SERIES
    assert {"frame", "end"} <= set(cards.KINDS)
    for fn in (cards.build_up, cards.end_card, cards.narration_plan, video.build_up_timeline, video.end_card_tail,
               voice.synthesize_with_store_line, rd.plan_video):
        assert callable(fn)


# --------------------------------------------------------------------------------------------------------------------
# PRODUCTION'S VIDEO SWITCH (2026-12-03). The owner: "turn on short_end now", then set the web's
# MARKETING_VIDEO_FEATURES = hook_card,data_card,push_in,short_end,build_up — of which a LESSON freezes hook_card +
# push_in + short_end. Here: the writer-sized lesson read-back the web sends under it, through the worker's stages —
# what it narrates, draws and declares (fenced by the server's own timeline check), and the end card's TIMING with each
# of `video.end_card_tail`'s two rules binding in turn. The whole chain against the REAL app — the web's own read-back,
# the server's on-screen and timeline checks, the posts — for one day of each kind (lesson, Form 4 roundup, Money Map,
# both 13F build-ups, earnings, Congress, stakes, theme, both lanes, a replacement) is
# test_marketing_first_tick_e2e.py's test_production_video_switch_…; what the web freezes from the string,
# test_marketing_script_flow.py's.
# --------------------------------------------------------------------------------------------------------------------

#: A lesson at the writer's maximum: the hook, six 13-word lines (narration lines are 11-13 words), three cards.
_PROD_LESSON: Dict[str, Any] = {
    "hook": "Meet your moody business partner.",
    "video_script": [
        "Picture a business partner who offers to buy or sell your share daily.",
        "Some days he is cheerful and names a price far above the business.",
        "Other days he is gloomy and names a price far below its worth.",
        "His mood changes every day, while the business itself barely changes at all.",
        "You never have to trade with him when his price makes no sense.",
        "His offers serve you; they never tell you what the business is worth.",
    ],
    "cards": [{"title": "The partner", "body": "He names a price every day."},
              {"title": "His moods", "body": "Cheerful one day, gloomy the next."},
              {"title": "The lesson", "body": "His mood is not the business."}],
    "carousel_slides": [],
    "outlets": ["tiktok", "x"],
}


@pytest.mark.parametrize("line_seconds, binds", [(1.8, "card_seconds"), (3.0, "hold")],
                         ids=["the_card_seconds_bind", "the_hold_binds"])
def test_production_features_a_writer_sized_lesson_opens_on_its_hook_and_ends_on_the_download_card(
        m, monkeypatch, env, line_seconds, binds):
    import os
    from datetime import date

    from app.schemas.marketing import AssetRegisterRequest
    from app.services.marketing import post_copy
    from app.services.marketing import run_service as mrs
    from marketing import cards
    from marketing import video as vd
    from marketing import voice as vc

    day = date.fromisoformat(os.environ["MARKETING_RUN_DATE"])              # the run the worker claims
    end_card = post_copy.end_card(day, "live")
    assert end_card["voice"] == "Download Caydex on the App Store." and end_card["icon"] is True
    script = dict(_PROD_LESSON, video_features=["hook_card", "push_in", "short_end"], end_card_cta=cards.DOWNLOAD_CTA,
                  look=cards.LOOK, end_card=end_card, disclaimer_card=post_copy.disclaimer_card(day))
    be, (kw,), md, audio_md = _v26_day(m, monkeypatch, script, source_ref="journey:mr_market",
                                       template_id="case_story", line_seconds=line_seconds)
    assert be.run["run_date"] == day.isoformat()
    n = len(script["video_script"])
    # the narration: the hook, every line, then the store line LAST
    lines = [script["hook"], *script["video_script"], end_card["voice"]]
    assert [w["w"] for w in audio_md["words"]] == [w for line in lines for w in line.split()]
    assert audio_md["narrated_store_line"] is True and audio_md.get("narrated_build_up") is not True
    # the cards: the hook card alone over the hook, the three text cards (lines 1-2, 3-4, 5-6), the end card
    assert [s.kind for s in kw["specs"]] == ["hook", "text", "text", "text", "end"]
    assert kw["specs"][0].title == script["hook"] and kw["hook_card"] is True and kw["push_in"] is True
    assert "build_up_rows" not in kw and kw["end_line"] == n + 1
    end = kw["specs"][-1]
    assert end.icon is True and end.end_cta == cards.DOWNLOAD_CTA
    starts: Dict[int, float] = {}
    for w in audio_md["words"]:
        starts[w["line"]] = min(starts.get(w["line"], w["s"]), w["s"])
    segs = kw["segments"]
    assert [(s.card, s.start) for s in segs] == [(0, 0.0), (1, starts[1]), (2, starts[3]), (3, starts[5]),
                                                  (4, starts[n + 1])]
    # the end card's timing (video.end_card_tail): it starts AT the store line and the video runs on after the
    # narration for max(the hold, the card's own seconds − the store line's length) — each case binds its own rule
    d = kw["narration_seconds"]
    card_rule = vc.DISCLAIMER_CARD_SECONDS - (d - starts[n + 1])
    assert ("card_seconds" if card_rule > vd.END_CARD_HOLD_SECONDS else "hold") == binds
    assert segs[-1].end == pytest.approx(d + max(vd.END_CARD_HOLD_SECONDS, card_rule))
    assert segs[-1].end - segs[-1].start >= vc.DISCLAIMER_CARD_SECONDS - 1e-9
    assert segs[-1].end - max(w["e"] for w in audio_md["words"]) >= vd.END_CARD_HOLD_SECONDS - 1e-9
    # what the video declares and draws
    assert md["video_features"] == ["hook_card", "push_in", "short_end"] and md["push_in"] is True
    assert md["end_line"] is True and "build_up" not in md and "push_in_fallback" not in md
    assert md["card_kinds"] == ["hook", "text", "text", "text", "end"] and md["data_card_slot"] is None
    drawn = set(md["onscreen_text"])
    assert {script["hook"], cards.DOWNLOAD_CTA, post_copy.END_CARD_NOTE, end_card["date"]} <= drawn
    assert {c[k] for c in script["cards"] for k in ("title", "body")} <= drawn
    assert not {script["disclaimer_card"], cards.CTA, cards.LEGACY_CTA} & drawn
    # the SERVER's own timeline fence, on the run the worker held and the output the read-back came from
    out = dict(script, run_date=day.isoformat(), store_state="live")         # the stored output's own fields
    mrs.MarketingRunService._check_declared_timeline(be.run["id"], dict(be.run), out, md, audio_md,
                                                     md["onscreen_text"], None)
    with pytest.raises(mrs.MarketingRequestInvalid):                        # anti-vacuity: a lie about the store line
        mrs.MarketingRunService._check_declared_timeline(be.run["id"], dict(be.run), out, {**md, "end_line": False},
                                                         audio_md, md["onscreen_text"], None)
    for reg in be.registered:
        AssetRegisterRequest.model_validate(reg)
    assert be.run["status"] == "media_ready"


# ── news-v27 (owner 2026-12-04): the Money Map build-up — `build_up_bars` ───────────────────────────────────────────


def test_news_v27_the_worker_declares_build_up_bars_only_because_it_draws_the_money_map_build_up(m):
    """`build_up_bars` is a promise about THIS image: the web freezes a Money Map build-up only for a holder that
    declared it, so the worker must read a Money Map's block (`cards.build_up` → `cards.build_up_problem_for`), build
    its cover from the picture's own spec (`news_layouts.bars_cover_image`) and cut its three frames
    (`news_layouts.cover_frame`) — appended LAST (the tenth, inside the claim's 16), never required, after video_v3
    (the feature it rides on)."""
    from app.schemas.marketing import (BUILD_UP_BARS_SERIES, RunClaimRequest, WORKER_CAPABILITY_BUILD_UP_BARS,
                                       WORKER_CAPABILITY_VIDEO_V3)
    from marketing import cards, news_layouts

    caps = m.BackendClient.WORKER_CAPABILITIES
    # video_v4 / video_v5 (2026-12-05) and video_v6 (2026-12-06) after it
    assert caps[-7] == WORKER_CAPABILITY_BUILD_UP_BARS == "build_up_bars"
    assert caps.index(WORKER_CAPABILITY_VIDEO_V3) < caps.index(WORKER_CAPABILITY_BUILD_UP_BARS)
    assert len(caps) == 16 <= 16 and len(set(caps)) == len(caps)
    assert RunClaimRequest.model_validate({"run_date": "2026-12-04", "worker_version": "t", "dry_run": True,
                                           "claim_nonce": "a" * 32, "capabilities": list(caps)}
                                          ).capabilities == sorted(caps)
    assert cards.BUILD_UP_BARS_SERIES == BUILD_UP_BARS_SERIES and set(BUILD_UP_BARS_SERIES) <= set(
        cards.BUILD_UP_SERIES)
    assert news_layouts.BARS_PANELS == len(cards.MONEY_MAP_BUILD_UP_ROWS)
    for fn in (cards.build_up_problem_for, cards.money_map_build_up_problem, news_layouts.bars_cover_image,
               news_layouts.bars_build_up_problem, news_layouts.cover_frame):
        assert callable(fn)


@pytest.mark.parametrize("name", ["costco_money_map", "rivian_money_map"])
def test_news_v27_a_money_map_whose_frames_cannot_be_timed_keeps_its_whole_picture_and_the_server_accepts(name,
                                                                                                         monkeypatch,
                                                                                                         caplog):
    """Review 2026-12-04: a Money Map line too short for its frame — never regrouped, never the plain opening card
    (it draws none of the figures the build-up voice speaks): the WHOLE picture (every panel) under every line, timed
    as ONE card (no `build_up_rows`), declared `build_up_fallback` "no_fit" — and the server's own fence and allow-list
    accept exactly what it drew (the panels are allowed on a declared build-up video)."""
    import test_marketing_cards as TC
    import test_marketing_news_templates as NT
    from app.schemas.marketing import VIDEO_BRAND_TEXT
    from app.services.marketing import news_templates as T
    from app.services.marketing import post_copy
    from app.services.marketing import run_service as mrs
    from app.services.marketing import template_onscreen as tos
    from marketing import cards, timings, video
    from marketing import render as rd

    script = TC._mm_readback(name)
    plan = cards.narration_plan(script, font_path=TC.FONT, layout_engine="basic")
    assert plan.build_up and len(plan.lines) == 5                               # hook, three panels, the store line
    seconds = [2.5, 2.5, 2.5, 2.5, 2.0]
    # a frame shorter than the floor (a Money Map's lines are long: the per-word minimum keeps each above 1.2 s, so
    # the floor is raised here — the path is what is tested, not the threshold)
    monkeypatch.setattr(video, "MIN_SEGMENT_SECONDS", 4.0)
    words = timings.as_table(timings.assemble(list(plan.lines), [(timings.proportional(line.split(), 0.0, d), d)
                                                                 for line, d in zip(plan.lines, seconds)]))
    d = sum(seconds) + 4 * timings.LINE_PAUSE_SECONDS
    with caplog.at_level(logging.ERROR):
        vp = rd.plan_video(script, words, narration_seconds=d, table=cards.logo_table(script), font=TC.FONT,
                           engine="basic", report={})
    assert [s.kind for s in vp.specs] == ["frame", "end"] and vp.specs[0].image is not None
    assert vp.specs[0].image.reveal == 3                                        # the whole picture
    assert vp.declarations() == {"build_up": True, "build_up_fallback": "no_fit", "end_line": True}
    assert vp.opening == {"end_line": 4} and vp.timeline == {"build_up_rows": None, "end_line": 4}
    assert any("the whole picture under every line" in r.getMessage() for r in caplog.records)
    # the server: its fence over the declared timeline, then its allow-list for a declared Money Map build-up
    (_n, factory, run_date), = [s for s in NT.SAMPLES if s[0] == name]
    out = T.compose(factory(), run_date=run_date, store_state="live", allow_x_url=False)
    out.update(logos=script["logos"], video_features=list(script["video_features"]),
               end_card=post_copy.end_card(run_date, "live"))
    drawn = list(dict.fromkeys(t for s in vp.specs for t in cards.onscreen_strings(s)))
    md = {**vp.declarations(), "onscreen_text": drawn}
    mrs.MarketingRunService._check_declared_timeline("r-v27", {"id": "r-v27", "run_date": run_date.isoformat()}, out,
                                                     md, {"words": words}, drawn, out["opening_card"])
    end = mrs.end_card_block(out, run_date)
    allowed = (set(VIDEO_BRAND_TEXT) | {c[k] for c in out["cards"] for k in ("title", "body")}
               | {out["disclaimer_card"], out["image_footer"], end["note"], end["date"]}
               | set(tos.opening_strings(out["opening_card"], out["logos"]))
               | set(mrs.build_up_frame_strings(out)))
    assert set(drawn) <= allowed, set(drawn) - allowed
    assert set(mrs.build_up_frame_strings(out)) <= set(drawn)                   # every figure the voice names


# ── 2026-12-05: the ENTRANCE and the SFX (video_v4; owner: "do first 2 second fix", "sound effects yes") ────────────


def _effects_spy(seen: List[Dict[str, Any]], *, entrance_frames=45, sfx_events=4, fail_with=None):
    """produce_video for an entrance + SFX day: records its keywords, reports what it 'drew' into `effects` like the
    real one, and raises `fail_with` on a call that still carries the entrance (the fallback then renders)."""
    spy = _feature_spy(seen)

    def produce(**kw):
        # like the real one: what was drawn is reported BEFORE ffmpeg runs (and so before it can fail)
        if "effects" in kw:
            kw["effects"].update({"entrance_frames": entrance_frames if kw.get("entrance") else 0,
                                  "sfx_events": sfx_events if kw.get("sfx") else 0})
        if fail_with is not None and kw.get("entrance"):
            seen.append(kw)
            raise fail_with
        return spy(**kw)
    return produce


def _effects_day(m, monkeypatch, features, **spy_kw):
    from marketing import render as rd

    script = dict(_VIDEO_SCRIPT, video_features=list(features), end_card_cta="Search Caydex on the App Store")
    be = FakeBackend(script_states=[{"status": "accepted", "source_ref": "journey:mr_market",
                                     "template_id": "case_story", "script": script}])
    seen: List[Dict[str, Any]] = []
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "produce_video", _effects_spy(seen, **spy_kw))
    be.exit_code = m.main()
    return be, seen, script


def test_video_v4_the_worker_declares_it_only_because_it_draws_the_entrance_and_the_sfx(m):
    from app.schemas.marketing import VIDEO_V4_FEATURES, WORKER_CAPABILITY_VIDEO_V4
    from marketing import cards, motion, sfx, video
    from marketing import render as rd

    assert m.BackendClient.WORKER_CAPABILITIES[-6] == WORKER_CAPABILITY_VIDEO_V4 == "video_v4"
    assert set(VIDEO_V4_FEATURES) <= set(cards.LESSON_VIDEO_FEATURES) & set(cards.TEMPLATE_VIDEO_FEATURES)
    assert "amix" in m.RENDER_FILTERS and "tpad" in m.RENDER_FILTERS
    for fn in (rd.write_entrance, motion.bands, motion.frames, sfx.events, sfx.write_bed, video.start_frames):
        assert callable(fn)
    # 2026-12-10: and the walker
    assert set(rd.FALLBACK_FEATURES) == {cards.VIDEO_FEATURE_PUSH_IN, *VIDEO_V4_FEATURES, cards.VIDEO_FEATURE_WALKER}


def test_video_v5_the_worker_declares_it_only_because_it_draws_the_series_badge(m):
    from app.schemas.marketing import SERIES_BADGES, VIDEO_V5_FEATURES, WORKER_CAPABILITY_VIDEO_V5
    from marketing import cards, look

    assert m.BackendClient.WORKER_CAPABILITIES[-5] == WORKER_CAPABILITY_VIDEO_V5 == "video_v5"
    assert set(VIDEO_V5_FEATURES) <= set(cards.LESSON_VIDEO_FEATURES) & set(cards.TEMPLATE_VIDEO_FEATURES)
    assert cards.SERIES_BADGES == SERIES_BADGES and set(look.SERIES_BADGE_FILLS) == set(SERIES_BADGES)
    for fn in (cards.series_badge, look.draw_series_badge, look.series_badge_box):
        assert callable(fn)
    # the badge is drawn by the video's cards (cards_for_script), so the strings the render declares carry it
    assert "series_badge" in {f.name for f in __import__("dataclasses").fields(cards.CardSpec)}


def test_video_v6_the_worker_declares_it_for_the_animated_money_map(m):
    """2026-12-06 (owner: "Yes, as recommended"): `video_v6` — the animated Money Map (`mm_animated`, the read-back's
    `mm_anim` block). The THIRTEENTH, appended LAST, inside the claim's 16 bound, ALWAYS declared (a fixed class
    constant). A template feature only — a lesson never carries it (Money Map only, owner decision a) — so the
    worker's closed `video_features` reader keeps it on a template read-back and refuses it on a lesson's."""
    from app.schemas.marketing import (RunClaimRequest, VIDEO_FEATURE_MM_ANIMATED, VIDEO_V6_FEATURES,
                                       WORKER_CAPABILITY_VIDEO_V6)
    from marketing import cards

    caps = m.BackendClient.WORKER_CAPABILITIES
    assert caps[-4] == WORKER_CAPABILITY_VIDEO_V6 == "video_v6" and len(caps) == 16 <= 16
    assert RunClaimRequest.model_validate({"run_date": "2026-12-06", "worker_version": "t", "dry_run": True,
                                           "claim_nonce": "a" * 32, "capabilities": list(caps)}
                                          ).capabilities == sorted(caps)
    assert cards.VIDEO_V6_FEATURES == VIDEO_V6_FEATURES == (VIDEO_FEATURE_MM_ANIMATED,)
    assert set(VIDEO_V6_FEATURES) <= set(cards.TEMPLATE_VIDEO_FEATURES)
    assert not set(VIDEO_V6_FEATURES) & set(cards.LESSON_VIDEO_FEATURES)
    template = {"authorship": "template", "video_features": ["build_up", "mm_animated", "short_end"]}
    assert cards.video_features(template) == ("build_up", "mm_animated", "short_end")
    assert cards.video_features({"authorship": "ai", "video_features": ["mm_animated"]}) == ()
    # the render stage (step 8): the animation's share of the ONE ffmpeg clock, its attempt marker, its declared
    # reasons and the filters only it needs — each the server's / video's, pinned equal
    from app.schemas import marketing as sch
    from marketing import render as rd
    from marketing import video as vid

    assert rd.ANIM_BUDGET_SECONDS == 150.0
    assert rd.RUN_META_MM_ANIM_RENDER_TRY == sch.RUN_META_MM_ANIM_RENDER_TRY
    assert rd.MM_ANIM_FALLBACK_REASONS == sch.MM_ANIM_FALLBACK_REASONS
    assert m.ANIM_FILTERS == vid.ANIM_FILTERS and not set(m.ANIM_FILTERS) & set(m.RENDER_FILTERS)


def _badge_day(m, monkeypatch, features, badge):
    from marketing import render as rd

    script = dict(_VIDEO_SCRIPT, video_features=list(features), end_card_cta="Search Caydex on the App Store",
                  template_id="myth_vs_fact", series_badge=badge)
    be = FakeBackend(script_states=[{"status": "accepted", "source_ref": "journey:mr_market",
                                     "template_id": "myth_vs_fact", "script": script}])
    seen: List[Dict[str, Any]] = []
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "produce_video", _effects_spy(seen))
    be.exit_code = m.main()
    return be, seen, script


@pytest.mark.parametrize("features, badge, drawn", [
    (("series_badge",), {"id": "myth_vs_fact", "text": "Myth vs Fact"}, True),
    (("entrance", "hook_card", "push_in", "series_badge", "sfx"), {"id": "myth_vs_fact", "text": "Myth vs Fact"},
     True),                                                              # beside every other lesson feature
    (("series_badge",), {"id": "thirteen_f", "text": "Quarter Shuffle"}, False),   # never another id's on a lesson
    ((), {"id": "myth_vs_fact", "text": "Myth vs Fact"}, False),          # a block without the feature: ignored
])
def test_a_badged_day_renders_the_badge_on_every_card_and_declares_it(m, monkeypatch, env, features, badge, drawn):
    """2026-12-05 (§12.29): the render stage's cards carry the badge into every card the video draws and into the
    strings it DECLARES, and the server's own allow-list (its helpers) admits exactly those."""
    from app.schemas.marketing import AssetRegisterRequest
    from app.services.marketing import run_service as mrs

    be, (kw,), script = _badge_day(m, monkeypatch, features, badge)
    assert be.exit_code == 0 and be.run["status"] == "media_ready"
    specs = kw["specs"]
    carriers = [sp for sp in specs if sp.kind != "brand"]
    assert carriers and all((sp.series_badge == "Myth vs Fact") is drawn for sp in carriers)
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    md = video["metadata"]
    assert ("Myth vs Fact" in md["onscreen_text"]) is drawn
    assert "Quarter Shuffle" not in md["onscreen_text"]
    out = dict(script, video_features=sorted(features))
    assert set(md["onscreen_text"]) <= _lesson_allowed(script) | set(mrs.series_badge_texts(out))
    for reg in be.registered:
        AssetRegisterRequest.model_validate(reg)


def test_a_day_with_the_entrance_and_the_sfx_renders_them_and_declares_what_it_drew(m, monkeypatch, env):
    from app.schemas.marketing import AssetRegisterRequest

    be, (kw,), script = _effects_day(m, monkeypatch, ("entrance", "hook_card", "push_in", "sfx"))
    assert be.exit_code == 0
    assert kw["entrance"] is True and kw["sfx"] is True and kw["push_in"] is True and kw["hook_card"] is True
    assert isinstance(kw["effects"], dict)
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    md = video["metadata"]
    assert md["video_features"] == ["entrance", "hook_card", "push_in", "sfx"]
    assert md["entrance_frames"] == 45 and md["sfx_events"] == 4 and "effects_fallback" not in md
    assert set(md["onscreen_text"]) <= _lesson_allowed(script)          # the entrance draws no new string
    for reg in be.registered:
        AssetRegisterRequest.model_validate(reg)
    (audio,) = [a for a in be.assets.values() if a["kind"] == "audio"]
    assert audio["metadata"].get("voice_shape") == "trim+peak"
    assert be.run["status"] == "media_ready"


def test_without_the_entrance_or_the_sfx_produce_video_gets_todays_keywords(m, monkeypatch, env):
    be, (kw,), _script = _effects_day(m, monkeypatch, ("hook_card", "push_in"))
    assert be.exit_code == 0
    assert "entrance" not in kw and "sfx" not in kw and "effects" not in kw
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    assert "entrance_frames" not in video["metadata"] and "sfx_events" not in video["metadata"]
    (audio,) = [a for a in be.assets.values() if a["kind"] == "audio"]
    assert "voice_shape" not in audio["metadata"]


def test_a_failed_entrance_render_falls_back_once_without_any_effect(m, monkeypatch, env, caplog):
    from marketing import video as vid

    caplog.set_level(logging.ERROR, logger="marketing.render")
    be, seen, _script = _effects_day(m, monkeypatch, ("entrance", "hook_card", "push_in", "sfx"),
                                     fail_with=vid.RenderFailed("run run-1: No such filter: 'amix'"))
    assert be.exit_code == 0
    first, second = seen
    assert first["entrance"] is True and first["sfx"] is True
    assert not ({"entrance", "sfx", "push_in", "effects"} & set(second)) and second["hook_card"] is True
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    md = video["metadata"]
    assert md["entrance_frames"] == 0 and md["sfx_events"] == 0 and md["push_in"] is False
    assert md["effects_fallback"] == "push_in,entrance,sfx" and "amix" in md["push_in_fallback"]
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any("FALLBACK" in e and "push_in,entrance,sfx" in e for e in errors), errors


def test_a_failed_render_whose_effects_drew_nothing_fails_without_a_pointless_fallback(m, monkeypatch, env, caplog):
    """Review 2026-12-05: the entrance and the SFX were frozen but nothing of them reached the argv (no band could move,
    no effect fitted) and the push-in is not frozen — the failed render carried no effect, so it is NOT rendered
    again under the same argv with an effect blamed for it; the failure stands, loudly."""
    from marketing import video as vid

    caplog.set_level(logging.ERROR, logger="marketing.render")
    be, seen, _script = _effects_day(m, monkeypatch, ("entrance", "hook_card", "sfx"), entrance_frames=0,
                                     sfx_events=0, fail_with=vid.RenderFailed("run run-1: something else broke"))
    assert len(seen) == 1 and seen[0]["entrance"] is True
    assert not [a for a in be.assets.values() if a["kind"] == "video"]
    assert not any("FALLBACK" in r.getMessage() for r in caplog.records)


def test_a_failed_render_with_only_the_walker_falls_back_once_without_it(m, monkeypatch, env, caplog):
    """Review 2026-12-10: the walker alone (no entrance, no SFX) still hands the render its `effects` dict, so a render
    the walker broke is rendered ONCE more without it — never a lost day; a good render declares its frames."""
    from marketing import render as rd
    from marketing import video as vid

    caplog.set_level(logging.ERROR, logger="marketing.render")
    seen: List[Dict[str, Any]] = []
    spy = _feature_spy(seen)

    def produce(**kw):
        if "effects" in kw:
            kw["effects"].update({"entrance_frames": 0, "sfx_events": 0,
                                  "walker_frames": 600 if kw.get("walker") else 0})
        if kw.get("walker"):
            seen.append(kw)
            raise vid.RenderFailed("run run-1: overlay broke")
        return spy(**kw)

    script = dict(_VIDEO_SCRIPT, video_features=["hook_card", "walker"], end_card_cta="Search Caydex on the App Store")
    be = FakeBackend(script_states=[{"status": "accepted", "source_ref": "journey:mr_market",
                                     "template_id": "case_story", "script": script}])
    _wire(m, monkeypatch, be)
    monkeypatch.setattr(rd, "produce_video", produce)
    be.exit_code = m.main()
    assert be.exit_code == 0 and len(seen) == 2
    first, second = seen
    assert first["walker"] is True and isinstance(first["effects"], dict)
    assert "walker" not in second and "effects" not in second
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    assert video["metadata"]["effects_fallback"] == "walker" and video["metadata"]["walker_frames"] == 0
    assert any("FALLBACK" in r.getMessage() and "walker" in r.getMessage() for r in caplog.records)


def test_the_video_render_version_names_the_walkers_drawing():
    from marketing import video as vid
    from marketing import walker

    assert f"/{walker.WALKER_VERSION}/" in vid.VIDEO_RENDER_VERSION


def test_a_failed_render_falls_back_only_from_the_effects_it_carried(m, monkeypatch, env, caplog):
    """The entrance drew no frame but the SFX did: the fallback blames the SFX alone."""
    from marketing import video as vid

    caplog.set_level(logging.ERROR, logger="marketing.render")
    be, seen, _script = _effects_day(m, monkeypatch, ("entrance", "hook_card", "sfx"), entrance_frames=0,
                                     fail_with=vid.RenderFailed("run run-1: No such filter: 'amix'"))
    assert be.exit_code == 0 and len(seen) == 2
    (video,) = [a for a in be.assets.values() if a["kind"] == "video"]
    assert video["metadata"]["effects_fallback"] == "sfx"



def test_news_v29_the_worker_declares_build_up_lists_only_because_it_draws_the_roster_build_up(m):
    """2026-12-08 (news-v29, owner: "it should show each card step by step"): `build_up_lists` — the Congress Count and
    Form 4 build-up. The FOURTEENTH, appended LAST, inside the claim's 16 bound; declared because this worker's cards
    really cut those covers into frames (`news_layouts.list_build_up_cover`) and read their blocks under the series'
    own row cap."""
    from app.schemas.marketing import (BUILD_UP_ROSTER_SERIES, RunClaimRequest, WORKER_CAPABILITY_BUILD_UP_LISTS)
    from app.services.marketing import template_onscreen as tos
    from marketing import cards, news_layouts

    caps = m.BackendClient.WORKER_CAPABILITIES
    assert caps[-3] == WORKER_CAPABILITY_BUILD_UP_LISTS == "build_up_lists" and len(caps) == 16 <= 16
    assert RunClaimRequest.model_validate({"run_date": "2026-12-08", "worker_version": "t", "dry_run": True,
                                           "claim_nonce": "a" * 32, "capabilities": list(caps)}
                                          ).capabilities == sorted(caps)
    assert cards.BUILD_UP_ROSTER_SERIES == BUILD_UP_ROSTER_SERIES
    assert set(BUILD_UP_ROSTER_SERIES) <= set(cards.BUILD_UP_SERIES)
    assert cards.BUILD_UP_MAX_ROWS_BY_SERIES == tos.BUILD_UP_MAX_ROWS_BY_SERIES
    assert callable(news_layouts.list_build_up_cover)


def test_news_v30_the_worker_declares_safe_zone_v1_only_because_it_draws_the_safe_geometry_and_longer_covers(m):
    """2026-12-10 (news-v30, owner: "we should avoid these area"): `safe_zone_v1` — the FIFTEENTH, appended LAST, inside
    the claim's 16 bound; declared because this worker's 9:16 cards really clear the platforms' buttons (the brand row
    below cards.TOP_CLEAR, nothing on cards.RAIL) and draw the longer covers the server then composes (the theme's 6 in
    compact rows, a 13F's / Congress Count's 5-row build-up)."""
    from app.schemas.marketing import RunClaimRequest, WORKER_CAPABILITY_SAFE_ZONE
    from app.services.marketing import news_templates as nt
    from app.services.marketing import template_onscreen as tos
    from marketing import cards, look, news_layouts

    caps = m.BackendClient.WORKER_CAPABILITIES
    assert caps[-2] == WORKER_CAPABILITY_SAFE_ZONE == "safe_zone_v1" and len(caps) == 16 <= 16
    assert RunClaimRequest.model_validate({"run_date": "2026-12-10", "worker_version": "t", "dry_run": True,
                                           "claim_nonce": "a" * 32, "capabilities": list(caps)}
                                          ).capabilities == sorted(caps)
    assert look.VIDEO_FRAME.brand[1] >= cards.TOP_CLEAR and look.VIDEO_FRAME.area[2] <= cards.RAIL[0]
    assert cards.MAX_OPENING_LIST_ROWS == tos.MAX_OPENING_LIST_ROWS == nt.THEME_COVER_ROWS_V30 == 6
    assert cards.BUILD_UP_MAX_ROWS_BY_SERIES == tos.BUILD_UP_MAX_ROWS_BY_SERIES
    assert news_layouts.TH_COVER_COMPACT_FROM == nt.THEME_COVER_COMPACT_FROM
