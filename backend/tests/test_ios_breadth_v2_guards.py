"""Source-scan guards for the iOS side of portfolio score v2 (2026-12-10). Swift-free.

Owner 2026-12-10: "Fixed-scale breadth (Recommended)", "20 holdings / 6 sectors, 60/40
(Recommended)", "Yes, look through (Recommended)". The iOS phase (package I1) pins here:

  1. The offline estimate is WITHHELD for a book holding a fund (an ETF, or a declared "fund"):
     the server scores a fund through its holdings and sectors (ETF look-through), which the
     device cannot reproduce — a fund-blind estimate would show a far lower, wrong number. The
     check covers every ENTERED row (an unpriced fund too), and on v2 a holding the price feed
     does not list (class unknown here) withholds it as well. The estimate's inputs follow the
     server (finite values only; an index / commodity / ^-symbol has no sector on v2). It is
     computed on the scale of the last LIVE answer (v1 code path kept for an older server).
  2. The Holdings snapshot never paints a score on an OLDER scale than this build's
     (`(scoringVersion ?? 1) < DiversificationBreadth.scoringVersion`; `<`, never `!=`, so a
     newer server's answer keeps instant paint), and never yields the Ask Cay AI cue: stripped
     on load AND on save (bytes and the payload held in memory). Review b2 #11: the last LIVE
     scale is stored on the device (`TrackingScoringScale`, cleared at a session end); once
     known, a kept answer on any OTHER scale is not painted and the offline estimate starts on
     it at launch. PARTIAL by nature: the stored scale is the last one SEEN, so the first cold
     launch after a server rollback to v1 still paints a kept v2 number once (one jump per
     device, as before the fix); from the first live v1 answer on, a kept v2 is never painted.
  3. The new insights keys decode leniently (a bad one is dropped, never a failed decode), with
     the server's exact names, every status / reason a String with an `.other` fallback.
  4. The Ask Cay AI accessor answers only for the live answer about the active group.
  5. The Swift constants equal the backend's (labels, budgets, bands, aliases, reserved labels).

The math itself is replayed through Swift by test_ios_breadth_v2_vectors.py (executed).
Per testing.md §3: comment-stripped, brace-bound, and every guard is mutation-checked IN MEMORY
below (`test_each_guard_fails_on_its_mutation`) — the Swift files are never edited.
"""

import re
from pathlib import Path
from typing import Callable, Dict

import pytest

from app.schemas.tracking import (
    LookThroughFundResponse, LookThroughOverlapResponse, LookThroughResponse,
    PortfolioInsightsResponse,
)
from app.services import portfolio_breadth as b
from app.services import portfolio_lookthrough as lt
from app.services.sector_benchmark_service import _FMP_SECTOR_MAP

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_FILES = {
    "calc": _IOS / "Core/Utilities/DiversificationCalculator.swift",
    "models": _IOS / "Models/TrackingModels.swift",
    "snapshot": _IOS / "Core/Repositories/TrackingSnapshot.swift",
    "vm": _IOS / "ViewModels/TrackingViewModel.swift",
}


def _strip_comments(src: str) -> str:
    """Drop // and /* */ comments, keeping string literals (a URL or a "//" inside a string
    survives)."""
    out = []
    i, n = 0, len(src)
    while i < n:
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j == -1 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        if src[i] == '"':
            j = i + 1
            while j < n and src[j] != '"' and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            out.append(src[i:j + 1])
            i = j + 1
            continue
        out.append(src[i])
        i += 1
    return "".join(out)


def _sources() -> Dict[str, str]:
    out = {}
    for key, path in _FILES.items():
        assert path.exists(), f"{path} moved — update this guard, do not delete it"
        out[key] = _strip_comments(path.read_text(encoding="utf-8"))
    return out


def _block(src: str, prefix: str) -> str:
    at = src.find(prefix)
    assert at != -1, f"{prefix!r} not found — this guard has drifted"
    start = src.index("{", at + len(prefix) - 1 if prefix.endswith("{") else at)
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
    raise AssertionError(f"unbalanced braces after {prefix!r}")


def _idx(body: str, token: str) -> int:
    at = body.find(token)
    assert at != -1, f"`{token}` not found"
    return at


_V2 = "private static func calculateV2("
_DISPATCH = "static func calculate(\n"
_KEPT = "static func keptInsights(_ score: DiversificationScore?, liveVersion: Int?) -> Insights"
_KEPT_PART = "static func keptInsightsPart(body: Data, score: DiversificationScore?,"
_SCALE = "nonisolated enum TrackingScoringScale {"
_STRIP = "static func bodyWithoutLiveOnlyKeys(_ body: Data) -> Data?"
_DECODE = "private static func decodeInsights("
_ESTIMATE = "var portfolioDiversificationScore: DiversificationScore?"
_ASK = "var portfolioInsightsAskCayAIPortfolioId: String?"
_PUBLISH = "private func publishPortfolioInsights(_ fetch: InsightsFetch, token: Int) -> Bool"
_PERFORM_SAVE = "if case .answered(let portfolioId, let score, let body)? = settled, portfolioId == capturedActiveId {"
_DTO = "struct PortfolioInsightsDTO: Codable {"


