//
//  InvestorJourneyLevelSection.swift
//  ios
//
//  Organism: Complete level section with header, progress bar, and horizontal lesson cards
//

import SwiftUI

struct InvestorJourneyLevelSection: View {
    let levelProgress: LevelProgress
    var onLessonTap: ((Lesson) -> Void)?

    /// Where the row should stand: the first lesson still to do. Nil for a finished level.
    private var nextTitle: String? {
        levelProgress.lessons.first { $0.status != .completed }?.title
    }

    /// Puts a card's left edge where the first card's is (the row's 16pt inset), not flush with
    /// the screen: the point is a fraction of both the 160pt card and the screen.
    private static let cardAnchor = UnitPoint(x: 0.07, y: 0.5)

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            // Level header
            LevelSectionHeader(
                level: levelProgress.level,
                completed: levelProgress.completedCount,
                total: levelProgress.totalCount
            )
            .padding(.horizontal, AppSpacing.lg)

            // Horizontal scrolling lesson cards. The row opens at the next lesson: with five of seven
            // done it used to show only finished ones, and the next one was two screens to the right.
            ScrollViewReader { proxy in
            ScrollView(.horizontal, showsIndicators: false) {
                // `alignment: .top` pairs with the card's `minHeight`/`maxHeight: .infinity` frame:
                // cards can now grow with the text, and a taller one must not vertically offset
                // its neighbours. Without it the HStack centres them and the row looks ragged.
                HStack(alignment: .top, spacing: AppSpacing.md) {
                    // By TITLE, the stable key: `Lesson.id` is a new UUID on every rebuild.
                    ForEach(levelProgress.lessons, id: \.title) { lesson in
                        LessonCard(lesson: lesson) {
                            onLessonTap?(lesson)
                        }
                    }
                }
                // The tallest card sets the height, and the others stretch to it.
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, AppSpacing.lg)
            }
            .onAppear {
                // On the next turn: the cards have no positions yet on this one.
                DispatchQueue.main.async { scrollToNext(proxy) }
            }
            // Progress can arrive after the first paint, and a finished lesson moves the target. An
            // ordinary rebuild keeps the title, so a row the learner scrolled by hand stays put.
            .onChange(of: nextTitle) { _, _ in
                withAnimation { scrollToNext(proxy) }
            }
            }

            // Level progress bar
            HStack {
                Spacer()
                
                LevelProgressBar(
                    progress: levelProgress.progress,
                    completed: levelProgress.completedCount,
                    total: levelProgress.totalCount,
                    color: levelProgress.level.color
                )
                .frame(maxWidth: 120)
            }
            .padding(.horizontal, AppSpacing.lg)
        }
    }

    private func scrollToNext(_ proxy: ScrollViewProxy) {
        guard let nextTitle, nextTitle != levelProgress.lessons.first?.title else { return }
        proxy.scrollTo(nextTitle, anchor: Self.cardAnchor)
    }
}

#Preview {
    ScrollView {
        VStack(spacing: AppSpacing.xxl) {
            InvestorJourneyLevelSection(
                levelProgress: InvestorJourneyData.sampleData.levels[0]
            )

            InvestorJourneyLevelSection(
                levelProgress: InvestorJourneyData.sampleData.levels[1]
            )
        }
        .padding(.vertical)
    }
    .background(AppColors.background)
}
