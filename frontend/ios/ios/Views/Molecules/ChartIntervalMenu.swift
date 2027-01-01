//
//  ChartIntervalMenu.swift
//  ios
//
//  Molecule: the menu over the chart's interval chip ("Daily", "5 min"), in the same glass panel as
//  the star's popup (`PortfolioPickerMenu`). A tap anywhere outside closes it.
//
//  The chart sends the open menu up and the page draws it: put `.chartIntervalMenu()` on the
//  screen's root, above the scroll content. It used to be drawn inside the chart, where only a tap
//  on the chart itself closed it: one on a tab, the header or a card went past it.
//

import SwiftUI

/// The open menu, sent up by the chip in `TickerChartView`. nil while it is closed.
struct ChartIntervalMenu {
    let chip: Anchor<CGRect>
    let intervals: [ChartInterval]
    let selected: ChartInterval
    let onPick: (ChartInterval) -> Void
    let onDismiss: () -> Void
}

struct ChartIntervalMenuKey: PreferenceKey {
    static var defaultValue: ChartIntervalMenu? = nil
    static func reduce(value: inout ChartIntervalMenu?, nextValue: () -> ChartIntervalMenu?) {
        value = value ?? nextValue()
    }
}

extension View {
    /// Draws the chart's interval menu over this whole screen while it is open.
    func chartIntervalMenu() -> some View {
        overlayPreferenceValue(ChartIntervalMenuKey.self) { menu in
            if let menu {
                GeometryReader { proxy in
                    ChartIntervalMenuPanel(menu: menu, chip: proxy[menu.chip], containerSize: proxy.size)
                }
                // On or off at once, like the star's popup.
                .transition(.identity)
            }
        }
    }
}

private struct ChartIntervalMenuPanel: View {
    let menu: ChartIntervalMenu
    let chip: CGRect
    let containerSize: CGSize

    private let width: CGFloat = 124
    private let rowHeight: CGFloat = 33

    var body: some View {
        ZStack(alignment: .topLeading) {
            MenuScrim(onDismiss: menu.onDismiss)

            VStack(spacing: 0) {
                ForEach(menu.intervals) { interval in
                    PortfolioMenuRow(title: interval.displayName, isChecked: interval == menu.selected) {
                        menu.onPick(interval)
                    }
                }
            }
            .frame(width: width, alignment: .leading)
            .padding(.vertical, AppSpacing.xs)
            .glassPanel(cornerRadius: AppCornerRadius.large)
            .accessibilityElement(children: .contain)
            .accessibilityAddTraits(.isModal)
            .accessibilityAction(.escape, menu.onDismiss)
            .offset(x: xOffset, y: yOffset)
        }
    }

    /// Right-aligned with the chip, never past a screen edge.
    private var xOffset: CGFloat {
        min(max(AppSpacing.sm, chip.maxX - width), containerSize.width - width - AppSpacing.sm)
    }

    /// Above the chip, so it never covers the tabs. Under it when the page is scrolled so far that
    /// the panel would stick out at the top.
    private var yOffset: CGFloat {
        let height = CGFloat(menu.intervals.count) * rowHeight + AppSpacing.sm
        let above = chip.minY - AppSpacing.xs - height
        return above >= 0 ? above : chip.maxY + AppSpacing.xs
    }
}

#Preview {
    struct PreviewWrapper: View {
        @State private var isOpen = true
        @State private var selected = ChartInterval.daily

        var body: some View {
            ZStack {
                AppColors.background.ignoresSafeArea()
                Button(selected.displayName) { isOpen = true }
                    .anchorPreference(key: ChartIntervalMenuKey.self, value: .bounds) { chip in
                        guard isOpen else { return nil }
                        return ChartIntervalMenu(
                            chip: chip, intervals: [.daily, .weekly, .monthly], selected: selected,
                            onPick: { selected = $0; isOpen = false }, onDismiss: { isOpen = false }
                        )
                    }
            }
            .chartIntervalMenu()
        }
    }

    return PreviewWrapper()
}
