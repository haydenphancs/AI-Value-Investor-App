"""Source-scan guards over the iOS weekly AI portfolio summary (2026-12-10, Pro/Max, switched
off until counsel approves): `PortfolioDigestModels.swift`, `PortfolioDigestViewModel.swift`,
`PortfolioDigestContentView.swift`, `PortfolioDigestSection.swift` and the two `APIEndpoint`
cases. Contract: `app/schemas/portfolio_digest.py`.

What is pinned, and why each one matters:

* **Contract**: every Swift DTO's CodingKeys equal its Pydantic model's fields (a rename is a
  silent blank card); the status is decoded as a STRING (never a failed decode): a non-empty
  value this build does not know HIDES the card, a missing / empty one reads `.unavailable`; every backend status / section key / stale reason has a Swift case.
* **Isolation** (the owner's first concern): an answer lands only through `admit(` — newest
  request token, the target portfolio, still the ACTIVE one, and the body naming it; the card
  draws only through `display(for:)`, which shows nothing of another portfolio; the preview pin
  is set only by `mock`.
* **Reads never write** — except the week's FIRST summary (owner 2026-12-13: "Saturday morning,
  no button"; "Write their first one right away"): the POST case is sent from ONE place,
  `generate(portfolioId:userInitiated:)`, reached only through `startGenerate(`, which only
  `autoWriteIfDue(` (after a load's read, once per portfolio-week per app run, with the current
  consent, only for a week with no summary of its own) and the Allow Cay AI path call. No other
  read path (fetch, Retry, the polls) writes; no other file names the POST.
* **No write button and no refusal over a summary**: the card has no Generate / Regenerate / Try
  again; a `capped`, `degraded` or `unavailable` answer never replaces a summary on screen
  (`keepsShownSummary` — the "limit is reached" card that hid the owner's summary). "On screen"
  is `lastShownSummary`, which a `generating` answer does not overwrite and a portfolio switch
  clears, and the card falls back to it over "couldn't be loaded" / "still being written".
* **A capped portfolio is promised nothing**: `capped` has its own neutral line ("No summary for
  this portfolio this week."); "arrives Saturday morning" stays for `none` / `degraded` only — a
  portfolio past the Saturday job's per-account number is capped every week.
* **The AI line leaves with the summary**: the host's `aiSummaryShown` is reset when the scored
  branch (its only writer) goes away, never on `.onDisappear` (a tab switch).
* **Reads follow the server, not the optimistic store**: the server-confirmed write counter is in
  the load key, and a load skipped during the POST runs once the POST's answer lands — else a
  `ready` read on the optimistic edit stays up where the server now answers `outdated`.
* **A refresh re-reads** (review b2 #9): a failed first read draws nothing while the feature is not
  known to be on, so the screen's pull-to-refresh count rides into the load key
  (TrackingViewModel.refreshGeneration → TrackingView → PortfolioInsightsSection → the section);
  a refresh is a GET for the ACTIVE portfolio, never a generate.
* **No unattended spinner**: every path that ends with no read scheduled rests through
  `restingPhase`, so a `generating` answer whose follow-up read failed offers "Check again".
* **Colour**: one place decides it (`PortfolioDigestInk`): a mover's ink comes only from
  `renderedSign` (the sign of `change_pct` at one decimal), a Snapshot point's (its arrow, level
  marks and new level) only from its decoded `trend` (up = gain, down = loss) — never from the
  value text, the detail line or the model's picks.
* **Layout** (the drawing the owner approved 2026-12-18, then split over two cards): "Weekly Top
  Movers" = no logo and no bar, the ticker and % in the portfolio rows' own fonts, "Updated every
  Saturday", never "Written Dec 13"; "Recent changes" in the Snapshots card = each changed rating a
  full-width row, the unchanged ones one line. They travel up through `PortfolioRatingChangesKey`,
  behind the same isolation gate as the card.
* **Failures are loud**: the user-initiated POST reports through `reportMutationFailure`; no
  `try?`, no `print(`.
* **Copy**: no advice wording in any string this feature owns; the server's `message` is never
  drawn; `disabled` draws nothing.

Every check is a function over SOURCE TEXT (comments stripped, declarations brace-bound), and
`test_each_guard_fails_on_its_mutation` runs each one against an in-memory mutation of the real
source — a guard that stays green on its mutation proves nothing (testing.md, rule 3).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import pytest

from app.schemas import portfolio_digest as schema
from app.services import portfolio_digest_facts as facts_mod
from app.services.portfolio_digest_facts import LEVEL_NAMES
from app.services.portfolio_digest_service import IOS_GENERATE_TIMEOUT_SECONDS

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_MODELS = _IOS / "Models/PortfolioDigestModels.swift"
_VM = _IOS / "ViewModels/PortfolioDigestViewModel.swift"
_CONTENT = _IOS / "Views/Molecules/PortfolioDigestContentView.swift"
_SECTION = _IOS / "Views/Organisms/PortfolioDigestSection.swift"
_ENDPOINT = _IOS / "Core/Services/APIEndpoint.swift"
_FEATURE_FILES = (_MODELS, _VM, _CONTENT, _SECTION)
_CARD = _IOS / "Views/Molecules/PortfolioSnapshotsCard.swift"     # draws the rating changes
# The portfolio's own rows, just above the weekly card (owner 2026-12-18: the same fonts).
_ASSET_ROW = _IOS / "Views/Molecules/AssetRow.swift"
_PRICE_CHANGE = _IOS / "Views/Atoms/PriceChangeLabel.swift"
# The refresh chain's hosts (review b2 #9).
_HOST = _IOS / "Views/Organisms/PortfolioInsightsSection.swift"
_SCREEN = _IOS / "Views/Screens/TrackingView.swift"
_TRACKING_VM = _IOS / "ViewModels/TrackingViewModel.swift"

# The server's ceiling on its own generate deadline (`PORTFOLIO_DIGEST_DEADLINE_SECONDS`, le=55).
_SERVER_DEADLINE_CEILING = 55


# ── helpers ────────────────────────────────────────────────────────────────────────────────

def _strip_comments(src: str) -> str:
    """Drop `/* */` and `//` comments, leaving string literals intact (a `//` inside a string
    literal is kept)."""
    out: list[str] = []
    i, n = 0, len(src)
    in_str = False
    while i < n:
        ch = src[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if src.startswith("/*", i):
            end = src.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if src.startswith("//", i):
            end = src.find("\n", i)
            i = n if end < 0 else end
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _without_previews(src: str) -> str:
    at = src.find("#Preview")
    return src if at < 0 else src[:at]


def _code(path: Path) -> str:
    return _strip_comments(path.read_text(encoding="utf-8"))


def _block(src: str, opener: str) -> str:
    """The brace-bounded body that follows the first occurrence of `opener` (braces included).
    Raises when the opener is missing, so a renamed declaration fails loudly."""
    at = src.index(opener)
    brace = src.index("{", at + len(opener) - 1 if opener.endswith("{") else at)
    depth = 0
    for i in range(brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[brace:i + 1]
    raise AssertionError(f"unbalanced braces after {opener!r}")


def _string_literals(src: str) -> list[str]:
    return re.findall(r'"((?:[^"\\\n]|\\.)*)"', src)


def _swift_coding_keys(struct_body: str) -> set[str]:
    """Wire names of a `CodingKeys` enum: `case a, b` → a, b; `case x = "y"` → y."""
    keys_block = _block(struct_body, "enum CodingKeys")
    names: set[str] = set()
    for line in keys_block.splitlines():
        line = line.strip()
        if not line.startswith("case "):
            continue
        for part in line[len("case "):].split(","):
            part = part.strip()
            if not part:
                continue
            m = re.fullmatch(r'(\w+)\s*=\s*"([^"]+)"', part)
            names.add(m.group(2) if m else part)
    return names


def _swift_enum_raw_values(src: str, enum_name: str) -> set[str]:
    body = _block(src, f"enum {enum_name}")
    values: set[str] = set()
    for m in re.finditer(r"^\s*case\s+(\w+)(?:\s*=\s*\"([^\"]+)\")?\s*$", body, flags=re.M):
        values.add(m.group(2) or m.group(1))
    return values


# ── the checks (each returns a list of problems; empty = pass) ─────────────────────────────

# The phase → card switch, behind `display(for:)`'s gate (which adds the kept-summary fallback).
_PHASE_DISPLAY = "private func phaseDisplay() -> PortfolioDigestDisplay"

_DTO_PAIRS = (
    ("struct PortfolioDigestWeekDTO", schema.DigestWeekResponse),
    ("struct PortfolioDigestRowDTO", schema.DigestRowResponse),
    ("struct PortfolioDigestSectionDTO", schema.DigestSectionResponse),
    ("struct PortfolioDigestBodyDTO", schema.DigestBodyResponse),
    ("struct PortfolioDigestResponseDTO", schema.PortfolioDigestResponse),
)


def check_coding_keys_match_the_schema(models: str) -> list[str]:
    problems = []
    for opener, model in _DTO_PAIRS:
        swift = _swift_coding_keys(_block(models, opener))
        wire = set(model.model_fields)
        if swift != wire:
            problems.append(f"{opener}: Swift keys {sorted(swift)} != backend {sorted(wire)}")
    return problems


def check_every_backend_value_has_a_swift_case(models: str) -> list[str]:
    problems = []
    for enum_name, backend in (
        ("PortfolioDigestStatus", schema.DIGEST_STATUSES),
        ("PortfolioDigestStaleReason", schema.STALE_REASONS),
        ("PortfolioDigestSectionKey", set(schema.SECTION_KEYS)),
        ("PortfolioDigestSectionStatus", schema.SECTION_STATUSES),
        ("PortfolioDigestTrend", schema.TRENDS),
    ):
        swift = _swift_enum_raw_values(models, enum_name)
        if swift != set(backend):
            problems.append(f"{enum_name}: Swift {sorted(swift)} != backend {sorted(backend)}")
    if re.search(r"\bcase\s+none\b", _block(models, "enum PortfolioDigestStatus")):
        problems.append("a `case none` reads as Optional.none in a switch over an optional")
    return problems


def check_status_decodes_as_a_string_with_an_unavailable_fallback(models: str) -> list[str]:
    problems = []
    init_wire = _block(_block(models, "enum PortfolioDigestStatus"), "init(wire: String?)")
    if "?? .unavailable" not in init_wire:
        problems.append("an unknown status must read .unavailable (never a failed decode)")
    response = _block(models, "struct PortfolioDigestResponseDTO")
    decoder = _block(response, "init(from decoder: Decoder)")
    if "decode(PortfolioDigestStatus" in decoder or "decodeIfPresent(PortfolioDigestStatus" in decoder:
        problems.append("the status must be decoded as a String, not as the enum")
    if not re.search(r"PortfolioDigestStatus\(wire:", decoder):
        problems.append("the status must go through PortfolioDigestStatus(wire:)")
    body = _block(models, "struct PortfolioDigestBodyDTO")
    if not re.search(r"let generatedAt:\s*String\?", body):
        problems.append("generated_at must be decoded as a String (whole-second UTC from the server)")
    return problems


def check_the_card_draws_no_disclaimer_and_the_host_covers_it(
        content: str, host: str, app_sources: "dict[str, str] | None" = None) -> list[str]:
    """Owner 2026-12-13 (remove "educational only, ... Details", "we already have it below it"):
    the summary card draws NO disclaimer of its own; the Insights section's Data Disclaimer
    (with its Details link) covers it. Both halves are pinned: the card draws none, and the
    host mounts the summary and draws the Data Disclaimer after it in the SAME branch, so a
    summary is never on screen without one. With `app_sources`, also: the summary is mounted
    nowhere else (outside previews)."""
    problems = []
    if re.search(r"AnalysisDisclaimerText|InlineDisclaimerNotice|\.disclaimer\b", content):
        problems.append("the summary card must not draw a disclaimer of its own (owner 2026-12-13)")
    branch = _block(host, "} else if let score = score {")
    mount = branch.find("weeklySummary(for: score)")
    if mount < 0:
        problems.append("the summary must be mounted in the host's scored branch")
    data = re.search(r"AnalysisDisclaimerText\(text: Self\.dataDisclaimerText\(aiSummaryShown: "
                     r"aiSummaryShown\)\)", branch)
    if not data:
        problems.append("the host's scored branch must draw the Data Disclaimer")
    elif mount >= 0 and data.start() < mount:
        problems.append("the Data Disclaimer must come after the summary")
    text_fn = _block(host, "static func dataDisclaimerText(aiSummaryShown: Bool) -> String")
    if not re.search(r'"Data Disclaimer: [^"]*"\s*\+\s*"not personalized investment advice', text_fn):
        problems.append("the Data Disclaimer must say it is not personalized investment advice")
    if "PortfolioDigestSection(" not in _block(host, "private func weeklySummary(for score: "):
        problems.append("weeklySummary must mount PortfolioDigestSection")
    for name, src in (app_sources or {}).items():
        code = _without_previews(src)
        if ("PortfolioDigestSection(" in code
                and not name.endswith(("PortfolioInsightsSection.swift", "PortfolioDigestSection.swift"))):
            problems.append(f"{name} mounts the summary away from the Data Disclaimer")
        if ("PortfolioDigestContentView(" in code
                and not name.endswith(("PortfolioDigestSection.swift", "PortfolioDigestContentView.swift"))):
            problems.append(f"{name} draws a summary away from the Data Disclaimer")
    return problems


def check_the_ai_line_follows_the_card(content: str, host: str, models: str) -> list[str]:
    """Owner 2026-12-13 ("yes. add it"): while the summary card shows anything Cay AI wrote or
    chose, the Data Disclaimer under it also says "AI-written parts may contain errors." — and
    only then (a Free user, a locked card or the switched-off feature never sees it). Pinned link
    by link: the card publishes `showsAIWriting`, the key ORs and defaults to false, the host
    listens, and the text adds the line only when told."""
    problems = []
    copy = _block(models, "enum PortfolioDigestCopy")
    if 'static let aiMayContainErrors = "AI-written parts may contain errors."' not in copy:
        problems.append('PortfolioDigestCopy.aiMayContainErrors must read "AI-written parts may contain errors."')
    shows = _block(models, "var showsAIWriting: Bool")
    if "!headline.isEmpty || visibleSections.contains { $0.shownAILabel != nil }" not in shows:
        problems.append("showsAIWriting = a headline or any section whose AI label is shown")
    body = _block(content, "struct PortfolioDigestContentView: View")
    if ".preference(key: PortfolioDigestAIShownKey.self, value: digest.showsAIWriting)" not in body:
        problems.append("the card must publish digest.showsAIWriting")
    key = _block(content, "struct PortfolioDigestAIShownKey: PreferenceKey")
    if "static let defaultValue: Bool = false" not in key:
        problems.append("no card drawn must mean no AI line (defaultValue false)")
    if "value = value || nextValue()" not in key:
        problems.append("the key must OR every card's answer")
    branch = _block(host, "} else if let score = score {")
    if ".onPreferenceChange(PortfolioDigestAIShownKey.self) { aiSummaryShown = $0 }" not in branch:
        problems.append("the host must listen for PortfolioDigestAIShownKey on the scored branch")
    if "@State private var aiSummaryShown: Bool = false" not in host:
        problems.append("aiSummaryShown starts false")
    text_fn = _block(host, "static func dataDisclaimerText(aiSummaryShown: Bool) -> String")
    if "guard aiSummaryShown else { return base }" not in text_fn:
        problems.append("without AI writing on screen the Data Disclaimer is unchanged")
    if 'return base + " " + PortfolioDigestCopy.aiMayContainErrors' not in text_fn:
        problems.append("with AI writing on screen the Data Disclaimer adds the AI line")
    return problems


def check_the_endpoint_arms(endpoint: str) -> list[str]:
    problems = []
    for case in ("case getPortfolioDigest(id: String)", "case generatePortfolioDigest(id: String)"):
        if case not in endpoint:
            problems.append(f"missing `{case}`")
    if not re.search(
        r"case \.getPortfolioDigest\(let id\), \.generatePortfolioDigest\(let id\):\s*"
        r'return "/api/v1/portfolios/\\\(id\)/digest"', endpoint):
        problems.append("both cases must route to /api/v1/portfolios/{id}/digest")
    method = _block(endpoint, "var method: HTTPMethod")
    post_arm = method[:method.index("return .POST")]
    post_arm = post_arm[post_arm.rfind("case "):]
    if ".generatePortfolioDigest" not in post_arm:
        problems.append("generatePortfolioDigest must be a POST (never retried after a 5xx)")
    if re.search(r"\.getPortfolioDigest\b", method):
        problems.append("getPortfolioDigest must fall to the default GET arm")
    timeout = _block(endpoint, "var timeout: TimeInterval")
    m = re.search(r"case \.generatePortfolioDigest:\s*return (\d+)\b", timeout)
    if not m:
        problems.append("generatePortfolioDigest needs its own timeout arm")
    elif int(m.group(1)) < IOS_GENERATE_TIMEOUT_SECONDS or int(m.group(1)) <= _SERVER_DEADLINE_CEILING:
        problems.append(f"the POST timeout {m.group(1)} s must be >= {IOS_GENERATE_TIMEOUT_SECONDS} "
                        f"and above the server's {_SERVER_DEADLINE_CEILING} s deadline ceiling")
    if re.search(r"case \.getPortfolioDigest\b[^:]*:\s*return \d+", timeout):
        problems.append("the GET only reads the cache: it keeps the default timeout")
    return problems


_WRITES_ANSWER = re.compile(r"(?<![\w.])(?:self\.)?response\s*=\s*answer\b")


def check_answers_pass_the_isolation_gate(vm: str) -> list[str]:
    problems = []
    admit = _block(vm, "private func admit(")
    for needle, why in (
        ("token == requestToken", "the newest request only"),
        ("portfolioId == targetPortfolioId", "the portfolio this card shows only"),
        ("portfolioStore.activePortfolioId", "only while it is still the ACTIVE portfolio"),
        ("answer.portfolioId", "only when the body names the same portfolio"),
    ):
        if needle not in admit:
            problems.append(f"admit( no longer checks `{needle}` ({why})")
    for opener in ("private func fetch()", "private func generate(portfolioId: String, userInitiated: Bool)"):
        body = _block(vm, opener)
        at_admit = body.find("admit(token:")
        at_apply = body.find("apply(answer)")
        if at_admit < 0 or at_apply < 0 or at_admit > at_apply:
            problems.append(f"{opener} must pass admit( before apply(")
        if re.search(_WRITES_ANSWER, body):
            problems.append(f"{opener} writes the answer around the gate")
    apply_body = _block(vm, "private func apply(")
    if "response = answer" not in apply_body:
        problems.append("apply( is the one writer of the answer")
    # `vm.response = answer` in the preview mock is a different instance's field (not matched).
    if len(re.findall(_WRITES_ANSWER, vm)) != 1:
        problems.append("the answer is written somewhere other than apply(")
    display = _block(vm, "func display(for portfolioId: String) -> PortfolioDigestDisplay")
    if not re.match(r"\{\s*guard isShowing\(portfolioId\) else", display):
        problems.append("display(for:) must open on the isShowing gate")
    showing = _block(vm, "func isShowing(_ portfolioId: String) -> Bool")
    if not ("portfolioId == targetPortfolioId" in showing
            and "portfolioId == portfolioStore.activePortfolioId" in showing):
        problems.append("isShowing must require the target AND the active portfolio")
    week = _block(vm, "func weekLine(for portfolioId: String) -> String?")
    if "guard isShowing(portfolioId)" not in week:
        problems.append("the week line must pass the same gate")
    reset = _block(vm, "private func reset(")
    for clear in ("response = nil", "requestToken &+= 1", "targetPortfolioId = portfolioId"):
        if clear not in reset:
            problems.append(f"a portfolio switch must `{clear}`")
    pins = [m.start() for m in re.finditer(r"pinnedForPreview\s*=\s*true", vm)]
    mock = _block(vm, "static func mock(")
    mock_at = vm.index(mock)
    if len(pins) != 1 or not (mock_at <= pins[0] < mock_at + len(mock)):
        problems.append("the preview pin may be set only inside static func mock(")
    return problems


def check_reads_never_generate(vm: str, app_sources: dict[str, str]) -> list[str]:
    problems = []
    if vm.count(".generatePortfolioDigest(") != 1:
        problems.append("the POST must be sent from exactly one place")
    gen = _block(vm, "private func generate(portfolioId: String, userInitiated: Bool)")
    if ".generatePortfolioDigest(" not in gen:
        problems.append("the POST must live in generate(portfolioId:)")
    for opener in ("func load(portfolioId: String) async", "private func fetch()",
                   "func retryTapped()", "private func schedulePoll()", "init(apiClient:"):
        body = _block(vm, opener)
        if re.search(r"generate|startGenerate", body, flags=re.I):
            problems.append(f"{opener} reaches the generate path: a read must never write")
    for opener in ("private func fetch()", "func retryTapped()", "private func schedulePoll()",
                   "init(apiClient:", "private func runDeferredRead("):
        if "autoWriteIfDue(" in _block(vm, opener):
            problems.append(f"{opener} calls autoWriteIfDue(: only a load's read may")
    starts = [m.start() for m in re.finditer(r"(?<!func )\bstartGenerate\(userInitiated:", vm)]
    allowed = [_block(vm, "private func autoWriteIfDue(portfolioId: String)"),
               _block(vm, "func consentAllowed()")]
    spans = [(vm.index(b), vm.index(b) + len(b)) for b in allowed]
    if len(starts) != 2 or any(not any(a <= c < z for a, z in spans) for c in starts):
        problems.append("startGenerate( may be called only by autoWriteIfDue( and consentAllowed()")
    callers = [m.start() for m in re.finditer(r"\bgenerate\(portfolioId:", vm)]
    start = _block(vm, "private func startGenerate(userInitiated: Bool)")
    start_at = vm.index(start)
    gen_decl = vm.index("private func generate(portfolioId: String, userInitiated: Bool)")
    outside = [c for c in callers if not (start_at <= c < start_at + len(start)) and c != gen_decl + len("private func ")]
    if outside:
        problems.append("generate(portfolioId:) may be called only from startGenerate()")
    for name, src in app_sources.items():
        if name.endswith("APIEndpoint.swift") or name.endswith("PortfolioDigestViewModel.swift"):
            continue
        if ".generatePortfolioDigest" in src:
            problems.append(f"{name} names the generate endpoint: only the digest ViewModel may")
    return problems


def check_generate_failure_is_reported(vm: str) -> list[str]:
    gen = _block(vm, "private func generate(portfolioId: String, userInitiated: Bool)")
    catch = gen[gen.index("} catch {"):]
    problems = []
    if "AppActions.shared.reportMutationFailure(" not in catch:
        problems.append("a failed tap-initiated POST must report through reportMutationFailure")
    elif not re.search(r"if userInitiated \{\s*AppActions\.shared\.reportMutationFailure\(", catch):
        problems.append("only the user's Allow Cay AI write toasts: the automatic first write must not")
    fetch = _block(vm, "private func fetch()")
    if "reportMutationFailure" in fetch:
        problems.append("a background READ must not toast: it shows its own Retry state")
    return problems


def check_mover_colour_comes_only_from_the_sign(content: str, models: str,
                                                section: str) -> list[str]:
    """Gain / loss is decided in ONE place, `PortfolioDigestInk`, whose functions take a sign or a
    trend and nothing else — so no value text, reason or Insight can pick a colour — and every
    call hands it the row's own `renderedSign` / `trend`."""
    problems = []
    ink = _block(content, "private enum PortfolioDigestInk")
    mover = _block(ink, "static func mover(sign: Int) -> Color")
    rating = _block(ink, "static func rating(_ trend: PortfolioDigestTrend?) -> Color")
    mark = _block(ink, "static func mark(_ trend: PortfolioDigestTrend?) -> Color")
    if ink.count("static func ") != 3:
        problems.append("PortfolioDigestInk has exactly mover(sign:), rating(_:) and mark(_:)")
    if not re.search(r"if sign > 0 \{ return AppColors\.gain \}", mover) or \
            not re.search(r"if sign < 0 \{ return AppColors\.loss \}", mover):
        problems.append("a mover above zero is gain ink, below zero loss ink")
    if not re.search(r"\}\s*return AppColors\.textPrimary\s*\}?\s*$", mover.strip()):
        problems.append("a flat mover is plain ink")
    for name, body, up, down in (("rating", rating, "gain", "loss"),
                                 ("mark", mark, "gainGraphic", "lossGraphic")):
        if "switch trend" not in body or \
                not re.search(rf"case \.up: return AppColors\.{up}\b", body) or \
                not re.search(rf"case \.down: return AppColors\.{down}\b", body):
            problems.append(f"{name}: a Snapshot point that moved up is gain, down is loss")
    outside = content.replace(ink, "")
    if re.search(r"AppColors\.(gain|loss)", outside):
        problems.append("gain / loss ink appears outside PortfolioDigestInk")
    if re.search(r"AppColors\.(gain|loss)", section):
        problems.append("the section colours something gain / loss itself")
    calls = re.findall(r"PortfolioDigestInk\.(\w+)\(([^()]*)\)", outside)
    want = {("mover", "sign: row.renderedSign"), ("rating", "row.trend"), ("mark", "row.trend")}
    if set(calls) != want:
        problems.append(f"the ink is asked with something other than the row's sign / trend: {calls}")
    arrow = re.search(r"Image\(systemName: ([^)]*)\)", _block(content, "private var nameAndMarks"))
    if not arrow or arrow.group(1) != 'row.trend == .down ? "arrow.down" : "arrow.up"':
        problems.append("a changed rating's arrow follows its trend")
    row = _block(models, "struct PortfolioDigestRowDTO")
    if not re.search(r"trend = DigestDecoding\.text\(c, \.trend\)", row):
        problems.append("the trend is decoded from the wire `trend` only")
    sign = _block(models, "var renderedSign: Int")
    if "changePct" not in sign or re.search(r"\bvalue\b|label", sign):
        problems.append("renderedSign must read change_pct only")
    if ".toNearestOrAwayFromZero" not in sign or "* 10" not in sign:
        problems.append("renderedSign must round to one decimal, half away from zero (0.0% = flat)")
    return problems


