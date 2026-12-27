"""Pins `documents/System Design/SYSTEM_DESIGN_GUIDELINES.md` to the code it describes.

Why this exists
---------------
Version 1.x of that document carried ~770 lines of illustrative Swift/Python that were never
reconciled with the codebase, and readers took them as descriptions. It asserted `APIService`,
`CacheManager`, `PersistenceManager`, `ResearchRepository`, `RetryPolicy`, Core Data, a
`{success, data, meta}` envelope and a `deep_research_reports` table — none of which have ever
existed. Nothing caught it for eight months, because appending a correction blockquote was always
cheaper than fixing the body.

So this module asserts the two classes of claim that actually rotted:

  A. NEGATIVE claims — "there is no Core Data / Redis / BackgroundTasks / ORM". A hit is always a
     real finding, so this family has no false positives by construction. It is also the family
     that inverted: the document said Core Data was a *pending task* while the iOS guide said it
     would never ship.
  B. POINTERS — every `path/to/file.ext` and `file.ext::symbol` the document names must resolve.
     Symbols, not line numbers: a line number decays silently inside an 800-line file.

Deliberately NOT asserted: a snake_case → table-name scanner. `user_message`, `error_code`,
`page`, `status`, `total`, `used`, `data`, `meta` and ~180 others in that document are backticked
snake_case that are not tables. That scanner is a false-positive machine; tables are covered by the
curated list below plus one inverse assertion that keeps the list honest.

Per .claude/rules/testing.md: comment-stripped, brace-bounded where it matters, anti-vacuity
sentinels, and mutation-tested by hand once (see MUTATION_LOG at the bottom).
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_DOC = _REPO / "documents" / "System Design" / "SYSTEM_DESIGN_GUIDELINES.md"
_BACKEND = _REPO / "backend"
_IOS = _REPO / "frontend" / "ios" / "ios"
_SNAPSHOT = _BACKEND / "database" / "schema_snapshot.sql"


# ─────────────────────────────────────────────────────────────────────────────
# Source helpers
# ─────────────────────────────────────────────────────────────────────────────

def _doc_text() -> str:
    assert _DOC.exists(), f"missing {_DOC}"
    return _DOC.read_text(encoding="utf-8")


def _doc_prose() -> str:
    """The document with fenced blocks removed.

    Only inline `backticked` spans are ever parsed. Fenced blocks are diagrams and would
    contribute box-drawing noise, and the whole point of version 2.0 is that there is no longer
    any fenced *code* to check.
    """
    return re.sub(r"```.*?```", "", _doc_text(), flags=re.S)


def _strip_comments(src: str, swift: bool) -> str:
    """Remove comments so prose about a fix is never mistaken for the fix.

    This is testing.md rule 1, and it is not hypothetical here: the codebase is full of comments
    that quote the exact wrong shape they replaced (`// NOT BackgroundTasks`, `// never the
    Keychain`). Scanning un-stripped source would let a revert stay green on its own changelog.
    """
    if swift:
        src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
        return "\n".join(l for l in src.splitlines() if not l.strip().startswith("//"))
    src = re.sub(r'"""(?:.|\n)*?"""', "", src)
    src = re.sub(r"'''(?:.|\n)*?'''", "", src)
    return "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))


def _sources(root: Path, suffix: str) -> list[tuple[Path, str]]:
    out = []
    for p in sorted(root.rglob(f"*{suffix}")):
        if any(part in {".venv", "venv", "venv_clone", "build", ".build", "DerivedData"}
               for part in p.parts):
            continue
        try:
            out.append((p, _strip_comments(p.read_text(encoding="utf-8", errors="ignore"),
                                           swift=(suffix == ".swift"))))
        except OSError:
            continue
    return out


_BACKEND_PY = None
_IOS_SWIFT = None


def _backend_py() -> list[tuple[Path, str]]:
    global _BACKEND_PY
    if _BACKEND_PY is None:
        _BACKEND_PY = _sources(_BACKEND / "app", ".py")
    return _BACKEND_PY


def _ios_swift() -> list[tuple[Path, str]]:
    global _IOS_SWIFT
    if _IOS_SWIFT is None:
        _IOS_SWIFT = _sources(_IOS, ".swift")
    return _IOS_SWIFT


# ─────────────────────────────────────────────────────────────────────────────
# A. Negative claims — the document asserts these do NOT exist
# ─────────────────────────────────────────────────────────────────────────────
# token -> (tree, section that would become false, human explanation)
_ABSENT_IOS = {
    "NSCache":          ("§7.1/§7.2", "the client cache is one plain [String: CacheEntry] dict"),
    "import CoreData":  ("§7.1/§9.2/§10", "there is no local database, and none is planned"),
    "import SwiftData": ("§7.1/§9.2/§10", "there is no local database, and none is planned"),
    "@Bindable":        ("§4.2", "ViewModels are ObservableObject + @Published, never @Bindable"),
    "class APIService": ("§3.2/App A", "the network entry point is `actor APIClient`"),
    "class CacheManager": ("§3.2", "no such type — the cache lives inside StockRepository"),
    "class PersistenceManager": ("§9.2", "persistence is Keychain + UserDefaults only"),
    "struct RetryPolicy": ("§6.4", "retry is a fixed 1s delay, not a policy object"),
    # App B, 2026-09-08: the live-price WebSocket was REMOVED (streaming is outside the
    # FMP Order Form); prices poll over REST. A socket client reappearing is a licence
    # problem, not a feature.
    "URLSessionWebSocketTask": ("App B 2026-09-08", "the live-price WebSocket is removed; prices poll over REST"),
}
_ABSENT_BACKEND = {
    "BackgroundTasks":  ("§5.3", "work is dispatched via asyncio.create_task through _spawn"),
    "from celery":      ("§5.3/App B", "there is no task queue"),
    "import celery":    ("§5.3/App B", "there is no task queue"),
    "import redis":     ("§7.1/§10", "Tier 1 dict + Tier 2 Supabase; no Redis"),
    "from redis":       ("§7.1/§10", "Tier 1 dict + Tier 2 Supabase; no Redis"),
    "sqlalchemy":       ("App A / CLAUDE.md inv. #5", "no ORM, ever"),
    "Accept-Version":   ("§8.2", "URL-path versioning only"),
    "X-API-Version":    ("§8.2", "URL-path versioning only"),
    "deep_research_reports": ("§5.3", "the table is `research_reports`"),
    "@router.websocket": ("App B 2026-09-08", "the live-price WebSocket is removed; prices poll over REST"),
}
# X-RateLimit-* are UPSTREAM headers: §8.3 says three integrations READ them and we never EMIT
# them. Matched case-insensitively (Brave and Upload-Post read lowercase names, which the old
# case-sensitive scan never saw), per header and in BOTH directions: a new file (an endpoint or a
# middleware that emits one) and a reader that went away both mean §8.3 needs rewriting.
_RATE_LIMIT_READERS = {
    "x-ratelimit-limit": {"integrations/fmp.py", "integrations/brave_search.py"},
    "x-ratelimit-remaining": {"integrations/fmp.py", "integrations/brave_search.py"},
    "x-ratelimit-reset": {"integrations/brave_search.py", "integrations/upload_post.py"},
    "x-ratelimit-policy": {"integrations/brave_search.py"},
}


@pytest.mark.parametrize("token", sorted(_ABSENT_IOS))
def test_ios_negative_claims_still_hold(token: str) -> None:
    section, why = _ABSENT_IOS[token]
    hits = [str(p.relative_to(_REPO)) for p, src in _ios_swift() if token in src]
    assert not hits, (
        f"{section} of SYSTEM_DESIGN_GUIDELINES.md says {why}, so `{token}` should not appear "
        f"in the iOS tree. Found it in: {hits[:5]}. Either revert the code or update that section "
        f"— the document is currently telling readers something false."
    )


@pytest.mark.parametrize("token", sorted(_ABSENT_BACKEND))
def test_backend_negative_claims_still_hold(token: str) -> None:
    section, why = _ABSENT_BACKEND[token]
    needle = token.lower()
    hits = [str(p.relative_to(_REPO)) for p, src in _backend_py() if needle in src.lower()]
    assert not hits, (
        f"{section} of SYSTEM_DESIGN_GUIDELINES.md says {why}, so `{token}` should not appear "
        f"in backend/app/. Found it in: {hits[:5]}."
    )


def test_no_core_data_model_files() -> None:
    found = [str(p) for p in (_REPO / "frontend").rglob("*.xcdatamodeld")]
    assert not found, f"§7.1 and §9.2 say there is no Core Data; found model files: {found}"


def test_rate_limit_headers_are_read_upstream_never_emitted_by_us() -> None:
    """§8.3: X-RateLimit-* are read from upstream responses by the integrations it names, never
    emitted on ours. Checked both ways: the code against this table, and §8.3's readers (each
    written `app/integrations/<file>.py` (<the headers it reads>)) against the same table. §8.3
    must also keep saying they are not emitted, and show none in its table or a code block."""
    app = _BACKEND / "app"
    for token, readers in sorted(_RATE_LIMIT_READERS.items()):
        hits = {p.relative_to(app).as_posix() for p, src in _backend_py() if token in src.lower()}
        assert hits == readers, (
            f"§8.3 says `{token}` is only READ, by {sorted(readers)}, and never emitted on our "
            f"responses. It now appears in {sorted(hits)}. Rewrite §8.3 and this table to match."
        )
    # §8.3 alone: up to the next heading of any level up to ###, so a later §8.x never counts.
    section = re.split(r"\n#{1,3} ", _doc_text().split("### 8.3", 1)[1], maxsplit=1)[0]
    assert re.search(r"\bare (?:not|never) emitted by this API\b", " ".join(section.split()), re.I), (
        "§8.3 no longer says the X-RateLimit-* headers are not emitted by this API.")
    fenced = False
    for line in section.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif (fenced or line.lstrip().startswith("|")) and "x-ratelimit" in line.lower():
            raise AssertionError(f"§8.3 shows an X-RateLimit-* header as one of ours: {line.strip()!r}")
    # Any whitespace before the parenthesis (a re-wrapped line) and one level of nesting inside it.
    pairs = re.findall(r"`app/(integrations/\w+\.py)`\s+\(((?:[^()]|\([^()]*\))*)\)", section)
    twice = sorted(rel for rel, n in Counter(rel for rel, _ in pairs).items() if n > 1)
    assert not twice, f"§8.3 names {twice} more than once; name each X-RateLimit-* reader once."
    named = {rel: " ".join(clause.split()) for rel, clause in pairs}
    expected = set().union(*_RATE_LIMIT_READERS.values())
    assert set(named) == expected, (
        f"§8.3 names {sorted(named)} as the X-RateLimit-* readers; the code's readers are "
        f"{sorted(expected)}. Write each as `app/integrations/<file>.py` (<the headers it reads>)."
    )
    for rel, clause in sorted(named.items()):
        said = set(re.findall(r"\b(Limit|Remaining|Reset|Policy)\b", clause))
        if "all four" in clause:
            said |= {"Limit", "Remaining", "Reset", "Policy"}
        reads = {token.rsplit("-", 1)[1].capitalize()
                 for token, readers in _RATE_LIMIT_READERS.items() if rel in readers}
        assert said == reads, f"§8.3 says app/{rel} reads {sorted(said)}; it reads {sorted(reads)}."


# ─────────────────────────────────────────────────────────────────────────────
# B. Pointer resolution — every path the document names must resolve
# ─────────────────────────────────────────────────────────────────────────────
# Paths the document names precisely BECAUSE they do not exist ("there is no app/tasks/").
# Asserting their absence turns a would-be false positive into a real assertion.
_ASSERTED_ABSENT_PATHS = {
    "app/agents/", "app/tasks/", "app/core/middleware.py",
    "App/", "Features/", "SharedUI/", "Models/{Domain,DTO}/",
    "tests/{unit,integration,e2e}",
}
# Spans that look like paths but are not repo files.
_NOT_A_PATH = re.compile(
    r"""^(
        (GET|POST|PUT|PATCH|DELETE)\s      # HTTP routes
      | /api/                              # route prefixes
      | /(auth|billing|users|research|stocks|home|admin|overview|list-error-codes)
      | \.claude/rules/\*                  # globs
      | .*[*{}]                            # any glob / brace expansion
    )""",
    re.X,
)
_PATHLIKE = re.compile(r"^[\w./{}\-*]+$")


def _doc_path_spans() -> set[str]:
    spans = set(re.findall(r"`([^`\n]+)`", _doc_prose()))
    out = set()
    for s in spans:
        if "::" in s:
            s = s.split("::", 1)[0]
        if not _PATHLIKE.match(s):
            continue
        if _NOT_A_PATH.match(s):
            continue
        if not ("/" in s or re.search(r"\.(py|swift|sql|sh|md|json|html|svg)$", s)):
            continue
        out.add(s)
    return out


_RESOLVE_ROOTS = [
    _REPO,
    _BACKEND,
    _BACKEND / "app",
    _BACKEND / "app" / "services",
    _BACKEND / "app" / "api" / "v1" / "endpoints",
    _BACKEND / "app" / "services" / "agents",
    _BACKEND / "tests",
    _REPO / "frontend" / "ios",
    _IOS,
    _IOS / "Core",
    _REPO / "documents" / "System Design",
]


def _exists_case_sensitively(p: Path) -> bool:
    """`p.exists()` is NOT enough on macOS.

    APFS is case-insensitive by default, so `backend/App` "exists" because `backend/app` does —
    which silently resolved the document's `App/` (a directory it states does NOT exist) and made
    test_paths_the_doc_says_are_absent_really_are fail for a filesystem reason rather than a real
    one. Walk the parts and require an exact name match at every level.
    """
    if not p.exists():
        return False
    cur = p
    parts = []
    while cur != cur.parent and cur not in _RESOLVE_ROOTS and cur != _REPO:
        parts.append(cur.name)
        cur = cur.parent
    for name in reversed(parts):
        try:
            if name not in {c.name for c in cur.iterdir()}:
                return False
        except OSError:
            return False
        cur = cur / name
    return True


def _resolve(span: str) -> Path | None:
    """Resolve a doc path span against the roots the document writes relative to."""
    for r in _RESOLVE_ROOTS:
        c = r / span
        if _exists_case_sensitively(c):
            return c
    return None


def test_every_path_the_doc_names_resolves() -> None:
    unresolved = sorted(
        s for s in _doc_path_spans()
        if s not in _ASSERTED_ABSENT_PATHS and _resolve(s) is None
    )
    assert not unresolved, (
        "SYSTEM_DESIGN_GUIDELINES.md names these paths, but they do not exist:\n  "
        + "\n  ".join(unresolved)
        + "\n\nEither the file moved (update the document) or the document is describing something "
          "that was never built. If the document names it precisely BECAUSE it does not exist, add "
          "it to _ASSERTED_ABSENT_PATHS."
    )


def test_paths_the_doc_says_are_absent_really_are() -> None:
    present = sorted(p for p in _ASSERTED_ABSENT_PATHS
                     if "*" not in p and "{" not in p and _resolve(p) is not None
                     and not (p == "app/models/"))
    assert not present, (
        f"The document states these do NOT exist, but they now do: {present}. "
        "Update the document before adding them back."
    )


# ─────────────────────────────────────────────────────────────────────────────
# file::symbol pointers
# ─────────────────────────────────────────────────────────────────────────────
# NOTE the trailing \b on every alternative. Without it these are VACUOUS: `actor APIClientZZ`
# contains the substring `actor APIClient`, so renaming the type left the guard green. That was
# caught by mutation M1 below and is exactly the failure .claude/rules/testing.md warns about.
_PY_DEF = r"\bdef {sym}\b|\bclass {sym}\b|^{sym}\s*[:=]"
_SWIFT_DEF = r"\b(?:class|struct|enum|actor|protocol|func|var|let)\s+{sym}\b"


def _defines(src: str, sym: str, swift: bool) -> bool:
    pat = (_SWIFT_DEF if swift else _PY_DEF).format(sym=re.escape(sym))
    return re.search(pat, src, flags=re.M) is not None


def test_file_symbol_pointers_resolve() -> None:
    """`path/to/file.ext::symbol` must name a symbol defined in that file."""
    bad = []
    for span in sorted(set(re.findall(r"`([^`\n]+)`", _doc_prose()))):
        if "::" not in span:
            continue
        left, sym = span.split("::", 1)
        if not re.search(r"\.(py|swift)$", left):
            continue          # `Class::method` shorthand is checked by the curated list instead
        target = _resolve(left)
        if target is None:
            bad.append(f"{span}  (file not found)")
            continue
        swift = target.suffix == ".swift"
        src = _strip_comments(target.read_text(encoding="utf-8", errors="ignore"), swift=swift)
        if not _defines(src, sym, swift):
            bad.append(f"{span}  (file exists, symbol not defined in it)")
    assert not bad, "Broken file::symbol pointers in SYSTEM_DESIGN_GUIDELINES.md:\n  " + "\n  ".join(bad)


# ─────────────────────────────────────────────────────────────────────────────
# C. Curated presence — the named replacements for the fictional types
# ─────────────────────────────────────────────────────────────────────────────
# (symbol, repo-relative file). Curated, never extracted: extraction is what produces false
# positives. Each entry is a name the document offers as "the REAL one".
_CURATED_SWIFT = [
    ("APIClient",                 "frontend/ios/ios/Core/Services/APIClient.swift"),
    ("TaskPollingManager",        "frontend/ios/ios/Core/Services/TaskPollingManager.swift"),
    ("NetworkMonitor",            "frontend/ios/ios/Core/Services/NetworkMonitor.swift"),
    ("KeychainService",           "frontend/ios/ios/Core/Services/AuthService.swift"),
    ("StockRepository",           "frontend/ios/ios/Core/Repositories/StockRepository.swift"),
    ("HomeRepository",            "frontend/ios/ios/Core/Repositories/HomeRepository.swift"),
    ("AppState",                  "frontend/ios/ios/Core/State/AppState.swift"),
    ("UserState",                 "frontend/ios/ios/Core/State/AppState.swift"),
    ("AuthState",                 "frontend/ios/ios/Core/State/AppState.swift"),
    ("WatchlistState",            "frontend/ios/ios/Core/State/AppState.swift"),
    ("ResearchState",             "frontend/ios/ios/Core/State/AppState.swift"),
    ("AppError",                  "frontend/ios/ios/Core/Utilities/AppError.swift"),
]
_CURATED_PY = [
    ("ErrorCode",                    "backend/app/api/error_response.py"),
    ("make_error_body",              "backend/app/api/error_response.py"),
    ("make_error_response",          "backend/app/api/error_response.py"),
    ("auth_error",                   "backend/app/api/error_response.py"),
    ("classify_exception",           "backend/app/api/error_response.py"),
    ("error_response_from_exception", "backend/app/api/error_response.py"),
    ("_spawn",                       "backend/app/main.py"),
    ("RateLimitChecker",             "backend/app/dependencies.py"),
    ("guest_user_id_for",            "backend/app/dependencies.py"),
]


@pytest.mark.parametrize("sym,rel", _CURATED_SWIFT, ids=[f"{s}" for s, _ in _CURATED_SWIFT])
def test_curated_swift_symbols_exist(sym: str, rel: str) -> None:
    p = _REPO / rel
    assert p.exists(), f"{rel} is named by SYSTEM_DESIGN_GUIDELINES.md but does not exist"
    src = _strip_comments(p.read_text(encoding="utf-8"), swift=True)
    assert _defines(src, sym, swift=True), (
        f"SYSTEM_DESIGN_GUIDELINES.md names `{sym}` as the real type in {rel}, "
        f"but nothing declares it there any more."
    )


@pytest.mark.parametrize("sym,rel", _CURATED_PY, ids=[f"{s}" for s, _ in _CURATED_PY])
def test_curated_python_symbols_exist(sym: str, rel: str) -> None:
    p = _REPO / rel
    assert p.exists(), f"{rel} is named by SYSTEM_DESIGN_GUIDELINES.md but does not exist"
    src = _strip_comments(p.read_text(encoding="utf-8"), swift=False)
    assert _defines(src, sym, swift=False), (
        f"SYSTEM_DESIGN_GUIDELINES.md names `{sym}` in {rel}, but nothing defines it there."
    )


# ─────────────────────────────────────────────────────────────────────────────
# D. Tables — curated, plus one inverse assertion that keeps the list honest
# ─────────────────────────────────────────────────────────────────────────────
_CURATED_TABLES = {
    "research_reports", "ticker_report_cache", "ticker_data_cache", "user_credits",
    "credit_transactions", "credit_purchases", "credit_packs", "plan_credits",
    "sector_benchmarks", "chat_sessions", "chat_messages", "chat_usage_budget",
    "notification_events", "trending_themes", "user_investor_profile", "user_memory_facts",
    "watchlist_items", "whale_trades", "whale_follows", "snapshot_cache", "etf_snapshot_cache",
    "signals_cache", "guest_report_budget",
    # §11.8 (2026-10-29): live earnings explains why the new push ships behind a flag — the
    # device registrations carry no app version to gate on.
    "device_tokens",
    # §11.4 (2026-12-10): the 13F sector donut reads company profiles from it (read only).
    "company_profile_cache",
    # §9b.11b (2026-12-20): the one market-wide "Economic Outlook" row the index screens share.
    "index_macro_forecast_cache",
    # §9b.3 (2026-12-25, review #4 D4): `get_current_user` answers 503 when its read of it fails,
    # one of the two causes of an owed purchase drain.
    "users",
    # 2026-09-11: `news_articles` was removed from the §7.1 cache tree — it is a DEAD table
    # (no read or write anywhere in app/ or scripts/) that migration 168 drops. The exemplar
    # is the live per-ticker cache. Curated so the doc line and the table stay coupled.
    "ticker_news_cache",
    # §12.18 (2026-10-22): the Wiser weekly engine's served table — migration 204 revoked its
    # client SELECT and added `source`; the prose describes both.
    "money_move_articles",
    # §7.1 names the three Phase 0–6 tables that follow the "no live price in Tier 2"
    # rule: two settled sessions, derived corporate actions, and the durable half of a
    # coin's fundamentals.
    "market_close_snapshot", "corporate_action_cache", "crypto_fundamentals_cache",
    "stock_fundamentals_cache",
    # §9b.9 (chat starters, migrations 161/162) names this table; the snapshot now holds it.
    "chat_starter_answers",
    # 2026-10-12: §9b.12 derives a paid credit period from the `subscriptions` row (migration
    # 196) — since 198 one row per Apple LINEAGE, the winning one. Curated so the prose and the
    # table stay coupled.
    "subscriptions",
    # 2026-10-22: §9b.12's D6 hand-grant rule names the per-period grant ledger (migration 196)
    # whose `revoked_at` / `period_end` decide when the grant must wait.
    "subscription_credit_periods",
    # 2026-09-18: the benchmark-scheduling invariants name the durable claim ledger the
    # quarterly chain and weekly TTM job hold their per-phase claims in (migration 147).
    "notification_job_state",
    # 2026-09-18: §9.3 LLM06 names the one tool-reachable write path (the grounded
    # catalyst's cache + audit rows), so the row stays coupled to those tables.
    "price_catalyst_cache", "price_catalyst_audit",
    # 2026-10-01: §7.3 "Industry TAM / CAGR" names the per-industry dossier table the Moat
    # card reads (the PLUG TAM/CAGR fix: grain rule, in-memory placeholder heal).
    "industry_dossier",
    # Named by §9c.0b as the corpus that is EMPTY — the reason the book source pill
    # had to be earned rather than asserted. Curated so dropping it fails here
    # instead of quietly orphaning that paragraph.
    "book_chunks",
    # 2026-12-18: §7.4 names the Saturday summary's record (migration 220, applied and re-dumped):
    # a row means the weekly summary is on for that account.
    "portfolio_digest_schedule",
    # 2026-12-18: §7.1 names the record behind a dollar holding that follows the price (221).
    "portfolio_amount_basis",
    # §12.5 (2026-09-24) names the marketing run ledger bare: the `source_ref` mirror on it is
    # informational since selection reads marketing_scripts. Curated so the prose stays coupled.
    "marketing_runs",
    # 2026-09-11: §3.3 names the reference implementation's table (`cached_at`-based, the
    # majority pattern) and §9.1 names the four tables whose `user_id` FK was dropped.
    "profit_power_cache", "portfolios", "portfolio_items",
    # §3.3 / §10: the two integrations that still own a Supabase cache, the long-TTL
    # AI-intel caches, the soft/hard-expiry one; §9.1: the never-FK'd unlinked tables.
    "short_interest_cache", "crypto_coin_id_cache", "competitor_intel_cache",
    "moat_intel_cache", "ip_intel_cache", "ai_insight_cache",
    # 2026-10-02: §3.3 names the retired grounded caches as EMPTY (migration 188), so a later
    # DROP must update that sentence too.
    "geopolitical_macro_cache",
    "user_learn_progress", "push_send_log",
    # 2026-09-27: 173-181 applied and re-dumped. The document already named these tables;
    # now that the snapshot holds them they are curated, so a DROP fails here.
    "marketing_scripts", "marketing_link_hits", "theme_rotation_runs", "theme_daily_insights",
    "trillion_club_stakes", "search_pick_daily", "news_sentiment_log", "news_sentiment_backfill",
    # 2026-10-22: 198 and 202 applied and re-dumped (with 203); the document names both.
    "subscription_transactions", "sec_concept_cache",
    # 2026-10-29: 205 applied and re-dumped; the document names its stake-finder ledger.
    "trillion_club_stake_findings",
    # 2026-11-13: 209 applied and re-dumped; §11.8 names the live earnings filing cache.
    "earnings_filing_cache",
    # 2026-11-27: 211, 213 and 214 applied and re-dumped. §9.1 names the Sign in with Apple
    # grant table (213) and the two server-side session tables (214); §9b.13 names the
    # deleted-account fingerprint ledger (211).
    "apple_sign_in_grants", "auth_refresh_families", "auth_refresh_tokens",
    "deleted_account_fingerprints",
    # 2026-11-27 (later): 216 applied and re-dumped. §3.6 and §9.1 name the Holdings widget
    # grant table.
    "widget_holdings_grants",
    # 2026-12-22: 222 and 223 applied and re-dumped. "Competitor selection" names the report's
    # competitor map cache (223); §12.34 names the weekend review's story table (222).
    "competitor_map_cache", "marketing_studio_items",
    # 2026-12-26: 226 applied and re-dumped. §7.1 "The market cap counts every share class" names
    # the table that remembers the counts per class.
    "share_class_cache",
}


def _snapshot_tables() -> set[str]:
    txt = _SNAPSHOT.read_text(encoding="utf-8")
    return set(re.findall(r"^CREATE TABLE public\.(\w+)", txt, flags=re.M))


def test_curated_tables_exist_in_the_schema() -> None:
    tables = _snapshot_tables()
    missing = sorted(t for t in _CURATED_TABLES if t not in tables)
    assert not missing, (
        f"SYSTEM_DESIGN_GUIDELINES.md names these tables; they are not in schema_snapshot.sql: "
        f"{missing}. Either they were dropped, or the snapshot needs regenerating "
        f"(backend/scripts/dump_schema.sh)."
    )


def test_every_real_table_the_doc_mentions_is_curated() -> None:
    """Inverse assertion: keeps _CURATED_TABLES honest without a false-positive-prone scanner.

    We do not try to GUESS which backticked snake_case spans are tables — ~180 of them are not
    (`user_message`, `page`, `status`, `total`, `data`, ...). We only ask: of the spans that ARE
    real tables, is each one in the curated list? That has no false positives by construction.
    """
    tables = _snapshot_tables()
    spans = {s for s in re.findall(r"`([^`\n]+)`", _doc_prose())
             if re.fullmatch(r"[a-z][a-z0-9_]+", s)}
    uncurated = sorted((spans & tables) - _CURATED_TABLES)
    assert not uncurated, (
        f"The document names these real tables but they are not in _CURATED_TABLES: {uncurated}. "
        f"Add them, so a later DROP fails this test instead of silently orphaning the prose."
    )


# ─────────────────────────────────────────────────────────────────────────────
# E. Structural invariants the document states as counts
# ─────────────────────────────────────────────────────────────────────────────
# Only counts that are genuine INVARIANTS live here. Non-invariant counts ("155 atoms") are
# deliberately absent from the document: they are guaranteed future falsehoods with no
# compensating value. Both frontend/ios/ios_structure.txt and iOS_ARCHITECTURE_GUIDE.md proved
# that — every one of their file counts had drifted 20-70% before this pass.
EXPECTED = {
    "middleware_registered": 6,   # AppVersionGateMiddleware, CORS, GZip, _security_headers, cap_json_body, add_process_time  (§8.3, §10)
    "integrations": 20,           # app/integrations/*.py excluding __init__     (§2)
}


def test_middleware_count_matches_the_doc() -> None:
    src = _strip_comments((_BACKEND / "app" / "main.py").read_text(encoding="utf-8"), swift=False)
    n = len(re.findall(r"app\.add_middleware\(", src)) + len(re.findall(r"@app\.middleware\(", src))
    assert n == EXPECTED["middleware_registered"], (
        f"§10 says the middleware stack is exactly {EXPECTED['middleware_registered']} entries "
        f"(AppVersionGateMiddleware, CORS, GZip, _security_headers, cap_json_body, add_process_time); main.py now registers {n}. "
        f"If that is intentional, update §10 and this number together."
    )


# Modules that live under `integrations/` but are NOT upstream clients. §2 counts
# "thin HTTP clients" — i.e. vendors — so a pure data module would inflate that number
# and misdescribe the architecture. Each entry is listed explicitly and is proved
# I/O-free by `test_non_client_integration_modules_really_do_no_io`, so a genuinely new
# vendor can never hide in here to dodge the count.
_NON_CLIENT_MODULES = {
    "fmp_entitlements",   # FMP licence manifest: which Data Packages we bought. Data only.
}


def _integration_client_modules() -> list:
    return [
        p for p in (_BACKEND / "app" / "integrations").glob("*.py")
        if p.stem != "__init__" and p.stem not in _NON_CLIENT_MODULES
    ]


def test_integration_count_matches_the_doc() -> None:
    n = len(_integration_client_modules())
    assert n == EXPECTED["integrations"], (
        f"§2 says there are {EXPECTED['integrations']} integrations; found {n}. "
        f"Update the diagram note in §2 and this number together."
    )


def test_non_client_integration_modules_really_do_no_io() -> None:
    """An exclusion is only legitimate while the module genuinely talks to nothing.

    Without this, `_NON_CLIENT_MODULES` becomes a hole in the count guard: someone adds
    a real vendor, drops its name in to silence the failure, and §2 quietly goes stale —
    which is the exact drift this whole file exists to catch.
    """
    forbidden = ("httpx", "requests", "urllib.request", "aiohttp", "socket")
    for stem in _NON_CLIENT_MODULES:
        src = (_BACKEND / "app" / "integrations" / f"{stem}.py").read_text()
        for token in forbidden:
            assert token not in src, (
                f"{stem}.py is excluded from the integration count as a data-only "
                f"module, but references {token!r}. Either it is a real integration "
                f"(remove it from _NON_CLIENT_MODULES and update §2), or the I/O "
                f"belongs somewhere else."
            )


# ─────────────────────────────────────────────────────────────────────────────
# F. Anti-vacuity — a broken path constant must go RED, not silently green
# ─────────────────────────────────────────────────────────────────────────────

def test_anti_vacuity_sentinels() -> None:
    """If these two stop behaving, every other assertion above is meaningless.

    testing.md: a source-scan guard that stops matching turns green, not red. These sentinels
    prove the scanners are actually reading source.
    """
    swift = _ios_swift()
    py = _backend_py()
    assert len(swift) > 300, f"iOS scan found only {len(swift)} Swift files — path constant broken?"
    assert len(py) > 100, f"backend scan found only {len(py)} Python files — path constant broken?"

    # KNOWN-PRESENT: `actor APIClient` is the network entry point the document names.
    assert any(re.search(r"\bactor APIClient\b", s) for _, s in swift), \
        "sentinel failed: `actor APIClient` not found — the Swift scanner is not reading source"
    # KNOWN-ABSENT: a string that must never appear, proving the scanner can also return False.
    assert not any("ZZ_SENTINEL_MUST_NOT_EXIST" in s for _, s in swift), \
        "sentinel failed: the Swift scanner matches everything"

    assert any(re.search(r"\bdef _spawn\b", s) for _, s in py), \
        "sentinel failed: `def _spawn` not found — the Python scanner is not reading source"

    doc = _doc_prose()
    assert len(doc) > 20_000, "sentinel failed: the doc parsed to almost nothing"
    assert "```" not in doc, "sentinel failed: fenced blocks were not stripped"


def test_doc_does_not_reintroduce_code_samples() -> None:
    """§0: 'If you are about to add a code sample here, it belongs in a rule file instead.'

    Version 1.x rotted because 770 lines of fenced Swift/Python could not be checked by anything.
    Diagrams (unlabelled fences) are fine and are what the remaining blocks are.
    """
    langs = re.findall(r"^```(\w+)", _doc_text(), flags=re.M)
    banned = sorted({l for l in langs if l.lower() in {"swift", "python", "py", "json", "javascript"}})
    assert not banned, (
        f"SYSTEM_DESIGN_GUIDELINES.md has regained language-tagged code fences: {banned}. "
        f"Per §0, prescriptive code belongs in .claude/rules/*.md, not here — that duplication is "
        f"exactly what let version 1.x drift for eight months."
    )


# ─────────────────────────────────────────────────────────────────────────────
# G. Fenced DIAGRAMS — the names drawn in boxes must be real
# ─────────────────────────────────────────────────────────────────────────────
# `_doc_prose()` strips fenced blocks on purpose (box-drawing noise), which is exactly why the
# §2 and §4 diagrams rotted unnoticed until 2026-09-11: they named `EducationAgent`,
# `NewsSummarizer`, `UserService`, `NewsService`, `WatchlistState.items`,
# `ResearchState.generating` and `ResearchState.selectedPersona` — none of which existed,
# and one of which (`selectedPersona`) the code carries a standing comment FORBIDDING.
# The check is deliberately narrow: only tokens that LOOK like a declared type (a known
# suffix) or a backend module, so a diagram can still say "Views" or "+ 8 more".

_DIAGRAM_TYPE_SUFFIXES = ("State", "Service", "Agent", "Repository", "Manager", "Client",
                          "Summarizer", "ViewModel")
# Framework / language types a diagram may legitimately draw without the repo declaring them.
_DIAGRAM_FOREIGN_TYPES = {"NavigationStack", "URLCache", "UserDefaults"}
_DIAGRAM_MODULE_RE = re.compile(r"\b([a-z][a-z0-9_]*_(?:service|prompts|router|specialists|agent))\b")


def _doc_fenced() -> str:
    return "\n".join(re.findall(r"```(?:\w+)?\n(.*?)```", _doc_text(), flags=re.S))


def _diagram_type_tokens() -> set[str]:
    suffix = "|".join(_DIAGRAM_TYPE_SUFFIXES)
    toks = set(re.findall(rf"\b([A-Z][A-Za-z0-9]*(?:{suffix}))\b", _doc_fenced()))
    return toks - _DIAGRAM_FOREIGN_TYPES


def _declared_anywhere(sym: str) -> bool:
    swift_pat = _SWIFT_DEF.format(sym=re.escape(sym))
    py_pat = rf"\bclass {re.escape(sym)}\b"
    return (any(re.search(swift_pat, src, flags=re.M) for _, src in _ios_swift())
            or any(re.search(py_pat, src, flags=re.M) for _, src in _backend_py()))


def test_diagram_scan_is_not_vacuous() -> None:
    toks = _diagram_type_tokens()
    assert {"AppState", "StockRepository", "APIClient", "ResearchAgent"} <= toks, sorted(toks)
    mods = set(_DIAGRAM_MODULE_RE.findall(_doc_fenced()))
    assert {"research_service", "chat_service", "narrative_prompts"} <= mods, sorted(mods)


@pytest.mark.parametrize("sym", sorted(_diagram_type_tokens()))
def test_every_type_drawn_in_a_diagram_is_declared(sym: str) -> None:
    assert _declared_anywhere(sym), (
        f"A fenced diagram in SYSTEM_DESIGN_GUIDELINES.md draws `{sym}`, but nothing in the iOS "
        f"or backend tree declares it. Rename the box to the real type, or add it to "
        f"_DIAGRAM_FOREIGN_TYPES if it is a framework type."
    )


# The sub-packages a diagram may draw a module from. `agents/` is the research pipeline;
# `marketing/` is the web-side half of the marketing engine (§12, 2026-09-17).
_SERVICE_SUBPACKAGES = ("", "agents", "marketing")


@pytest.mark.parametrize("mod", sorted(set(_DIAGRAM_MODULE_RE.findall(_doc_text()))))
def test_every_backend_module_drawn_in_a_diagram_exists(mod: str) -> None:
    services = _BACKEND / "app" / "services"
    assert any((services / sub / f"{mod}.py").exists() for sub in _SERVICE_SUBPACKAGES), (
        f"SYSTEM_DESIGN_GUIDELINES.md draws `{mod}` as a backend module; there is no "
        f"app/services/{{,agents/,marketing/}}{mod}.py"
    )


# §4.1 draws the MEMBERS of the four state objects. Checked brace-bound inside the declaring
# type (testing.md §3 rule 2): a `var reports` on some other type must not satisfy
# `ResearchState.reports`.
_CURATED_STATE_MEMBERS = [
    ("AuthState", "status"), ("AuthState", "accessToken"),
    ("UserState", "profile"), ("UserState", "credits"), ("UserState", "tier"),
    ("WatchlistState", "stocks"), ("WatchlistState", "isLoading"),
    ("ResearchState", "reports"), ("ResearchState", "generatingReports"),
]


def _section_4_1_block() -> str:
    """The one fenced block that draws the four state objects — a bare substring over ALL
    fenced blocks would find `status` / `credits` / `tier` in unrelated diagrams."""
    blocks = re.findall(r"```(?:\w+)?\n(.*?)```", _doc_text(), flags=re.S)
    hits = [b for b in blocks if "AuthState" in b and "ResearchState" in b]
    assert len(hits) == 1, f"expected exactly one §4.1 state diagram, found {len(hits)}"
    return hits[0]


def _swift_type_body(src: str, name: str) -> str | None:
    m = re.search(rf"^(?:final\s+)?(?:class|struct|actor)\s+{re.escape(name)}\b[^\n]*\{{", src, flags=re.M)
    if not m:
        return None
    depth, i = 0, m.end() - 1
    while i < len(src):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[m.end():i]
        i += 1
    return None


@pytest.mark.parametrize("owner,member", _CURATED_STATE_MEMBERS,
                         ids=[f"{o}.{m}" for o, m in _CURATED_STATE_MEMBERS])
def test_state_members_drawn_in_section_4_exist(owner: str, member: str) -> None:
    src = _strip_comments((_IOS / "Core" / "State" / "AppState.swift").read_text(encoding="utf-8"),
                          swift=True)
    body = _swift_type_body(src, owner)
    assert body is not None, f"{owner} is not declared in AppState.swift"
    assert re.search(rf"\bvar {re.escape(member)}\b", body), (
        f"§4.1 draws `{owner}.{member}`, but {owner}'s body declares no such property"
    )
    block = _section_4_1_block()
    assert re.search(rf"\b{re.escape(member)}\b", block), (
        f"§4.1 no longer draws `{member}` — drop it from the curated list"
    )


def test_section_4_does_not_draw_the_forbidden_member() -> None:
    """AppState.swift carries a standing comment forbidding `selectedPersona` on ResearchState;
    the diagram drew it for months."""
    assert "selectedPersona" not in _doc_fenced()


# ─────────────────────────────────────────────────────────────────────────────
# H. Cross-references into .claude/rules/*.md must point at a section that exists
# ─────────────────────────────────────────────────────────────────────────────
_RULE_XREF = re.compile(r"\.claude/rules/([\w-]+)\.md[^\n§]{0,12}§\s*(\d+[a-z]?)")


def _rule_xrefs() -> set[tuple[str, str]]:
    return set(_RULE_XREF.findall(_doc_text()))


def test_rule_xref_scan_is_not_vacuous() -> None:
    refs = _rule_xrefs()
    assert ("auth", "1a") in refs and len(refs) >= 3, sorted(refs)


@pytest.mark.parametrize("rule,section", sorted(_rule_xrefs()), ids=lambda x: str(x))
def test_every_rule_cross_reference_resolves(rule: str, section: str) -> None:
    p = _REPO / ".claude" / "rules" / f"{rule}.md"
    assert p.exists(), f"SYSTEM_DESIGN_GUIDELINES.md cites .claude/rules/{rule}.md, which does not exist"
    text = p.read_text(encoding="utf-8")
    assert re.search(rf"^#{{2,4}}\s+{re.escape(section)}\.", text, flags=re.M), (
        f"SYSTEM_DESIGN_GUIDELINES.md cites .claude/rules/{rule}.md §{section}, "
        f"but that file has no `## {section}.` heading"
    )


# MUTATION_LOG — hand-verified once, 2026-08-27 (testing.md rule 3):
#   * renamed `actor APIClient` -> `actor APIClientZZ`     => GREEN (!) => substring match, no \b
#       -> fixed _SWIFT_DEF/_PY_DEF to require word boundaries; re-ran => 2 tests RED => restored
#   * added `import CoreData` to a scratch .swift file     => 1 test  RED  => file deleted
#   * added ```swift fence to the doc                      => 1 test  RED  => reverted
#   * broke _IOS path constant                             => sentinel RED => restored


# ─────────────────────────────────────────────────────────────────────────────
# F. Rulebook pins that are guaranteed to rot
# ─────────────────────────────────────────────────────────────────────────────
# CLAUDE.md and database.md carried "#168 as of 2026-09-11" and "136 at the 2026-09-11
# dump, 101 in public" — the migration number rotted from #111 to #168 to #171 and the
# table count is regenerated with every dump. The rulebook points at `ls … | tail -1`
# and the atlas header instead; this keeps a literal from coming back (F13-9).


@pytest.mark.parametrize("rel", ["CLAUDE.md", ".claude/rules/database.md"])
def test_the_rulebook_carries_no_migration_number_or_table_count_literal(rel):
    text = (_REPO / rel).read_text(encoding="utf-8")
    assert not re.search(r"#\d{3} as of \d{4}-\d{2}-\d{2}", text), f"{rel}: migration-number pin is back"
    assert not re.search(r"\(\d+ at the \d{4}-\d{2}-\d{2} dump", text), f"{rel}: table-count pin is back"
