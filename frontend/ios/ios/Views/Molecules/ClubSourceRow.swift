//
//  ClubSourceRow.swift
//  ios
//
//  Molecule: one line of a Trillion-Dollar Club "Sources" list — the document's name, its date,
//  and a tap that opens it in the in-app browser. No logo: it lists documents, not companies.
//

import SwiftUI

struct ClubSourceRow: View {
    let source: ClubSource
    let onOpen: (URL) -> Void

    var body: some View {
        Button { onOpen(source.url) } label: {
            HStack(alignment: .firstTextBaseline, spacing: AppSpacing.md) {
                Text(source.name)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.primaryBlue)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Text(source.date)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .multilineTextAlignment(.trailing)
            }
            .padding(.horizontal, AppSpacing.md)
            .padding(.vertical, AppSpacing.sm)
            .frame(maxWidth: .infinity, minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(source.accessibilityText)
        .accessibilityHint("Opens the source document")
    }
}

#Preview {
    VStack(spacing: 0) {
        ForEach(TrillionClubSamples.nvidiaDetailLocked?.sources ?? []) {
            ClubSourceRow(source: $0, onOpen: { _ in })
        }
    }
    .cardSurface()
    .padding()
    .background(AppColors.background)
}