def check_the_approved_layout(content: str, models: str, section: str) -> list[str]:
    """The drawing the owner approved on 2026-12-18, split over two cards the same day ("move the
    Snapshot rating to the Snapshot card"; "use one title only"): no mover logo ("remove the
    logo", the same day) and no mover bar, changed ratings as full-width rows, the
    unchanged ones as one quiet line, one title per card with the week beside it, and a footer that
    says when the next summary comes instead of "Written Dec 13"."""
    problems = []
    host = _block(content, "struct PortfolioDigestContentView: View")
    # "use one title only": the card's header is the title, so the movers' part draws none.
    if "PortfolioDigestHeading(" in host or "section.title" in content or "section.subtitle" in content:
        problems.append("the movers card has ONE title: its own header's")
    if ".snapshots" in host or "PortfolioDigestChangedRatingRow" in host:
        problems.append("the rating changes are drawn in the Snapshots card, not under the movers")
    movers = _block(host, "private var movers: some View")
    order = [movers.find(s) for s in ("digest.section(.movers)", "PortfolioDigestInsight(section: section)",
                                      "PortfolioDigestMoverRow(row: row)", "section.note",
                                      "PortfolioDigestCopy.noMovers")]
    if -1 in order or order != sorted(order):
        problems.append("the movers are the Insight, the rows, then the note — and a line when there are none")
    changes = _block(content, "struct PortfolioRatingChangesView: View")
    order = [changes.find(s) for s in (
        "PortfolioDigestHeading(title: PortfolioDigestCopy.changesTitle, trailing: changes.periodText)",
        "changes.staleNote", "PortfolioDigestInsight(section: section)",
        "section.changedRows.enumerated()", "PortfolioDigestChangedRatingRow(row: row)",
        "section.unmovedText", "PortfolioDigestUncomparedList(rows: uncompared)", "changes.note")]
    if -1 in order or order != sorted(order):
        problems.append("Recent changes: title and week, the Insight, the changed rows, the unmoved line, "
                        "the uncompared, then the note")
    if "section.listedUncomparedRows" not in changes:
        problems.append("a rating with nothing to compare is listed only when it adds something")
    if len(re.findall(r"PortfolioDigestInsight\(section: section\)", content)) != 2:
        problems.append("each part draws its Insight once")
    mover = _block(content, "private struct PortfolioDigestMoverRow: View")
    if re.search(r"Logo|\w*Image\(|Monogram", mover):
        problems.append("a mover row draws a logo or an icon: the owner had it removed")
    if re.search(r"\b(Rectangle|RoundedRectangle|Capsule|ProgressView|GeometryReader)\(", mover):
        problems.append("a mover row draws a shape: the owner had the bar removed")
    changed = _block(content, "private struct PortfolioDigestChangedRatingRow: View")
    if "ViewThatFits(in: .horizontal)" not in changed or ".portfolioDigestInset()" not in changed or \
            "nameAndMarks.fixedSize(horizontal: true" not in changed or \
            "levels.fixedSize(horizontal: true" not in changed:
        problems.append("a changed rating is a full-width inset row that stacks when it does not fit")
    inset = _block(content, "func portfolioDigestInset() -> some View")
    if ".frame(maxWidth: .infinity, alignment: .leading)" not in inset or \
            ".fill(AppColors.cardBackgroundLight)" not in inset:
        problems.append("the inset is the full width on cardBackgroundLight")
    dto = _block(models, "struct PortfolioDigestSectionDTO")
    for prop, rule in (("var changedRows", r"trend == \.up \} \+ shownRows\.filter \{ \$0\.trend == \.down"),
                       ("var unchangedRows", r"shownRows\.filter \{ \$0\.trend == \.same \}"),
                       ("var uncomparedRows", r"shownRows\.filter \{ \$0\.trend == nil \}")):
        if not re.search(rule, _block(dto, prop)):
            problems.append(f"{prop} no longer reads the trend")
    listed = _block(dto, "var listedUncomparedRows")
    if not re.search(r"if rows\.count < shownRows\.count \{ return rows \}", listed) or \
            not re.search(r"sharedUncomparedDetail == nil \? rows\.filter \{ \$0\.detail != nil \} : \[\]", listed):
        problems.append("bare levels are never listed: the star rows above already show them")
    unmoved = _block(dto, "var unmovedText")
    if "unchangedRows.map(\\.label)" not in unmoved or "guard !shownRows.isEmpty, shownText == nil" not in unmoved:
        problems.append("the unmoved line names the unchanged ratings, and never repeats the Insight")
    changed_dto = _block(models, "struct PortfolioRatingChanges")
    if "var periodText: String? { section.subtitle ?? weekText }" not in changed_dto:
        problems.append("the title names the covered week, or the OLDER week the ratings were compared with")
    if "section.status != .empty" not in changed_dto:
        problems.append("nothing is drawn when no rating exists: the card above says so")
    if "subtitle = DigestDecoding.text(c, .subtitle)" not in _block(dto, "init(from decoder: Decoder)"):
        problems.append("subtitle must be decoded leniently")
    change = _block(models, "struct PortfolioDigestRatingChange")
    names = re.search(r"static let levelNames: \[String\] = \[([^\]]*)\]", change)
    want = [LEVEL_NAMES[n] for n in range(1, 6)]
    if not names or re.findall(r'"([^"]*)"', names.group(1)) != want:
        problems.append(f"the level names must be the server's, weakest first: {want}")
    footer = _block(models, "var footerText: String")
    if "PortfolioDigestCopy.cadence" not in footer or "generatedAt" in footer:
        problems.append("the footer says when the next summary comes, never when this one was written")
    copy = _block(models, "enum PortfolioDigestCopy")
    if 'static let cadence = "Updated every Saturday"' not in copy:
        problems.append("the footer says the card is updated every Saturday")
    if 'static let title = "Weekly Top Movers"' not in copy or \
            'static let changesTitle = "Recent changes"' not in copy or \
            "static let lockedTitle = title" not in copy:
        problems.append("the two titles are the owner's (2026-12-18), the locked card's included")
    week = re.search(r"static func weekLine\(_ week: PortfolioDigestWeekDTO\?\) -> String\? "
                     r"\{ week\?\.rangeText \}", copy)
    if not week:
        problems.append("the week beside the title is the dates alone")
    header = _block(section, "private var header: some View")
    if "PortfolioDigestHeading(" not in header or "trailing: week" not in header or \
            "viewModel.weekLine(for: portfolioId)" not in header:
        problems.append("the card's title carries the covered week on its right")
    return problems


