//
//  MarkdownText.swift
//  ios
//
//  Atom: lightweight Markdown renderer for Cay AI chat messages.
//
//  The backend writes "clean markdown" (## headers, **bold**, - bullets, 1.
//  lists, and a table when asked for one). This atom splits the text into block elements and renders inline
//  spans (**bold** / *italic* / `code`) via AttributedString(markdown:) — no
//  SPM dependency. Every inline parse is wrapped in `try?` with a plain-text
//  fallback, because streamed text arrives in PARTIAL fragments (an unclosed
//  `**` mid-token would otherwise throw and blank the row).
//

import SwiftUI

struct MarkdownText: View {
    let text: String

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            ForEach(Array(Self.blocks(from: text).enumerated()), id: \.offset) { _, block in
                block.view
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - Block model

    fileprivate enum Block {
        case heading(String, level: Int)
        case bullet(String, depth: Int)
        case numbered(String, marker: String, depth: Int)
        case paragraph(String)
        case table(MarkdownTable)
        case rule

        @ViewBuilder var view: some View {
            switch self {
            case .heading(let s, let level):
                MarkdownInline(raw: s)
                    .font(level <= 1 ? AppTypography.heading : AppTypography.headingSmall)
                    .foregroundColor(AppColors.textPrimary)
                    .padding(.top, AppSpacing.xxs)

            case .bullet(let s, let depth):
                HStack(alignment: .top, spacing: AppSpacing.sm) {
                    Text("•")
                        .font(AppTypography.bodyEmphasis)
                        .foregroundColor(AppColors.primaryBlue)
                    MarkdownInline(raw: s)
                        .font(AppTypography.body)
                        .foregroundColor(AppColors.textPrimary)
                }
                .padding(.leading, CGFloat(depth) * AppSpacing.lg)

            case .numbered(let s, let marker, let depth):
                HStack(alignment: .top, spacing: AppSpacing.sm) {
                    Text(marker)
                        .font(AppTypography.bodyEmphasis)
                        .foregroundColor(AppColors.primaryBlue)
                    MarkdownInline(raw: s)
                        .font(AppTypography.body)
                        .foregroundColor(AppColors.textPrimary)
                }
                .padding(.leading, CGFloat(depth) * AppSpacing.lg)

            case .paragraph(let s):
                MarkdownInline(raw: s)
                    .font(AppTypography.body)
                    .foregroundColor(AppColors.textPrimary)

            case .table(let table):
                MarkdownTableView(table: table)

            case .rule:
                Divider().overlay(AppColors.divider)
            }
        }
    }

    // MARK: - Block parsing

    fileprivate static func blocks(from text: String) -> [Block] {
        var out: [Block] = []
        let rawLines = text
            .replacingOccurrences(of: "\r\n", with: "\n")
            .components(separatedBy: "\n")
        let lines = rawLines.map { $0.trimmingCharacters(in: .whitespaces) }
        /// The indents of the list items still open above this line, outermost first.
        var listIndents: [Int] = []
        var i = 0
        while i < lines.count {
            let line = lines[i]
            if line.isEmpty { i += 1; continue }
            if let (table, end) = parseTable(at: i, in: lines) {
                out.append(.table(table))
                listIndents = []
                i = end
                continue
            }
            let indent = leadingIndent(rawLines[i])
            i += 1
            if isRule(line) {
                out.append(.rule)
                listIndents = []
            } else if isSeparatorRow(line) {
                continue   // a table's dashes with no header above them say nothing
            } else if let level = headingLevel(line) {
                out.append(.heading(stripHeadingMarks(line), level: level))
                listIndents = []
            } else if line.hasPrefix("- ") || line.hasPrefix("* ") {
                let item = String(line.dropFirst(2)).trimmingCharacters(in: .whitespaces)
                out.append(.bullet(item, depth: listDepth(indent, &listIndents)))
            } else if let (marker, rest) = numberedItem(line) {
                out.append(.numbered(rest, marker: marker, depth: listDepth(indent, &listIndents)))
            } else {
                out.append(.paragraph(pipeRowText(line) ?? line))
                if indent == 0 { listIndents = [] }
            }
        }
        // A rule with nothing under it separates nothing — and mid-stream it may be the start
        // of something else.
        if case .rule? = out.last { out.removeLast() }
        return out
    }

    /// Three or more of one of `-` `*` `_` and nothing else ("---", "* * *").
    private static func isRule(_ line: String) -> Bool {
        let marks = line.filter { $0 != " " }
        guard marks.count >= 3, let first = marks.first, "-*_".contains(first) else { return false }
        return marks.allSatisfy { $0 == first }
    }

    private static func leadingIndent(_ rawLine: String) -> Int {
        var width = 0
        for c in rawLine {
            if c == " " { width += 1 } else if c == "\t" { width += 4 } else { break }
        }
        return width
    }

    /// How deep a list item sits, from its indent against the open items above it: models indent
    /// by 2, 3 or 4 spaces, so the width alone does not say. Capped for a phone's width.
    private static func listDepth(_ indent: Int, _ open: inout [Int]) -> Int {
        while let last = open.last, indent < last { open.removeLast() }
        if let last = open.last {
            if indent >= last + 2 { open.append(indent) }
        } else {
            open.append(indent)
        }
        return min(open.count - 1, 3)
    }

    // MARK: - Tables

    /// The table starting at `start`, and the index of the first line after it. A table is a
    /// header row with a dashes row under it; until that second row streams in, the header shows
    /// as text. Every later row grows the table in place.
    private static func parseTable(at start: Int, in lines: [String]) -> (MarkdownTable, Int)? {
        guard start + 1 < lines.count, lines[start].contains("|"),
              !isSeparatorRow(lines[start]), isSeparatorRow(lines[start + 1]) else { return nil }
        let header = cells(of: lines[start])
        guard !header.isEmpty else { return nil }
        var rows: [[String]] = []
        var i = start + 2
        while i < lines.count, lines[i].contains("|") {
            let row = cells(of: lines[i])
            if !row.isEmpty { rows.append(row) }
            i += 1
        }
        return (MarkdownTable(header: header, rows: rows), i)
    }

    /// "|---|:--:|", whole or still arriving.
    private static func isSeparatorRow(_ line: String) -> Bool {
        guard line.contains("|"), line.contains("-") else { return false }
        let parts = cells(of: line)
        return !parts.isEmpty && parts.allSatisfy { part in
            !part.isEmpty && part.allSatisfy { $0 == "-" || $0 == ":" }
        }
    }

    /// A row's cells, trimmed. The outer pipes are optional, and `\|` is a pipe inside a cell.
    private static func cells(of line: String) -> [String] {
        var parts: [String] = []
        var current = ""
        var escaped = false
        for c in line {
            if escaped {
                current += c == "|" ? "|" : "\\" + String(c)
                escaped = false
            } else if c == "\\" {
                escaped = true
            } else if c == "|" {
                parts.append(current)
                current = ""
            } else {
                current.append(c)
            }
        }
        if escaped { current += "\\" }
        parts.append(current)
        parts = parts.map { $0.trimmingCharacters(in: .whitespaces) }
        if line.hasPrefix("|") { parts.removeFirst() }
        if line.hasSuffix("|"), parts.last == "" { parts.removeLast() }
        return parts
    }

    /// A finished "| a | b |" row outside a table, as "a · b". nil for anything else, so a row
    /// still arriving and an absolute value ("|x| > 2") keep their own text.
    private static func pipeRowText(_ line: String) -> String? {
        guard line.hasPrefix("| "), line.hasSuffix(" |") else { return nil }
        let filled = cells(of: line).filter { !$0.isEmpty }
        return filled.count >= 2 ? filled.joined(separator: " · ") : nil
    }

    private static func headingLevel(_ line: String) -> Int? {
        if line.hasPrefix("#### ") { return 4 }
        if line.hasPrefix("### ") { return 3 }
        if line.hasPrefix("## ") { return 2 }
        if line.hasPrefix("# ") { return 1 }
        return nil
    }

    private static func stripHeadingMarks(_ line: String) -> String {
        var s = Substring(line)
        while s.first == "#" { s = s.dropFirst() }
        return String(s).trimmingCharacters(in: .whitespaces)
    }

    /// Matches "1. text" or "12) text"; returns ("1.", "text"). nil otherwise.
    private static func numberedItem(_ line: String) -> (marker: String, rest: String)? {
        var digits = ""
        var i = line.startIndex
        while i < line.endIndex, line[i].isNumber {
            digits.append(line[i])
            i = line.index(after: i)
        }
        guard !digits.isEmpty, i < line.endIndex else { return nil }
        let sep = line[i]
        guard sep == "." || sep == ")" else { return nil }
        let afterSep = line.index(after: i)
        guard afterSep < line.endIndex, line[afterSep] == " " else { return nil }
        let rest = String(line[line.index(after: afterSep)...]).trimmingCharacters(in: .whitespaces)
        return ("\(digits).", rest)
    }
}

// MARK: - Table

fileprivate struct MarkdownTable {
    let header: [String]
    let rows: [[String]]

    var columnCount: Int { max(header.count, rows.map(\.count).max() ?? 0) }

    /// Rows come from a model, and one at a time: a short one has blank cells, never a crash.
    static func cell(_ row: [String], _ column: Int) -> String {
        row.indices.contains(column) ? row[column] : ""
    }
}

/// Up to three columns as a grid; more (or a very large text size) as one block per row, its
/// values named by their column, because four columns of text do not fit a phone.
private struct MarkdownTableView: View {
    let table: MarkdownTable
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    private static let maxGridColumns = 3

