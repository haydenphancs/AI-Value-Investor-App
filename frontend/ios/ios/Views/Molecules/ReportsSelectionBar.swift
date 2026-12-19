//
//  ReportsSelectionBar.swift
//  ios
//
//  Molecule: Bottom action bar shown in Reports selection mode. Hosts
//  "Select All" / "Deselect All" beside the destructive "Delete (N Selected)"
//  button. Both float above the app tab bar, not in the list header, because
//  the header scrolls away with the list.
//

import SwiftUI

struct ReportsSelectionBar: View {
    let selectedCount: Int
    var isDeleting: Bool = false
    /// False when no row on screen can be selected (a filter matched nothing).
    var canSelectAll: Bool = true
    var areAllSelected: Bool = false
    var onToggleSelectAll: (() -> Void)?
    var onDelete: (() -> Void)?

    private var isEnabled: Bool { selectedCount > 0 && !isDeleting }

    var body: some View {
        HStack(spacing: AppSpacing.sm) {
            Spacer()
            Button(action: { onToggleSelectAll?() }) {
                HStack(spacing: AppSpacing.xs) {
                    Image(systemName: areAllSelected ? "circle" : "checkmark.circle")
                        .font(AppTypography.iconSmall).fontWeight(.semibold)
                        // VoiceOver reads a checkmark symbol as "Selected" on the button.
                        .accessibilityHidden(true)
                    Text(areAllSelected ? "Deselect All" : "Select All")
                        .font(AppTypography.labelSmallEmphasis)
                }
                .foregroundColor(AppColors.primaryBlue)
                .padding(.horizontal, AppSpacing.lg)
                .padding(.vertical, AppSpacing.sm)
                // The outline is what separates this pill from the report card it floats over.
                .background(Capsule().fill(AppColors.cardBackgroundLight))
                .overlay(Capsule().strokeBorder(AppColors.primaryBlue, lineWidth: 1))
                .shadow(color: AppColors.shadowKey, radius: 6, y: 2)
                .opacity(canSelectAll && !isDeleting ? 1 : 0.4)
            }
            .buttonStyle(PlainButtonStyle())
            .disabled(!canSelectAll || isDeleting)

            Button(action: { onDelete?() }) {
                HStack(spacing: AppSpacing.xs) {
                    if isDeleting {
                        ProgressView()
                            .tint(AppColors.textOnFill)
                    } else {
                        Image(systemName: "trash")
                            .font(AppTypography.iconSmall).fontWeight(.semibold)
                    }
                    Text(selectedCount > 0 ? "Delete (\(selectedCount) Selected)" : "Delete")
                        .font(AppTypography.labelSmallEmphasis)
                }
                .foregroundColor(AppColors.textOnFill)
                .padding(.horizontal, AppSpacing.lg)
                .padding(.vertical, AppSpacing.sm)
                // OPAQUE in both states, with the disabled fade applied to the COMPOSED
                // button below instead. Fading only the fill was a 2.12:1 defect: `lossFill`
                // at 40% over the page composites to #713D44, and the near-black `textOnFill`
                // this button carries measured 2.12 on it in dark where the white it replaced
                // measured 8.56. `isEnabled` is false while `isDeleting`, so the spinner and
                // its label went near-invisible exactly while the user watched the delete run.
                //
                // Fading ink and surface TOGETHER keeps their ratio at 6.41 dark / 5.55 light
                // in every state, which also makes the fill-ink contract honest rather than
                // something this site has to work around.
                .background(Capsule().fill(AppColors.lossFill))
                // Subtle shadow so the floating button reads over scrolling
                // content — there's no longer a bar behind it.
                .shadow(color: AppColors.shadowKey, radius: 6, y: 2)
                .opacity(isEnabled ? 1 : 0.4)
            }
            .buttonStyle(PlainButtonStyle())
            .disabled(!isEnabled)
            .accessibilityHint("Deletes \(selectedCount) report\(selectedCount == 1 ? "" : "s")")
            Spacer()
        }
        .padding(.bottom, AppSpacing.sm)
    }
}

#Preview {
    VStack(spacing: 0) {
        Spacer()
        ReportsSelectionBar(selectedCount: 0)
        ReportsSelectionBar(selectedCount: 3, areAllSelected: true)
        ReportsSelectionBar(selectedCount: 1, isDeleting: true)
    }
    .background(AppColors.background)
}