def check_the_rating_changes_reach_the_snapshots_card(content: str, vm: str, section: str, host: str,
                                                      card: str) -> list[str]:
    """The rating changes come from the summary card's ViewModel (one read, one isolation gate) and
    are drawn by the Snapshots card: the summary hands them up through a preference, the host keeps
    them only for the portfolio on screen, and they leave with the branch that wrote them."""
    problems = []
    key = _block(content, "struct PortfolioRatingChangesKey: PreferenceKey")
    if "static let defaultValue: PortfolioRatingChanges? = nil" not in key or \
            "value = value ?? nextValue()" not in key:
        problems.append("no summary drawn = no changes")
    read = _block(vm, "func ratingChanges(for portfolioId: String) -> PortfolioRatingChanges?")
    gate = read.find("guard isShowing(portfolioId) else { return nil }")
    if gate < 0 or read.find("onScreen()") < gate:
        problems.append("ratingChanges(for:) must pass the isolation gate before it reads an answer")
    if "PortfolioDigestCopy.weekLine(shown.answer?.week)" not in read:
        problems.append("the changes carry the DRAWN answer's week")
    if not re.search(r"case \.ready\(let digest\):.*?case \.outdated\(let digest, let reason\):.*?"
                     r"staleReason: reason\).*?default:\s*return nil", read, flags=re.S):
        problems.append("only a summary on screen has changes to hand up")
    if not re.search(r"\.preference\(key: PortfolioRatingChangesKey\.self, "
                     r"value: viewModel\.ratingChanges\(for: portfolioId\)\)",
                     _block(section, "var body: some View")):
        problems.append("the summary card must hand its rating changes up")
    if "@State private var ratingChanges: PortfolioRatingChanges? = nil" not in host:
        problems.append("the host starts with no changes")
    if "guard let published, published.portfolioId == portfolioId else { return nil }" not in \
            _block(host, "static func ratingChanges("):
        problems.append("one portfolio's changes may never be drawn under another")
    if "changes: Self.ratingChanges(ratingChanges, for: digestPortfolioId)," not in host:
        problems.append("the Snapshots card must get the changes through the portfolio check")
    if ".onPreferenceChange(PortfolioRatingChangesKey.self) { ratingChanges = $0 }" not in \
            _block(host, "} else if let score = score {"):
        problems.append("the host must listen on the scored branch")
    if not re.search(r"if !visible \{[^}]*\bratingChanges = nil\b[^}]*\}", _block(host, "var body: some View")):
        problems.append("the changes must leave with the scored branch")
    writes = [w.strip() for w in re.findall(r"(?<![\w.])ratingChanges\s*=(?!=)\s*([^\n]*)", host)]
    if sorted(writes) != ["$0 }", "nil"]:
        problems.append(f"ratingChanges is written outside the listener and the reset: {writes!r}")
    drawn = _block(card, "var body: some View")
    if not re.search(r"if isExpanded \{\s*expandedContent\s*"
                     r"if let changes, Self\.showsChanges\(phase: phase\) \{\s*"
                     r"PortfolioRatingChangesView\(changes: changes\)\s*"
                     r"\.padding\(\.top, AppSpacing\.(?:md|lg|xl)\)\s*\}\s*\}", drawn):
        problems.append("Recent changes sit under the ratings, inside the open card, clearly apart")
    shows = _block(card, "static func showsChanges(phase: PortfolioQualityPhase) -> Bool")
    if not re.search(r"case \.loaded, \.failed: return true\s*case \.idle, \.loading: return false", shows):
        problems.append("the changes wait while the ratings above are on their way")
    if len(re.findall(r"\bPortfolioRatingChangesView\(", content + section + host + card)) != 1:
        problems.append("the changes are drawn once")
    return problems


def check_the_retired_lines_are_dropped(models: str) -> list[str]:
    """Owner 2026-12-18: "still have the "change from the Fri,..." and "compared with the..." remove
    it for me". The server stopped sending both, but the app drops them too, so an older server (or
    an answer it cached) cannot bring them back. Same two sentences as the server's own clean-up."""
    problems = []
    digest = _block(models, "struct PortfolioDigestResponseDTO: Decodable, Sendable, Equatable")
    if not re.search(r"digest = DigestDecoding\.lenient\(c, PortfolioDigestBodyDTO\.self, \.digest\)\?"
                     r"\s*\.withoutRetiredLines\(week: summaryWeek\)", digest):
        problems.append("every decoded answer must pass through withoutRetiredLines(week:)")
    if not re.search(r"let summaryWeek: PortfolioDigestWeekDTO\? = DigestDecoding\.lenient\("
                     r"c, PortfolioDigestWeekDTO\.self, \.week\)\s*week = summaryWeek", digest):
        problems.append("the clean-up reads the summary's own week")
    body = _block(models, "struct PortfolioDigestBodyDTO: Decodable, Sendable, Equatable")
    if "sections: sections.map { $0.withoutRetiredLines(week: week) }" not in body:
        problems.append("every section is cleaned")
    section = _block(_block(models, "struct PortfolioDigestSectionDTO: Decodable, Sendable, Equatable"),
                     "func withoutRetiredLines(week: PortfolioDigestWeekDTO?) -> PortfolioDigestSectionDTO")
    if not re.search(r"case \.movers:\s*shownNote = PortfolioDigestRetiredNote\.movers\(note\)", section):
        problems.append("the movers' line must go")
    if not re.search(r"case \.snapshots:\s*\(shownSubtitle, shownNote\) = PortfolioDigestRetiredNote\.ratings\(",
                     section):
        problems.append("the ratings' line must go")
    if "subtitle: shownSubtitle" not in section or "note: shownNote" not in section:
        problems.append("the cleaned subtitle and note must be the ones kept")
    rule = _block(models, "enum PortfolioDigestRetiredNote")
    if 'compared == weekBefore ? nil : "Since the week of " + compared' not in rule or \
            "dayText(week?.startDate, daysBefore: 7)" not in rule:
        problems.append("an older compared week keeps its name; the week before needs none")
    literals = dict(re.findall(r'private static let (\w+): String =\s*"([^"\n]*)"', rule))
    for name, theirs in (("moversLine", facts_mod._OLD_MOVERS_NOTE_RE),
                         ("comparedLine", facts_mod._OLD_COMPARED_NOTE_RE)):
        ours = literals.get(name, "").replace("\\(day)", literals.get("day", "")).replace("\\\\", "\\")
        if ours.replace("[0-9]", "\\d") != re.sub(r"[()]", "", theirs.pattern):
            problems.append(f"{name} differs from the server's: {ours!r}")
    return problems


def check_no_silent_failure(sources: dict[str, str]) -> list[str]:
    problems = []
    for name, src in sources.items():
        if "try?" in src:
            problems.append(f"{name}: `try?` swallows a failure (log it instead)")
        if re.search(r"\bprint\(", src):
            problems.append(f"{name}: print( (use the Logger)")
    return problems


_ADVICE = re.compile(
    r"\b(should|consider\w*|rebalanc\w*|trim\w*|too concentrated|buy|sell|reduce|increase "
    r"your|diversify|you must|recommend(?!ation))\b",
    flags=re.I,
)


def check_copy_is_plain(sources: dict[str, str]) -> list[str]:
    problems = []
    for name, src in sources.items():
        for lit in _string_literals(_without_previews(src)):
            if _ADVICE.search(lit):
                problems.append(f"{name}: advice wording in {lit!r}")
    return problems


def check_server_message_is_never_drawn(content: str, section: str) -> list[str]:
    problems = []
    for name, src in (("content", content), ("section", section)):
        if re.search(r"\.message\b", src):
            problems.append(f"the {name} view reads a `.message`: the card speaks iOS copy only")
    return problems


def check_disabled_draws_nothing(vm: str, section: str) -> list[str]:
    problems = []
    mapping = _block(vm, "static func display(for response: PortfolioDigestResponseDTO")
    if not re.search(r"case \.disabled:\s*return \.hidden", mapping):
        problems.append("`disabled` must map to .hidden")
    state = _block(section, "private var stateView: some View")
    if not re.search(r"case \.hidden:\s*EmptyView\(\)", state):
        problems.append("the hidden state must draw EmptyView()")
    if not re.search(r"case \.loading\(let showsCard\):\s*if showsCard\s*\{", state):
        problems.append("a first read before the feature is known live must draw nothing")
    failed = re.search(r"case \.failed:\s*return ([^\n]+)", _block(vm, _PHASE_DISPLAY))
    if not failed or "featureKnownLive ?" not in failed.group(1):
        problems.append("a failed first read must not draw a Retry card for a feature that may be off")
    return problems


def check_an_unrecognised_status_hides_the_card(models: str, vm: str) -> list[str]:
    """2026-12-10 main-session decision: a NON-EMPTY status this build does not know (a newer
    server's) HIDES the card, as `schemas/portfolio_digest.py` says; a Retry would only fetch
    the same value again. A missing / empty status stays `.unavailable` (Retry may help)."""
    problems = []
    response = _block(models, "struct PortfolioDigestResponseDTO")
    pred = _block(response, "static func isUnrecognised(_ wire: String?) -> Bool")
    if not re.search(r"guard !key\.isEmpty else \{ return false \}", pred):
        problems.append("a missing or empty status must NOT count as unrecognised (it reads .unavailable)")
    if "PortfolioDigestStatus(rawValue: key) == nil" not in pred:
        problems.append("unrecognised = a non-empty value with no PortfolioDigestStatus case")
    if not re.search(r"var statusIsUnrecognised: Bool \{ Self\.isUnrecognised\(rawStatus\) \}", response):
        problems.append("statusIsUnrecognised must read the RAW wire value")
    mapping = _block(vm, "static func display(for response: PortfolioDigestResponseDTO")
    first = mapping.index("switch response.status")
    if not re.search(r"if response\.statusIsUnrecognised \{ return \.hidden \}", mapping[:first]):
        problems.append("an unrecognised status must map to .hidden BEFORE the status switch")
    return problems


def test_an_unrecognised_status_hides_the_card():
    assert check_an_unrecognised_status_hides_the_card(_code(_MODELS), _code(_VM)) == []


def check_reads_follow_server_confirmed_writes(vm: str) -> list[str]:
    """The holdings signature follows the store's OPTIMISTIC rows, so a read sent on that change
    can see the server's old rows and answer `ready`; when the write confirms, the rows do not
    change again. The confirmed-write counter must therefore be part of the load key, and a
    load skipped while this card's POST is out must run once the POST's answer lands."""
    problems = []
    key = _block(vm, _LOAD_KEY)
    if not re.search(r"let confirmedWrites: Int = portfolioStore\.confirmedMutationCount\b", key):
        problems.append("loadKey must read portfolioStore.confirmedMutationCount")
    if not re.search(r'return\s+"[^"\n]*\\\(confirmedWrites\)[^"\n]*"', key):
        problems.append("the confirmed-write counter must be IN the returned key")
    load = _block(vm, "func load(portfolioId: String) async")
    skip = re.search(r"else if phase == \.generating \{(.*?)return\s*\}", load, flags=re.S)
    if not skip or not re.search(r"\bdeferredRead = true\b", skip.group(1)):
        problems.append("a load skipped during the POST must set deferredRead = true")
    gen = _block(vm, "private func generate(portfolioId: String, userInitiated: Bool)")
    catch_at = gen.index("} catch {")
    catch = _block(gen[catch_at:], "} catch {")
    after_catch = gen[gen.index(catch, catch_at) + len(catch):]
    if "await runDeferredRead(portfolioId: portfolioId)" not in after_catch:
        problems.append("generate( must run the deferred read after its do/catch")
    deferred = _block(vm, "private func runDeferredRead(portfolioId: String) async")
    if "deferredRead = false" not in deferred or "await fetch()" not in deferred:
        problems.append("runDeferredRead must clear the flag and READ (never generate)")
    if re.search(r"generate", deferred, flags=re.I):
        problems.append("runDeferredRead reaches the generate path")
    for opener, clear in (("private func fetch()", "deferredRead = false"),
                          ("private func reset(", "deferredRead = false")):
        if clear not in _block(vm, opener):
            problems.append(f"{opener} must `{clear}`")
    return problems


def check_a_generating_answer_never_spins_unattended(vm: str) -> list[str]:
    """A spinner (`.working`) is drawn only while a read or POST is on the wire or scheduled.
    Every path that ends with nothing scheduled rests through `restingPhase`, which turns a
    `generating` answer into "Check again" (`.pollExhausted`) — a failed follow-up read used to
    leave the card on an endless spinner with no button."""
    problems = []
    resting = _block(vm, "private var restingPhase: Phase")
    if not re.search(r"response\.status == \.generating \? \.pollExhausted : \.settled", resting):
        problems.append("restingPhase must rest a `generating` answer on .pollExhausted")
    for opener in ("private func fetch()", "private func generate(portfolioId: String, userInitiated: Bool)"):
        body = _block(vm, opener)
        catch = _block(body[body.index("} catch {"):], "} catch {")
        if re.search(r"phase\s*=\s*[^\n]*:\s*\.settled\b", catch):
            problems.append(f"{opener}'s catch settles directly: it must rest through restingPhase")
        if catch.count("restingPhase") < 2:
            problems.append(f"{opener}'s cancel AND failure paths must both use restingPhase")
    cancel = _block(vm, "private func cancelPoll()")
    if not re.search(r"if phase == \.polling \{ phase = restingPhase \}", cancel):
        problems.append("cancelPoll must rest through restingPhase")
    display = _block(vm, _PHASE_DISPLAY)
    settled = display[display.index("case .settled:"):] if "case .settled:" in display else ""
    if not re.search(r"if response\.status == \.generating \{ return \.stillWorking \}", settled):
        problems.append("a settled `generating` answer must draw .stillWorking, never .working")
    return problems


