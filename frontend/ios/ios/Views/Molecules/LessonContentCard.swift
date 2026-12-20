//
//  LessonContentCard.swift
//  ios
//
//  Molecule: Content card for lesson story - displays optional image and highlighted text content
//  Supports AI voice reading with word-by-word highlighting
//

import SwiftUI

struct LessonContentCard: View {
    let imageName: String?
    let contentSegments: [HighlightedTextSegment]
    let currentWordRange: NSRange
    let isReading: Bool

    // Computed full content text for reading
    var contentText: String {
        contentSegments.map { $0.text }.joined()
    }

    /// The words follow the text size set on the phone. The card cannot scroll (the prev/next strips
    /// and the swipe own its gestures), so the first size whose full text fits is drawn, and only
    /// the last one may shrink.
    var body: some View {
        ViewThatFits(in: .vertical) {
            card(font: LessonReadingFont.scaled)
            card(font: LessonReadingFont.standard)
            card(font: LessonReadingFont.standard, keepsFullText: false)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func card(font: Font, keepsFullText: Bool = true) -> some View {
        VStack(spacing: AppSpacing.xl) {
            Spacer(minLength: 0)

            // Optional image slot — content cards are text-focused, so only shown
            // when an image is explicitly provided for this card.
            if let imageName = imageName, !imageName.isEmpty {
                LessonImageSlot(imageName: imageName)
            }

            // Content text with reading highlight
            ReadingHighlightSegmentedText(
                segments: contentSegments,
                currentWordRange: currentWordRange,
                isReading: isReading,
                font: font
            )
            .multilineTextAlignment(.leading)
            .minimumScaleFactor(keepsFullText ? 1 : 0.6)
            .fixedSize(horizontal: false, vertical: keepsFullText)
            .padding(.horizontal, AppSpacing.xxl)

            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

/// The font of a lesson's narrated words, the one text this screen is for. It stayed at 20pt whatever
/// text size the phone was set to, while the headline above it grew.
enum LessonReadingFont {
    static var scaled: Font {
        .system(size: AppTypography.scaledSize(20, .body, maxScale: AppTypography.readingCap), weight: .regular)
    }
    static let standard = Font.system(size: 20, weight: .regular)
}

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        LessonContentCard(
            imageName: nil,
            contentSegments: [
                HighlightedTextSegment("Price is what the "),
                HighlightedTextSegment("market", highlighted: true),
                HighlightedTextSegment(" asks. Value is what the business is worth. The gap between them is where investing opportunities are found.")
            ],
            currentWordRange: NSRange(location: 18, length: 6), // "market"
            isReading: true
        )
    }
}
