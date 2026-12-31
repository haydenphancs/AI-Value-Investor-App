//
//  PlayAudioButton.swift
//  ios
//
//  Atom: Play audio button that integrates with AudioManager
//  Displays play/pause state and triggers audio playback
//

import SwiftUI

struct PlayAudioButton: View {
    @EnvironmentObject private var audioManager: AudioManager
    @ObservedObject private var entitlement = LearnAudioEntitlement.shared
    let episode: AudioEpisode
    var style: Style = .primary
    var size: Size = .medium

    enum Style {
        case primary   // Filled blue button
        case secondary // Outlined button
        case minimal   // Just icon
    }

    enum Size {
        case small
        case medium
        case large

        var iconSize: CGFloat {
            switch self {
            case .small: return 12
            case .medium: return 14
            case .large: return 18
            }
        }

        var padding: (h: CGFloat, v: CGFloat) {
            switch self {
            case .small: return (AppSpacing.md, AppSpacing.sm)
            case .medium: return (AppSpacing.lg, AppSpacing.sm)
            case .large: return (AppSpacing.xl, AppSpacing.md)
            }
        }
    }

    private var isCurrentEpisode: Bool {
        audioManager.currentEpisode?.id == episode.id
    }

    /// A tap pauses: playing, or still buffering. Keys the glyph and the words, so a clip that is
    /// loading does not invite a second tap that cancels it.
    private var showsPause: Bool {
        isCurrentEpisode && audioManager.showsPauseControl
    }

    var body: some View {
        Button(action: handleTap) {
            HStack(spacing: AppSpacing.sm) {
                // Narration is Pro/Max. The engine refuses a locked episode and raises the
                // paywall (see LearnAudioEntitlement), so the control stays tappable — it just
                // has to LOOK like an offer rather than a broken play button.
                Image(systemName: offersPlan ? "lock.fill" : (showsPause ? "pause.fill" : "play.fill"))
                    .font(.system(size: size.iconSize, weight: .semibold))
                    .offset(x: (showsPause || offersPlan) ? 0 : 1)

                if style != .minimal {
                    Text(buttonLabel)
                        .font(AppTypography.bodySmallEmphasis)
                }
            }
            .foregroundColor(foregroundColor)
            .padding(.horizontal, size.padding.h)
            .padding(.vertical, size.padding.v)
            .background(background)
            .clipShape(Capsule())
        }
        .buttonStyle(PlainButtonStyle())
    }

    /// This episode's narration is behind the caller's plan, and that plan has been read.
    private var offersPlan: Bool { entitlement.offersPlan(for: episode) }

    private var buttonLabel: String {
        if offersPlan {
            return "Listen"          // the offer, not an error — the tap opens the plan sheet
        } else if showsPause {
            return "Pause"
        } else if isCurrentEpisode && audioManager.playbackState == .paused {
            return "Resume"
        } else if audioManager.savedResumePoint(for: episode) != nil {
            return "Resume"
        } else {
            return "Listen"
        }
    }

    private var foregroundColor: Color {
        switch style {
        case .primary:
            return AppColors.textOnAccent
        case .secondary:
            return AppColors.primaryBlue
        case .minimal:
            return AppColors.textPrimary
        }
    }

    @ViewBuilder
    private var background: some View {
        switch style {
        case .primary:
            LinearGradient(
                colors: [AppColors.primaryBlue, AppColors.aiRampStart],
                startPoint: .leading,
                endPoint: .trailing
            )
        case .secondary:
            Capsule()
                .strokeBorder(AppColors.primaryBlue, lineWidth: 1.5)
        case .minimal:
            Color.clear
        }
    }

    private func handleTap() {
        if isCurrentEpisode {
            audioManager.togglePlayPause()
        } else {
            // Where it was left, if another narration played since or the app was closed.
            audioManager.play(episode, startAt: audioManager.savedResumePoint(for: episode) ?? 0)
        }
    }
}

// MARK: - Large Play Button (for hero cards)
struct LargePlayButton: View {
    @EnvironmentObject private var audioManager: AudioManager
    @ObservedObject private var entitlement = LearnAudioEntitlement.shared
    let episode: AudioEpisode
    var showLabel: Bool = true

