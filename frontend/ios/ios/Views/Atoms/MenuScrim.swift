//
//  MenuScrim.swift
//  ios
//
//  Atom: the invisible layer behind a menu that is drawn over a page. A tap on it closes the menu.
//

import SwiftUI

/// Put it first in the menu's `ZStack`, and draw the menu on the page's ROOT: the layer catches only
/// the taps on what it covers. Four menus each had a copy of it, and three of them lay over a part
/// of their page, so a tap on the header or a tab went past it and left the menu open.
struct MenuScrim: View {
    let onDismiss: () -> Void

    @Environment(\.isActiveTab) private var isActiveTab

    var body: some View {
        Color.black.opacity(0.001)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .contentShape(Rectangle())
            .onTapGesture(perform: onDismiss)
            .accessibilityHidden(true)
            // The bottom bar stands outside some of these pages, and a tab that is left stays
            // mounted: the menu was still open when the user came back.
            .onChange(of: isActiveTab) { onDismiss() }
    }
}

#Preview {
    struct PreviewWrapper: View {
        @State private var isOpen = true

        var body: some View {
            ZStack {
                AppColors.background.ignoresSafeArea()
                Button("Open") { isOpen = true }
                if isOpen {
                    MenuScrim { isOpen = false }
                    Text("Menu")
                        .foregroundColor(AppColors.textPrimary)
                        .padding(AppSpacing.lg)
                        .glassPanel(cornerRadius: AppCornerRadius.large)
                }
            }
        }
    }

    return PreviewWrapper()
}
