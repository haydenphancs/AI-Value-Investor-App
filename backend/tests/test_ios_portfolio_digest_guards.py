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
* **Reads never write**: the POST case is sent from ONE place, `generate(portfolioId:)`, reached
  only from a tap handler; no load path names it.
* **Reads follow the server, not the optimistic store**: the server-confirmed write counter is in
  the load key, and a load skipped during the POST runs once the POST's answer lands — else a
  `ready` read on the optimistic edit stays up where the server now answers `outdated`.
* **A refresh re-reads** (review b2 #9): a failed first read draws nothing while the feature is not
  known to be on, so the screen's pull-to-refresh count rides into the load key
  (TrackingViewModel.refreshGeneration → TrackingView → PortfolioInsightsSection → the section);
  a refresh is a GET for the ACTIVE portfolio, never a generate.
* **No unattended spinner**: every path that ends with no read scheduled rests through
  `restingPhase`, so a `generating` answer whose follow-up read failed offers "Check again".
* **Colour**: a mover's ink comes only from `renderedSign` (the sign of `change_pct` at one
  decimal), a Snapshot point's only from its decoded `trend` (up = gain, down = loss) — never
  from the value text, the detail line or the model's picks.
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
from app.services.agents.portfolio_boundary import PORTFOLIO_DIGEST_DISCLAIMER
from app.services.portfolio_digest_service import IOS_GENERATE_TIMEOUT_SECONDS

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_MODELS = _IOS / "Models/PortfolioDigestModels.swift"
_VM = _IOS / "ViewModels/PortfolioDigestViewModel.swift"
_CONTENT = _IOS / "Views/Molecules/PortfolioDigestContentView.swift"
_SECTION = _IOS / "Views/Organisms/PortfolioDigestSection.swift"
_ENDPOINT = _IOS / "Core/Services/APIEndpoint.swift"
_FEATURE_FILES = (_MODELS, _VM, _CONTENT, _SECTION)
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


def check_the_disclaimer_fallback_matches_the_server(models: str) -> list[str]:
    copy = _block(models, "enum PortfolioDigestCopy")
    m = re.search(r'static let disclaimerFallback = "([^"]*)"', copy)
    if not m or m.group(1) != PORTFOLIO_DIGEST_DISCLAIMER:
        return [f"disclaimerFallback must equal the server's {PORTFOLIO_DIGEST_DISCLAIMER!r}"]
    body = _block(models, "struct PortfolioDigestBodyDTO")
    if "disclaimer ?? PortfolioDigestCopy.disclaimerFallback" not in body:
        return ["the server's disclaimer wins; the fallback is only for a missing one"]
    return []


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
    for opener in ("private func fetch()", "private func generate(portfolioId: String)"):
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
    gen = _block(vm, "private func generate(portfolioId: String)")
    if ".generatePortfolioDigest(" not in gen:
        problems.append("the POST must live in generate(portfolioId:)")
    for opener in ("func load(portfolioId: String) async", "private func fetch()",
                   "func retryTapped()", "private func schedulePoll()", "init(apiClient:"):
        body = _block(vm, opener)
        if re.search(r"generate|startGenerate", body, flags=re.I):
            problems.append(f"{opener} reaches the generate path: a read must never write")
    callers = [m.start() for m in re.finditer(r"\bgenerate\(portfolioId:", vm)]
    start = _block(vm, "private func startGenerate()")
    start_at = vm.index(start)
    gen_decl = vm.index("private func generate(portfolioId: String)")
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
    gen = _block(vm, "private func generate(portfolioId: String)")
    catch = gen[gen.index("} catch {"):]
    problems = []
    if "AppActions.shared.reportMutationFailure(" not in catch:
        problems.append("a failed tap-initiated POST must report through reportMutationFailure")
    fetch = _block(vm, "private func fetch()")
    if "reportMutationFailure" in fetch:
        problems.append("a background READ must not toast: it shows its own Retry state")
    return problems


