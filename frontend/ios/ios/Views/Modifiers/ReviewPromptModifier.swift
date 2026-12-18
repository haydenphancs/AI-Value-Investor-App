//
//  ReviewPromptModifier.swift
//  ios
//
//  Shows Apple's rating prompt a moment after a lesson or report closes, if
//  `ReviewPromptPolicy` agrees and the person is not already doing something else.
//

import StoreKit
import SwiftUI
import UIKit

private struct ReviewPromptModifier: ViewModifier {
    /// Bumped by the host when a good moment has just ended.
    let trigger: Int
    @Environment(\.requestReview) private var requestReview
    /// Every tab stays mounted, so switching tabs does not cancel a task by itself.
    @Environment(\.isActiveTab) private var isActiveTab
    /// `.task` runs again whenever the screen reappears; each moment is considered once.
    @State private var handled = 0

    func body(content: Content) -> some View {
        content.task(id: Moment(trigger: trigger, onActiveTab: isActiveTab)) {
            guard trigger != handled else { return }
            handled = trigger
            // Let the screen settle. A new moment, another tab, or leaving the screen cancels this.
            try? await Task.sleep(for: .seconds(1.5))
            guard !Task.isCancelled, Self.nothingInFront,
                  ReviewPromptStore.shared.claimAsk() else { return }
            requestReview()
        }
    }

    private struct Moment: Equatable {
        let trigger: Int
        let onActiveTab: Bool
    }

    /// No chat, next lesson, paywall, alert or other app in the way. The full-screen audio player
    /// is a layer of the root view, not a presentation, so it is asked about by name.
    private static var nothingInFront: Bool {
        guard UIApplication.shared.applicationState == .active,
              !AudioManager.shared.showFullScreenPlayer else { return false }
        let scene = UIApplication.shared.connectedScenes
            .compactMap { $0 as? UIWindowScene }
            .first { $0.activationState == .foregroundActive }
        guard let root = scene?.keyWindow?.rootViewController else { return false }
        return root.presentedViewController == nil
    }
}

extension View {
    func reviewPrompt(after trigger: Int) -> some View {
        modifier(ReviewPromptModifier(trigger: trigger))
    }
}

#Preview {
    Text("Nothing visible: the prompt is iOS's own.")
        .reviewPrompt(after: 0)
}
