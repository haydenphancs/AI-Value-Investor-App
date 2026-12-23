//
//  PlanSelectorRow.swift
//  ios
//
//  Molecule: one selectable plan on the upgrade screen — name, CURRENT badge, monthly
//  credits, price.
//
//  A full-width row rather than a segmented `Picker`: `Picker(.segmented)` truncates its
//  labels to fit and does not grow with Dynamic Type, so "Max $39.99" becomes "Max $3…"
//  on the accessibility sizes — on the control that decides what the user is buying.
//

import SwiftUI

struct PlanSelectorRow: View {
    let plan: PlanDTO
    /// Apple's localized price, or nil when Apple has not quoted one. The catalog's
    /// `priceLabel` is USD cents from our own DB, so a PAID row never shows it — "$14.99" while
    /// the App Store charges €16.99 is a refund request and an App Review note. It used to be
    /// the fallback, so a failed product load showed exactly that. Only the free plan reads the
    /// catalog's label ("Free" is not a price Apple quotes).
    let displayPrice: String?
    let isSelected: Bool
    let isCurrent: Bool
    /// True while the App Store products are loading. A paid row with no price yet shows a
    /// spinner then, and "Price unavailable" only once the load has ended without one.
    var isLoadingPrice: Bool = false
    let action: () -> Void

    private var isPaid: Bool { plan.priceCents > 0 }

    /// The price as VoiceOver reads it — the same value the row draws, in words. Nil for a free
    /// plan whose label just repeats its name ("Free, Free").
    private var spokenPrice: String? {
        guard isPaid else {
            let label = plan.priceLabel.trimmingCharacters(in: .whitespacesAndNewlines)
            let repeatsName = label.caseInsensitiveCompare(plan.displayName) == .orderedSame
            return label.isEmpty || repeatsName ? nil : label
        }
        if let displayPrice { return "\(displayPrice) per month" }
        return isLoadingPrice ? "price loading" : Self.priceUnavailable
    }

    /// Name, price, monthly credits, current — what a sighted user reads off the row. The credit
    /// count is interpolated as a NUMBER so it is grouped ("4,000") exactly like the caption.
    private var accessibilitySummary: Text {
        var price = ""
        if let spokenPrice { price = spokenPrice + ", " }
        let current = isCurrent ? ", current plan" : ""
        return Text("\(plan.displayName), \(price)\(plan.monthlyCredits) credits a month\(current)")
    }

    private static let priceUnavailable = "Price unavailable"

    var body: some View {
        Button(action: action) {
            HStack(spacing: AppSpacing.md) {
                Image(systemName: isSelected ? "largecircle.fill.circle" : "circle")
                    .font(AppTypography.iconMedium)
                    .foregroundColor(isSelected ? AppColors.primaryBlue : AppColors.textMuted)
                    .accessibilityHidden(true)

                // Name+price side by side normally; stacked once the text no longer fits,
                // so neither half ever truncates.
                ViewThatFits(in: .horizontal) {
                    HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
                        nameAndCredits
                        Spacer(minLength: AppSpacing.sm)
                        priceLabel
                    }
                    VStack(alignment: .leading, spacing: AppSpacing.xs) {
                        nameAndCredits
                        priceLabel
                    }
                }
            }
            .padding(AppSpacing.md)
            .background(
                RoundedRectangle(cornerRadius: AppCornerRadius.large)
                    .cardFill()
                    .overlay(
                        RoundedRectangle(cornerRadius: AppCornerRadius.large)
                            .stroke(
                                isSelected ? AppColors.primaryBlue.opacity(0.5) : Color.clear,
                                lineWidth: 1.5
                            )
                    )
            )
        }
        .buttonStyle(PlainButtonStyle())
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(accessibilitySummary)
        .accessibilityAddTraits(isSelected ? [.isButton, .isSelected] : .isButton)
    }

    private var nameAndCredits: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xxs) {
            HStack(spacing: AppSpacing.sm) {
                Text(plan.displayName)
                    .font(AppTypography.heading)
                    .foregroundColor(AppColors.textPrimary)
                if isCurrent {
                    Text("CURRENT")
                        .font(AppTypography.captionEmphasis)
                        .foregroundColor(AppColors.textOnAccent)
                        .padding(.horizontal, AppSpacing.sm)
                        .padding(.vertical, 2)
                        .background(Capsule().fill(AppColors.primaryFill))
                }
            }
            Text("\(plan.monthlyCredits) credits / month")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textSecondary)
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    /// Free → the catalog's "Free". Paid → Apple's price + " /mo", a spinner while products
    /// load, else "Price unavailable" with no " /mo" (it is not a monthly anything).
    @ViewBuilder
    private var priceLabel: some View {
        if !isPaid {
            Text(plan.priceLabel)
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)
        } else if let displayPrice {
            Text(displayPrice)
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)
            + Text(" /mo")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
        } else if isLoadingPrice {
            ProgressView()
                .controlSize(.small)
                .tint(AppColors.textMuted)
        } else {
            Text(Self.priceUnavailable)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

#Preview {
    VStack(spacing: AppSpacing.sm) {
        PlanSelectorRow(
            plan: PlanDTO(tier: "free", displayName: "Free", monthlyCredits: 50,
                          priceCents: 0, priceLabel: "Free"),
            displayPrice: nil, isSelected: false, isCurrent: true, action: {}
        )
        PlanSelectorRow(
            plan: PlanDTO(tier: "pro", displayName: "Pro", monthlyCredits: 1200,
                          priceCents: 1499, priceLabel: "$14.99"),
            displayPrice: "$14.99", isSelected: true, isCurrent: false, action: {}
        )
        PlanSelectorRow(
            plan: PlanDTO(tier: "premium", displayName: "Max", monthlyCredits: 4000,
                          priceCents: 3999, priceLabel: "$39.99"),
            displayPrice: "$39.99", isSelected: false, isCurrent: false, action: {}
        )
    }
    .padding()
    .background(AppColors.background)
}