    private var isCurrentEpisode: Bool {
        audioManager.currentEpisode?.id == episode.id
    }

    private var isPlaying: Bool {
        isCurrentEpisode && audioManager.isPlaying
    }

    /// A tap pauses: playing, or still buffering. Keys the glyph and the words, so a clip that is
    /// loading does not invite a second tap that cancels it.
    private var showsPause: Bool {
        isCurrentEpisode && audioManager.showsPauseControl
    }

    var body: some View {
        Button(action: handleTap) {
            HStack(spacing: AppSpacing.md) {
                ZStack {
                    Circle()
                        .fill(AppColors.mediaSurface)
                        .frame(width: 48, height: 48)

                    Image(systemName: entitlement.offersPlan(for: episode)
                          ? "lock.fill" : (showsPause ? "pause.fill" : "play.fill"))
                        .font(AppTypography.iconMedium).fontWeight(.bold)
                        // NOT `AppColors.background`: that is #F4F5F8 in light, so this
                        // play triangle measured 1.09:1 on its own white circle and was
                        // simply invisible on every Money Moves hero in light mode.
                        .foregroundColor(AppColors.textOnMediaSurface)
                        // The nudge centers the play triangle. A lock is already centered.
                        .offset(x: showsPause || entitlement.offersPlan(for: episode) ? 0 : 2)
                }

                // The playing indicator lives HERE, immediately right of the button, rather
                // than as a second row underneath. The hero used to render both: this label
                // already says "Now Playing", and a separate `[bars] Now Playing` line sat
                // below it saying the same thing again.
                if isPlaying {
                    NowPlayingBars()
                }

                if showLabel {
                    VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                        // ⚠️ `textPrimary`, NOT `textOnAccent`. The comment here used to read
                        // "sits on the article hero gradient" — that stopped being true when
                        // the headline moved off the artwork, and `NowPlayingBars` right above
                        // already records the move. `textOnAccent` is #FFFFFF in BOTH
                        // appearances, so on the #F4F5F8 light page this label measured ~1.05:1
                        // — the Listen Now / Now Playing row was invisible in light mode. The
                        // button's own circle keeps `textOnMediaSurface`: that IS on a filled
                        // white disc, so it is the one part that really is on-accent.
                        Text(entitlement.offersPlan(for: episode)
                             ? "Listen with Pro"
                             : (showsPause ? "Now Playing"
                                : (audioManager.savedResumePoint(for: episode) != nil ? "Resume" : "Listen Now")))
                            .font(AppTypography.bodyEmphasis)
                            .foregroundColor(AppColors.textPrimary)

                        Text(episode.formattedDuration)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textSecondary)
                    }
                }
            }
        }
        .buttonStyle(PlainButtonStyle())
    }

    private func handleTap() {
        if isCurrentEpisode {
            audioManager.togglePlayPause()
        } else {
            // Where it was left, if another narration played since or the app was closed.
            audioManager.play(episode, startAt: audioManager.savedResumePoint(for: episode) ?? 0)
        }
    }
}

// MARK: - Preview
#Preview {
    VStack(spacing: AppSpacing.xl) {
        // Primary styles
        HStack(spacing: AppSpacing.lg) {
            PlayAudioButton(episode: .sampleMoneyMoves, style: .primary, size: .small)
            PlayAudioButton(episode: .sampleMoneyMoves, style: .primary, size: .medium)
            PlayAudioButton(episode: .sampleMoneyMoves, style: .primary, size: .large)
        }

        // Secondary style
        PlayAudioButton(episode: .sampleMoneyMoves, style: .secondary)

        // Minimal style
        PlayAudioButton(episode: .sampleMoneyMoves, style: .minimal)

        // Large play button
        ZStack {
            LinearGradient(
                colors: [Color(hex: "1E3A5F"), Color(hex: "0D1B2A")],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            .frame(height: 120)
            .clipShape(RoundedRectangle(cornerRadius: AppCornerRadius.large))

            LargePlayButton(episode: .sampleMoneyMoves)
        }
    }
    .padding()
    .background(AppColors.background)
    .environmentObject(AudioManager.shared)
}
