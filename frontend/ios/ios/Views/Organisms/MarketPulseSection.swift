//
//  MarketPulseSection.swift
//  ios
//
//  Organism: the "Markets Open" status row + horizontally-scrolling pulse strip
//  of index / crypto / commodity tiles at the top of the Home dashboard.
//

import SwiftUI

struct MarketPulseSection: View {
    let statusText: String
    let isOpen: Bool
    let items: [MarketPulseItem]
    var onTap: ((MarketPulseItem) -> Void)? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 7) {
                BlinkingDot(color: isOpen ? AppColors.bullish : AppColors.textMuted, pulses: isOpen)
                Text(statusText)
                    .font(AppTypography.labelEmphasis)
                    .foregroundColor(AppColors.textPrimary)
                Spacer()
            }
            .padding(.horizontal, AppSpacing.lg)
            .padding(.bottom, 10)

            if items.isEmpty {
                // The status header above is still correct when the tiles fail
                // (it's derived server-side from the clock + holiday calendar, not
                // from quotes), so say plainly that the quotes are missing rather
                // than silently rendering an empty strip.
                Text("Market data unavailable — pull to refresh.")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .padding(.horizontal, AppSpacing.lg)
            } else {
                ScrollView(.horizontal, showsIndicators: false) {
                    // `EqualWidthHStack`, not `HStack`: every tile takes the width (and
                    // height) of the widest. An HStack sized each tile to its own label
                    // ("Nasdaq Composite ETF" stood out, TestFlight 2026-09-23; at larger text
                    // "Russell 2000 ETF" / a six-figure BTC do too). Still content-derived,
                    // so Dynamic Type grows the row instead of clipping it.
                    EqualWidthHStack(spacing: 10) {
                        ForEach(items) { item in
                            MarketPulseCard(item: item) { onTap?(item) }
                        }
                    }
                    .padding(.horizontal, AppSpacing.lg)
                }
            }
        }
    }
}

/// Small "live" dot: green and pulsing while the market is open, muted and still otherwise.
///
/// The repeating animation runs only while there is something live to signal AND the dot can
/// be SEEN. A repeating animation keeps SwiftUI's display link firing every frame for as long as
/// it runs, visible or not: measured on the simulator (2026-12-13), this dot alone cost ~3% CPU
/// over an idle screen.
/// - `pulses`: the market is open. A pulse reads as "live", so "Markets Closed" — and the saved
///   snapshot's "Updated <time>", which is not live either — hold still (owner 2026-12-13,
///   "Yes, still when closed"); that also spares the evening and the whole weekend.
/// - `isActiveTab`: tabs are opacity-mounted, so a hidden Home tab never leaves the hierarchy
///   and `onDisappear` never fires.
/// - `onScreen`: Home is a plain (non-lazy) stack, so the dot scrolled off the top stays in the
///   tree and would keep pulsing for nobody. Same gate as `CardAuraGlow`.
/// - Reduce Motion: the dot holds still at full strength.
private struct BlinkingDot: View {
    let color: Color
    let pulses: Bool
    @Environment(\.isActiveTab) private var isActiveTab
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var dim = false
    /// Starts true: outside a scroll view (previews) no visibility callback ever comes.
    @State private var onScreen = true

    var body: some View {
        Circle()
            .fill(color)
            .frame(width: 7, height: 7)
            .opacity(dim ? 0.25 : 1)
            .onScrollVisibilityChange(threshold: 0.01) { visible in
                onScreen = visible
            }
            .onChange(of: pulses && isActiveTab && !reduceMotion && onScreen, initial: true) { _, active in
                if active {
                    withAnimation(.easeInOut(duration: 1).repeatForever(autoreverses: true)) {
                        dim = true
                    }
                } else {
                    // Replacing the repeating animation with a finite one cancels the loop.
                    withAnimation(.easeInOut(duration: 0.2)) { dim = false }
                }
            }
    }
}

#Preview {
    MarketPulseSection(
        statusText: "Markets Open",
        isOpen: true,
        items: MockHomeRepository.pulse
    )
    .padding(.vertical)
    .background(AppColors.background)
}