# ── 1. The offline estimate ───────────────────────────────────────────────────────────


_V2_FILTER = "let holdings = rawHoldings.filter { $0.marketValue.isFinite && $0.marketValue > 0 }"


def _check_estimate_withheld_for_funds(s):
    v2 = _block(s["calc"], _V2)
    # On EVERY entered row (`rawHoldings`), before the value filter: an ETF this device cannot
    # price still holds value on the server, so dropping it and scoring the rest is the same
    # fund-blind number (skeptic 2026-12-10).
    guard = "guard !rawHoldings.contains(where: { $0.assetType == .etf }) else { return nil }"
    assert guard in v2, "the v2 estimate is no longer withheld for a book holding a fund (any entered row)"
    assert _idx(v2, guard) < _idx(v2, _V2_FILTER), (
        "the fund check runs after the value filter — an unpriced fund is dropped and the rest scored"
    )
    assert _idx(v2, guard) < _idx(v2, "DiversificationBreadth.exposures(fromRows:"), (
        "the fund check runs after the score was built"
    )
    assert _idx(v2, guard) < _idx(v2, "return DiversificationScore("), "the fund check is not on the path"
    assert v2.count("return DiversificationScore(") == 1, "a second exit can return an estimate"
    estimate = _block(s["vm"], _ESTIMATE)
    assert re.search(r'case "etf", "fund": mappedAssetType = \.etf', estimate), (
        "a declared fund (\"fund\") no longer withholds the estimate"
    )
    # A holding the feed does not list has no known class here — it may be a fund: withheld on v2.
    unlisted = "let unlistedHolding: Bool = active.items.contains { item in"
    assert unlisted in estimate, "a holding missing from the feed no longer withholds the v2 estimate"
    assert "item.isHolding && assetsByTicker[item.ticker.uppercased()] == nil" in _block(estimate, unlisted), (
        "the unlisted-holding check no longer looks for an entered row with no feed row"
    )
    withhold = "if breadthScale && unlistedHolding { return nil }"
    assert withhold in estimate, "an unlisted holding no longer withholds the v2 estimate"
    assert _idx(estimate, withhold) < _idx(estimate, "DiversificationCalculator.calculate("), (
        "the unlisted-holding withhold runs after the estimate was computed"
    )


def _check_estimate_inputs_mirror_server(s):
    """The two input rules the executed vector harness cannot see (it calls the pure block
    directly): the server's finite-value filter, and `_v2_group`'s "an index or a commodity has
    no sector" on the v2 scale (skeptic 2026-12-10)."""
    v2 = _block(s["calc"], _V2)
    assert _V2_FILTER in v2, "the v2 estimate no longer drops a non-finite value (the server's filter)"
    assert _idx(v2, _V2_FILTER) < _idx(v2, "let total = DiversificationBreadth.sortedSum("), (
        "the total is summed before the finite filter"
    )
    estimate = _block(s["vm"], _ESTIMATE)
    assert "let breadthScale: Bool = lastLiveScoringVersion >= DiversificationBreadth.scoringVersion" in estimate
    assert re.search(
        r'let sectorless = assetTypeLower == "index" \|\| assetTypeLower == "commodity"\s*'
        r'\|\| ticker\.hasPrefix\("\^"\)', estimate,
    ), "an index, a commodity or a ^-symbol keeps the feed's sector on v2 (the server's `_v2_group` drops it)"
    line = 'let sector: String? = (breadthScale && sectorless) ? nil : asset?.sector'
    assert line in estimate, "a sectorless holding counts the feed's sector on v2"
    holding = estimate[_idx(estimate, "return PortfolioHolding("):]
    assert "sector: sector," in holding[:_idx(holding, ")")], "the estimate's holding ignores the v2 sector rule"


def _check_estimate_scale(s):
    dispatch = _block(s["calc"], _DISPATCH)
    assert "let version = scoringVersion ?? 1" in dispatch
    v1_at = _idx(dispatch, "if version < DiversificationBreadth.scoringVersion {")
    assert "return calculateV1(holdings: holdings)" in dispatch[v1_at:v1_at + 120], (
        "an older server's scale no longer gets the v1 estimate"
    )
    assert "guard version == DiversificationBreadth.scoringVersion else { return nil }" in dispatch, (
        "a NEWER server scale gets an estimate this build cannot reproduce"
    )
    estimate = _block(s["vm"], _ESTIMATE)
    assert "scoringVersion: lastLiveScoringVersion" in estimate, "the estimate ignores the live scale"
    publish = _block(s["vm"], _PUBLISH)
    answered = publish[_idx(publish, "case .answered(let portfolioId, let score, _):"):
                       _idx(publish, "case .failed(")]
    assert _idx(answered, "guard portfolioId == portfolioStore.activePortfolioId else { return false }") < \
        _idx(answered, "lastLiveScoringVersion = score.scoringVersion ?? 1"), (
        "the live scale is taken from an answer about another group"
    )