def check_the_section_wiring(section: str) -> list[str]:
    problems = []
    body = _block(section, "var body: some View")
    if body.count(".task(id: loadKey)") != 1:
        problems.append("one .task(id: loadKey) on the persistent container")
    if ".task(" in _block(section, "private var stateView: some View"):
        problems.append("a .task inside a state re-runs the read on every state change")
    reset = _block(body, ".onPresentationReset")
    for clear in ("showPaywall = false", "viewModel.isConsentPresented = false"):
        if clear not in reset:
            problems.append(f"the presentation reset must `{clear}`")
    for modifier in (".sheet(isPresented: $showPaywall)",
                     ".fullScreenCover(isPresented: $viewModel.isConsentPresented"):
        if modifier not in body:
            problems.append(f"missing `{modifier}`")
    for inject in (".environment(\\.appState, appState)",):
        if body.count(inject) < 2:
            problems.append("both presented screens must be re-injected with \\.appState")
    if "init(portfolioId: String, refreshToken: Int) {" not in section:
        problems.append("the host's entry point is init(portfolioId:refreshToken:)")
    return problems


_LOAD_KEY = "func loadKey(portfolioId: String, tier: String, isSignedIn: Bool, refreshToken: Int) -> String"


def check_a_refresh_re_reads_the_digest(vm: str, section: str, host: str, screen: str,
                                        tvm: str) -> list[str]:
    """Review b2 #9: while the feature is not yet known to be on, a failed first read draws
    NOTHING (no Retry: the feature may be off) — and nothing in the load key moved on a
    pull-to-refresh, so the card stayed hidden until an edit, a switch or a relaunch. The
    screen's refresh count now rides the chain TrackingViewModel.refresh() → TrackingView →
    PortfolioInsightsSection → PortfolioDigestSection → the load key, so a refresh re-reads
    the ACTIVE portfolio's summary: a GET (a load never generates — `check_reads_never_generate`)
    that a POST on the wire still defers (`check_reads_follow_server_confirmed_writes`)."""
    problems = []
    key = _block(vm, _LOAD_KEY)
    if not re.search(r'return\s+"[^"\n]*\\\(refreshToken\)[^"\n]*"', key):
        problems.append("the refresh token must be IN the returned load key")
    # The same portfolio after a refresh must reach the read: the only early exits in `load`
    # are the POST-on-the-wire skip and the not-active guard.
    load = _block(vm, "func load(portfolioId: String) async")
    allowed = (_block(load, "else if phase == .generating {"),
               _block(load, "guard portfolioId == portfolioStore.activePortfolioId else {"))
    rest = load
    for block in allowed:
        rest = rest.replace(block, "{}", 1)
    if re.search(r"\breturn\b", rest):
        problems.append("load( returns early outside the POST skip / not-active guard: a refresh may not re-read")
    if "await fetch()" not in rest:
        problems.append("load( no longer reads")

    if not re.search(r"^\s*let refreshToken: Int\s*$", section, flags=re.M):
        problems.append("PortfolioDigestSection must hold the host's refresh token")
    live_init = _block(section, "init(portfolioId: String, refreshToken: Int) {")
    if "self.refreshToken = refreshToken" not in live_init:
        problems.append("the live init drops the host's refresh token")
    if "refreshToken: refreshToken" not in _block(section, "private var loadKey: String {"):
        problems.append("the section's load key ignores the refresh token")

    if not re.search(r"\bvar digestRefreshToken: Int = 0\b", host):
        problems.append("PortfolioInsightsSection must carry the refresh token")
    entries = _block(host, "private func weeklySummary(")
    if "PortfolioDigestSection(portfolioId: digestId, refreshToken: digestRefreshToken)" not in entries:
        problems.append("the summary card is mounted without the refresh token")

    insights = _block(screen, "private var insightsSection: some View {")
    if "digestRefreshToken: viewModel.refreshGeneration" not in insights:
        problems.append("the screen does not hand its refresh count to the summary card")

    if not re.search(r"@Published private\(set\) var refreshGeneration: Int = 0\b", tvm):
        problems.append("TrackingViewModel.refreshGeneration is gone (or writable from outside)")
    refresh = _block(tvm, "func refresh() async {")
    bump = "refreshGeneration &+= 1"
    if bump not in refresh:
        problems.append("refresh() no longer bumps refreshGeneration")
    elif refresh.index("await loadData()") > refresh.index(bump):
        problems.append("refreshGeneration is bumped before the reload: the summary reads the old list")
    if len(re.findall(r"\brefreshGeneration\s*(?:&?[-+]=|=(?!=))", tvm)) != 1:
        problems.append("refreshGeneration is written outside refresh()")
    return problems


# ── tests ──────────────────────────────────────────────────────────────────────────────────

def _sources() -> dict[str, str]:
    return {p.name: _code(p) for p in _FEATURE_FILES}


def _app_sources() -> dict[str, str]:
    return {str(p.relative_to(_IOS)): _code(p) for p in sorted(_IOS.rglob("*.swift"))}


def test_the_feature_files_exist():
    for path in _FEATURE_FILES:
        assert path.is_file(), f"missing {path.relative_to(_REPO)}"


def test_coding_keys_match_the_schema():
    assert check_coding_keys_match_the_schema(_code(_MODELS)) == []


def test_every_backend_value_has_a_swift_case():
    assert check_every_backend_value_has_a_swift_case(_code(_MODELS)) == []


def test_status_decodes_as_a_string_with_an_unavailable_fallback():
    assert check_status_decodes_as_a_string_with_an_unavailable_fallback(_code(_MODELS)) == []


def test_the_card_draws_no_disclaimer_and_the_host_covers_it():
    assert check_the_card_draws_no_disclaimer_and_the_host_covers_it(
        _code(_CONTENT), _code(_HOST), _app_sources()) == []


def test_the_ai_line_follows_the_card():
    assert check_the_ai_line_follows_the_card(_code(_CONTENT), _code(_HOST), _code(_MODELS)) == []


def test_the_app_wide_mount_scan_is_not_vacuous():
    """The app-wide half must see the real mounts (a scan that read nothing passes on anything)
    and must flag a summary mounted on another screen."""
    app = _app_sources()
    assert any("PortfolioDigestSection(" in _without_previews(src) for src in app.values())
    moved = dict(app)
    moved["Views/Screens/SomeOtherScreen.swift"] = "struct X { var body: some View { PortfolioDigestSection(portfolioId: id, refreshToken: 0) } }"
    assert check_the_card_draws_no_disclaimer_and_the_host_covers_it(
        _code(_CONTENT), _code(_HOST), moved)


def test_the_endpoint_arms():
    assert check_the_endpoint_arms(_code(_ENDPOINT)) == []


def test_answers_pass_the_isolation_gate():
    assert check_answers_pass_the_isolation_gate(_code(_VM)) == []


def test_reads_never_generate():
    assert check_reads_never_generate(_code(_VM), _app_sources()) == []


def test_generate_failure_is_reported():
    assert check_generate_failure_is_reported(_code(_VM)) == []


def test_mover_colour_comes_only_from_the_sign():
    assert check_mover_colour_comes_only_from_the_sign(
        _code(_CONTENT), _code(_MODELS), _code(_SECTION)) == []


def test_the_approved_layout():
    assert check_the_approved_layout(_code(_CONTENT), _code(_MODELS), _code(_SECTION)) == []


def _font_of(source: str, text: str) -> str | None:
    """The AppTypography token of the one `Text(<text>)` in `source`; None when it is not there once."""
    found = re.findall(re.escape(f"Text({text})") + r"\s*\.font\(([\w.]+)\)", source)
    return found[0] if len(found) == 1 else None


def check_the_mover_rows_match_the_portfolio_rows(content: str, row: str, label: str) -> list[str]:
    """"the % on weekly top movers much be the same size as the % move of the portfolio card" and
    "the ticker code ... the same size and font as on the portfolio" (owner 2026-12-18). Both fonts
    are read from the portfolio row's own sources (`AssetRow`, `PriceChangeLabel`)."""
    problems = []
    mover = _block(content, "private struct PortfolioDigestMoverRow: View")
    ticker = _font_of(row, "asset.ticker")
    if ticker is None:
        return ["the portfolio row's ticker font was not found"]
    if _font_of(mover, "row.label") != ticker:
        problems.append(f"the mover's ticker is {_font_of(mover, 'row.label')}, the portfolio row's is {ticker}")
    # The day change: `AssetRow` asks for no size of its own, so it draws the label's default.
    day = re.search(r"PriceChangeLabel\(\s*changePercent: asset\.changePercent,(.*?)\n\s*\)", row, flags=re.S)
    if not day or "fontSize" in day.group(1):
        problems.append("the portfolio row's % no longer uses PriceChangeLabel's default size")
    if "var fontSize: CGFloat = PriceChangeLabel.dayChangeSize" not in label or \
            not re.search(r"static func textFont\(size: CGFloat = PriceChangeLabel\.dayChangeSize\) -> Font \{\s*"
                          r"\.system\(size: size, weight: \.semibold\)\s*\}", label) or \
            not re.search(r"Text\(formattedChange\)\s*\.font\(Self\.textFont\(size: fontSize\)\)", label):
        problems.append("PriceChangeLabel must draw its text with textFont, at dayChangeSize by default")
    if not re.search(r"Text\(row\.value\)\s*\.font\(PriceChangeLabel\.textFont\(\)\)", mover):
        problems.append("the mover's % must use the portfolio row's own % font")
    if mover.count(".font(") != 3:
        problems.append("a mover row has three texts: the ticker, the % and the reason")
    return problems


def test_the_mover_rows_match_the_portfolio_rows():
    assert check_the_mover_rows_match_the_portfolio_rows(
        _code(_CONTENT), _code(_ASSET_ROW), _code(_PRICE_CHANGE)) == []


def check_the_rating_rows_match_the_snapshot_rows(content: str, card: str) -> list[str]:
    """"use the same font size as the snapshot. for both growth,... and moderate->solid, and the
    other" (owner 2026-12-18): every rating row under Recent changes uses the fonts of the Snapshot
    rows above it, read from that card's own source."""
    problems = []
    fonts = _block(content, "private enum PortfolioDigestRatingFont")
    tokens = dict(re.findall(r"static var (\w+): Font \{ (AppTypography\.\w+) \}", fonts))
    name, level = _font_of(card, "category.rawValue"), _font_of(card, "Self.axisRatingText(axis)")
    if name is None or level is None:
        return ["the Snapshot row's name or level font was not found"]
    if tokens.get("name") != name:
        problems.append(f"the rating name is {tokens.get('name')}, the Snapshot row's is {name}")
    if tokens.get("level") != level:
        problems.append(f"the rating level is {tokens.get('level')}, the Snapshot row's is {level}")
    # The old level is the same size, not bold: the new one is the rating that counts.
    if f"{tokens.get('oldLevel')}Emphasis" != level:
        problems.append("the old level is the Snapshot level's size, regular weight")
    for struct, want in (
            ("PortfolioDigestChangedRatingRow", {"row.label": "name", "change.before": "oldLevel",
                                                 '"→"': "oldLevel", "change.after": "level", "row.value": "level"}),
            ("PortfolioDigestUncomparedList", {"row.label": "name", "row.value": "level"})):
        block = _block(content, f"private struct {struct}: View")
        for text, role in want.items():
            if _font_of(block, text) != f"PortfolioDigestRatingFont.{role}":
                problems.append(f"{struct}: {text} does not use the {role} font")
    return problems


def test_the_rating_rows_match_the_snapshot_rows():
    assert check_the_rating_rows_match_the_snapshot_rows(_code(_CONTENT), _code(_CARD)) == []


def test_the_rating_changes_reach_the_snapshots_card():
    assert check_the_rating_changes_reach_the_snapshots_card(
        _without_previews(_code(_CONTENT)), _code(_VM), _without_previews(_code(_SECTION)),
        _without_previews(_code(_HOST)), _without_previews(_code(_CARD))) == []


def test_the_retired_lines_are_dropped():
    assert check_the_retired_lines_are_dropped(_code(_MODELS)) == []


def test_no_silent_failure():
    assert check_no_silent_failure(_sources()) == []


def test_copy_is_plain():
    assert check_copy_is_plain(_sources()) == []


def test_server_message_is_never_drawn():
    assert check_server_message_is_never_drawn(_code(_CONTENT), _code(_SECTION)) == []


def test_disabled_draws_nothing():
    assert check_disabled_draws_nothing(_code(_VM), _code(_SECTION)) == []


def test_the_section_wiring():
    assert check_the_section_wiring(_code(_SECTION)) == []


def test_reads_follow_server_confirmed_writes():
    assert check_reads_follow_server_confirmed_writes(_code(_VM)) == []


def test_a_generating_answer_never_spins_unattended():
    assert check_a_generating_answer_never_spins_unattended(_code(_VM)) == []


def test_a_refresh_re_reads_the_digest():
    assert check_a_refresh_re_reads_the_digest(
        _code(_VM), _code(_SECTION), _code(_HOST), _code(_SCREEN), _code(_TRACKING_VM)) == []


def check_ai_labels_are_drawn(content: str, models: str) -> list[str]:
    """2026-12-12 review: a mover's reason line may be Cay AI's (an Updates card's cause, a
    headline Cay AI picked) and drew unmarked. The server owns the label (`ai_label`); the card
    draws it over each section, and an older body without one keeps "Insight" over its text —
    never AI-chosen text with no label."""
    problems = []
    box = _block(content, "private struct PortfolioDigestInsight: View")
    if not re.search(r"if let label = section\.shownAILabel \{\s*"
                     r"box\(label: label, text: section\.shownText\)\s*\}", _block(box, "var body: some View")):
        problems.append("the Insight must be drawn from section.shownAILabel")
    if "PortfolioDigestCopy.insightLabel" in content:
        problems.append("the views must not draw a fixed label over the server's own")
    if len(re.findall(r"\bsection\.(?:shownText|text)\b", content)) != 1:
        problems.append("a section's text is drawn only inside its labelled Insight box")
    if not re.search(r"AIInsightLabel\(\s*text: label,", _block(box, "private func mark(_ label: String)")):
        problems.append("the Insight's mark is AIInsightLabel(text: label)")
    body = _block(box, "private func box(label: String, text: String?)")
    if body.count("mark(label)\n") != 2 or not re.search(r"\{\s*mark\(label\)\s*Text\(text\)", body) or \
            not re.search(r"\} else \{\s*mark\(label\)\s*\}", body):
        problems.append("the label must sit above the AI text, and stay when there is no text")
    dto = _block(models, "struct PortfolioDigestSectionDTO")
    decoder = _block(dto, "init(from decoder: Decoder)")
    if "aiLabel = DigestDecoding.text(c, .aiLabel)" not in decoder:
        problems.append("ai_label must be decoded leniently (DigestDecoding.text)")
    shown = _block(dto, "var shownAILabel: String?")
    if "guard status == .ok else { return nil }" not in shown:
        problems.append("only an ok section carries a label")
    if not re.search(r"if let label = aiLabel, !label\.isEmpty \{ return label \}", shown):
        problems.append("the server's label wins")
    if "return shownText == nil ? nil : PortfolioDigestCopy.insightLabel" not in shown:
        problems.append("an older body's AI text keeps the Insight label")
    return problems


