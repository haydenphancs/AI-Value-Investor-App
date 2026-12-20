//
//  LessonTitleCard.swift
//  ios
//
//  Molecule: Title card for lesson story - displays main title and highlighted subtitle
//  Supports AI voice reading with word-by-word highlighting
//

import SwiftUI

struct LessonTitleCard: View {
    let title: String
    let subtitleSegments: [HighlightedTextSegment]
    let currentWordRange: NSRange
    let isReading: Bool
    var imageName: String? = nil

    // Computed full subtitle text for reading
    var subtitleText: String {
        subtitleSegments.map { $0.text }.joined()
    }

    /// The card cannot scroll (the prev/next strips and the swipe own its gestures), and the
    /// artwork's fixed height used to leave the narrated sentence one truncated line on a small
    /// phone. So the ARTWORK gives way: the first layout whose full text fits is drawn, down to no
    /// artwork at all, and only the last one may shrink its text.
    var body: some View {
        ViewThatFits(in: .vertical) {
            card(imageHeight: 180)
            card(imageHeight: 150)
            card(imageHeight: 120)
            card(imageHeight: 96)
            card(imageHeight: 72)
            card(imageHeight: nil)
            card(imageHeight: nil, topSpace: 0, font: LessonReadingFont.standard)
            card(imageHeight: nil, topSpace: 0, font: LessonReadingFont.standard, keepsFullText: false)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func card(
        imageHeight: CGFloat?,
        topSpace: CGFloat = 40,
        font: Font = LessonReadingFont.scaled,
        keepsFullText: Bool = true
    ) -> some View {
        VStack(spacing: AppSpacing.xl) {
            Spacer()
                .frame(height: topSpace)

            // Optional hero-image slot (first card of the lesson)
            if let imageHeight, let imageName, !imageName.isEmpty {
                LessonImageSlot(imageName: imageName, height: imageHeight)
            }

            // Main title
            Text(title)
                .font(AppTypography.titleHero)
                .foregroundColor(AppColors.textPrimary)
                .multilineTextAlignment(.center)
                .lineSpacing(4)
                .minimumScaleFactor(keepsFullText ? 1 : 0.6)
                .fixedSize(horizontal: false, vertical: keepsFullText)
                .padding(.horizontal, AppSpacing.xl)
                .layoutPriority(1)

            // Subtitle with reading highlight
            ReadingHighlightSegmentedText(
                segments: subtitleSegments,
                currentWordRange: currentWordRange,
                isReading: isReading,
                font: font
            )
            .multilineTextAlignment(.center)
            .minimumScaleFactor(keepsFullText ? 1 : 0.6)
            .fixedSize(horizontal: false, vertical: keepsFullText)
            .padding(.horizontal, AppSpacing.xxl)
            .layoutPriority(1)

            Spacer()
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        LessonTitleCard(
            title: "Buying Dollar Bills for 50 Cents",
            subtitleSegments: [
                HighlightedTextSegment("Why", highlighted: true),
                HighlightedTextSegment(" Warren Buffett never pays retail price.")
            ],
            currentWordRange: NSRange(location: 4, length: 6), // "Warren"
            isReading: true
        )
    }
}