    var body: some View {
        if table.columnCount <= Self.maxGridColumns && !dynamicTypeSize.isAccessibilitySize {
            grid
        } else {
            rowBlocks
        }
    }

    private var grid: some View {
        Grid(alignment: .topLeading, horizontalSpacing: AppSpacing.md, verticalSpacing: AppSpacing.sm) {
            GridRow {
                ForEach(0..<table.columnCount, id: \.self) { column in
                    headerText(column)
                }
            }
            ForEach(0..<table.rows.count, id: \.self) { index in
                Divider().overlay(AppColors.divider)
                GridRow {
                    ForEach(0..<table.columnCount, id: \.self) { column in
                        valueText(table.rows[index], column)
                    }
                }
            }
        }
    }

    private var rowBlocks: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            if table.rows.isEmpty {
                MarkdownInline(raw: table.header.joined(separator: " · "))
                    .font(AppTypography.labelSmallEmphasis)
                    .foregroundColor(AppColors.textSecondary)
            }
            ForEach(0..<table.rows.count, id: \.self) { index in
                rowBlock(table.rows[index])
            }
        }
    }

    private func rowBlock(_ row: [String]) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.xxs) {
            MarkdownInline(raw: MarkdownTable.cell(row, 0))
                .font(AppTypography.bodyEmphasis)
                .foregroundColor(AppColors.textPrimary)
            ForEach(1..<max(1, table.columnCount), id: \.self) { column in
                if !MarkdownTable.cell(row, column).isEmpty {
                    HStack(alignment: .firstTextBaseline, spacing: AppSpacing.md) {
                        headerText(column)
                        valueText(row, column)
                    }
                }
            }
        }
    }

    private func headerText(_ column: Int) -> some View {
        MarkdownInline(raw: MarkdownTable.cell(table.header, column))
            .font(AppTypography.labelSmallEmphasis)
            .foregroundColor(AppColors.textSecondary)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func valueText(_ row: [String], _ column: Int) -> some View {
        MarkdownInline(raw: MarkdownTable.cell(row, column))
            .font(AppTypography.bodySmall)
            .foregroundColor(AppColors.textPrimary)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

// MARK: - Inline renderer (tolerant of malformed streamed fragments)

private struct MarkdownInline: View {
    let raw: String

    var body: some View {
        Text(attributed)
            .fixedSize(horizontal: false, vertical: true)
    }

    /// Parse inline markdown; on ANY failure fall back to the raw string so a
    /// half-streamed fragment (e.g. an unclosed `**`) never crashes/blanks the row.
    private var attributed: AttributedString {
        var parsed = (try? AttributedString(
            markdown: Self.escapingLiteralMarks(raw),
            options: AttributedString.MarkdownParsingOptions(
                interpretedSyntax: .inlineOnlyPreservingWhitespace
            )
        )) ?? AttributedString(raw)
        Self.stripLinks(&parsed)
        return parsed
    }

    /// Escape the two marks Markdown reads into ordinary figures: "5*3*2 = 30" lost its signs
    /// and showed "532 = 30", and "~$5~$6" struck the $5 out. Only a `*` between two digits and
    /// a single `~`; never inside a `code` span, where the backslash itself would show.
    static func escapingLiteralMarks(_ raw: String) -> String {
        guard raw.contains("*") || raw.contains("~") else { return raw }
        let chars = Array(raw)
        var out = ""
        var i = 0
        while i < chars.count {
            let c = chars[i]
            if c == "\\", i + 1 < chars.count {
                out.append(c)
                out.append(chars[i + 1])
                i += 2
                continue
            }
            if c == "`", let end = codeSpanEnd(chars, from: i) {
                out.append(contentsOf: chars[i..<end])
                i = end
                continue
            }
            let previous: Character = i > 0 ? chars[i - 1] : " "
            let next: Character = i + 1 < chars.count ? chars[i + 1] : " "
            let isTimesSign = c == "*" && previous.isNumber && next.isNumber
            let isLoneTilde = c == "~" && previous != "~" && next != "~"
            if isTimesSign || isLoneTilde { out.append("\\") }
            out.append(c)
            i += 1
        }
        return out
    }

    /// The index just past the code span opening at `start`, or nil when it never closes (a
    /// half-streamed line), which makes its backticks ordinary text.
    private static func codeSpanEnd(_ chars: [Character], from start: Int) -> Int? {
        var open = start
        while open < chars.count, chars[open] == "`" { open += 1 }
        let length = open - start
        var i = open
        while i < chars.count {
            guard chars[i] == "`" else { i += 1; continue }
            let runStart = i
            while i < chars.count, chars[i] == "`" { i += 1 }
            if i - runStart == length { return i }
        }
        return nil
    }

    /// Drop every link attribute the parser produced, keeping the label as plain text.
    ///
    /// A `[label](target)` in a Cay AI bubble is MODEL OUTPUT — steered by a headline, a
    /// tool result, a cached brief or the user's own earlier turn — and `Text` rendered it
    /// as a tappable blue link that left the app for ANY scheme: a phishing page, a
    /// `tel:+1900…` dialer prompt, an `sms:…&body=…` pre-filled message. Cay AI cites through
    /// the `sources` pills, never inline, so the label stays and the tap target goes — no
    /// dead blue text either, which a discarded `OpenURLAction` would have left.
    static func stripLinks(_ text: inout AttributedString) {
        for run in text.runs where run.link != nil {
            text[run.range].link = nil
        }
    }
}

// MARK: - Preview

#Preview {
    ScrollView {
        VStack(alignment: .leading, spacing: 16) {
            MarkdownText(text: """
            ## Quality
            **Apple** scores high on durability with a *wide* moat.

            Key drivers:
            - Gross margin 46% (sector 38%)
            - ROIC 31%
            1. Ecosystem lock-in
            2. Services growth

            Watch the `net_margin` trend into next quarter.
            """)

            MarkdownText(text: """
            | Metric | AAPL | MSFT |
            |---|---|---|
            | P/E | 31 | **35** |
            | Net margin | 24% | 36% |
            ---
            - Services
              - App Store
            - 5*3*2 = 30
            """)

            // Malformed / partial streamed fragment must not crash.
            MarkdownText(text: "Apple's margins are **expanding into")
        }
        .padding()
    }
    .background(AppColors.background)
}