def check_the_insight_copy(models: str) -> list[str]:
    """Owner 2026-12-13: "let's use the spark icon and "Insight" only ... for both", and "Change
    "this week's moves" to Top Movers". The app's own fallbacks (an older body without
    `ai_label`, its headline label, a body without a title) say the same as the server."""
    problems = []
    copy = _block(models, "enum PortfolioDigestCopy")
    for name in ("aiLabel", "insightLabel"):
        if f'static let {name} = "Insight"' not in copy:
            problems.append(f'PortfolioDigestCopy.{name} must be "Insight"')
    title = _block(models, "var fallbackTitle: String")
    if 'case .movers: return "Top Movers"' not in title:
        problems.append('the movers fallback title must be "Top Movers"')
    for old in ("Cay AI Insight", "Reasons by Cay AI", "Cay AI summary", "This week's moves"):
        if f'"{old}"' in models:
            problems.append(f"retired copy {old!r} is still in the models")
    return problems


def check_no_write_button(vm: str, section: str, models: str) -> list[str]:
    """Owner 2026-12-13: "we don't need the button right?" — "Saturday morning, no button". The
    card has no Generate / Regenerate / Try again; a failed write (`degraded`) reads as the quiet
    "arrives Saturday morning" line, never "limit is reached" (a `capped` answer has its own
    neutral line: `check_a_capped_portfolio_is_promised_nothing`)."""
    problems = []
    for name, src in (("ViewModel", vm), ("section", section)):
        if "generateTapped" in src:
            problems.append(f"the {name} still has generateTapped: there is no write button")
    buttons = [m.start() for m in re.finditer(r"\bprimaryButton\(", section)]
    consent = _block(section, "private func consentContent(canGrantHere: Bool) -> some View")
    c_at = section.index(consent)
    decl = section.find("private func primaryButton(")
    stray = [b for b in buttons if not (c_at <= b < c_at + len(consent)) and b != decl + len("private func ")]
    if stray:
        problems.append("a primary button outside the Allow Cay AI card: only the consent card has one")
    copy = _block(models, "enum PortfolioDigestCopy")
    for gone in ("generate", "regenerate", "tryAgain", "capped", "degraded"):
        if re.search(rf"static let {gone}\b", copy):
            problems.append(f"PortfolioDigestCopy.{gone} is back")
    for lit in _string_literals(copy):
        if re.search(r"generate|limit is reached|try again", lit, flags=re.I):
            problems.append(f"button-era copy {lit!r}")
    if 'static let notGenerated = "Your weekly summary arrives Saturday morning."' not in copy:
        problems.append("no summary to show must say it arrives Saturday morning")
    display = _block(models, "enum PortfolioDigestDisplay")
    if re.search(r"case (capped|degraded)\b", display):
        problems.append("the card has a capped / degraded state again")
    mapping = _block(vm, "static func display(for response: PortfolioDigestResponseDTO")
    if not re.search(r"case \.degraded:\s*return \.notGenerated\b", mapping):
        problems.append("a failed write (degraded) must map to the quiet .notGenerated line")
    note = _block(models, "static func staleNote(")
    if not re.search(r"case \.formatChanged: return nil", note):
        problems.append("a summary in an earlier format is shown with no line")
    if 'static let staleHoldingsChanged = "Written before your latest holdings change."' not in copy:
        problems.append("the holdings-change line is the quiet one the owner approved")
    return problems


_CAPPED_LINE = "No summary for this portfolio this week."
# A capped portfolio's line promises nothing and names no limit (owner 2026-12-13).
_CAPPED_PROMISES = re.compile(r"saturday|limit|reached|next|soon|later|tomorrow|arrive|\d", flags=re.I)


def check_a_capped_portfolio_is_promised_nothing(vm: str, section: str, models: str) -> list[str]:
    """2026-12-13 review: the Saturday job writes at most a set number of portfolios per
    account-week, so a portfolio past it is `capped` EVERY week — and "Your weekly summary
    arrives Saturday morning." promised it a summary every week. `capped` gets its own neutral
    card ("No summary for this portfolio this week.": no promise, never "limit reached"); `none`
    and `degraded` keep the Saturday line."""
    problems = []
    mapping = _block(vm, "static func display(for response: PortfolioDigestResponseDTO")
    if not re.search(r"case \.capped:\s*return \.noSummaryThisWeek\b", mapping):
        problems.append("a capped answer must map to .noSummaryThisWeek")
    if len(re.findall(r"\.noSummaryThisWeek\b", mapping)) != 1:
        problems.append(".noSummaryThisWeek is returned for something other than capped")
    if re.search(r"case [^:\n]*\.capped\b[^:\n]*:\s*return \.notGenerated\b", mapping) or \
            re.search(r"case [^:\n]*\.notGenerated\b[^:\n]*\.capped\b", mapping):
        problems.append("capped shares the Saturday line again")
    display = _block(models, "enum PortfolioDigestDisplay")
    if not re.search(r"^\s*case noSummaryThisWeek\s*$", display, flags=re.M):
        problems.append("PortfolioDigestDisplay needs its own noSummaryThisWeek case")
    copy = _block(models, "enum PortfolioDigestCopy")
    m = re.search(r'static let noSummaryThisWeek = "((?:[^"\\\n]|\\.)*)"', copy)
    if not m:
        problems.append("PortfolioDigestCopy.noSummaryThisWeek is missing")
    else:
        if m.group(1) != _CAPPED_LINE:
            problems.append(f"the capped line must read {_CAPPED_LINE!r}")
        if _CAPPED_PROMISES.search(m.group(1)):
            problems.append(f"the capped line promises or names a limit: {m.group(1)!r}")
    # 2026-12-14 check: only the POST answers `capped`; a later read of that week answers `none`.
    # The app run remembers the refused portfolio-week and keeps the quiet line for it.
    if not re.search(r"^\s*private static var cappedWeeks = Set<String>\(\)\s*$", vm, flags=re.M):
        problems.append("the app run must remember capped portfolio-weeks (static cappedWeeks)")
    # Recorded in `generate`, BEFORE the isolation gate: a portfolio switch or holdings edit
    # during the POST drops the answer, and this app run never POSTs that week again.
    gen = _block(vm, "private func generate(portfolioId: String, userInitiated: Bool) async")
    rec = re.search(r"if answer\.status == \.capped \{\s*"
                    r"Self\.cappedWeeks\.insert\(Self\.autoWriteKey\(portfolioId: portfolioId, now: Date\(\)\)\)\s*\}",
                    gen)
    gate = gen.find("guard admit(token: token, portfolioId: portfolioId, answer: answer)")
    if not rec or gate < 0 or rec.start() > gate:
        problems.append("generate must record a capped week BEFORE admit( (a dropped answer still counts)")
    phase = _block(vm, "private func phaseDisplay()")
    if not re.search(r"if case \.notGenerated = drawn, isCappedThisWeek\(\) \{ return \.noSummaryThisWeek \}",
                     phase):
        problems.append("a `none` read of a capped week must draw the quiet line")
    capped_q = _block(vm, "private func isCappedThisWeek()")
    if "Self.cappedWeeks.contains(Self.autoWriteKey(portfolioId: portfolioId, now: Date()))" not in capped_q:
        problems.append("isCappedThisWeek must read this portfolio-week's key")
    if len(re.findall(r"cappedWeeks\.insert\(", vm)) != 1:
        problems.append("only a capped answer records a capped week")
    # The capped state is read ONLY on the `none` arm: it must never hide a summary.
    if vm.count("isCappedThisWeek()") != 2:
        problems.append("isCappedThisWeek() is read only by phaseDisplay's `none` arm (a capped week "
                        "never hides a ready or outdated summary)")
    state = _block(section, "private var stateView: some View")
    if not re.search(r"case \.noSummaryThisWeek:\s*card \{ noticeText\(PortfolioDigestCopy\.noSummaryThisWeek\) \}",
                     state):
        problems.append("the section must draw the capped line as a plain notice card")
    if re.search(r"case \.noSummaryThisWeek:[^\n]*(primaryButton|secondaryButton|retryNotice)", state):
        problems.append("the capped card has a button")
    return problems


def check_a_shown_summary_is_kept(vm: str) -> list[str]:
    """The owner's screenshot (2026-12-13): a capped answer replaced his saved summary with
    "This week's summary limit is reached". `apply(` must keep a shown summary over a refusal —
    the LAST SHOWN one (`lastShownSummary`), since the automatic first write's `generating`
    answer replaces `response` before a follow-up read can answer `unavailable`."""
    problems = []
    apply_body = _block(vm, "private func apply(")
    opener = "if Self.keepsShownSummary(shown: lastShownSummary, answer: answer) {"
    keep = apply_body.find(opener)
    write = apply_body.find("response = answer")
    if keep < 0 or write < 0 or keep > write:
        problems.append("apply( must check keepsShownSummary(shown: lastShownSummary, …) BEFORE writing the answer")
    else:
        kept = _block(apply_body[keep:], opener)
        if not re.search(r"\breturn\b", kept) or re.search(r"\bresponse\s*=\s*answer\b", kept):
            problems.append("a kept summary must return without writing the answer")
        if not re.search(r"(?<![\w.])response = lastShownSummary\b", kept):
            problems.append("a kept summary must be the answer on screen again (`response = lastShownSummary`)")
    if re.search(r"keepsShownSummary\(shown: (?:self\.)?response\b", vm):
        problems.append("keepsShownSummary compares against `response`, which a generating answer replaces")
    pred = _block(vm, "static func keepsShownSummary(")
    if "guard let shown, drawsSummary(shown) else { return false }" not in pred:
        problems.append("only a drawn summary (drawsSummary) is kept")
    if not re.search(r"case \.capped, \.degraded, \.unavailable: return true", pred):
        problems.append("capped, degraded and unavailable must each keep the shown summary")
    if not re.search(r"default: return false", pred):
        problems.append("any other answer replaces the summary")
    draws = _block(vm, "static func drawsSummary(")
    if "response.status == .ready || response.status == .outdated" not in draws or \
            "response.digest?.hasContent == true" not in draws:
        problems.append("drawsSummary = ready / outdated WITH content")
    return problems


def check_the_kept_summary_is_this_portfolios(vm: str) -> list[str]:
    """2026-12-13 review (finding 1): `lastShownSummary` is the last summary drawn for the
    CURRENT portfolio. A `generating` answer never overwrites it; any other answer that replaces
    it (locked, Allow Cay AI, none …) clears it; every path that clears `response` (a portfolio
    switch, a dropped answer) clears it too, so portfolio A's summary is never drawn on B. The
    card falls back to it where it would say "couldn't be loaded" or "still being written"."""
    problems = []
    if not re.search(r"^\s*private var lastShownSummary: PortfolioDigestResponseDTO\?\s*$", vm, flags=re.M):
        problems.append("lastShownSummary must be a private optional answer")
    apply_body = _block(vm, "private func apply(")
    after = apply_body[apply_body.find("response = answer"):] if "response = answer" in apply_body else ""
    if not re.search(r"if Self\.drawsSummary\(answer\) \{\s*lastShownSummary = answer\s*\}"
                     r"\s*else if answer\.status != \.generating \{\s*lastShownSummary = nil\s*\}", after):
        problems.append("after the answer is written: keep a drawn summary, leave it over `generating`, "
                        "clear it for anything else")
    if len(re.findall(r"(?<![\w.])lastShownSummary = answer\b", vm)) != 1:
        problems.append("lastShownSummary takes an answer in exactly one place (apply's drawsSummary branch)")
    # Every writer lives in apply / reset / admit / load.
    allowed = [_block(vm, opener) for opener in (
        "private func apply(", "private func reset(", "private func admit(",
        "func load(portfolioId: String) async")]
    spans = [(vm.index(b), vm.index(b) + len(b)) for b in allowed]
    for m in re.finditer(r"(?<![\w.])(?:self\.)?lastShownSummary\s*=(?!=)", vm):
        if not any(a <= m.start() < z for a, z in spans):
            problems.append("lastShownSummary is written outside apply / reset / admit / load")
            break
    # Every path that clears `response` clears it too — and no other path clears `response`.
    clears = 0
    for opener in ("private func reset(", "private func admit(", "func load(portfolioId: String) async"):
        body = _block(vm, opener)
        n_resp = len(re.findall(r"(?<![\w.])response = nil\b", body))
        n_kept = len(re.findall(r"(?<![\w.])lastShownSummary = nil\b", body))
        clears += n_resp
        if n_resp == 0 or n_resp != n_kept:
            problems.append(f"{opener}: every `response = nil` needs a `lastShownSummary = nil` beside it")
    if len(re.findall(r"(?<![\w.])(?:self\.)?response = nil\b", vm)) != clears:
        problems.append("`response` is cleared somewhere that does not clear lastShownSummary")
    display = _block(vm, "func display(for portfolioId: String) -> PortfolioDigestDisplay")
    if not re.search(r"return onScreen\(\)\.display\b", display):
        problems.append("display(for:) must draw onScreen().display")
    screen = _block(vm, "private func onScreen()")
    if "let state: PortfolioDigestDisplay = phaseDisplay()" not in screen:
        problems.append("onScreen() must read the phase's card through phaseDisplay()")
    if not re.search(r"case \.unavailable, \.stillWorking:\s*if let kept = keptSummaryDisplay\(\) "
                     r"\{ return \(kept, lastShownSummary\) \}\s*return \(state, response\)", screen):
        problems.append("over \"couldn't be loaded\" / \"still being written\" the kept summary is drawn, "
                        "and it is the answer on screen")
    if vm.count("keptSummaryDisplay()") != 2 or vm.count("phaseDisplay()") != 2 or \
            vm.count("onScreen()") != 4:
        problems.append("phaseDisplay() / keptSummaryDisplay() are reached only through onScreen(), and "
                        "onScreen() only behind display(for:) / weekLine(for:) / ratingChanges(for:)'s gate")
    if not re.search(r"case \.working:\s*return \(state, response\?\.status == \.generating \? response : nil\)",
                     screen):
        problems.append("the write's spinner shows a week line only for its own generating answer "
                        "(never the earlier week's answer it started from)")
    # 2026-12-14 check: the week line names the week of the answer DRAWN, never `response`'s (a
    # `generating` answer's week is this week while the kept summary is an earlier week's).
    week = _block(vm, "func weekLine(for portfolioId: String) -> String?")
    if "guard isShowing(portfolioId) else { return nil }" not in week or \
            "PortfolioDigestCopy.weekLine(onScreen().answer?.week)" not in week:
        problems.append("the week line must read the drawn answer's week (onScreen().answer)")
    kept = _block(vm, "private func keptSummaryDisplay() -> PortfolioDigestDisplay?")
    if "guard let lastShownSummary else { return nil }" not in kept:
        problems.append("keptSummaryDisplay must draw lastShownSummary only")
    if not re.search(r"case \.ready, \.outdated: return kept\s*default: return nil", kept):
        problems.append("keptSummaryDisplay draws a summary card or nothing")
    reset = _block(vm, "private func reset(")
    if "lastShownSummary = nil" not in reset:
        problems.append("a portfolio switch must clear lastShownSummary")
    return problems