# ── 2. The snapshot keep rule ─────────────────────────────────────────────────────────


def _check_snapshot_drops_older_scale(s):
    kept = _block(s["snapshot"], _KEPT)
    assert "let version: Int = kept.scoringVersion ?? 1" in kept, "a missing version must read as v1"
    rule = "if version < DiversificationBreadth.scoringVersion {"
    assert rule in kept, "an older-scale snapshot is painted"
    assert "return .unknown" in _block(kept, rule), "an older-scale snapshot is not dropped to unknown"
    # Against the BUILD's scale: `<`, never `!=` (a NEWER server's answer keeps instant paint).
    # The `!=` below is against the LIVE scale only (review b2 #11, `live_scale_persisted`).
    assert "!= DiversificationBreadth.scoringVersion" not in kept, (
        "`!=` drops a NEWER server's answer too (instant paint lost until an update)"
    )
    assert "guard var kept = score else { return .known(nil) }" in kept, "a kept null is no longer known"
    decode = _block(s["snapshot"], _DECODE)
    assert "return keptInsights(dto?.toDiversificationScore(), liveVersion: liveVersion)" in decode, (
        "a snapshot load bypasses the keep rule"
    )


def _check_snapshot_never_keeps_ask(s):
    kept = _block(s["snapshot"], _KEPT)
    assert _idx(kept, "kept.askCayAI = nil") < _idx(kept, "return .known(kept)"), (
        "a snapshot load yields the Ask Cay AI cue"
    )
    # The only known exits are the kept null and the STRIPPED copy: an early
    # `return .known(score)` (or a second `.known(kept)` before the strip) would yield the cue.
    exits = re.findall(r"\.known\(([^)]*)\)", kept)
    assert sorted(exits) == ["kept", "nil"], (
        f"keptInsights has known exits {exits}; only `.known(nil)` and the stripped `.known(kept)` may"
    )
    part = _block(s["snapshot"], _KEPT_PART)
    assert "let insights = keptInsights(score, liveVersion: liveVersion)" in part, "a save bypasses the keep rule"
    assert "bodyWithoutLiveOnlyKeys(body)" in part, "a save keeps the cue in the bytes"
    assert "return (body: stripped, insights: insights)" in part
    strip = _block(s["snapshot"], _STRIP)
    loop = "for key in liveOnlyInsightsKeys where fields[key] != nil {"
    assert loop in strip and "fields.removeValue(forKey: key)" in _block(strip, loop), (
        "the live-only keys are no longer removed from the kept bytes"
    )
    keys = re.search(r"static let liveOnlyInsightsKeys: \[String\] = \[([^\]]*)\]", s["snapshot"])
    assert keys and '"ask_cay_ai"' in keys.group(1), "`ask_cay_ai` is not a live-only key"
    assert "ask_cay_ai" in PortfolioInsightsResponse.model_fields, "the schema field was renamed"
    save = _block(s["vm"], _PERFORM_SAVE)
    assert "TrackingSnapshot.keptInsightsPart(body: body, score: score," in save, (
        "the Holdings save keeps the raw insights bytes (the cue, an older scale)"
    )
    assert "insightsBody = kept.body" in save and "insights = kept.insights" in save
    assert "insightsBody = body" not in save and ".known(score)" not in save, (
        "the save writes the unfiltered answer"
    )


