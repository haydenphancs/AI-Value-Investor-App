//
//  AppUpdateGate.swift
//  ios
//
//  The forced update: covers the whole app with `AppUpdateRequiredView` when the server says this
//  version is too old (`MIN_SUPPORTED_APP_VERSION`, backend `app/core/app_version_gate.py`).
//
//  The signal is the response header `X-Caydex-Min-App-Version`, which `APIClient` reads on every
//  response, and on a `/health/live` probe at launch and on each foreground. The probe is what
//  shows the screen to someone who is signed out, and what takes it down again if the minimum is
//  lowered.
//
//  It fails OPEN: no answer, no header or an unreadable one never blocks the app, and the header
//  is compared with this build's OWN version, so a wrong or cached one cannot lock out a build
//  that is new enough.
//
//  Its own `UIWindow`, for the reason in `AppLockManager.swift`: an in-tree overlay is drawn
//  BEHIND every sheet and full-screen cover. One level above the lock: there is nothing private on
//  it, and while it is up `AppLockView` does not ask for Face ID by itself.
//

import OSLog
import SwiftUI
import UIKit

@MainActor
final class AppUpdateGate {

    static let shared = AppUpdateGate()

    nonisolated static let minimumVersionHeader = "X-Caydex-Min-App-Version"

    private static let log = Logger(subsystem: "com.phan.caydex", category: "AppUpdateGate")

    private var window: UIWindow?

    private init() {}

    // MARK: - The rule

    /// True only when BOTH versions are readable and ours is lower. Part by part, like Apple and the
    /// backend: "1.05" is 1 then 5, so it is newer than "1.1".
    nonisolated static func isUpdateRequired(minimum: String?, current: String) -> Bool {
        guard let minimum = parse(minimum), let current = parse(current) else { return false }
        return current.lexicographicallyPrecedes(minimum)
    }

    /// Up to three numeric parts, padded to three; nil for anything else.
    nonisolated private static func parse(_ raw: String?) -> [Int]? {
        guard let text = raw?.trimmingCharacters(in: .whitespaces), !text.isEmpty else { return nil }
        let pieces = text.split(separator: ".", omittingEmptySubsequences: false)
        guard pieces.count <= 3 else { return nil }
        var parts: [Int] = []
        for piece in pieces {
            guard piece.count <= 4, piece.allSatisfy({ $0.isASCII && $0.isNumber }),
                  let number = Int(piece) else { return nil }
            parts.append(number)
        }
        while parts.count < 3 { parts.append(0) }
        return parts
    }

    // MARK: - The window

    /// Whether the screen is up. A window whose scene iOS has since disconnected covers nothing.
    var isCovering: Bool {
        guard let scene = window?.windowScene else { return false }
        return UIApplication.shared.connectedScenes.contains(scene)
    }

    /// Cover the app. Idempotent; with no scene yet it does nothing and the next signal retries.
    func require() {
        guard !isCovering else { return }
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        guard let scene = scenes.first(where: { $0.activationState != .background }) ?? scenes.first
        else { return }

        Self.log.notice("This version is below the server's minimum: showing the update screen")
        // A keyboard is drawn in its own window, above ours.
        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder),
                                        to: nil, from: nil, for: nil)

        let controller = UIHostingController(rootView: AppUpdateRequiredView())
        controller.view.backgroundColor = UIColor(AppColors.background)
        controller.view.accessibilityViewIsModal = true

        let cover = UIWindow(windowScene: scene)
        cover.rootViewController = controller
        cover.windowLevel = .alert + 2
        cover.overrideUserInterfaceStyle = AppearanceManager.current.interfaceStyle
        cover.makeKeyAndVisible()
        window = cover
    }

    /// Uncover the app: the server answered and this version is allowed (the minimum was lowered).
    func clear() {
        guard let cover = window else { return }
        window = nil
        cover.isHidden = true
        // Key status goes to the topmost window left, which is the App Lock's while it is up.
        cover.windowScene?.windows
            .filter { $0 !== cover && !$0.isHidden }
            .max { $0.windowLevel < $1.windowLevel }?
            .makeKey()
        cover.rootViewController = nil
        cover.windowScene = nil
    }
}
