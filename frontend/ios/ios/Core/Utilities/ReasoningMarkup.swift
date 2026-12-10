//
//  ReasoningMarkup.swift
//  ios
//
//  The thinking card's reasoning text, as displayed.
//
//  The model titles each reasoning step "**Investigating the filing**". Shown through a plain
//  `Text(String)` those markers read as raw asterisks, which nobody saw while the chat stream
//  only rendered at the end (SSEFrameParser.swift); once the card streamed live, every step
//  title showed them. This renders a CLOSED, single-line `**…**` span bold and drops its
//  markers. Nothing else is parsed on purpose: full Markdown would turn a model-written
//  `[label](url)` into a tappable link inside the card.
//
//  Foundation-only: `backend/tests/test_ios_reasoning_markup.py` pipes this file into
//  `xcrun swift -` and runs it.
//

import Foundation

nonisolated enum ReasoningMarkup {
    private static let marker = "**"

    /// `text` with each `**title**` span bold (`.stronglyEmphasized`, which SwiftUI `Text`
    /// draws in the bold face of its font) and its markers removed. An unclosed marker (a title
    /// still streaming in), an empty pair, or a pair spanning a line break stays literal.
    static func attributed(_ text: String) -> AttributedString {
        var result = AttributedString()
        var rest = text[...]
        while let open = rest.range(of: marker) {
            let afterOpen = rest[open.upperBound...]
            guard let close = afterOpen.range(of: marker) else { break }
            let inner = afterOpen[..<close.lowerBound]
            if inner.isEmpty || inner.contains(where: \.isNewline) {
                // Not a title: keep the opening marker and look again right after it.
                result += AttributedString(String(rest[..<open.upperBound]))
                rest = afterOpen
                continue
            }
            result += AttributedString(String(rest[..<open.lowerBound]))
            var title = AttributedString(String(inner))
            title.inlinePresentationIntent = .stronglyEmphasized
            result += title
            rest = afterOpen[close.upperBound...]
        }
        result += AttributedString(String(rest))
        return result
    }
}