def _check_live_scale_persisted(s):
    """Review b2 #11: the live scale was known only in memory (seeded with this build's v2), and
    the keep rule dropped only an OLDER scale — so after a server rollback of the score
    (PORTFOLIO_SCORING_V2_ENABLED off, v1 live) a kept v2 answer was painted at launch and then
    jumped to the live v1 number, and an offline estimate came out on v2. The last LIVE scale is
    now stored on the device, seeds the estimate's scale, and once known, a kept answer on any
    other scale is unknown. Before any live scale is known: the older rules alone. Not covered
    (no app-side signal exists before the first paint): the FIRST cold launch after a rollback,
    whose stored scale is still the pre-rollback v2 — it paints the kept v2 once and jumps."""
    scale = _block(s["snapshot"], _SCALE)
    stored = _block(scale, "static func storedLiveVersion(")
    assert "guard let raw = defaults.object(forKey: defaultsKey) else { return nil }" in stored, (
        "nothing stored must read as unknown (nil), never as a scale"
    )
    plausible = "guard let version = raw as? Int, version >= 1, version <= maxPlausibleVersion else {"
    assert plausible in stored, "an implausible stored scale is trusted"
    bad = _block(stored, plausible)
    assert "defaults.removeObject(forKey: defaultsKey)" in bad and "return nil" in bad, (
        "an implausible stored scale is kept or read as a scale"
    )
    assert "trackingSnapshotLog.warning(" in bad, "an implausible stored scale is dropped silently"
    record = _block(scale, "static func recordLiveVersion(")
    guard = "guard version >= 1, version <= maxPlausibleVersion else {"
    assert guard in record and "return" in _block(record, guard), "an implausible live scale is stored"
    assert record.index(guard) < record.index("defaults.set(version, forKey: defaultsKey)")
    clear = _block(scale, "static func clearForEndedSession(")
    assert "defaults.removeObject(forKey: defaultsKey)" in clear, "a session end keeps the stored scale"

    kept = _block(s["snapshot"], _KEPT)
    live_rule = "if let liveVersion, version != liveVersion {"
    assert live_rule in kept, "a kept answer on another scale than the LIVE one is painted"
    assert "return .unknown" in _block(kept, live_rule)
    assert kept.index(live_rule) < kept.index("return .known(kept)")
    decode = _block(s["snapshot"], _DECODE)
    assert "let liveVersion: Int? = TrackingScoringScale.storedLiveVersion()" in decode, (
        "a snapshot load ignores the stored live scale"
    )
    snapshot_type = _block(s["snapshot"], "struct TrackingSnapshot: AccountSnapshotPayload {")
    assert "recordLiveVersion(" not in snapshot_type, "a KEPT answer records the live scale"

    vm = s["vm"]
    assert re.search(
        r"private var lastLiveScoringVersion: Int = TrackingScoringScale\.storedLiveVersion\(\)\s*"
        r"\?\? DiversificationBreadth\.scoringVersion\n", vm,
    ), "the estimate's scale is not seeded from the stored live scale"
    assert vm.count("TrackingScoringScale.recordLiveVersion(") == 1, (
        "the live scale is recorded from somewhere other than the live answer"
    )
    publish = _block(vm, _PUBLISH)
    answered = publish[_idx(publish, "case .answered(let portfolioId, let score, _):"):
                       _idx(publish, "case .failed(")]
    store = "TrackingScoringScale.recordLiveVersion(lastLiveScoringVersion)"
    assert store in _block(answered, "if let score {"), "the live scale is not stored with the live score"
    assert _idx(answered, "guard portfolioId == portfolioStore.activePortfolioId else { return false }") < \
        _idx(answered, store), "the live scale is stored from an answer about another group"
    assert _idx(answered, "lastLiveScoringVersion = score.scoringVersion ?? 1") < _idx(answered, store)
    save = _block(vm, _PERFORM_SAVE)
    assert re.search(r"keptInsightsPart\(body: body, score: score,\s*liveVersion: lastLiveScoringVersion\)", save), (
        "the save keeps an answer without the live scale it was published on"
    )


# ── 3. Lenient decoding with the server's names ───────────────────────────────────────


def _coding_keys(struct_body: str) -> Dict[str, str]:
    """`case a, b` / `case swiftName = "wire"` → {swift: wire}."""
    keys_block = _block(struct_body, "enum CodingKeys: String, CodingKey {")
    out = {}
    for line in keys_block.splitlines():
        line = line.strip()
        if not line.startswith("case "):
            continue
        m = re.match(r'case (\w+) = "([^"]+)"$', line)
        if m:
            out[m.group(1)] = m.group(2)
        else:
            for name in line[len("case "):].split(","):
                out[name.strip()] = name.strip()
    return out


def _check_dto_lenient(s):
    dto = _block(s["models"], _DTO)
    for token in (
        "scoringVersion = Self.lenient(c, Int.self, .scoringVersion)",
        "lookThrough = Self.lenient(c, LookThroughDTO.self, .lookThrough)",
        "sectorRollup = Self.lenient(c, [LenientElement<SectorAllocationDTO>].self, .sectorRollup)?",
        "askCayAI = Self.lenient(c, Bool.self, .askCayAI)",
    ):
        assert token in dto, f"a v2 key is decoded strictly (`{token}` missing)"
    keys = _coding_keys(dto)
    for swift, wire in (("scoringVersion", "scoring_version"), ("lookThrough", "look_through"),
                        ("sectorRollup", "sector_rollup"), ("askCayAI", "ask_cay_ai")):
        assert keys.get(swift) == wire, f"{swift} decodes `{keys.get(swift)}`, the server sends `{wire}`"
        assert wire in PortfolioInsightsResponse.model_fields
    mapper = _block(dto, "func toDiversificationScore()")
    for token in ("scoringVersion: scoringVersion", "lookThrough: lookThrough?.toLookThrough()",
                  "sectorRollup: (sectorRollup ?? []).map { $0.toSectorAllocation() }",
                  "askCayAI: askCayAI"):
        assert token in mapper, f"the mapper drops a v2 field (`{token}`)"
    for struct_name, model in (("struct LookThroughDTO: Codable {", LookThroughResponse),
                               ("struct LookThroughFundDTO: Codable {", LookThroughFundResponse),
                               ("struct LookThroughOverlapDTO: Codable {", LookThroughOverlapResponse)):
        body = _block(s["models"], struct_name)
        wire = set(_coding_keys(body).values())
        assert wire == set(model.model_fields), (
            f"{struct_name} keys {sorted(wire)} != {model.__name__} {sorted(model.model_fields)}"
        )
        init = _block(body, "init(from decoder: Decoder) throws {")
        assert "lenientLookThroughField(" in init
        # Every status / reason is a String with a fallback, never a strict decode.
        for field in ("status", "sectorsStatus", "holdingsStatus", "reason", "bucket", "lowerBound",
                      "sectorsSplit", "holdingsLookedThrough", "asOf"):
            assert f"forKey: .{field})" not in init, f"`{field}` is decoded strictly"
    lt_init = _block(_block(s["models"], "struct LookThroughDTO: Codable {"), "init(from decoder: Decoder) throws {")
    assert 'status = lenientLookThroughField(c, String.self, .status) ?? ""' in lt_init
    overlap = _block(s["models"], "struct LookThroughOverlapDTO: Codable {")
    assert "lowerBound = lenientLookThroughField(c, Bool.self, .lowerBound) ?? true" in overlap, (
        "a missing lower_bound must read as 'at least' (never overstates)"
    )
    helper = _block(s["models"], "private func lenientLookThroughField<")
    assert "return try c.decodeIfPresent(type, forKey: key)" in helper and "return nil" in helper