def check_the_ai_line_resets_off_the_scored_branch(host: str) -> list[str]:
    """2026-12-13 review (finding 3): `aiSummaryShown` is written only by the scored branch's
    `.onPreferenceChange`, so when that branch goes away (Insights off, the account gate, no
    score) nothing reports false and the Data Disclaimer elsewhere kept "AI-written parts may
    contain errors." The body resets it when the branch is no longer visible — never on
    `.onDisappear`, which also fires on a tab switch or a push while the summary is on screen."""
    problems = []
    if not re.search(r"private var showsScoredBranch: Bool \{\s*isEnabled && !isGated && score != nil\s*\}", host):
        problems.append("showsScoredBranch must be exactly `isEnabled && !isGated && score != nil`")
    content = _block(host, "private var content: some View")
    if not re.match(r"\{\s*if !isEnabled \{.*?\} else if isGated \{.*?\} else if let score = score \{",
                    content, flags=re.S):
        problems.append("content's first branches no longer match showsScoredBranch")
    body = _block(host, "var body: some View")
    if not re.search(r"\.onChange\(of: showsScoredBranch\) \{ _, visible in\s*"
                     r"if !visible \{\s*aiSummaryShown = false\s*ratingChanges = nil\s*\}\s*\}", body):
        problems.append("the body must reset aiSummaryShown when the scored branch goes away")
    branch = _block(host, "} else if let score = score {")
    if "showsScoredBranch" in branch:
        problems.append("the reset must sit on the persistent body, not inside the branch it watches")
    if re.search(r"\.onDisappear\b", host):
        problems.append(".onDisappear fires on a tab switch: it would drop the AI line under a shown summary")
    writes = re.findall(r"(?<![\w.])aiSummaryShown\s*=(?!=)\s*([^\n]*)", host)
    if sorted(w.strip() for w in writes) != ["$0 }", "false"]:
        problems.append(f"aiSummaryShown is written outside the listener and the reset: {writes!r}")
    return problems


def check_the_first_write_is_gated(vm: str) -> list[str]:
    """"Write their first one right away" (owner 2026-12-13) — and only that: once per
    portfolio-week per app run, after a load's read, with the current consent, for a week with no
    summary of its own (never a holdings or format change: next Saturday's covers those)."""
    problems = []
    load = _block(vm, "func load(portfolioId: String) async")
    if not re.search(r"await fetch\(\)\s*\n\s*autoWriteIfDue\(portfolioId: portfolioId\)", load):
        problems.append("load( must call autoWriteIfDue( right after its read")
    if vm.count("autoWriteIfDue(") != 2:
        problems.append("autoWriteIfDue( is declared once and called only from load(")
    auto = _block(vm, "private func autoWriteIfDue(portfolioId: String)")
    for needle, why in (
        ("portfolioId == targetPortfolioId", "the portfolio this card shows"),
        ("portfolioId == portfolioStore.activePortfolioId", "the ACTIVE portfolio"),
        ("phase == .settled", "only once the read settled (never over a running write)"),
        ("Self.wantsFirstWrite(response)", "only a week with no summary of its own"),
        ("consentStore.hasConsented", "only with the current Cay AI permission"),
        ("guard !Self.autoWritesTried.contains(key) else { return }", "once per portfolio-week per run"),
        ("startGenerate(userInitiated: false)", "an automatic write is not the user's action"),
    ):
        if needle not in auto:
            problems.append(f"autoWriteIfDue( no longer checks `{needle}` ({why})")
    wants = _block(vm, "static func wantsFirstWrite(")
    for arm in (r"case \.notGenerated: return true",
                r"case \.outdated: return response\.staleReason == \.newWeek",
                r"default: return false"):
        if not re.search(arm, wants):
            problems.append(f"wantsFirstWrite lost `{arm}`")
    start = _block(vm, "private func startGenerate(userInitiated: Bool)")
    ins = start.find("Self.autoWritesTried.insert(")
    task = start.find("Task {")
    if ins < 0 or task < 0 or ins > task:
        problems.append("startGenerate( must count the portfolio-week before the write goes out")
    key = _block(vm, "static func autoWriteKey(")
    if 'TimeZone(identifier: "America/New_York")' not in key or "weekday % 7" not in key:
        problems.append("the key's week flips Saturday 00:00 New York time, like the server's")
    allowed = _block(vm, "func consentAllowed()")
    if "startGenerate(userInitiated: true)" not in allowed:
        problems.append("Allow Cay AI writes the summary as the user's own action")
    if "PortfolioDigestScheduleSync.shared.permissionGranted()" not in allowed:
        problems.append("Allow Cay AI on the card must start the account's Saturday summaries")
    mapping = _block(vm, "static func display(for response: PortfolioDigestResponseDTO")
    if not re.search(r"case \.notGenerated:\s*return hasCurrentConsent \? \.notGenerated : "
                     r"\.consentRequired\(canGrantHere: true\)", mapping):
        problems.append("a week with no summary and no current consent must offer Allow Cay AI")
    return problems


def test_no_write_button():
    assert check_no_write_button(_code(_VM), _code(_SECTION), _code(_MODELS)) == []


def test_a_shown_summary_is_kept():
    assert check_a_shown_summary_is_kept(_code(_VM)) == []


def test_the_kept_summary_is_this_portfolios():
    assert check_the_kept_summary_is_this_portfolios(_code(_VM)) == []


def test_a_capped_portfolio_is_promised_nothing():
    assert check_a_capped_portfolio_is_promised_nothing(_code(_VM), _code(_SECTION), _code(_MODELS)) == []


def test_the_ai_line_resets_off_the_scored_branch():
    assert check_the_ai_line_resets_off_the_scored_branch(_code(_HOST)) == []


def test_the_first_write_is_gated():
    assert check_the_first_write_is_gated(_code(_VM)) == []


def test_the_insight_copy():
    assert check_the_insight_copy(_code(_MODELS)) == []


def test_ai_labels_are_drawn():
    assert check_ai_labels_are_drawn(_code(_CONTENT), _code(_MODELS)) == []


def test_the_comment_stripper_keeps_strings_and_drops_comments():
    src = 'let a = "x // y" // gone\n/* gone */ let b = 1'
    out = _strip_comments(src)
    assert '"x // y"' in out and "gone" not in out and "let b = 1" in out


# ── mutation checks: each guard must FAIL on the regression it exists for ────────────────────

def _sub(old: str, new: str, count: int = 1) -> Callable[[str], str]:
    def apply(src: str) -> str:
        assert old in src, f"mutation anchor {old!r} not found: update the mutation"
        return src.replace(old, new, count)
    return apply


def _resub(pattern: str, repl: str) -> Callable[[str], str]:
    def apply(src: str) -> str:
        out, n = re.subn(pattern, repl, src, count=1, flags=re.S)
        assert n == 1, f"mutation pattern {pattern!r} not found: update the mutation"
        return out
    return apply


def _run(check: str, models: str, vm: str, content: str, section: str, endpoint: str,
         host: str = "", screen: str = "", tvm: str = "", card: str = "", row: str = "",
         pct: str = "") -> list[str]:
    srcs = {"PortfolioDigestModels.swift": models, "PortfolioDigestViewModel.swift": vm,
            "PortfolioDigestContentView.swift": content, "PortfolioDigestSection.swift": section}
    if check == "keys":
        return check_coding_keys_match_the_schema(models)
    if check == "cases":
        return check_every_backend_value_has_a_swift_case(models)
    if check == "status":
        return check_status_decodes_as_a_string_with_an_unavailable_fallback(models)
    if check == "disclaimer":
        return check_the_card_draws_no_disclaimer_and_the_host_covers_it(content, host)
    if check == "ailine":
        return check_the_ai_line_follows_the_card(content, host, models)
    if check == "endpoint":
        return check_the_endpoint_arms(endpoint)
    if check == "gate":
        return check_answers_pass_the_isolation_gate(vm)
    if check == "reads":
        app = {"ViewModels/PortfolioDigestViewModel.swift": vm,
               "Views/Organisms/PortfolioDigestSection.swift": section}
        return check_reads_never_generate(vm, app)
    if check == "report":
        return check_generate_failure_is_reported(vm)
    if check == "colour":
        return check_mover_colour_comes_only_from_the_sign(content, models, section)
    if check == "silent":
        return check_no_silent_failure(srcs)
    if check == "copy":
        return check_copy_is_plain(srcs)
    if check == "message":
        return check_server_message_is_never_drawn(content, section)
    if check == "disabled":
        return check_disabled_draws_nothing(vm, section)
    if check == "wiring":
        return check_the_section_wiring(section)
    if check == "confirmed":
        return check_reads_follow_server_confirmed_writes(vm)
    if check == "resting":
        return check_a_generating_answer_never_spins_unattended(vm)
    if check == "unknown":
        return check_an_unrecognised_status_hides_the_card(models, vm)
    if check == "refresh":
        return check_a_refresh_re_reads_the_digest(vm, section, host, screen, tvm)
    if check == "ailabel":
        return check_ai_labels_are_drawn(content, models)
    if check == "insight":
        return check_the_insight_copy(models)
    if check == "button":
        return check_no_write_button(vm, section, models)
    if check == "kept":
        return check_a_shown_summary_is_kept(vm)
    if check == "first":
        return check_the_first_write_is_gated(vm)
    if check == "keptsum":
        return check_the_kept_summary_is_this_portfolios(vm)
    if check == "capped":
        return check_a_capped_portfolio_is_promised_nothing(vm, section, models)
    if check == "layout":
        return check_the_approved_layout(content, models, section)
    if check == "moverfont":
        return check_the_mover_rows_match_the_portfolio_rows(content, row, pct)
    if check == "ratingfont":
        return check_the_rating_rows_match_the_snapshot_rows(content, card)
    if check == "retired":
        return check_the_retired_lines_are_dropped(models)
    if check == "changes":
        return check_the_rating_changes_reach_the_snapshots_card(
            _without_previews(content), vm, _without_previews(section), _without_previews(host),
            _without_previews(card))
    if check == "aireset":
        return check_the_ai_line_resets_off_the_scored_branch(host)
    raise AssertionError(check)


