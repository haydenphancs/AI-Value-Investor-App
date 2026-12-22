//
//  ReasoningMarkup.swift
//  ios
//
//  The step title the working thinking card shows.
//
//  The model titles each reasoning step "**Investigating the filing**". Since 2026-12-21 the
//  card draws ONLY the latest complete title, on one line, and never the reasoning under it
//  (owner: "i don't think we need to show out details the reason, only show out the title is
//  good"). The server sends titles only too (`chat_thought_titles.py`), so an older build that
//  still renders the whole text shows titles and nothing else. Nothing else is parsed on
//  purpose: full Markdown would turn a model-written `[label](url)` into a tappable link.
//
//  Foundation-only: `backend/tests/test_ios_reasoning_markup.py` pipes this file into
//  `xcrun swift -` and runs it.
//

import Foundation

nonisolated enum ReasoningMarkup {
    private static let marker = "**"

    /// The latest COMPLETE step title in streamed reasoning — the one line the working thinking
    /// card shows (owner 2026-12-21: titles only, one at a time, at a fixed height).
    ///
    /// A title is a WHOLE line `**…**` with something non-blank inside. Not a title: a line still
    /// streaming in (`**Reviewing rec`), a bold word inside a sentence, a pair spanning a line
    /// break, an empty pair, a line with a second marker inside. The text under a title is never
    /// returned. nil when no complete title has arrived (the card then says "Thinking…").
    static func latestTitle(_ text: String?) -> String? {
        guard let text, !text.isEmpty else { return nil }
        var latest: String?
        for raw in text.split(whereSeparator: \.isNewline) {
            let line = raw.trimmingCharacters(in: .whitespaces)
            guard line.count > 2 * marker.count, line.hasPrefix(marker), line.hasSuffix(marker) else {
                continue
            }
            let inner = line.dropFirst(marker.count).dropLast(marker.count)
                .trimmingCharacters(in: .whitespaces)
            guard !inner.isEmpty, !inner.contains(marker) else { continue }
            latest = inner
        }
        return latest
    }
}