def check_mover_colour_comes_only_from_the_sign(content: str, models: str,
                                                section: str) -> list[str]:
    problems = []
    color = _block(content, "private var valueColor: Color")
    by_sign = color[color.find("case .bySign:"):color.find("case .byTrend:")]
    by_trend = color[color.find("case .byTrend:"):]
    if "case .bySign:" not in color or "row.renderedSign" not in by_sign:
        problems.append("the mover ink must come from row.renderedSign")
    if "case .byTrend:" not in color or "switch row.trend" not in by_trend:
        problems.append("the Snapshot point ink must come from row.trend")
    if not re.search(r"case \.up: return AppColors\.gain\b", by_trend) or \
            not re.search(r"case \.down: return AppColors\.loss\b", by_trend):
        problems.append("a Snapshot point that moved up is gain ink, down is loss ink")
    ink = _block(content, "init(_ key: PortfolioDigestSectionKey?)")
    if not re.search(r"case \.movers: self = \.bySign", ink) or \
            not re.search(r"case \.snapshots: self = \.byTrend", ink):
        problems.append("movers are inked by sign, snapshots by trend")
    for banned in (r"row\.(value|label|detail|changePct)\b", r"\.text\b", r"\bheadline\b",
                   r"hasPrefix", r"contains\(", r"\bsection\b"):
        if re.search(banned, color):
            problems.append(f"valueColor reads `{banned}`: colour comes only from the sign")
    outside = content.replace(color, "")
    if re.search(r"AppColors\.(gain|loss)\b", outside):
        problems.append("gain / loss ink appears outside valueColor")
    if re.search(r"AppColors\.(gain|loss)\b", section):
        problems.append("the section colours something gain / loss itself")
    row = _block(models, "struct PortfolioDigestRowDTO")
    if not re.search(r"trend = DigestDecoding\.text\(c, \.trend\)", row):
        problems.append("the trend is decoded from the wire `trend` only")
    sign = _block(models, "var renderedSign: Int")
    if "changePct" not in sign or re.search(r"\bvalue\b|label", sign):
        problems.append("renderedSign must read change_pct only")
    if ".toNearestOrAwayFromZero" not in sign or "* 10" not in sign:
        problems.append("renderedSign must round to one decimal, half away from zero (0.0% = flat)")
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
    failed = re.search(r"case \.failed:\s*return ([^\n]+)", _block(vm, "func display(for portfolioId: String)"))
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
    gen = _block(vm, "private func generate(portfolioId: String)")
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
    for opener in ("private func fetch()", "private func generate(portfolioId: String)"):
        body = _block(vm, opener)
        catch = _block(body[body.index("} catch {"):], "} catch {")
        if re.search(r"phase\s*=\s*[^\n]*:\s*\.settled\b", catch):
            problems.append(f"{opener}'s catch settles directly: it must rest through restingPhase")
        if catch.count("restingPhase") < 2:
            problems.append(f"{opener}'s cancel AND failure paths must both use restingPhase")
    cancel = _block(vm, "private func cancelPoll()")
    if not re.search(r"if phase == \.polling \{ phase = restingPhase \}", cancel):
        problems.append("cancelPoll must rest through restingPhase")
    display = _block(vm, "func display(for portfolioId: String) -> PortfolioDigestDisplay")
    settled = display[display.index("case .settled:"):]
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
    entries = _block(host, "private func cayAIEntries(")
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


def test_the_disclaimer_fallback_matches_the_server():
    assert check_the_disclaimer_fallback_matches_the_server(_code(_MODELS)) == []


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
    block = _block(content, "private struct PortfolioDigestSectionBlock: View")
    drawn = re.search(r"if let label = section\.shownAILabel \{\s*AIInsightLabel\(\s*text: label,",
                      block)
    if not drawn:
        problems.append("the section block must draw AIInsightLabel(text: label) from section.shownAILabel")
    if "PortfolioDigestCopy.insightLabel" in block:
        problems.append("the section block must not draw a fixed label over the server's own")
    if drawn and "section.shownText" in block and block.index("section.shownText") < drawn.start():
        problems.append("the label must sit above the AI text")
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
         host: str = "", screen: str = "", tvm: str = "") -> list[str]:
    srcs = {"PortfolioDigestModels.swift": models, "PortfolioDigestViewModel.swift": vm,
            "PortfolioDigestContentView.swift": content, "PortfolioDigestSection.swift": section}
    if check == "keys":
        return check_coding_keys_match_the_schema(models)
    if check == "cases":
        return check_every_backend_value_has_a_swift_case(models)
    if check == "status":
        return check_status_decodes_as_a_string_with_an_unavailable_fallback(models)
    if check == "disclaimer":
        return check_the_disclaimer_fallback_matches_the_server(models)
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
    raise AssertionError(check)


