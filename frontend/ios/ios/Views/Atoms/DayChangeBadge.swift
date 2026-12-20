//
//  DayChangeBadge.swift
//  ios
//
//  Atom: the solid green / red day-change capsule ("+1.53%"). One view for the Emerging
//  Frontiers card and the theme page's "What's moving today" card, so the two can never look different.
//

import SwiftUI

struct DayChangeBadge: View {
    let text: String
    let isPositive: Bool

    var body: some View {
        Text(text)
            .font(AppTypography.captionEmphasis)
            .lineLimit(1)
            .foregroundColor(AppColors.textOnFill)
            .padding(.horizontal, 9)
            .padding(.vertical, 4)
            // FILL tokens, opaque: the card's badge sits on a PHOTO, so no surface luminance can
            // be assumed. `gainFill` / `lossFill` clear 4.5:1 under this ink on any of them.
            .background(Capsule().fill(isPositive ? AppColors.gainFill : AppColors.lossFill))
    }
}

#Preview {
    HStack {
        DayChangeBadge(text: "+1.53%", isPositive: true)
        DayChangeBadge(text: "-1.30%", isPositive: false)
    }
    .padding()
    .background(AppColors.background)
}