_ENUMS = {
    # Swift enum declaration → the wire values the server can send for it.
    "enum Status: Equatable {": {lt.STATUS_COMPLETE, lt.STATUS_PARTIAL},
    "enum SectorsStatus: Equatable {": {lt.SECTORS_SPLIT, lt.WHOLE, lt.UNAVAILABLE},
    "enum HoldingsStatus: Equatable {": {lt.HOLDINGS_LOOKED_THROUGH, lt.WHOLE, lt.UNAVAILABLE},
    "enum Reason: Equatable {": {lt.REASON_NON_EQUITY, lt.REASON_SHOWN_WHOLE, lt.REASON_UNAVAILABLE,
                                  lt.REASON_PENDING, lt.REASON_NOT_CHECKED, lt.REASON_NO_BREAKDOWN},
}


def _check_enums_fall_back(s):
    lookthrough = s["models"][_idx(s["models"], "struct PortfolioLookThrough: Equatable {"):
                              _idx(s["models"], "struct TrackingFeedResponse: nonisolated Codable {")]
    for decl, wire in _ENUMS.items():
        enum = _block(lookthrough, decl)
        init = _block(enum, "init(wire: String) {")
        assert "default: self = .other(wire)" in init, f"{decl} traps or guesses on an unknown value"
        assert "case other(String)" in enum
        known = set(re.findall(r'case "([a-z_]+)": self = \.', init))
        assert known == wire, f"{decl} knows {sorted(known)}, the server sends {sorted(wire)}"


# ── 4. The Ask Cay AI accessor ────────────────────────────────────────────────────────


def _check_ask_accessor(s):
    ask = _block(s["vm"], _ASK)
    for token in ("!portfolioInsightsIsGated", "portfolioInsightsPhase == .known",
                  "let groupId = portfolioInsightsPortfolioId",
                  "groupId == portfolioStore.activePortfolioId",
                  "let score = portfolioInsights", "!score.isOfflineEstimate",
                  "score.askCayAI == true",
                  "if let seed = presentedSnapshot, seed.activePortfolioId != groupId { return nil }",
                  "return groupId"):
        assert token in ask, f"the Ask Cay AI accessor lost `{token}`"
    assert "keptSeedInsightsForLiveGroup" not in ask and "insightsCarriedFromSnapshot" not in ask, (
        "the cue is read from a kept answer"
    )


# ── 5. Constants parity ───────────────────────────────────────────────────────────────


def _swift_str(src: str, name: str) -> str:
    m = re.search(rf'static let {name} = "([^"]*)"', src)
    assert m, f"{name} not found"
    return m.group(1)


def _swift_num(src: str, name: str) -> float:
    m = re.search(rf"static let {name}(?:: \w+)? = ([0-9_.]+)", src)
    assert m, f"{name} not found"
    return float(m.group(1).replace("_", ""))


