//
//  TypedSearch.swift
//  ios
//
//  A typed search compared with what this device holds: the chat history and the Reports list.
//

import Foundation

enum TypedSearch {
    /// One spelling for both sides of the search. The iOS keyboard types a curly apostrophe
    /// where our chip questions, and so the chats named after them, carry a straight one.
    /// No locale: Turkish case rules would stop "info" matching "Info".
    static func key(_ text: String) -> String {
        text.replacingOccurrences(of: "\u{2018}", with: "'")
            .replacingOccurrences(of: "\u{2019}", with: "'")
            .replacingOccurrences(of: "\u{201C}", with: "\"")
            .replacingOccurrences(of: "\u{201D}", with: "\"")
            .folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
    }

    /// The letters and digits alone, without "and": people type "coca cola", "mcdonalds",
    /// "jp morgan" and "johnson and johnson".
    static func lettersAndDigits(_ key: String) -> String {
        key.split { !$0.isLetter && !$0.isNumber }.filter { $0 != "and" }.joined()
    }

    /// Whether the text names this company or ticker without spelling it that way: "coca cola",
    /// "mcdonalds", "BRK.B", "sp500". `query` is already a `key`.
    static func names(_ query: String, ticker: String?, company: String?) -> Bool {
        let typed = lettersAndDigits(query)
        // From five letters on: with the spaces gone, "ko" is also in "Bank of America".
        if typed.count >= 5, let company, lettersAndDigits(key(company)).contains(typed) { return true }
        // From three on: "p&g" is not PGR.
        guard typed.count >= 3, let ticker else { return false }
        return lettersAndDigits(key(ticker)).hasPrefix(typed)
    }
}