_MUTATIONS = [
    # (check, file, mutation)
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
    ("disclaimer", "models", _sub("may contain errors.\"", "may contain mistakes.\"")),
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
    ("gate", "vm", _sub("        response = nil\n        phase = .idle\n        pollsUsed = 0", "        phase = .idle\n        pollsUsed = 0")),
    ("gate", "vm", _sub("            guard admit(token: token, portfolioId: portfolioId, answer: answer) else { return }\n", "")),
    ("gate", "vm", _sub("        vm.pinnedForPreview = true\n", "")),
    ("gate", "vm", _sub("if pinnedForPreview { return true }", "if pinnedForPreview || targetPortfolioId != nil { return true }\n        pinnedForPreview = true")),
    ("reads", "vm", _sub("        await fetch()\n    }", "        startGenerate()\n    }")),
    ("reads", "vm", _sub("endpoint: .getPortfolioDigest(id: portfolioId)", "endpoint: .generatePortfolioDigest(id: portfolioId)")),
    ("reads", "section", _sub("var body: some View {", "var body: some View {\n        let _: APIEndpoint = .generatePortfolioDigest(id: portfolioId)")),
    ("report", "vm", _sub("            AppActions.shared.reportMutationFailure(\n", "            AppActions.shared.reportMutationFailureLater(\n")),
    ("colour", "content", _sub("let sign: Int = row.renderedSign", "let sign: Int = row.value.hasPrefix(\"-\") ? -1 : 1")),
    ("colour", "content", _sub(".foregroundColor(AppColors.textPrimary)\n                    .fixedSize(horizontal: false, vertical: true)\n                if let detail",
                               ".foregroundColor(AppColors.gain)\n                    .fixedSize(horizontal: false, vertical: true)\n                if let detail")),
    ("colour", "models", _sub("let tenths = (pct * 10).rounded(.toNearestOrAwayFromZero)", "let tenths = pct")),
    ("colour", "content", _sub("case .up: return AppColors.gain", "case .up: return AppColors.loss")),
    ("colour", "content", _sub("switch row.trend {", "switch PortfolioDigestTrend(rawValue: (row.detail ?? \"\").lowercased()) {")),
    ("colour", "content", _sub("case .snapshots: self = .byTrend", "case .snapshots: self = .plain")),
    ("colour", "models", _sub("trend = DigestDecoding.text(c, .trend)", "trend = DigestDecoding.text(c, .detail)")),
    ("silent", "vm", _sub("let answer = try await apiClient.request(\n                endpoint: .getPortfolioDigest",
                          "let answer = try? await apiClient.request(\n                endpoint: .getPortfolioDigest")),
    ("copy", "models", _sub('static let notGenerated = "No summary for this week yet."',
                            'static let notGenerated = "You should generate a summary to rebalance."')),
    ("copy", "models", _sub('static let regenerate = "Generate new summary"', 'static let regenerate = "Consider a new summary"')),
    ("message", "section", _sub("noticeText(PortfolioDigestCopy.capped)", "noticeText(viewModel.response?.message ?? \"\")")),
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
    ("resting", "vm", _resub(r"(private func generate\(portfolioId: String\).*?)phase = restingPhase",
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
    ("refresh", "vm", _sub("pollsUsed = 0\n        await fetch()\n    }",
                           "pollsUsed = 0\n        if phase == .failed { return }\n        await fetch()\n    }")),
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
    ("ailabel", "content", _sub("text: label,", "text: PortfolioDigestCopy.insightLabel,")),
    ("ailabel", "content", _resub(r"if let label = section\.shownAILabel \{.*?\n            \}\n", "")),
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
             "host": _code(_HOST), "screen": _code(_SCREEN), "tvm": _code(_TRACKING_VM)}
    assert _run(check, **texts) == [], f"{check} is red before the mutation"
    texts[file] = mutate(texts[file])
    assert _run(check, **texts), f"the {check} guard stayed green on its mutation"