def _check_constants_parity(s):
    enum = _block(s["calc"], "nonisolated enum DiversificationBreadth {")
    assert _swift_num(enum, "scoringVersion") == b.SCORING_VERSION
    assert _swift_num(enum, "targetEffectiveHoldings") == b.TARGET_EFFECTIVE_HOLDINGS
    assert _swift_num(enum, "targetEffectiveSectors") == b.TARGET_EFFECTIVE_SECTORS
    assert _swift_num(enum, "qualityScale") == b.QUALITY_SCALE
    assert _swift_num(enum, "positionBudget") == b.POSITION_BUDGET
    assert _swift_num(enum, "sectorBudget") == b.SECTOR_BUDGET
    assert _swift_num(enum, "positionBudgetAlone") == b.POSITION_BUDGET_ALONE
    assert _swift_num(enum, "rollupKeepSlices") == lt.ROLLUP_KEEP_SLICES
    assert _swift_num(enum, "rollupMinShare") == lt.ROLLUP_MIN_SHARE
    for name, want in (("positionKey", b.POSITION_KEY), ("sectorKey", b.SECTOR_KEY),
                       ("positionLabel", b.POSITION_LABEL), ("sectorLabel", b.SECTOR_LABEL),
                       ("messageFloor", b.MESSAGE_FLOOR), ("zoneFloor", b.ZONE_FLOOR),
                       ("cryptoGroup", b.CRYPTO_GROUP), ("otherLabel", lt.OTHER_LABEL),
                       ("fundBucket", lt.FUND_BUCKET), ("smallerSectors", lt.SMALLER_SECTORS)):
        assert _swift_str(enum, name) == want, f"{name} != {want!r}"
    bands = re.findall(r"\(floor: (\d+), text: \"([^\"]+)\"\)", enum)
    assert [(int(f), t) for f, t in bands] == list(b.MESSAGE_BANDS)
    zones = re.findall(r"\(floor: (\d+), name: \"([^\"]+)\"\)", enum)
    assert [(int(f), t) for f, t in zones] == list(b.ZONE_BANDS)
    excluded = re.search(r"static let excludedBuckets: \[String\] = \[([^\]]*)\]", enum)
    assert excluded and re.findall(r'"([^"]+)"', excluded.group(1)) == list(lt.EXCLUDED_BUCKETS)
    reserved = re.search(r"static let reservedLabels: Set<String> = \[([^\]]*)\]", enum)
    assert reserved and set(re.findall(r'"([^"]+)"', reserved.group(1))) == set(lt.RESERVED_LABELS)
    aliases = re.search(r"static let sectorAliases: \[String: String\] = \[(.*?)\n    \]", enum, flags=re.S)
    assert aliases, "sectorAliases not found"
    pairs = dict(re.findall(r'"([^"]+)": "([^"]+)"', aliases.group(1)))
    assert pairs == dict(_FMP_SECTOR_MAP), "the iOS sector aliases drifted from the server's map"
    v1_sector = _block(s["calc"], "static func sectorBucket(")
    assert "DiversificationBreadth.sectorAliases[sector] ?? sector" in v1_sector, (
        "the v1 sector bucket no longer normalises FMP aliases like the server"
    )


GUARDS: Dict[str, Callable[[Dict[str, str]], None]] = {
    "estimate_withheld_for_funds": _check_estimate_withheld_for_funds,
    "estimate_inputs_mirror_server": _check_estimate_inputs_mirror_server,
    "estimate_scale": _check_estimate_scale,
    "snapshot_drops_older_scale": _check_snapshot_drops_older_scale,
    "snapshot_never_keeps_ask": _check_snapshot_never_keeps_ask,
    "live_scale_persisted": _check_live_scale_persisted,
    "dto_lenient": _check_dto_lenient,
    "enums_fall_back": _check_enums_fall_back,
    "ask_accessor": _check_ask_accessor,
    "constants_parity": _check_constants_parity,
}


@pytest.mark.parametrize("name", sorted(GUARDS))
def test_the_guard_holds_on_the_real_source(name):
    GUARDS[name](_sources())


# ── In-memory mutations: each guard must fail on its own break ────────────────────────


def _rep(old: str, new: str) -> Callable[[str], str]:
    def mutate(src: str) -> str:
        assert src.count(old) >= 1, f"mutation anchor {old!r} not found"
        return src.replace(old, new, 1)
    return mutate


_FUND_CHECK = "guard !rawHoldings.contains(where: { $0.assetType == .etf }) else { return nil }"
_FUND_CHECK_FILTERED = "guard !holdings.contains(where: { $0.assetType == .etf }) else { return nil }"
_V2_FILTER_LINE = "        let holdings = rawHoldings.filter { $0.marketValue.isFinite && $0.marketValue > 0 }\n"


def _fund_check_after_filter(src: str) -> str:
    """The pre-skeptic order: filter first, then the fund check on the FILTERED rows."""
    assert src.count(_FUND_CHECK) == 1 and src.count(_V2_FILTER_LINE) == 1
    src = src.replace(_FUND_CHECK, "", 1).replace(_V2_FILTER_LINE, "", 1)
    anchor = "        let n = holdings.count\n"
    at = src.index(anchor, src.index("private static func calculateV2("))
    return src[:at] + _V2_FILTER_LINE + "        " + _FUND_CHECK_FILTERED + "\n" + src[at:]


