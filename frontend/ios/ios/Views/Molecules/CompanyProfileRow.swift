//
//  CompanyProfileRow.swift
//  ios
//
//  Molecule: Row displaying company profile information
//

import SwiftUI

struct CompanyProfileRow: View {
    let label: String
    let value: String
    var valueColor: Color? = nil
    var isLink: Bool = false

    var body: some View {
        HStack {
            Text(label)
                .font(AppTypography.labelSmall)
                .foregroundColor(AppColors.textSecondary)

            Spacer()

            Text(value)
                .font(AppTypography.labelSmallEmphasis)
                .foregroundColor(valueColor ?? (isLink ? AppColors.primaryBlue : AppColors.textPrimary))
        }
    }
}

/// A profile row whose value is a web address (Website, Whitepaper).
///
/// The blue value + arrow is drawn ONLY when `profileLinkURL(value)` can build a real http(s)
/// address. Otherwise the value is plain text ("N/A" as sent, "—" for an empty one): a link that
/// opens `https://N/A` or a bare `https://`, or an arrow that does nothing, reads as broken.
struct CompanyProfileLinkRow: View {
    let label: String
    let value: String
    var onTap: (() -> Void)?

    /// What the row prints in either branch: trimmed, and "—" for an empty value.
    private var displayValue: String {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "—" : trimmed
    }

    var body: some View {
        if profileLinkURL(value) != nil {
            HStack {
                Text(label)
                    .font(AppTypography.labelSmall)
                    .foregroundColor(AppColors.textSecondary)

                Spacer()

                Button(action: {
                    onTap?()
                }) {
                    HStack(spacing: AppSpacing.xs) {
                        Text(displayValue)
                            .font(AppTypography.labelSmallEmphasis)
                            .foregroundColor(AppColors.primaryBlue)

                        Image(systemName: "arrow.up.right")
                            .font(AppTypography.iconTiny).fontWeight(.semibold)
                            .foregroundColor(AppColors.primaryBlue)
                    }
                }
                .buttonStyle(PlainButtonStyle())
            }
        } else {
            CompanyProfileRow(label: label, value: displayValue, valueColor: AppColors.textSecondary)
        }
    }
}

#Preview {
    VStack(spacing: AppSpacing.md) {
        CompanyProfileRow(label: "CEO", value: "Tim Cook")
        CompanyProfileRow(label: "IPO Date", value: ProfileDateFormat.display("1980-12-12"))
        CompanyProfileRow(label: "Employees", value: "161,000")
        CompanyProfileRow(label: "Headquarters", value: "Cupertino, CA")
        CompanyProfileRow(label: "Website", value: "www.apple.com", isLink: true)
        CompanyProfileLinkRow(label: "Website", value: "www.apple.com", onTap: {})
        CompanyProfileLinkRow(label: "Website", value: "N/A", onTap: {})
    }
    .padding()
    .background(AppColors.cardBackground)
    .cornerRadius(AppCornerRadius.large)
    .padding()
    .background(AppColors.background)
}