_MUTATIONS = [
    # (check, file, mutation)
    # 2026-12-14 checks: a capped week stays quiet on a later read; the week line follows the drawn answer.
    ("capped", "vm", _sub("if case .notGenerated = drawn, isCappedThisWeek() { return .noSummaryThisWeek }\n", "")),
    ("capped", "vm", _sub("            if answer.status == .capped {\n                Self.cappedWeeks",
                          "            if answer.status == .degraded {\n                Self.cappedWeeks")),
    ("capped", "vm", _resub(r"(\s*if answer\.status == \.capped \{\s*Self\.cappedWeeks\.insert\([^\n]*\n\s*\}\n)"
                            r"(            guard admit\(token: token, portfolioId: portfolioId, answer: answer\) else \{ return \}\n)",
                            r"\2\1")),
    ("capped", "vm", _sub("        guard isShowing(portfolioId) else { return .loading(showsCard: featureKnownLive) }\n"
                          "        return onScreen().display",
                          "        guard isShowing(portfolioId) else { return .loading(showsCard: featureKnownLive) }\n"
                          "        if isCappedThisWeek() { return .noSummaryThisWeek }\n"
                          "        return onScreen().display")),
    ("keptsum", "vm", _sub("return (state, response?.status == .generating ? response : nil)",
                           "return (state, response)")),
    ("capped", "vm", _sub("Self.cappedWeeks.contains(Self.autoWriteKey(portfolioId: portfolioId, now: Date()))",
                          "Self.cappedWeeks.contains(portfolioId)")),
    ("keptsum", "vm", _sub("PortfolioDigestCopy.weekLine(onScreen().answer?.week)",
                           "PortfolioDigestCopy.weekLine(response?.week)")),
    ("keptsum", "vm", _sub("if let kept = keptSummaryDisplay() { return (kept, lastShownSummary) }",
                           "if let kept = keptSummaryDisplay() { return (kept, response) }")),
    ("keys", "models", _sub('case changePct = "change_pct"', 'case changePct = "changePct"')),
    ("keys", "models", _sub('case generatedAt = "generated_at"', 'case generatedAt = "generatedAt"')),
    ("cases", "models", _sub('case consentRequired = "consent_required"\n', "")),
    ("cases", "models", _sub('case notGenerated = "none"', "case none")),
    ("cases", "models", _sub("    case down\n    case same\n", "    case down\n")),
    ("keys", "models", _sub("case label, value, detail, ticker, trend", "case label, value, detail, ticker")),
    ("status", "models", _sub("?? .unavailable", "?? .disabled")),
    ("status", "models", _resub(r"let wire: String\? = DigestDecoding\.text\(c, \.status\)\n\s*let decodedStatus = PortfolioDigestStatus\(wire: wire\)",
                                "let wire: String? = nil\n        let decodedStatus = try c.decode(PortfolioDigestStatus.self, forKey: .status)")),
    ("status", "models", _sub("let generatedAt: String?", "let generatedAt: Date?")),
    ("disclaimer", "content", _sub("            Text(digest.footerText)",
                                   "            AnalysisDisclaimerText.aiGenerated\n"
                                   "            Text(digest.footerText)")),
    ("disclaimer", "host", _sub(
        "                AnalysisDisclaimerText(text: Self.dataDisclaimerText(aiSummaryShown: aiSummaryShown))\n"
        "                    .frame(maxWidth: .infinity, alignment: .leading)\n", "")),
    ("disclaimer", "host", _sub("                weeklySummary(for: score)\n", "")),
    # the summary moved BELOW the Data Disclaimer
    ("disclaimer", "host", lambda src: _sub(
        "                    .frame(maxWidth: .infinity, alignment: .leading)\n            }\n"
        "            .padding(.horizontal, AppSpacing.lg)\n",
        "                    .frame(maxWidth: .infinity, alignment: .leading)\n"
        "                weeklySummary(for: score)\n            }\n"
        "            .padding(.horizontal, AppSpacing.lg)\n")(
            _sub("                weeklySummary(for: score)\n\n", "")(src))),
    ("disclaimer", "host", _sub('+ "not personalized investment advice or a recommendation to buy or sell. "',
                                '+ "a measure of your holdings. "')),
    ("disclaimer", "host", _sub("PortfolioDigestSection(portfolioId: digestId, refreshToken: digestRefreshToken)",
                                "EmptyView()")),
    ("ailine", "models", _sub('"AI-written parts may contain errors."', '"AI content may differ."')),
    ("ailine", "models", _sub("!headline.isEmpty || visibleSections.contains { $0.shownAILabel != nil }",
                              "!headline.isEmpty")),
    ("ailine", "models", _sub("!headline.isEmpty || visibleSections.contains { $0.shownAILabel != nil }",
                              "!headline.isEmpty || visibleSections.contains { $0.aiLabel != nil }")),
    ("ailine", "content", _sub("        .preference(key: PortfolioDigestAIShownKey.self, value: digest.showsAIWriting)\n", "")),
    ("ailine", "content", _sub("value: digest.showsAIWriting)", "value: true)")),
    ("ailine", "content", _sub("static let defaultValue: Bool = false", "static let defaultValue: Bool = true")),
    ("ailine", "content", _sub("value = value || nextValue()", "value = nextValue()")),
    ("ailine", "host", _sub("            .onPreferenceChange(PortfolioDigestAIShownKey.self) { aiSummaryShown = $0 }\n", "")),
    ("ailine", "host", _sub("@State private var aiSummaryShown: Bool = false", "@State private var aiSummaryShown: Bool = true")),
    ("ailine", "host", _sub("guard aiSummaryShown else { return base }", "guard true else { return base }")),
    ("ailine", "host", _sub('return base + " " + PortfolioDigestCopy.aiMayContainErrors', "return base")),
    ("disclaimer", "host", _sub("dataDisclaimerText(aiSummaryShown: aiSummaryShown))", "dataDisclaimerText(aiSummaryShown: true))")),
    ("endpoint", "endpoint", _sub("             .generatePortfolioDigest:\n            return .POST",
                                  "             .claimGuestData:\n            return .POST")),
    ("endpoint", "endpoint", _resub(r"case \.generatePortfolioDigest:(\s*)return 75", r"case .generatePortfolioDigest:\1return 45")),
    ("endpoint", "endpoint", _sub('return "/api/v1/portfolios/\\(id)/digest"', 'return "/api/v1/portfolios/\\(id)/digests"')),
    ("gate", "vm", _sub("guard token == requestToken, portfolioId == targetPortfolioId else { return false }",
                        "guard portfolioId == targetPortfolioId else { return false }")),
    ("gate", "vm", _sub("if let named = answer.portfolioId,", "if let named = Optional<String>.none,")),
    ("gate", "vm", _resub(r"(private func admit\(.*?)guard portfolioId == portfolioStore\.activePortfolioId else \{.*?return false\n        \}",
                          r"\1")),
    ("gate", "vm", _sub("guard isShowing(portfolioId) else { return .loading(showsCard: featureKnownLive) }", "")),
    ("gate", "vm", _sub("        response = nil\n        lastShownSummary = nil\n        phase = .idle\n        pollsUsed = 0",
                        "        lastShownSummary = nil\n        phase = .idle\n        pollsUsed = 0")),
    ("gate", "vm", _sub("            guard admit(token: token, portfolioId: portfolioId, answer: answer) else { return }\n", "")),
    ("gate", "vm", _sub("        vm.pinnedForPreview = true\n", "")),
    ("gate", "vm", _sub("if pinnedForPreview { return true }", "if pinnedForPreview || targetPortfolioId != nil { return true }\n        pinnedForPreview = true")),
    ("reads", "vm", _sub("        await fetch()\n        autoWriteIfDue(portfolioId: portfolioId)\n    }",
                         "        await fetch()\n        startGenerate(userInitiated: false)\n    }")),
    ("reads", "vm", _resub(r"(func retryTapped\(\) \{.*?)await self\?\.fetch\(\)",
                           r"\1await self?.fetch()\n            self?.autoWriteIfDue(portfolioId: id)")),
    ("reads", "vm", _sub("    func allowCayAITapped() {\n        guard canStartGenerate else { return }\n",
                         "    func allowCayAITapped() {\n        guard canStartGenerate else { return }\n        startGenerate(userInitiated: true)\n")),
    ("reads", "vm", _sub("endpoint: .getPortfolioDigest(id: portfolioId)", "endpoint: .generatePortfolioDigest(id: portfolioId)")),
    ("reads", "section", _sub("var body: some View {", "var body: some View {\n        let _: APIEndpoint = .generatePortfolioDigest(id: portfolioId)")),
    ("report", "vm", _sub("            AppActions.shared.reportMutationFailure(\n", "            AppActions.shared.reportMutationFailureLater(\n")),
    ("report", "vm", _sub("            if userInitiated {\n                AppActions", "            if true {\n                AppActions")),
    ("colour", "content", _sub("PortfolioDigestInk.mover(sign: row.renderedSign)",
                               "PortfolioDigestInk.mover(sign: row.value.hasPrefix(\"-\") ? -1 : 1)")),
    ("colour", "content", _sub("                    .font(AppTypography.headingSmall)\n                    .foregroundColor(AppColors.textPrimary)",
                               "                    .font(AppTypography.headingSmall)\n                    .foregroundColor(AppColors.gain)")),
    ("colour", "models", _sub("let tenths = (pct * 10).rounded(.toNearestOrAwayFromZero)", "let tenths = pct")),
    ("colour", "content", _sub("case .up: return AppColors.gain\n", "case .up: return AppColors.loss\n")),
    ("colour", "content", _sub("case .down: return AppColors.lossGraphic", "case .down: return AppColors.gainGraphic")),
    ("colour", "content", _sub("if sign < 0 { return AppColors.loss }", "if sign < 0 { return AppColors.gain }")),
    ("colour", "content", _sub("PortfolioDigestInk.rating(row.trend)",
                               "PortfolioDigestInk.rating(PortfolioDigestTrend(rawValue: (row.detail ?? \"\").lowercased()))")),
    ("colour", "content", _sub('row.trend == .down ? "arrow.down" : "arrow.up"', 'row.trend == .down ? "arrow.up" : "arrow.down"')),
    ("colour", "content", _sub(".fill(mark <= step ? PortfolioDigestInk.mark(row.trend) : AppColors.borderStrong)",
                               ".fill(mark <= step ? AppColors.gainGraphic : AppColors.borderStrong)")),
    # The layout the owner approved (2026-12-18).
    ("layout", "content", _sub("                Text(row.label)\n                    .font(AppTypography.headingSmall)",
                               "                CompanyLogoView(ticker: row.label, size: 36)\n"
                               "                Text(row.label)\n                    .font(AppTypography.headingSmall)")),
    # "the same size and font as on the portfolio" (2026-12-18): broken on either side.
    ("moverfont", "content", _sub("Text(row.label)\n                    .font(AppTypography.headingSmall)",
                                  "Text(row.label)\n                    .font(AppTypography.bodySmallEmphasis)")),
    ("moverfont", "content", _sub(".font(PriceChangeLabel.textFont())", ".font(AppTypography.bodySmallEmphasis)")),
    ("moverfont", "content", _sub(".font(PriceChangeLabel.textFont())", ".font(PriceChangeLabel.textFont(size: 14))")),
    ("moverfont", "row", _resub(r"(Text\(asset\.ticker\)\s*\.font\()AppTypography\.headingSmall", r"\1AppTypography.heading")),
    ("moverfont", "row", _sub("isKnown: asset.changeKnown\n", "isKnown: asset.changeKnown, fontSize: 15\n")),
    ("moverfont", "pct", _sub("var fontSize: CGFloat = PriceChangeLabel.dayChangeSize", "var fontSize: CGFloat = 15")),
    ("moverfont", "pct", _sub(".font(Self.textFont(size: fontSize))", ".font(.system(size: fontSize, weight: .bold))")),
    # "use the same font size as the snapshot" (2026-12-18).
    ("ratingfont", "content", _sub("static var name: Font { AppTypography.bodySmall }",
                                   "static var name: Font { AppTypography.bodySmallEmphasis }")),
    ("ratingfont", "content", _sub("static var level: Font { AppTypography.captionEmphasis }",
                                   "static var level: Font { AppTypography.bodySmallEmphasis }")),
    ("ratingfont", "content", _sub("static var oldLevel: Font { AppTypography.caption }",
                                   "static var oldLevel: Font { AppTypography.bodySmall }")),
    ("ratingfont", "content", _sub("Text(change.after)\n                    .font(PortfolioDigestRatingFont.level)",
                                   "Text(change.after)\n                    .font(AppTypography.bodySmallEmphasis)")),
    ("ratingfont", "content", _sub("Text(row.value)\n                .font(PortfolioDigestRatingFont.level)\n"
                                   "                .foregroundColor(AppColors.textSecondary)",
                                   "Text(row.value)\n                .font(AppTypography.bodySmall)\n"
                                   "                .foregroundColor(AppColors.textSecondary)")),
    ("ratingfont", "card", _sub("Text(category.rawValue)\n                            .font(AppTypography.bodySmall)",
                                "Text(category.rawValue)\n                            .font(AppTypography.body)")),
    ("layout", "content", _sub("                    .fixedSize()\n            }\n            if let detail = row.detail {",
                               "                    .fixedSize()\n            }\n            Capsule().frame(height: 3)\n"
                               "            if let detail = row.detail {")),
    ("layout", "content", _sub("trailing: changes.periodText)", "trailing: nil)")),
    ("layout", "content", _sub("            VStack(alignment: .leading, spacing: AppSpacing.sm) {\n"
                               "                PortfolioDigestInsight(section: section)\n                if !rows.isEmpty {",
                               "            VStack(alignment: .leading, spacing: AppSpacing.sm) {\n"
                               "                PortfolioDigestHeading(title: section.title, trailing: section.subtitle)\n"
                               "                PortfolioDigestInsight(section: section)\n                if !rows.isEmpty {")),
    ("layout", "content", _sub("                PortfolioDigestInsight(section: section)\n                if !rows.isEmpty {",
                               "                if !rows.isEmpty {")),
    ("layout", "content", _sub("            PortfolioDigestInsight(section: section)\n            ForEach(",
                               "            ForEach(")),
    ("layout", "content", _sub("            if let rest = section.unmovedText {", "            if let rest = section.note {")),
    ("layout", "content", _sub("            PortfolioDigestQuietText(PortfolioDigestCopy.noMovers)\n", "            EmptyView()\n")),
    ("layout", "content", _sub("= section.listedUncomparedRows", "= section.uncomparedRows")),
    ("layout", "models", _sub("if rows.count < shownRows.count { return rows }", "if !rows.isEmpty { return rows }")),
    ("layout", "models", _sub("guard !shownRows.isEmpty, shownText == nil else { return nil }",
                              "guard !shownRows.isEmpty else { return nil }")),
    ("layout", "models", _sub("{ section.subtitle ?? weekText }", "{ weekText }")),
    ("layout", "models", _sub(", section.status != .empty else { return nil }", " else { return nil }")),
    ("layout", "models", _sub('static let title = "Weekly Top Movers"', 'static let title = "Weekly Summary"')),
    ("layout", "models", _sub("static let lockedTitle = title", 'static let lockedTitle = "Weekly Summary"')),
    # The rating changes' way from the summary card to the Snapshots card (2026-12-18).
    ("changes", "vm", _resub(r"(func ratingChanges\(for portfolioId: String\) -> PortfolioRatingChanges\? \{\s*)"
                             r"guard isShowing\(portfolioId\) else \{ return nil \}\n", r"\1")),
    ("changes", "vm", _sub("PortfolioDigestCopy.weekLine(shown.answer?.week)", "PortfolioDigestCopy.weekLine(response?.week)")),
    ("changes", "vm", _sub("staleReason: reason)", "staleReason: nil)")),
    ("changes", "section", _sub("        .preference(key: PortfolioRatingChangesKey.self, value: viewModel.ratingChanges(for: portfolioId))\n", "")),
    ("changes", "host", _sub("guard let published, published.portfolioId == portfolioId else { return nil }",
                             "guard let published else { return nil }")),
    ("changes", "host", _sub("changes: Self.ratingChanges(ratingChanges, for: digestPortfolioId),", "changes: ratingChanges,")),
    ("changes", "host", _sub("            .onPreferenceChange(PortfolioRatingChangesKey.self) { ratingChanges = $0 }\n", "")),
    ("changes", "host", _sub("                ratingChanges = nil\n", "")),
    ("changes", "content", _sub("value = value ?? nextValue()", "value = nextValue()")),
    ("retired", "models", _resub(r"\?\s*\.withoutRetiredLines\(week: summaryWeek\)", "")),
    ("retired", "models", _sub(".withoutRetiredLines(week: summaryWeek)", ".withoutRetiredLines(week: nil)")),
    ("retired", "models", _sub("sections: sections.map { $0.withoutRetiredLines(week: week) }", "sections: sections")),
    ("retired", "models", _sub("shownNote = PortfolioDigestRetiredNote.movers(note)", "shownNote = note")),
    ("retired", "models", _sub("rows: rows, note: shownNote, aiLabel: aiLabel)", "rows: rows, note: note, aiLabel: aiLabel)")),
    ("retired", "models", _sub("daysBefore: 7)", "daysBefore: 0)")),
    ("retired", "models", _sub('"Compared with the summary for ', '"Compared with the week of ')),
    ("retired", "models", _sub('"Change from the [A-Z]', '"Change since the [A-Z]')),
    ("retired", "models", _sub('compared == weekBefore ? nil : "Since the week of " + compared', "nil")),
    ("changes", "card", _sub("if let changes, Self.showsChanges(phase: phase) {", "if let changes {")),
    ("changes", "card", _sub("                        .padding(.top, AppSpacing.md)\n                }\n            }\n",
                             "                }\n            }\n")),
    ("changes", "card", _sub("case .loaded, .failed: return true", "case .loaded: return true\n        case .failed: return false")),
    ("changes", "card", _sub("            if isExpanded {\n                expandedContent\n", "            if isExpanded { expandedContent }\n            if phase != .loading {\n")),
    ("layout", "content", _sub("nameAndMarks.fixedSize(horizontal: true, vertical: false)", "nameAndMarks")),
    ("layout", "content", _sub("            .frame(maxWidth: .infinity, alignment: .leading)\n            .background(",
                               "            .background(")),
    ("layout", "models", _sub("shownRows.filter { $0.trend == nil }", "shownRows.filter { $0.trend != .same }")),
    ("layout", "models", _sub("shownRows.filter { $0.trend == .up } + ", "")),
    ("layout", "models", _sub("        subtitle = DigestDecoding.text(c, .subtitle)\n", "        subtitle = nil\n")),
    ("layout", "models", _sub('["Low", "Soft", "Moderate", "Solid", "High"]', '["Weak", "Soft", "Average", "Solid", "High"]')),
    ("layout", "models", _sub('return holdings + " · " + PortfolioDigestCopy.cadence',
                              'return holdings + " · Written " + (generatedAt ?? "")')),
    ("layout", "models", _sub('static let cadence = "Updated every Saturday"', 'static let cadence = "Updated weekly"')),
    ("layout", "models", _sub("-> String? { week?.rangeText }", '-> String? { week?.rangeText.map { "Week of " + $0 } }')),
    ("layout", "section", _sub("title: PortfolioDigestCopy.title, trailing: week,", "title: PortfolioDigestCopy.title, trailing: nil,")),
    ("colour", "models", _sub("trend = DigestDecoding.text(c, .trend)", "trend = DigestDecoding.text(c, .detail)")),
    ("silent", "vm", _sub("let answer = try await apiClient.request(\n                endpoint: .getPortfolioDigest",
                          "let answer = try? await apiClient.request(\n                endpoint: .getPortfolioDigest")),
    ("copy", "models", _sub('static let notGenerated = "Your weekly summary arrives Saturday morning."',
                            'static let notGenerated = "You should rebalance before Saturday."')),
    ("copy", "models", _sub('static let staleHoldingsChanged = "Written before your latest holdings change."',
                            'static let staleHoldingsChanged = "Consider a new summary after your holdings change."')),
    ("message", "section", _sub("noticeText(PortfolioDigestCopy.notGenerated)", "noticeText(viewModel.response?.message ?? \"\")")),
    # No button (owner 2026-12-13).
    ("button", "section", _sub("            card { noticeText(PortfolioDigestCopy.notGenerated) }",
                               "            card { primaryButton(\"Write it now\") { viewModel.retryTapped() } }")),
    ("button", "section", _sub("            PortfolioDigestContentView(digest: digest)\n        }\n    }",
                               "            primaryButton(\"New\") { viewModel.generateTapped() }\n            PortfolioDigestContentView(digest: digest)\n        }\n    }")),
    ("button", "models", _sub('    static let notEnoughData', '    static let capped = "This week\'s summary limit is reached."\n    static let notEnoughData')),
    ("button", "models", _sub('static let notGenerated = "Your weekly summary arrives Saturday morning."',
                              'static let notGenerated = "No summary for this week yet."')),
    ("button", "models", _sub("    case outdated(PortfolioDigestBodyDTO, PortfolioDigestStaleReason?)\n",
                              "    case outdated(PortfolioDigestBodyDTO, PortfolioDigestStaleReason?)\n    case capped\n")),
    ("button", "vm", _resub(r"case \.degraded:(\s*)return \.notGenerated", r"case .degraded:\1return .unavailable")),
    ("button", "models", _sub("case .formatChanged: return nil", 'case .formatChanged: return "Written in an earlier format."')),
    # A refusal must never replace a summary on screen.
    ("kept", "vm", _sub("        if Self.keepsShownSummary(shown: lastShownSummary, answer: answer) {",
                        "        if false && Self.keepsShownSummary(shown: lastShownSummary, answer: answer) {")),
    # Finding 1: compared against `response`, which the first write's `generating` replaces.
    ("kept", "vm", _sub("Self.keepsShownSummary(shown: lastShownSummary, answer: answer)",
                        "Self.keepsShownSummary(shown: response, answer: answer)")),
    ("kept", "vm", _sub("            response = lastShownSummary\n", "")),
    ("kept", "vm", _sub("            response = lastShownSummary\n", "            response = answer\n")),
    ("kept", "vm", _sub("guard let shown, drawsSummary(shown) else { return false }",
                        "guard let shown else { return false }")),
    ("kept", "vm", _sub("case .capped, .degraded, .unavailable: return true", "case .degraded, .unavailable: return true")),
    ("kept", "vm", _sub("            pollsUsed = 0\n            phase = .settled\n            return\n",
                        "            pollsUsed = 0\n            phase = .settled\n")),
    ("kept", "vm", _sub("response.status == .ready || response.status == .outdated", "response.status == .ready")),
    ("kept", "vm", _sub("&& response.digest?.hasContent == true", "")),
    # Finding 1: the kept summary is the CURRENT portfolio's, and outlives only `generating`.
    ("keptsum", "vm", _resub(r"\} else if answer\.status != \.generating \{", "} else {")),
    ("keptsum", "vm", _resub(r"if Self\.drawsSummary\(answer\) \{(\s*)lastShownSummary = answer",
                             r"if answer.status != .disabled {\1lastShownSummary = answer")),
    ("keptsum", "vm", _sub("        response = answer\n", "        response = answer\n        lastShownSummary = answer\n")),
    ("keptsum", "vm", _resub(r"(private func reset\(.*?)        lastShownSummary = nil\n", r"\1")),
    ("keptsum", "vm", _resub(r"(private func admit\(.*?)            lastShownSummary = nil\n", r"\1")),
    ("keptsum", "vm", _resub(r"(func load\(portfolioId: String\) async \{.*?)            lastShownSummary = nil\n", r"\1")),
    ("keptsum", "vm", _sub("            if let kept = keptSummaryDisplay() { return (kept, lastShownSummary) }\n", "")),
    ("keptsum", "vm", _sub("        case .unavailable, .stillWorking:", "        case .unavailable:")),
    ("keptsum", "vm", _resub(r"case \.ready, \.outdated: return kept(\s*)default: return nil",
                             r"default: return kept")),
    ("keptsum", "vm", _sub("        guard isShowing(portfolioId) else { return .loading(showsCard: featureKnownLive) }\n",
                           "        if let kept = keptSummaryDisplay() { return kept }\n"
                           "        guard isShowing(portfolioId) else { return .loading(showsCard: featureKnownLive) }\n")),
    ("keptsum", "vm", _sub("    func stop() {\n        cancelPoll()\n",
                           "    func stop() {\n        cancelPoll()\n        lastShownSummary = response\n")),
    ("keptsum", "vm", _sub("            pollsUsed = 0\n            phase = .settled\n            return\n",
                           "            pollsUsed = 0\n            phase = .settled\n            response = nil\n            return\n")),
    # The first write: gated, once per portfolio-week per run.
    ("first", "vm", _sub("        autoWriteIfDue(portfolioId: portfolioId)\n", "")),
    # Finding 2: a capped portfolio (past the account's weekly number EVERY week) is promised nothing.
    ("capped", "vm", _resub(r"case \.capped:(\s*)return \.noSummaryThisWeek", r"case .capped:\1return .notGenerated")),
    ("capped", "vm", _resub(r"case \.notEnoughData:(\s*)return \.notEnoughData", r"case .notEnoughData:\1return .noSummaryThisWeek")),
    ("capped", "models", _sub('static let noSummaryThisWeek = "No summary for this portfolio this week."',
                              'static let noSummaryThisWeek = "Your summary limit is reached for this week."')),
    ("capped", "models", _sub('static let noSummaryThisWeek = "No summary for this portfolio this week."',
                              'static let noSummaryThisWeek = "No summary for this portfolio until Saturday."')),
    ("capped", "models", _sub("    case noSummaryThisWeek\n", "")),
    ("capped", "section", _sub("card { noticeText(PortfolioDigestCopy.noSummaryThisWeek) }",
                               "card { noticeText(PortfolioDigestCopy.notGenerated) }")),
    ("capped", "section", _sub("card { noticeText(PortfolioDigestCopy.noSummaryThisWeek) }",
                               "card { retryNotice(PortfolioDigestCopy.noSummaryThisWeek, title: PortfolioDigestCopy.retry) }")),
    # Finding 3: the AI line must leave with the branch that wrote it — never on a tab switch.
    ("aireset", "host", _resub(r"\.onChange\(of: showsScoredBranch\) \{ _, visible in\s*if !visible \{[^}]*\}\s*\}\n",
                               "")),
    ("aireset", "host", _resub(r"\.onChange\(of: showsScoredBranch\) \{ _, visible in\s*if !visible \{[^}]*\}\s*\}",
                               ".onDisappear { aiSummaryShown = false }")),
    ("aireset", "host", _sub("isEnabled && !isGated && score != nil", "isEnabled && score != nil")),
    ("aireset", "host", _sub("if !visible {\n", "if visible {\n")),
    ("aireset", "host", _sub("            .onPreferenceChange(PortfolioDigestAIShownKey.self) { aiSummaryShown = $0 }\n",
                             "            .onPreferenceChange(PortfolioDigestAIShownKey.self) { aiSummaryShown = $0 }\n"
                             "            .onChange(of: showsScoredBranch) { _, visible in if !visible { aiSummaryShown = false } }\n")),
    ("first", "vm", _sub("              consentStore.hasConsented else { return }\n        let key",
                         "              true else { return }\n        let key")),
    ("first", "vm", _sub("        guard !Self.autoWritesTried.contains(key) else { return }\n", "")),
    ("first", "vm", _sub("case .outdated: return response.staleReason == .newWeek", "case .outdated: return true")),
    ("first", "vm", _resub(r"(static func wantsFirstWrite\(.*?)default: return false", r"\1default: return true")),
    ("first", "vm", _sub("phase == .settled, let response", "let response")),
    ("first", "vm", _resub(r"(private func startGenerate\(userInitiated: Bool\) \{.*?)        Self\.autoWritesTried\.insert\([^\n]*\n", r"\1")),
    ("first", "vm", _sub("let sinceSaturday: Int = weekday % 7", "let sinceSaturday: Int = weekday - 1")),
    ("first", "vm", _sub("        PortfolioDigestScheduleSync.shared.permissionGranted()\n", "")),
    ("first", "vm", _sub("return hasCurrentConsent ? .notGenerated : .consentRequired(canGrantHere: true)\n        case .generating",
                         "return .notGenerated\n        case .generating")),
    ("disabled", "vm", _sub("case .disabled:\n            return .hidden", "case .disabled:\n            return .unavailable")),
    ("disabled", "section", _sub("case .hidden:\n            EmptyView()", "case .hidden:\n            card { EmptyView() }")),
    ("disabled", "vm", _sub("return featureKnownLive ? .unavailable : .loading(showsCard: false)\n        case .settled",
                            "return .unavailable\n        case .settled")),
    ("wiring", "section", _sub("            viewModel.isConsentPresented = false\n        }", "        }")),
    ("wiring", "section", _resub(r"\.task\(id: loadKey\) \{.*?\n        \}\n", ".onAppear {\n        }\n")),
    ("wiring", "section", _sub("            stateView\n        }", "            stateView.task(id: loadKey) { }\n        }")),
    # A read on the optimistic edit can see the server's old rows; the confirmed write must re-read.
    ("confirmed", "vm", _sub("|\\(confirmedWrites)|", "|")),
    ("confirmed", "vm", _sub("let confirmedWrites: Int = portfolioStore.confirmedMutationCount",
                             "let confirmedWrites: Int = 0")),
    ("confirmed", "vm", _sub("            deferredRead = true\n", "")),
    ("confirmed", "vm", _sub("        await runDeferredRead(portfolioId: portfolioId)\n", "")),
    ("confirmed", "vm", _resub(r"(private func runDeferredRead\(portfolioId: String\) async \{.*?)await fetch\(\)",
                               r"\1startGenerate()")),
    ("confirmed", "vm", _resub(r"(private func reset\(.*?)        deferredRead = false\n", r"\1")),
    # A failed follow-up read of a `generating` answer must not leave an endless spinner.
    ("resting", "vm", _sub("? .pollExhausted : .settled", "? .settled : .settled")),
    ("resting", "vm", _sub("phase = response == nil ? .failed : restingPhase",
                           "phase = response == nil ? .failed : .settled")),
    ("resting", "vm", _resub(r"(private func generate\(portfolioId: String, userInitiated: Bool\).*?)phase = restingPhase",
                             r"\1phase = response == nil ? .idle : .settled")),
    ("resting", "vm", _sub("if phase == .polling { phase = restingPhase }",
                           "if phase == .polling { phase = response == nil ? .idle : .settled }")),
    ("resting", "vm", _sub("            if response.status == .generating { return .stillWorking }\n", "")),
    ("unknown", "vm", _sub("if response.statusIsUnrecognised { return .hidden }", "if response.statusIsUnrecognised { return .unavailable }")),
    ("unknown", "vm", _sub("        if response.statusIsUnrecognised { return .hidden }\n", "")),
    ("unknown", "models", _sub("guard !key.isEmpty else { return false }", "guard !key.isEmpty else { return true }")),
    ("unknown", "models", _sub("PortfolioDigestStatus(rawValue: key) == nil", "PortfolioDigestStatus(rawValue: key) != nil")),
    ("unknown", "models", _sub("var statusIsUnrecognised: Bool { Self.isUnrecognised(rawStatus) }", "var statusIsUnrecognised: Bool { Self.isUnrecognised(status.rawValue) }")),
    # Review b2 #9: a pull-to-refresh must re-read the summary (a hidden failed card comes back).
    ("refresh", "vm", _sub("|\\(isSignedIn)|\\(refreshToken)\"", "|\\(isSignedIn)\"")),
    ("refresh", "vm", _sub("pollsUsed = 0\n        await fetch()\n",
                           "pollsUsed = 0\n        if phase == .failed { return }\n        await fetch()\n")),
    ("refresh", "section", _sub("        self.refreshToken = refreshToken\n", "        self.refreshToken = 0\n")),
    ("refresh", "section", _sub("            refreshToken: refreshToken\n", "            refreshToken: 0\n")),
    ("refresh", "host", _sub("PortfolioDigestSection(portfolioId: digestId, refreshToken: digestRefreshToken)",
                             "PortfolioDigestSection(portfolioId: digestId, refreshToken: 0)")),
    ("refresh", "screen", _sub("digestRefreshToken: viewModel.refreshGeneration,", "")),
    ("refresh", "tvm", _sub("        refreshGeneration &+= 1\n", "")),
    ("refresh", "tvm", lambda src: _sub("        isRefreshing = true\n        await loadData()\n",
                                        "        isRefreshing = true\n        refreshGeneration &+= 1\n        await loadData()\n")(
                                            _sub("        refreshGeneration &+= 1\n", "")(src))),
    ("ailabel", "content", _sub("if let label = section.shownAILabel {", "if let label = section.aiLabel {")),
    ("ailabel", "content", _sub("            text: label,\n", "            text: PortfolioDigestCopy.insightLabel,\n")),
    ("ailabel", "content", _sub("box(label: label, text: section.shownText)", "Text(section.shownText ?? \"\")")),
    ("ailabel", "content", _sub("                mark(label)\n                Text(text)", "                Text(text)")),
    ("ailabel", "content", _resub(r"\} else \{\s*mark\(label\)\s*\}", "}")),
    ("ailabel", "models", _sub("aiLabel = DigestDecoding.text(c, .aiLabel)", "aiLabel = nil")),
    ("ailabel", "models", _sub("return shownText == nil ? nil : PortfolioDigestCopy.insightLabel", "return nil")),
    ("ailabel", "models", _sub("guard status == .ok else { return nil }\n        if let label",
                               "if let label")),
    ("insight", "models", _sub('static let aiLabel = "Insight"', 'static let aiLabel = "Cay AI summary"')),
    ("insight", "models", _sub('static let insightLabel = "Insight"', 'static let insightLabel = "Cay AI Insight"')),
    ("insight", "models", _sub('case .movers: return "Top Movers"', 'case .movers: return "This week\'s moves"')),
    ("insight", "models", _sub('aiLabel: "Insight"\n        ))', 'aiLabel: "Reasons by Cay AI"\n        ))')),
    ("refresh", "tvm", _sub("@Published private(set) var refreshGeneration: Int = 0",
                            "@Published var refreshGeneration: Int = 0")),
    ("refresh", "tvm", _sub("    func refresh() async {",
                            "    func resetRefresh() { refreshGeneration = 0 }\n\n    func refresh() async {")),
]


@pytest.mark.parametrize("check, file, mutate", _MUTATIONS,
                         ids=[f"{c}-{i}" for i, (c, _, _) in enumerate(_MUTATIONS)])
def test_each_guard_fails_on_its_mutation(check, file, mutate):
    texts = {"models": _code(_MODELS), "vm": _code(_VM), "content": _code(_CONTENT),
             "section": _code(_SECTION), "endpoint": _code(_ENDPOINT),
             "host": _code(_HOST), "screen": _code(_SCREEN), "tvm": _code(_TRACKING_VM),
             "card": _code(_CARD), "row": _code(_ASSET_ROW), "pct": _code(_PRICE_CHANGE)}
    assert _run(check, **texts) == [], f"{check} is red before the mutation"
    texts[file] = mutate(texts[file])
    assert _run(check, **texts), f"the {check} guard stayed green on its mutation"
