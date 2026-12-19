//
//  BookmarkButton.swift
//  ios
//
//  Atom: Bookmark toggle button for saving content
//

import SwiftUI

/// Place it as an `.overlay(alignment: .topTrailing)` on a block at least 44pt high, with
/// `BookmarkButton.reservedWidth(size:)` of trailing padding on the text beside it. Inline in a
/// one-line row the tall target would stretch the row, and extra hit area is clipped by it.
struct BookmarkButton: View {
    let isBookmarked: Bool
    var size: CGFloat = 20
    var onTap: (() -> Void)?

    /// What the glyph and its gap take from the line it sits beside.
    static func reservedWidth(size: CGFloat) -> CGFloat { size + AppSpacing.sm }

    var body: some View {
        Button(action: {
            onTap?()
        }) {
            Image(systemName: isBookmarked ? "bookmark.fill" : "bookmark")
                .font(.system(size: size, weight: .medium))
                .foregroundColor(isBookmarked ? AppColors.primaryBlue : AppColors.textMuted)
                // The glyph stays in the corner; the target is the app's 44pt minimum. On a card
                // that opens on tap, a near miss used to open the book instead.
                .frame(width: HitSlop.minimumTarget, height: HitSlop.minimumTarget,
                       alignment: .topTrailing)
                .contentShape(Rectangle())
        }
        .buttonStyle(PlainButtonStyle())
        .accessibilityLabel(isBookmarked ? "Remove bookmark" : "Bookmark")
    }
}

#Preview {
    HStack(spacing: AppSpacing.xl) {
        BookmarkButton(isBookmarked: false)
        BookmarkButton(isBookmarked: true)
    }
    .padding()
    .background(AppColors.cardBackground)
}
