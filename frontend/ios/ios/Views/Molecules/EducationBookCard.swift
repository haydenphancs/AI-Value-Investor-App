//
//  EducationBookCard.swift
//  ios
//
//  Molecule: Card showing an educational book with an Ask the Agent button
//

import SwiftUI

struct EducationBookCard: View {
    let book: EducationBook
    /// Whether this book is bookmarked (from BookmarkStore, keyed by title).
    var isBookmarked: Bool = false
    var onTap: (() -> Void)?
    var onChatWithBook: (() -> Void)?
    var onToggleBookmark: (() -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Editorial pick. The flag is still `isMostRead` in the model, but the label is
            // "Featured": no readership is measured, so "Most Read" was an unbacked claim.
            if book.isMostRead {
                Text("Featured")
                    .font(AppTypography.captionEmphasis)
                    .foregroundColor(AppColors.textSecondary)
                    .padding(.bottom, -AppSpacing.sm)
            }

            HStack(alignment: .top, spacing: AppSpacing.lg) {
                BookCoverImage(title: book.title)

                // Book details
                VStack(alignment: .leading, spacing: AppSpacing.sm) {
                    // Title, clear of the bookmark. Three lines, not two: at the larger Text
                    // Sizes a two-line cap dropped the end of the longer titles.
                    Text(book.title)
                        .font(AppTypography.headingSmall)
                        .foregroundColor(AppColors.textPrimary)
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.trailing, BookmarkButton.reservedWidth(size: 18))
                        // The card opens on a tap gesture, which VoiceOver cannot see: the
                        // title says it is a button and opens the book itself.
                        .accessibilityAddTraits(onTap == nil ? [] : .isButton)
                        .accessibilityHint(onTap == nil ? "" : "Opens the book")
                        .accessibilityAction { onTap?() }

                    // Author
                    Text(book.author)
                        .font(AppTypography.bodySmall)
                        .foregroundColor(AppColors.textSecondary)

                    // Description
                    Text(book.description)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textSecondary)
                        .lineLimit(2)

                    // Meta info
                    HStack(spacing: AppSpacing.md) {
                        Text(book.formattedPages)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textMuted)

                        Text("•")
                            .foregroundColor(AppColors.textMuted)
                            .accessibilityHidden(true)

                        Text(book.formattedPublished)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textMuted)
                    }
                }
                // Bookmark toggle (replaces the old star rating)
                .overlay(alignment: .topTrailing) {
                    BookmarkButton(isBookmarked: isBookmarked, size: 18) {
                        onToggleBookmark?()
                    }
                }
            }
            .contentShape(Rectangle())
            .onTapGesture {
                onTap?()
            }

            // Action button — Ask the Agent: OPENS the book chat (it does not ask anything).
            Button(action: {
                onChatWithBook?()
            }) {
                HStack(spacing: AppSpacing.sm) {
                    Image(systemName: "bubble.left.fill")
                        .font(AppTypography.iconXS)

                    Text("Ask the Agent")
                        .font(AppTypography.bodySmallEmphasis)
                        .lineLimit(1)
                        .minimumScaleFactor(0.85)
                }
                .foregroundColor(AppColors.primaryBlue)
                .frame(maxWidth: .infinity)
                .padding(.vertical, AppSpacing.md)
                // Opaque: `primaryBlue` on its own 15% tint is 4.19:1 in light
                // (test_ios_theme_parity §6c).
                .background(AppColors.cardBackgroundLight)
                .cornerRadius(AppCornerRadius.medium)
            }
            .buttonStyle(PlainButtonStyle())
        }
        .padding(AppSpacing.lg)
        .cardSurface(cornerRadius: AppCornerRadius.extraLarge)
    }

}

#Preview {
    ScrollView {
        VStack(spacing: AppSpacing.lg) {
            ForEach(EducationBook.sampleData) { book in
                EducationBookCard(book: book)
            }
        }
        .padding()
    }
    .background(AppColors.background)
}