MUTATIONS = [
    # (guard, file key, mutate)
    ("estimate_withheld_for_funds", "calc", _rep(_FUND_CHECK, "")),
    ("estimate_withheld_for_funds", "calc",
     _rep("$0.assetType == .etf }) else { return nil }", "$0.assetType == .bond }) else { return nil }")),
    ("estimate_withheld_for_funds", "calc", _fund_check_after_filter),
    ("estimate_withheld_for_funds", "calc",
     _rep("guard !rawHoldings.contains(where:", "guard !rawHoldings.filter({ $0.marketValue > 0 }).contains(where:")),
    ("estimate_withheld_for_funds", "vm", _rep('case "etf", "fund": mappedAssetType = .etf',
                                               'case "etf": mappedAssetType = .etf')),
    ("estimate_withheld_for_funds", "vm", _rep("if breadthScale && unlistedHolding { return nil }", "")),
    ("estimate_withheld_for_funds", "vm",
     _rep("if breadthScale && unlistedHolding { return nil }", "if breadthScale && false { return nil }")),
    ("estimate_withheld_for_funds", "vm",
     _rep("item.isHolding && assetsByTicker[item.ticker.uppercased()] == nil",
          "item.isHolding && assetsByTicker[item.ticker] == nil")),
    ("estimate_inputs_mirror_server", "calc",
     _rep("$0.marketValue.isFinite && $0.marketValue > 0 }", "$0.marketValue > 0 }")),
    ("estimate_inputs_mirror_server", "vm",
     _rep("(breadthScale && sectorless) ? nil : asset?.sector", "asset?.sector")),
    ("estimate_inputs_mirror_server", "vm",
     _rep("(breadthScale && sectorless) ? nil : asset?.sector", "(breadthScale && !sectorless) ? nil : asset?.sector")),
    ("estimate_inputs_mirror_server", "vm",
     _rep('assetTypeLower == "index" || assetTypeLower == "commodity"', 'assetTypeLower == "index"')),
    ("estimate_inputs_mirror_server", "vm", _rep('\n                || ticker.hasPrefix("^")', "")),
    ("estimate_inputs_mirror_server", "vm", _rep("                sector: sector,\n",
                                                 "                sector: asset?.sector,\n")),
    ("estimate_scale", "calc", _rep("return calculateV1(holdings: holdings)", "return calculateV2(holdings: holdings)")),
    ("estimate_scale", "calc", _rep("guard version == DiversificationBreadth.scoringVersion else { return nil }", "")),
    ("estimate_scale", "vm", _rep("holdings: holdings, scoringVersion: lastLiveScoringVersion", "holdings: holdings")),
    ("estimate_scale", "vm", _rep("                lastLiveScoringVersion = score.scoringVersion ?? 1\n", "")),
    ("snapshot_drops_older_scale", "snapshot",
     _rep("if version < DiversificationBreadth.scoringVersion {", "if version != DiversificationBreadth.scoringVersion {")),
    ("snapshot_drops_older_scale", "snapshot",
     _rep("if version < DiversificationBreadth.scoringVersion {", "if version < 0 {")),
    ("snapshot_drops_older_scale", "snapshot", _rep("kept.scoringVersion ?? 1", "kept.scoringVersion ?? 2")),
    ("snapshot_drops_older_scale", "snapshot",
     _rep("return keptInsights(dto?.toDiversificationScore(), liveVersion: liveVersion)",
          "return .known(dto?.toDiversificationScore())")),
    ("snapshot_never_keeps_ask", "snapshot", _rep("kept.askCayAI = nil", "")),
    ("snapshot_never_keeps_ask", "snapshot",
     _rep("        kept.askCayAI = nil\n",
          "        if kept.askCayAI == true { return .known(score) }\n        kept.askCayAI = nil\n")),
    ("snapshot_never_keeps_ask", "snapshot",
     _rep("        kept.askCayAI = nil\n",
          "        if kept.askCayAI == true { return .known(kept) }\n        kept.askCayAI = nil\n")),
    ("snapshot_never_keeps_ask", "snapshot", _rep('["ask_cay_ai"]', '["askCayAI"]')),
    ("snapshot_never_keeps_ask", "snapshot", _rep("fields.removeValue(forKey: key)", "_ = key")),
    ("snapshot_never_keeps_ask", "snapshot", _rep("bodyWithoutLiveOnlyKeys(body) else", "Optional(body) else")),
    ("snapshot_never_keeps_ask", "vm", _rep("insightsBody = kept.body", "insightsBody = body")),
    ("snapshot_never_keeps_ask", "vm",
     _rep("TrackingSnapshot.keptInsightsPart(body: body, score: score,\n"
          "                                                                liveVersion: lastLiveScoringVersion)",
          "Optional((body: body, insights: .known(score)))")),
    # Review b2 #11: the last LIVE scale is stored and governs the keep rule and the estimate.
    ("live_scale_persisted", "vm",
     _rep("                TrackingScoringScale.recordLiveVersion(lastLiveScoringVersion)\n", "")),
    ("live_scale_persisted", "vm",
     lambda src: _rep("            guard portfolioId == portfolioStore.activePortfolioId else { return false }\n"
                      "            portfolioInsights = score\n",
                      "            TrackingScoringScale.recordLiveVersion(lastLiveScoringVersion)\n"
                      "            guard portfolioId == portfolioStore.activePortfolioId else { return false }\n"
                      "            portfolioInsights = score\n")(
         _rep("                TrackingScoringScale.recordLiveVersion(lastLiveScoringVersion)\n", "")(src))),
    ("live_scale_persisted", "vm",
     _rep("TrackingScoringScale.storedLiveVersion()\n        ?? DiversificationBreadth.scoringVersion",
          "DiversificationBreadth.scoringVersion")),
    ("live_scale_persisted", "vm",
     _rep("liveVersion: lastLiveScoringVersion) {", "liveVersion: nil) {")),
    ("live_scale_persisted", "snapshot",
     _rep("if let liveVersion, version != liveVersion {", "if let liveVersion, version < liveVersion {")),
    ("live_scale_persisted", "snapshot",
     _rep("let liveVersion: Int? = TrackingScoringScale.storedLiveVersion()", "let liveVersion: Int? = nil")),
    ("live_scale_persisted", "snapshot",
     _rep("guard let version = raw as? Int, version >= 1, version <= maxPlausibleVersion else {",
          "guard let version = raw as? Int else {")),
    ("live_scale_persisted", "snapshot",
     _rep("    static func clearForEndedSession(defaults: UserDefaults = .standard) {\n"
          "        defaults.removeObject(forKey: defaultsKey)\n",
          "    static func clearForEndedSession(defaults: UserDefaults = .standard) {\n"
          "        _ = defaults\n")),
    ("live_scale_persisted", "snapshot",
     _rep("            return keptInsights(dto?.toDiversificationScore(), liveVersion: liveVersion)\n",
          "            TrackingScoringScale.recordLiveVersion(dto?.toDiversificationScore()?.scoringVersion ?? 1)\n"
          "            return keptInsights(dto?.toDiversificationScore(), liveVersion: liveVersion)\n")),
    ("live_scale_persisted", "snapshot",
     _rep("        guard version >= 1, version <= maxPlausibleVersion else {\n",
          "        guard version >= 1 else {\n")),
    ("dto_lenient", "models",
     _rep("scoringVersion = Self.lenient(c, Int.self, .scoringVersion)",
          "scoringVersion = try c.decode(Int.self, forKey: .scoringVersion)")),
    ("dto_lenient", "models", _rep('case askCayAI = "ask_cay_ai"', 'case askCayAI = "ask_cayai"')),
    ("dto_lenient", "models", _rep("askCayAI: askCayAI\n", "askCayAI: nil\n")),
    ("dto_lenient", "models",
     _rep('status = lenientLookThroughField(c, String.self, .status) ?? ""',
          "status = try c.decode(String.self, forKey: .status)")),
    ("dto_lenient", "models",
     _rep("lowerBound = lenientLookThroughField(c, Bool.self, .lowerBound) ?? true",
          "lowerBound = lenientLookThroughField(c, Bool.self, .lowerBound) ?? false")),
    ("dto_lenient", "models", _rep('case asOf = "as_of"', 'case asOf = "asof"')),
    ("enums_fall_back", "models",
     _rep('case "partial": self = .partial\n            default: self = .other(wire)',
          'case "partial": self = .partial\n            default: self = .complete')),
    ("enums_fall_back", "models", _rep('case "no_breakdown": self = .noBreakdown\n', "")),
    ("ask_accessor", "vm", _rep("score.askCayAI == true", "score.askCayAI != false")),
    ("ask_accessor", "vm", _rep("let score = portfolioInsights, !score.isOfflineEstimate,\n",
                                "let score = portfolioInsights,\n")),
    ("ask_accessor", "vm", _rep("              groupId == portfolioStore.activePortfolioId,\n", "")),
    ("ask_accessor", "vm", _rep("guard !portfolioInsightsIsGated, portfolioInsightsPhase == .known,\n",
                                "guard portfolioInsightsPhase == .known,\n")),
    ("constants_parity", "calc", _rep('static let positionLabel = "Holdings Spread"', 'static let positionLabel = "Position Balance"')),
    ("constants_parity", "calc", _rep("static let targetEffectiveSectors: Double = 6.0", "static let targetEffectiveSectors: Double = 5.0")),
    ("constants_parity", "calc", _rep('"Materials": "Basic Materials",', '"Materials": "Materials",')),
    ("constants_parity", "calc", _rep('(floor: 55, text: "Moderately diversified")', '(floor: 50, text: "Moderately diversified")')),
    ("constants_parity", "calc", _rep('"other", "funds", "smaller sectors",', '"funds", "smaller sectors",')),
]


@pytest.mark.parametrize("guard,key,mutate", MUTATIONS,
                         ids=[f"{g}-{i}" for i, (g, _, _) in enumerate(MUTATIONS)])
def test_each_guard_fails_on_its_mutation(guard, key, mutate):
    raw = {k: p.read_text(encoding="utf-8") for k, p in _FILES.items()}
    raw[key] = mutate(raw[key])
    mutated = {k: _strip_comments(v) for k, v in raw.items()}
    with pytest.raises(AssertionError):
        GUARDS[guard](mutated)


def test_every_guard_has_a_mutation():
    assert {g for g, _, _ in MUTATIONS} == set(GUARDS)


def test_the_stripper_drops_comments_and_keeps_literals():
    raw = _FILES["calc"].read_text(encoding="utf-8")
    assert "Bucketing mirrors the backend too" in raw
    code = _strip_comments(raw)
    assert "Bucketing mirrors the backend too" not in code
    assert '"Holdings Spread"' in code and '"n/a"' in code
    assert _strip_comments('let a = "x // y" // gone\n') == 'let a = "x // y" \n'
