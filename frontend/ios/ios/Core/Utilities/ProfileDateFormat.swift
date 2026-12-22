//
//  ProfileDateFormat.swift
//  ios
//
//  The ONE display style for a date row on an asset profile card: "MMM d, yyyy" ("Nov 9, 2020").
//
//  Before this, the same kind of row printed three styles depending on which backend wrote it:
//  a stock's IPO date raw ISO ("2020-11-09"), an ETF's inception "Jul 26, 2002" / "Jan 03, 2009",
//  an index's "January 22, 1993", a curated coin's "January 3, 2009" next to a non-curated coin's
//  raw CoinGecko "2009-01-03". It is formatted HERE, on the client, on purpose: the stock value
//  is also read raw by chat and company facts on the backend, and a client-side format also
//  covers cached payloads and older backends.
//
//  ⚠️ FOUNDATION ONLY — no `import SwiftUI`.
//  `backend/tests/test_ios_overview_deepcheck_2026_12_21_i1b_runtime.py` pipes this file into
//  `xcrun swift -` to execute it; a SwiftUI import makes it unrunnable there (the import rule is
//  also pinned, without running Swift, by `test_profile_date_format_keeps_its_contract` in
//  `test_ios_overview_deepcheck_2026_12_21_i1b.py`).
//

import Foundation

enum ProfileDateFormat {

    /// `raw` in the profile cards' date style, "MMM d, yyyy", or `raw` UNCHANGED when it is not a
    /// whole calendar date this recognises.
    ///
    /// Recognised:
    /// - ISO `yyyy-MM-dd`, alone or as the prefix of a date-time ("2020-11-09T00:00:00Z",
    ///   "2020-11-09 00:00:00");
    /// - a month-NAME date, full or abbreviated, day padded or not ("January 22, 1993",
    ///   "Jul 26, 2002", "Jan 03, 2009", "Sept. 5, 2000").
    ///
    /// Everything else passes through untouched: a placeholder ("N/A", "—", "Unknown"), a partial
    /// date ("November 2021", "2009") and an impossible one ("2021-02-30", "0000-00-00"). Showing
    /// the source's own text beats inventing a day it never gave.
    ///
    /// The date is read as WRITTEN — a calendar day, no clock: a date-time's time and offset are
    /// ignored, so "2009-01-03T23:00:00-05:00" stays Jan 3, the day the source named, and never
    /// moves with the device's time zone. That is the en_US_POSIX + UTC reading, done without a
    /// DateFormatter: the function is pure (its only statics are Sendable `[String]` tables), so
    /// it is safe off the main actor and allocates no formatter per row.
    ///
    /// Idempotent: its own output parses back to itself, so a caller that formats twice (a model
    /// accessor and a view) prints the same string.
    nonisolated static func display(_ raw: String) -> String {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let date = isoDate(text) ?? namedDate(text) else { return raw }
        return "\(monthAbbreviations[date.month - 1]) \(date.day), \(date.year)"
    }

    // MARK: - Tables

    /// en_US_POSIX `MMM` month names — the output, and one of the accepted inputs.
    nonisolated private static let monthAbbreviations: [String] = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ]

    nonisolated private static let monthNames: [String] = [
        "january", "february", "march", "april", "may", "june",
        "july", "august", "september", "october", "november", "december",
    ]

    // MARK: - Parsing

    /// `yyyy-MM-dd`, optionally followed by `T` / a space and anything (the clock part).
    nonisolated private static func isoDate(_ text: String) -> (year: Int, month: Int, day: Int)? {
        let chars = Array(text)
        guard chars.count >= 10, chars[4] == "-", chars[7] == "-" else { return nil }
        if chars.count > 10 {
            let next = chars[10]
            guard next == "T" || next == "t" || next == " " else { return nil }
        }
        guard let year = asciiNumber(chars[0..<4]),
              let month = asciiNumber(chars[5..<7]),
              let day = asciiNumber(chars[8..<10]) else { return nil }
        return validated(year: year, month: month, day: day)
    }

    /// `<Month> <d|dd>, <yyyy>` with a full or 3-letter month name (and "Sept"), any case, an
    /// optional trailing period on the month.
    nonisolated private static func namedDate(_ text: String) -> (year: Int, month: Int, day: Int)? {
        let halves = text.split(separator: ",", omittingEmptySubsequences: false)
        guard halves.count == 2 else { return nil }
        let yearChars = Array(halves[1].trimmingCharacters(in: .whitespaces))
        guard yearChars.count == 4, let year = asciiNumber(yearChars[...]) else { return nil }
        let words = halves[0].split(separator: " ", omittingEmptySubsequences: true)
        guard words.count == 2 else { return nil }
        let dayChars = Array(words[1])
        guard (1...2).contains(dayChars.count), let day = asciiNumber(dayChars[...]),
              let month = monthNumber(String(words[0])) else { return nil }
        return validated(year: year, month: month, day: day)
    }

    nonisolated private static func monthNumber(_ word: String) -> Int? {
        var name = word.lowercased()
        if name.hasSuffix(".") { name.removeLast() }
        if let index = monthNames.firstIndex(of: name) { return index + 1 }
        if name == "sept" { return 9 }
        if let index = monthAbbreviations.firstIndex(where: { $0.lowercased() == name }) {
            return index + 1
        }
        return nil
    }

    /// The value of a run of ASCII digits; nil for anything else (a sign, a space, an Arabic-Indic
    /// digit — `Int(_:)` alone would accept "+1").
    nonisolated private static func asciiNumber(_ chars: ArraySlice<Character>) -> Int? {
        guard !chars.isEmpty else { return nil }
        var value = 0
        for char in chars {
            guard char.isASCII, let digit = char.wholeNumberValue else { return nil }
            value = value * 10 + digit
        }
        return value
    }

    /// A real proleptic-Gregorian day, or nil: month 0, Feb 30 and year 0000 are not dates.
    nonisolated private static func validated(
        year: Int, month: Int, day: Int
    ) -> (year: Int, month: Int, day: Int)? {
        guard (1...9999).contains(year), (1...12).contains(month),
              (1...daysIn(month: month, year: year)).contains(day) else { return nil }
        return (year, month, day)
    }

    nonisolated private static func daysIn(month: Int, year: Int) -> Int {
        switch month {
        case 2:
            let leap = (year % 4 == 0 && year % 100 != 0) || year % 400 == 0
            return leap ? 29 : 28
        case 4, 6, 9, 11:
            return 30
        default:
            return 31
        }
    }
}
