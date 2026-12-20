//
//  LessonCard.swift
//  ios
//
//  Molecule: Card showing individual lesson with title, description, duration, and status
//

import SwiftUI

struct LessonCard: View {
    let lesson: Lesson
    var onTap: (() -> Void)?

    var body: some View {
        Button(action: {
            onTap?()
        }) {
            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                // The badge has its own line: beside the title it left so little width that
                // "Bitcoin: Digital Gold?" lost its last word and "Tokenomics" broke in two.
                if lesson.category == .crypto {
                    LessonCategoryBadge(category: lesson.category)
                }

                Text(lesson.title)
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textPrimary)
                    .lineLimit(3)
                    .multilineTextAlignment(.leading)

                // Description, in full: it is shown nowhere else on this screen, and the card's height
                // is only a floor, so the row grows with it.
                Text(lesson.description)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
                    .multilineTextAlignment(.leading)

                Spacer(minLength: AppSpacing.sm)

                // Footer: duration on the left, status pinned to the trailing edge
                // (completed check sits at the far right; "Up Next" pill shifts right too).
                HStack {
                    LessonDurationLabel(durationMinutes: lesson.durationMinutes)

                    Spacer(minLength: AppSpacing.sm)

                    LessonStatusBadge(status: lesson.status)
                }
            }
            .padding(AppSpacing.md)
            // Height is a FLOOR, not a fixed size. See the header of RelatedTickerCard.swift
            // for the full rationale: a `.frame(height:)` centres an oversized child, so text
            // that outgrows the box bleeds off the top AND bottom edges. `maxHeight: .infinity`
            // lets the card take the height the parent HStack resolves, which keeps interior
            // Spacers working (so nothing moves at the default content size) and keeps every
            // card in the row the same height. Parent uses `HStack(alignment: .top)` to match.
            // The width comes FIRST, on its own: a horizontal ScrollView proposes no width, and with
            // min/max only the height was measured with every text on one line, then cut to fit it.
            .frame(width: 160)
            .frame(minHeight: 150, maxHeight: .infinity, alignment: .topLeading)
            .cardSurface(cornerRadius: AppCornerRadius.large)
        }
        .buttonStyle(PlainButtonStyle())
    }
}

#Preview {
    ScrollView(.horizontal, showsIndicators: false) {
        HStack(spacing: AppSpacing.md) {
            LessonCard(lesson: Lesson(
                title: "Compound Interest",
                description: "See how earning returns on your returns makes savings snowball over time.",
                durationMinutes: 3,
                status: .completed
            ))

            LessonCard(lesson: Lesson(
                title: "Stock vs. Business",
                description: "Learn to think like an owner, not a trader. The fundamental shift.",
                durationMinutes: 4,
                status: .upNext
            ))

            LessonCard(lesson: Lesson(
                title: "Bitcoin: Digital Gold?",
                description: "Understanding the \"Store of Value\" thesis.",
                durationMinutes: 4,
                status: .notStarted,
                category: .crypto
            ))
        }
        .padding()
    }
    .background(AppColors.background)
}
