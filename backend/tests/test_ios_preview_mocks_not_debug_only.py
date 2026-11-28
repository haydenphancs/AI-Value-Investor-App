"""A `#Preview` outside `#if DEBUG` never names a preview fixture that exists only in DEBUG.

2026-11-28: the 1.04 Archive failed with "Type 'ConfirmIdentityViewModel' has no member
'mockError'". `#Preview` blocks are still type-checked in a Release build, but the mock they
named was declared inside `#if DEBUG`. ⌘B, the canonical (Debug) build and every Simulator run
stayed green, so only the owner's Archive saw it. Every other ViewModel mock
(`ChangeEmailViewModel.mockCodesSent`, `TrillionClubDetailViewModel.mockLocked`) is declared
unconditionally; this pins that.

Scope: the preview-fixture names (`mock*`, `sample*`, `preview*`) declared only inside an
`#if DEBUG` branch (never in its `#else`, never anywhere outside one), across ios/, Shared/ and
CaydexWidgets/, against every `#Preview { … }` that is not itself inside `#if DEBUG`. Comments
and string literals are stripped before scanning (.claude/rules/testing.md §3).
"""

from __future__ import annotations

import re
from pathlib import Path

_IOS_ROOT = Path(__file__).resolve().parents[2] / "frontend" / "ios"
_SCAN_DIRS = ("ios", "Shared", "CaydexWidgets")

_FIXTURE_DECL = re.compile(
    r"\b(?:static\s+)?(?:var|let|func)\s+((?:mock|sample|preview)[A-Za-z0-9_]*)\b"
)
_IF_DEBUG = re.compile(r"#if\s+DEBUG\s*$")


def _strip(line: str) -> str:
    line = re.sub(r'"(?:[^"\\]|\\.)*"', '""', line)
    return line.split("//", 1)[0]


def _swift_files() -> list[Path]:
    files: list[Path] = []
    for d in _SCAN_DIRS:
        files.extend(sorted((_IOS_ROOT / d).rglob("*.swift")))
    return files


_TYPE_DECL = re.compile(
    r"\b(?:extension|class|struct|enum|actor)\s+([A-Za-z_][\w.]*)"
)


def _scan() -> tuple[dict[tuple[str, str], str], set[tuple[str, str]], list[tuple[str, int, str]]]:
    """(owner type, fixture name) declared only in DEBUG / unconditionally, and the previews."""
    debug_only: dict[tuple[str, str], str] = {}
    unconditional: set[tuple[str, str]] = set()
    previews: list[tuple[str, int, str]] = []
    for path in _swift_files():
        rel = str(path.relative_to(_IOS_ROOT))
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        stack: list[bool] = []  # True while inside a DEBUG-only branch
        types: list[tuple[str, int]] = []  # (type name, brace depth its body opened at)
        depth = 0
        in_block_comment = False
        for i, raw in enumerate(lines):
            line = raw
            if in_block_comment:
                if "*/" not in line:
                    continue
                line = line.split("*/", 1)[1]
                in_block_comment = False
            if "/*" in line and "*/" not in line.split("/*", 1)[1]:
                line = line.split("/*", 1)[0]
                in_block_comment = True
            s = line.strip()
            if s.startswith("#if"):
                stack.append(bool(_IF_DEBUG.match(s)))
                continue
            if s.startswith("#else") or s.startswith("#elseif"):
                if stack:
                    stack[-1] = False
                continue
            if s.startswith("#endif"):
                if stack:
                    stack.pop()
                continue
            in_debug = any(stack)
            code = _strip(s)
            owner = types[-1][0] if types else ""
            for m in _FIXTURE_DECL.finditer(code):
                key = (owner, m.group(1))
                if in_debug:
                    debug_only.setdefault(key, rel)
                else:
                    unconditional.add(key)
            if s.startswith("#Preview") and not in_debug:
                pdepth, body, j = 0, [], i
                while j < len(lines):
                    body.append(_strip(lines[j]))
                    pdepth += lines[j].count("{") - lines[j].count("}")
                    if pdepth <= 0 and "{" in "".join(body):
                        break
                    j += 1
                previews.append((rel, i + 1, "\n".join(body)))
            t = _TYPE_DECL.search(code)
            if t and "{" in code:
                types.append((t.group(1).split(".")[-1], depth))
            depth += code.count("{") - code.count("}")
            while types and depth <= types[-1][1]:
                types.pop()
    return debug_only, unconditional, previews


def test_scan_sees_the_app() -> None:
    _, unconditional, previews = _scan()
    # Non-vacuity: the tree has hundreds of previews and the known unconditional mocks.
    assert len(previews) > 300
    assert {
        ("ConfirmIdentityViewModel", "mockError"),
        ("ChangeEmailViewModel", "mockCodesSent"),
        ("TrillionClubDetailViewModel", "mockLocked"),
    } <= unconditional


def test_no_release_preview_names_a_debug_only_fixture() -> None:
    debug_only, unconditional, previews = _scan()
    only = {k: f for k, f in debug_only.items() if k not in unconditional}
    unconditional_names = {name for _, name in unconditional}
    hits = []
    for file, line, body in previews:
        for (owner, name), decl in only.items():
            # `Owner.name` is that type's fixture; a bare `.name` (implicit member) counts only
            # when no type declares a fixture of that name unconditionally.
            qualified = owner and re.search(rf"\b{re.escape(owner)}\s*\.\s*{re.escape(name)}\b", body)
            bare = name not in unconditional_names and re.search(rf"\.{re.escape(name)}\b", body)
            if qualified or bare:
                hits.append(f"{file}:{line} uses `{owner}.{name}`, declared only under #if DEBUG in {decl}")
    assert not hits, (
        "A #Preview is type-checked in Release (Archive) builds, so these fail to compile "
        "there. Declare the fixture outside #if DEBUG, or wrap the #Preview in #if DEBUG:\n"
        + "\n".join(hits)
    )
