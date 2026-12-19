//
//  AppLockView.swift
//  ios
//
//  Full-screen cover shown while the app is locked (App Lock setting on). Auto-prompts
//  for biometrics/passcode once per lock, when the app is in front; a manual "Unlock" button re-prompts if dismissed.
//

import SwiftUI

struct AppLockView: View {
    @State private var appLock = AppLockManager.shared
    @State private var isAuthenticating = false

    var body: some View {
        ZStack {
            AppColors.background.ignoresSafeArea()

            VStack(spacing: AppSpacing.xl) {
                CaydexLogoMark(size: 96)

                VStack(spacing: AppSpacing.xs) {
                    Text("Caydex is locked")
                        .font(AppTypography.titleCompact)
                        .foregroundColor(AppColors.textPrimary)
                    Text("Unlock with \(appLock.biometryLabel) to continue.")
                        .font(AppTypography.bodySmall)
                        .foregroundColor(AppColors.textSecondary)
                        .multilineTextAlignment(.center)
                }

                Button(action: unlock) {
                    HStack(spacing: AppSpacing.xs) {
                        Image(systemName: "lock.open.fill")
                            .font(AppTypography.iconSmall)
                        Text("Unlock")
                            .font(AppTypography.bodyEmphasis)
                    }
                    .foregroundColor(AppColors.textOnAccent)
                    .padding(.horizontal, AppSpacing.xl)
                    .padding(.vertical, AppSpacing.md)
                    .background(
                        RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                            .fill(AppColors.primaryFill)
                    )
                }
                .buttonStyle(PlainButtonStyle())
                .disabled(isAuthenticating)
            }
            .padding(AppSpacing.xl)
        }
        .task { await promptIfOwed() }
        // The lock goes up while the app is in the BACKGROUND, where iOS shows no prompt, and
        // this view is then already on screen when the user comes back.
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)) { _ in
            Task { await promptIfOwed() }
        }
    }

    private func promptIfOwed() async {
        // Under the update screen there is nothing to unlock; the button still works later.
        guard UIApplication.shared.applicationState != .background,
              !AppUpdateGate.shared.isCovering,
              !isAuthenticating,
              appLock.takePendingPrompt() else { return }
        await authenticate()
    }

    private func unlock() { Task { await authenticate() } }

    private func authenticate() async {
        guard !isAuthenticating else { return }
        isAuthenticating = true
        _ = await appLock.authenticate()
        isAuthenticating = false
    }
}

#Preview {
    AppLockView()
}
