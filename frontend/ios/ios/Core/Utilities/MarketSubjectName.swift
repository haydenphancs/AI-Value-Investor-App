//
//  MarketSubjectName.swift
//  ios
//
//  What a Cay AI question calls an index or a commodity.
//
//  The detail screens' question chips are templates ("What does {symbol} actually
//  measure?") that `ChatStartersStore.detailStarters` fills in. On an index or a commodity
//  screen the route symbol is a data code ("^GSPC", "GCUSD"), and filling THAT in put the
//  code into the user's own question bubble and the chat's history title: "What does
//  ^GSPC actually measure?" (2026-12-22). The question now names the subject ("the S&P
//  500", "gold"). A symbol these maps do not know gets a generic subject ("this index",
//  "this commodity"), never the code. The chat is still grounded on the code itself
//  (`stockId` / `referenceId`), so the answer knows exactly which market it is about.
//
//  The names mirror the backend's own maps: `_TRACKED_INDEX` in chat_context_resolver.py
//  and `_COMMODITY_SUBJECTS` in news_cache_service.py. tests/test_ios_market_subject_name.py
//  pins both; tests/test_ios_market_subject_name_exec.py runs this file.
//
//  Foundation only: the exec test pipes this file into the Swift interpreter.
//

import Foundation

enum MarketSubjectName {
    /// The plain name of a tracked index: "^GSPC" → "S&P 500". nil for any other symbol.
    static func index(_ symbol: String) -> String? {
        switch symbol.trimmingCharacters(in: .whitespacesAndNewlines).uppercased() {
        case "^GSPC": return "S&P 500"
        case "^IXIC": return "Nasdaq Composite"
        case "^DJI": return "Dow Jones Industrial Average"
        default: return nil
        }
    }

    /// The plain name of a commodity, from its pair ("GCUSD") or its root ("GC"): "gold".
    /// nil for anything else.
    ///
    /// Strips only a TRAILING "USD", like `CryptoSymbol.bare`: a global replace would turn
    /// a code holding "USD" anywhere else into a different root. The `count > 3` guard
    /// keeps the bare "USD" itself intact (it then matches nothing).
    static func commodity(_ symbol: String) -> String? {
        let code = symbol.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        let root = code.count > 3 && code.hasSuffix("USD") ? String(code.dropLast(3)) : code
        switch root {
        case "GC": return "gold"
        case "SI": return "silver"
        case "CL": return "crude oil"
        case "NG": return "natural gas"
        case "PL": return "platinum"
        case "PA": return "palladium"
        case "HG": return "copper"
        default: return nil
        }
    }

    /// What an index screen's questions call the index: "the S&P 500", "the Nasdaq Composite",
    /// "the Dow Jones"; else "this index". Every index template puts the subject mid-sentence,
    /// so the lowercase "the" reads right (pinned by the test).
    ///
    /// The Dow is "the Dow Jones", the way people say it: its full name made 7 of its 20
    /// chips wider than the whole chip row on a 6.1-inch phone, cut off mid-word at the edge.
    static func indexQuestionSubject(_ symbol: String) -> String {
        switch index(symbol) {
        case "Dow Jones Industrial Average"?: return "the Dow Jones"
        case let name?: return "the \(name)"
        case nil: return "this index"
        }
    }

    /// What a commodity screen's questions call the commodity: "gold", else "this commodity".
    static func commodityQuestionSubject(_ symbol: String) -> String {
        commodity(symbol) ?? "this commodity"
    }
}
