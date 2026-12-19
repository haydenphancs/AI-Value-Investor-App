//
//  AppUpdateRequiredView.swift
//  ios
//
//  Full-screen cover for a version the server no longer supports. One way out: the App Store.
//  Hosted by `AppUpdateGate` in its own window; nothing here can dismiss it.
//

import SwiftUI

struct AppUpdateRequiredView: View {
    @State private var couldNotOpenStore = false

    var body: some View {
        ZStack {
            AppColors.background.ignoresSafeArea()

            // Scrolls only when large text needs it; centred otherwise.
            ViewThatFits(in: .vertical) {
                content
                ScrollView { content }
            }
        }
    }

    private var content: some View {
        VStack(spacing: AppSpacing.xl) {
            CaydexLogoMark(size: 96)

            VStack(spacing: AppSpacing.sm) {
                Text("Update Caydex")
                    .font(AppTypography.titleCompact)
                    .foregroundColor(AppColors.textPrimary)
                    .accessibilityAddTraits(.isHeader)
                Text("Update to get the newest features and improvements.")
                    .font(AppTypography.body)
                    .foregroundColor(AppColors.textSecondary)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Button(action: openStore) {
                Text("Open the App Store")
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textOnAccent)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, AppSpacing.md)
                    .background(
                        RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                            .fill(AppColors.primaryFill)
                    )
            }
            .buttonStyle(PlainButtonStyle())

            if couldNotOpenStore {
                Text("The App Store didn't open. Open it yourself and search for Caydex.")
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(AppSpacing.xl)
        .frame(maxWidth: 420)
    }

    private func openStore() {
        guard let url = AppInfo.appStoreURL else {
            couldNotOpenStore = true
            return
        }
        couldNotOpenStore = false
        // The shared opener's own toast is drawn under this window, so the failure is said here too.
        openInSystem(url, action: "open the App Store") { couldNotOpenStore = true }
    }
}

#Preview {
    AppUpdateRequiredView()
}
