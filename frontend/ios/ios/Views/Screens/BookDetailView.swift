//
//  BookDetailView.swift
//  ios
//
//  Book Detail View - Detailed view for each book in the library
//  Displays book information, audio playback, and content tabs
//

import SwiftUI

// MARK: - Book Detail Tab
enum BookDetailTab: String, CaseIterable {
    case core = "Core"
    case about = "About"
}

// MARK: - Book Detail View
struct BookDetailView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.appState) private var appState
    @EnvironmentObject private var audioManager: AudioManager
    @ObservedObject private var progress = BookProgressStore.shared
    @ObservedObject private var bookmarks = BookmarkStore.shared
    @State private var selectedTab: BookDetailTab = .core
    @State private var showShareSheet: Bool = false
    @State private var scrollOffset: CGFloat = 0
    @State private var aiInputText: String = ""
    /// Set when the player's "Read" button is tapped — the core whose reading view should open.
    @State private var playerTargetCore: BookCoreChapter?
    /// See `BookDetailCoreContent.closeBookAfterReader` — the same two-step dismissal, for the
    /// player's "Read" route into the reader. A SEPARATE flag on purpose: the two covers live on
    /// different views and must not share one.
    @State private var closeBookAfterPlayerReader = false
    /// Stable token keying this screen's audio overlay.
    @State private var compactToken = UUID().uuidString
    /// Owns the chat conversation for this book so it resumes while the screen is open.
    @StateObject private var chatViewModel = ChatViewModel()
    @State private var showAIChat = false

    let book: LibraryBook

    /// Bookmark state for this book (BookmarkStore, keyed by title) — shared with every card.
    private var isBookmarked: Bool { bookmarks.isBookmarked(book.title) }

    // Sticky mini-header opacity driven by scroll. The hero's own nav row (44pt button + small top
    // padding) clears at ~52px, so the mini-header fades in over 12→50px and is fully solid right as
    // the hero nav leaves — no header-less gap. Its icons are pixel-aligned with the hero nav, so any
    // brief overlap during the fade is invisible (the two bars draw identically).
    private static let headerFadeStart: CGFloat = 12
    private static let headerFadeEnd: CGFloat = 50

    private var headerOpacity: Double {
        if scrollOffset < Self.headerFadeStart { return 0 }
        if scrollOffset >= Self.headerFadeEnd { return 1 }
        return Double((scrollOffset - Self.headerFadeStart) / (Self.headerFadeEnd - Self.headerFadeStart))
    }

    /// How far the page is scrolled, kept to what the header's fade reads: past its end the value
    /// stops changing, so the page is not drawn again for every frame of a long scroll.
    private static func headerOffset(_ geometry: ScrollGeometry) -> CGFloat {
        let scrolled = geometry.contentOffset.y + geometry.contentInsets.top
        return min(max(scrolled, 0), headerFadeEnd)
    }

    var body: some View {
        ZStack(alignment: .top) {
            // Background
            AppColors.background
                .ignoresSafeArea()
                .frame(maxWidth: .infinity, maxHeight: .infinity)

            // Main scrollable content
            ScrollView(showsIndicators: false) {
                VStack(spacing: 0) {
                    // Hero section with book cover and info
                    BookDetailHeroSection(
                        book: book,
                        onBackTapped: { dismiss() },
                        isBookmarked: isBookmarked,
                        onBookmarkTapped: { bookmarks.toggle(book.title) },
                        onShareTapped: { showShareSheet = true }
                    )

                    // Tab selector and content
                    VStack(spacing: 0) {
                        // Tab selector
                        BookDetailTabSelector(selectedTab: $selectedTab)
                            .padding(.top, AppSpacing.lg)

                        // Tab content
                        switch selectedTab {
                        case .about:
                            BookDetailAboutContent(book: book)
                        case .core:
                            // `dismiss()` here is presentation-relative, so it closes whichever
                            // cover presented THIS book — BookLibraryView's or LearnView's. That's
                            // why neither of those screens needs to know about the finale.
                            BookDetailCoreContent(book: book, onBookFinished: { dismiss() })
                        }
                    }

                    // Bottom padding for Ask AI bar
                    Color.clear.frame(height: 100)
                }
            }
            // The scroll view's own offset. It came from a GeometryReader and a PreferenceKey, which
            // stopped arriving here: the hero's buttons scrolled away, the bar below never drew, and
            // the page had no Back at all (seen 2026-12-27; the article screen had it before).
            .onScrollGeometryChange(for: CGFloat.self) { geometry in
                Self.headerOffset(geometry)
            } action: { _, offset in
                scrollOffset = offset
            }

            // Sticky mini header — always present, fading in as the hero scrolls away so a header is
            // pinned at the top throughout scrolling (invisible + non-interactive at the very top, so
            // the hero's own nav bar receives taps there).
            BookDetailMiniHeader(
                opacity: headerOpacity,
                isBookmarked: isBookmarked,
                onBackTapped: { dismiss() },
                onBookmarkTapped: { bookmarks.toggle(book.title) },
                onShareTapped: { showShareSheet = true }
            )
            .opacity(headerOpacity)
            // Its buttons answer from the moment it draws. They waited for half opacity, and
            // between a 12-pt and a 31-pt scroll the hero's buttons had already slid up from under
            // the drawn ones, so a tap on the visible Back did nothing (review 2026-12-22). Both
            // bars run the same actions. Its blank part waits for a solid bar (`opacity`).
            .allowsHitTesting(headerOpacity > 0)

            // Bottom Ask AI bar. The audio player is the square at the bar's left
            // (`ChatBarAudioControl`), never a mini player stacked above the bar.
            VStack(spacing: 0) {
                Spacer()

                CaydexAIChatBar(
                    inputText: $aiInputText,
                    onSend: {
                        let text = aiInputText.trimmingCharacters(in: .whitespacesAndNewlines)
                        guard !text.isEmpty else { return }
                        aiInputText = ""
                        // Our study guide is bundled in the app, not on the backend — so BOOK
                        // is the one context that passes a client string through. Send the
                        // guide OUTLINE rather than a bare title/author pointer: grounded on
                        // our own writing, the agent discusses our guide instead of reciting
                        // its recollection of the published book (Terms of Use §8).
                        chatViewModel.startNewConversation(
                            firstMessage: text,
                            context: book.studyGuideContext(),
                            contextType: .book,
                            referenceId: String(book.curriculumOrder)
                        )
                        showAIChat = true
                    }
                )
            }
        }
        .backSwipe { dismiss() }
        // The full-screen player (this screen is a fullScreenCover above RootContainerView, whose
        // own layer it hides). "Read" opens the reading view at the core the narration is
        // currently in — for THIS book; another book's narration opens that book's reader via the
        // modifier instead.
        .globalAudioOverlay(token: compactToken, readerHost: BookReaderHost(
            curriculumOrder: book.curriculumOrder,
            openCore: { coreNumber in
                playerTargetCore = book.coreChapters.first(where: { $0.number == coreNumber })
            }
        ))
        .navigationBarHidden(true)
        .aiChatCover(isPresented: $showAIChat, viewModel: chatViewModel)
        .sheet(isPresented: $showShareSheet) {
            // Was `https://app.example.com/book/\(book.id)` — a dead host that shipped, so
            // every recipient got a broken link. There is no per-book web page to point at,
            // so the share carries the book and the app link, and nothing invented.
            ShareSheet(items: ShareContent.items("\(book.title)\nby \(book.author)"))
        }
        // Player "Read" → open the reading view for the currently-narrated core.
        .fullScreenCover(item: $playerTargetCore, onDismiss: {
            guard closeBookAfterPlayerReader else { return }
            closeBookAfterPlayerReader = false
            dismiss()
        }) { chapter in
            if let content = chapter.getDetailContent(for: book) {
                BookCoreDetailView(content: content, book: book, onFinishedBook: {
                    closeBookAfterPlayerReader = true
                    playerTargetCore = nil
                })
                .environmentObject(AudioManager.shared)
                .environment(appState)
                .environment(\.appState, appState)
            }
        }
        // Cores complete themselves as the narration plays past them, whether or not this screen is
        // open (`LearnListeningRecorder`); here that is only felt.
        .onReceive(LearnListeningRecorder.shared.didCompleteCores) { event in
            guard event.curriculumOrder == book.curriculumOrder,
                  LearnListeningRecorder.shared.claimFeedback(for: event) else { return }
            Haptics.success()
        }
        // Narration is Pro/Max: the audio ENGINE refuses a locked episode and asks for
        // an upgrade, so this presenter is what turns that into the plan sheet. Needed on
        // each screen because these are fullScreenCovers — a modifier on the presenter
        // does not reach them.
        .learnAudioPaywall()
        // A failed play or bookmark raised from inside this cover is drawn behind it otherwise.
        .errorPresentationHost()
    }
}

// MARK: - Hero Section
private struct BookDetailHeroSection: View {
    @EnvironmentObject private var audioManager: AudioManager
    let book: LibraryBook
    let onBackTapped: () -> Void
    let isBookmarked: Bool
    let onBookmarkTapped: () -> Void
    let onShareTapped: () -> Void

    var body: some View {
        VStack(spacing: 0) {
            // Navigation header
            HStack {
                // The same bar as `BookDetailMiniHeader`, which takes over once the page scrolls:
                // the same 44-pt targets. Without `.contentShape` only the glyph answered, and at
                // the top of the page this Back is the way out (review 2026-12-22).
                Button(action: onBackTapped) {
                    Image(systemName: "chevron.left")
                        .font(AppTypography.iconMedium).fontWeight(.semibold)
                        .foregroundColor(AppColors.textPrimary)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(PlainButtonStyle())

                Spacer()

                HStack(spacing: AppSpacing.md) {
                    Button(action: onBookmarkTapped) {
                        Image(systemName: isBookmarked ? "bookmark.fill" : "bookmark")
                            .font(AppTypography.iconMedium).fontWeight(.medium)
                            .foregroundColor(isBookmarked ? AppColors.primaryBlue : AppColors.textPrimary)
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(PlainButtonStyle())
                    // The fill is the only sign of the state; the same words as `BookmarkButton`.
                    .accessibilityLabel(isBookmarked ? "Remove bookmark" : "Bookmark")

                    Button(action: onShareTapped) {
                        Image(systemName: "square.and.arrow.up")
                            .font(AppTypography.iconMedium).fontWeight(.medium)
                            .foregroundColor(AppColors.textPrimary)
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(PlainButtonStyle())
                }
            }
            .padding(.horizontal, AppSpacing.md)
            .padding(.top, AppSpacing.sm)

            // Book cover
            BookDetailCoverImage(book: book)
                .padding(.top, AppSpacing.xl)
                .padding(.bottom, AppSpacing.xxl)

            // Title and author
            VStack(spacing: AppSpacing.sm) {
                Text(book.title)
                    .font(AppTypography.title)
                    .foregroundColor(AppColors.textPrimary)
                    .multilineTextAlignment(.center)
                    .lineLimit(2)

                Text(book.author)
                    .font(AppTypography.body)
                    .foregroundColor(AppColors.textSecondary)
            }
            .padding(.horizontal, AppSpacing.lg)

            // Category badges
            BookDetailBadgeRow(book: book)
                .padding(.top, AppSpacing.lg)

            // Listen Now row
            BookDetailListenRow(book: book)
                .padding(.top, AppSpacing.xl)
                .padding(.horizontal, AppSpacing.lg)
        }
    }
}

// MARK: - Book Cover Image
private struct BookDetailCoverImage: View {
    let book: LibraryBook

    var body: some View {
        ZStack {
            // Shadow layer
            RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                .fill(
                    LinearGradient(
                        colors: [
                            Color(hex: book.coverGradientStart),
                            Color(hex: book.coverGradientEnd)
                        ],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    )
                )
                .frame(width: 160, height: 220)
                .shadow(color: Color(hex: book.coverGradientStart).opacity(0.4), radius: 20, y: 10)

            // The 160x220 hero uses its own larger master, whose type was set optically
            // at that size rather than scaled up from the thumbnail.
            BookCoverImage(
                title: book.title,
                width: 160,
                height: 220,
                showsSpine: true,
                fallbackGradient: (book.coverGradientStart, book.coverGradientEnd)
            )
        }
        // The cover keeps its colours under Smart Invert (`BookCoverImage`), so its glow must too,
        // or a blue cover sat in an amber halo (review 2026-12-22).
        .accessibilityIgnoresInvertColors()
    }
}

// MARK: - Badge Row
private struct BookDetailBadgeRow: View {
    let book: LibraryBook

    var body: some View {
        HStack(spacing: AppSpacing.md) {
            // Level badge
            BookDetailBadge(
                text: book.level.rawValue,
                color: book.level.color
            )

            // Separator
            Text("|")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .accessibilityHidden(true)

            // Chapters badge
            BookDetailBadge(
                text: book.formattedChapters,
                color: AppColors.accentCyan
            )

            // Separator
            Text("|")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .accessibilityHidden(true)

            // Primary category tag
            if let firstTag = book.categoryTags.first {
                BookDetailBadge(
                    text: firstTag.rawValue,
                    color: AppColors.accentCyan
                )
            }
        }
    }
}

// MARK: - Badge Component
private struct BookDetailBadge: View {
    let text: String
    let color: Color

    var body: some View {
        Text(text)
            .font(AppTypography.bodySmallEmphasis)
            .foregroundColor(color)
    }
}

// MARK: - Listen Row
private struct BookDetailListenRow: View {
    @ObservedObject private var entitlement = LearnAudioEntitlement.shared
    @EnvironmentObject private var audioManager: AudioManager
    @ObservedObject private var progress = BookProgressStore.shared
    let book: LibraryBook

    /// True while the signed narration URL is being fetched. Drives a spinner on the play
    /// button and swallows repeat taps.
    @State private var isPreparingAudio = false

    /// This book's narration is playing or buffering, so a tap pauses it. Both, or the button shows
    /// Play while a tap cancels the start.
    private var showsPause: Bool {
        audioManager.currentEpisode?.id == bookAudioEpisode.id && audioManager.showsPauseControl
    }

    /// This book is paused part-way: Play carries on from the playhead. A narration that reached its
    /// end is also `.paused`, and "resuming" that one would start the whole book again.
    private var canResumeInPlace: Bool {
        audioManager.currentEpisode?.id == bookAudioEpisode.id
            && audioManager.hasActiveEpisode
            && audioManager.playbackState == .paused
            && audioManager.currentTime < audioManager.duration - 0.5
    }

    /// This book's narration failed part-way through playback the listener had started: a tap
    /// carries on from the playhead, so the row says "Resume". It used to say "Continue Core N" or
    /// "Listen Again" while the tap resumed mid-book at the failure point (2026-12-21). ONE
    /// definition drives both the label and the tap. A prepared-only episode that failed, or a
    /// failure at the very end, keeps the ordinary label and start.
    private var failedHere: Bool {
        audioManager.currentEpisode?.id == bookAudioEpisode.id
            && audioManager.hasActiveEpisode
            && audioManager.playbackErrorMessage != nil
            && audioManager.currentTime < audioManager.duration - 0.5
    }

    // User has progress if they've completed at least one core.
    private var hasProgress: Bool {
        progress.hasProgress(order: book.curriculumOrder)
    }

    // Every core finished — resumeCore returns the last core in this state, so "Continue Core N"
    // would wrongly point at an already-read core; show a restart affordance instead.
    private var isMastered: Bool {
        progress.isMastered(order: book.curriculumOrder, totalCores: book.chapterCount)
    }

    // The core to resume from: the first one they haven't finished yet.
    private var resumeCoreNumber: Int {
        progress.resumeCore(order: book.curriculumOrder, totalCores: book.chapterCount)
    }

    // The whole book plays as ONE narration file; we just resume at the right core's start offset.
    private var bookAudioEpisode: AudioEpisode { book.audioEpisode }

    /// Where the book was left, when that is inside the core the row names: another narration
    /// played since, or the app was closed, and the core used to start over (2026-12-21). Nil for a
    /// fully-read book. ONE value drives both the label and the start: a first listen stopped
    /// inside core 1 resumed mid-core under "Listen Now" (review 2026-12-22).
    private var savedPlaceInResumeCore: TimeInterval? {
        guard !isMastered else { return nil }
        return book.resumePoint(audioManager.savedResumePoint(for: bookAudioEpisode), inCore: resumeCoreNumber)
    }

    private var resumeStartSeconds: TimeInterval {
        // A fully-read book "Listen Again"s from the top; otherwise resume at the first unfinished core.
        if isMastered { return 0 }
        return savedPlaceInResumeCore ?? TimeInterval(book.coreStartSeconds(resumeCoreNumber) ?? 0)
    }

    // Button label based on state
    private var buttonLabel: String {
        // First, as on an article: the tap opens the plan sheet, whatever was read before. It said
        // "Continue Core 2" beside a lock. Not before the plan has been read: it may be Pro.
        if entitlement.offersPlan(for: bookAudioEpisode) {
            return "Listen with Pro"
        } else if showsPause {
            return "Now Playing"
        } else if canResumeInPlace {
            return "Resume"
        } else if failedHere {
            return "Resume"
        } else if isMastered {
            return "Listen Again"
        } else if hasProgress || savedPlaceInResumeCore != nil {
            return "Continue Core \(resumeCoreNumber)"
        } else {
            return "Listen Now"
        }
    }

    var body: some View {
        HStack(spacing: 0) {
            // Play button
            Button(action: handlePlayTapped) {
                HStack(spacing: AppSpacing.md) {
                    ZStack {
                        Circle()
                            .fill(AppColors.textPrimary)
                            .frame(width: 48, height: 48)

                        // Book narration is Pro/Max. AudioManager refuses a locked episode
                        // and raises the paywall, so the row stays tappable and reads as an
                        // offer rather than a dead play button.
                        if isPreparingAudio {
                            // The signed URL is being fetched. Without this the button reads
                            // as dead for a whole round trip on a cold launch.
                            ProgressView()
                                .progressViewStyle(.circular)
                                .tint(AppColors.background)
                        } else {
                            Image(systemName: entitlement.offersPlan(for: bookAudioEpisode)
                                  ? "lock.fill" : (showsPause ? "pause.fill" : "play.fill"))
                                .font(AppTypography.iconMedium).fontWeight(.bold)
                                .foregroundColor(AppColors.background)
                                // The nudge centers the play triangle. A lock is already centered.
                                .offset(x: showsPause || entitlement.offersPlan(for: bookAudioEpisode) ? 0 : 2)
                        }
                    }

                    VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                        Text(buttonLabel)
                            .font(AppTypography.bodyEmphasis)
                            .foregroundColor(AppColors.textPrimary)

                        Text(book.formattedAudioDuration)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textSecondary)
                    }
                }
                // The page's main action answers on its whole row: a plain button is hit only
                // where its label draws, and the gap between the disc and the words, the bands
                // above and below them and the space after the shorter line did nothing
                // (review 2026-12-22).
                .contentShape(Rectangle())
            }
            .buttonStyle(PlainButtonStyle())

            Spacer()

            // Stats
            VStack(alignment: .trailing, spacing: AppSpacing.xs) {
                HStack(spacing: AppSpacing.md) {
                    // Read time
                    HStack(spacing: AppSpacing.xs) {
                        Image(systemName: "clock")
                            .font(AppTypography.iconXS).fontWeight(.medium)
                            .foregroundColor(AppColors.textMuted)

                        Text(book.formattedReadTime)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textSecondary)
                    }

                    // Views. There is no count yet, and an eye beside nothing reads as a glitch.
                    if !book.formattedViewCount.isEmpty {
                        HStack(spacing: AppSpacing.xs) {
                            Image(systemName: "eye")
                                .font(AppTypography.iconXS).fontWeight(.medium)
                                .foregroundColor(AppColors.textMuted)

                            Text(book.formattedViewCount)
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textSecondary)
                        }
                    }
                }

                // Date
                Text(book.formattedLastUpdated)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
            }
        }
        .padding(AppSpacing.lg)
        .cardSurface(cornerRadius: AppCornerRadius.large)
    }

    private func handlePlayTapped() {
        if showsPause || canResumeInPlace {
            audioManager.togglePlayPause()
            return
        }
        // Entitlement FIRST, before any URL work. `BookAudioURLStore` returns nil for a locked
        // account, so resolving first would make the tap do nothing at all instead of raising
        // the paywall — the offer has to fire here.
        guard !entitlement.refuseIfLocked(bookAudioEpisode) else { return }
        guard !isPreparingAudio else { return }
        isPreparingAudio = true
        // After a failure, carry on from where it stopped (the label says "Resume").
        let startAt = failedHere ? audioManager.currentTime : resumeStartSeconds
        let generation = audioManager.playbackGeneration
        Task {
            defer { isPreparingAudio = false }
            do {
                // Resolves the signed URL (fetching if the memo is cold), so a paying user who
                // taps before the prefetch lands waits one request rather than hitting
                // `AudioManager.isMissingNarration`'s hard refuse.
                let episode = try await book.playableAudioEpisode()
                guard !audioManager.hasMovedOn(since: generation, from: episode) else { return }
                audioManager.play(episode, startAt: startAt)
            } catch LibraryBook.PlayableAudioFailure.notNarrated {
                // Nothing to play and nothing broken — the Listen row shouldn't have been
                // tappable. Silent by design.
            } catch LibraryBook.PlayableAudioFailure.locked {
                // The server refused narration to a plan that has ended: the plan sheet, as a
                // locked tap gets, never a connection error (2026-12-21).
                guard !audioManager.hasMovedOn(since: generation, from: bookAudioEpisode) else { return }
                entitlement.requestUpgradeForRefusedNarration()
            } catch {
                // A user-initiated action that failed: say so. A bare `return` here left the
                // spinner reverting to a play glyph with no toast, no log, no retry — the
                // silent-revert pattern auth.md §6 exists to ban. Not when they have already
                // started something else: that failure is no longer about anything on screen.
                guard !audioManager.hasMovedOn(since: generation, from: bookAudioEpisode) else { return }
                AppActions.shared.reportMutationFailure(error, action: "play book narration")
            }
        }
    }
}

// MARK: - Tab Selector
private struct BookDetailTabSelector: View {
    @Binding var selectedTab: BookDetailTab

    var body: some View {
        HStack(spacing: AppSpacing.sm) {
            ForEach(BookDetailTab.allCases, id: \.self) { tab in
                Button(action: {
                    withAnimation(.easeInOut(duration: 0.2)) {
                        selectedTab = tab
                    }
                }) {
                    Text(tab.rawValue)
                        .font(AppTypography.bodySmallEmphasis)
                        .foregroundColor(selectedTab == tab ? AppColors.textPrimary : AppColors.textMuted)
                        .padding(.horizontal, AppSpacing.lg)
                        .padding(.vertical, AppSpacing.sm)
                        .background(
                            selectedTab == tab
                                ? AppColors.cardBackgroundLight
                                : Color.clear
                        )
                        .cornerRadius(AppCornerRadius.pill)
                        // The unselected pill draws nothing but its word (a clear background takes
                        // no touches): the whole pill answers (review 2026-12-22).
                        .contentShape(Capsule())
                }
                .buttonStyle(PlainButtonStyle())
                // The pill is the only sign of the selected tab.
                .accessibilityAddTraits(selectedTab == tab ? .isSelected : [])
            }

            Spacer()
        }
        .padding(.horizontal, AppSpacing.lg)
    }
}

// MARK: - About Content
private struct BookDetailAboutContent: View {
    let book: LibraryBook

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xxl) {
            // Why this book section
            VStack(alignment: .leading, spacing: AppSpacing.md) {
                Text("Why this book?")
                    .font(AppTypography.headingSmall)
                    .foregroundColor(AppColors.textPrimary)

                Text(book.whyThisBook)
                    .font(AppTypography.body)
                    .foregroundColor(AppColors.textSecondary)
                    .lineSpacing(4)
            }

            // Author section
            VStack(alignment: .leading, spacing: AppSpacing.md) {
                Text("The Author")
                    .font(AppTypography.headingSmall)
                    .foregroundColor(AppColors.textPrimary)

                BookDetailAuthorCard(author: book.authorDetail)
            }
        }
        .padding(.horizontal, AppSpacing.lg)
        .padding(.top, AppSpacing.xl)
    }
}

// MARK: - Author Card
private struct BookDetailAuthorCard: View {
    let author: BookAuthor

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Author header
            HStack(spacing: AppSpacing.md) {
                // Avatar
                ZStack {
                    Circle()
                        .fill(
                            LinearGradient(
                                colors: author.avatarGradientColors.map { Color(hex: $0) },
                                startPoint: .topLeading,
                                endPoint: .bottomTrailing
                            )
                        )
                        .frame(width: 56, height: 56)

                    Text(author.name.prefix(1))
                        .font(AppTypography.title)
                        .foregroundColor(AppColors.textOnAccent)
                }

                VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                    Text(author.name)
                        .font(AppTypography.bodyEmphasis)
                        .foregroundColor(AppColors.textPrimary)

                    Text(author.title)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textSecondary)
                }
            }

            // Bio
            Text(author.bio)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .lineSpacing(3)
        }
        .padding(AppSpacing.lg)
        .cardSurface(cornerRadius: AppCornerRadius.large)
    }
}

// MARK: - Core Content
private struct BookDetailCoreContent: View {
    @Environment(\.appState) private var appState
    let book: LibraryBook
    /// Raised once the reader's whole-book finale has closed the reader — asks the BOOK to close too.
    var onBookFinished: (() -> Void)?

    @State private var selectedChapter: BookCoreChapter?

    /// Set by the reader's finale so `onDismiss` below closes the book as well — but ONLY after the
    /// reader's own dismissal has actually finished. Dismissing both covers in the same runloop
    /// turn collapses them into one transition with the reader still drawn on top of it, and can
    /// leave this nested `item` binding unreconciled (which surfaces as "Attempt to present while a
    /// presentation is in progress" on the NEXT book open). `onDismiss` is the exact "the first one
    /// is gone" hook; the flag is what keeps an ordinary X-button close from taking the book with it.
    @State private var closeBookAfterReader = false

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xxl) {
            // Core Chapters Section (with progress tracking)
            CoreChaptersSection(
                chapters: book.coreChapters,
                curriculumOrder: book.curriculumOrder,
                onChapterTapped: { chapter in
                    selectedChapter = chapter
                }
            )

            // Discussion Section removed — the reviews it rendered were invented
            // (see the note on LibraryBook.sampleData). `DiscussionSection` is kept
            // for when a real review feature exists to feed it.

            // Attribution. The screen shows the real title, author and author bio right above
            // this, so the line has to be explicit that this is our own writing about the book
            // rather than the book itself or an authorised edition — but it does NOT need to
            // repeat the title and author to do it, which is what the previous five-sentence
            // version did. Non-affiliation, whose rights the book is, and the AI narration now
            // live in the "Book Guides" card of DisclaimersView, which "Details" opens.
            AnalysisDisclaimerText.book
                .padding(.top, AppSpacing.md)
        }
        .padding(.horizontal, AppSpacing.lg)
        .padding(.top, AppSpacing.xl)
        .fullScreenCover(item: $selectedChapter, onDismiss: {
            guard closeBookAfterReader else { return }
            closeBookAfterReader = false
            onBookFinished?()
        }) { chapter in
            if let content = chapter.getDetailContent(for: book) {
                BookCoreDetailView(content: content, book: book, onFinishedBook: {
                    closeBookAfterReader = true
                    selectedChapter = nil
                })
                .environmentObject(AudioManager.shared)
                .environment(appState)
                .environment(\.appState, appState)
            }
        }
    }
}

// MARK: - Key Highlights Section
private struct KeyHighlightsSection: View {
    let highlights: [BookKeyHighlight]

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            Text("Key Highlights")
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)

            VStack(spacing: AppSpacing.md) {
                ForEach(highlights) { highlight in
                    KeyHighlightCard(highlight: highlight)
                }
            }
        }
    }
}

// MARK: - Key Highlight Card
private struct KeyHighlightCard: View {
    let highlight: BookKeyHighlight

    var body: some View {
        HStack(alignment: .top, spacing: AppSpacing.md) {
            // Icon
            ZStack {
                Circle()
                    .fill(Color(themedHex: highlight.iconColor, role: .graphic, fallback: AppColors.primaryBlue).opacity(0.15))
                    .frame(width: 40, height: 40)

                Image(systemName: highlight.iconName)
                    .font(AppTypography.iconDefault).fontWeight(.semibold)
                    // A meaningful glyph on a card is TEXT (4.5), not a chart mark (3.0).
                    // The 0.15 tint behind it stays `.graphic` — it carries no ink.
                    .foregroundColor(Color(themedHex: highlight.iconColor, role: .text, fallback: AppColors.primaryBlue))
            }

            // Content
            VStack(alignment: .leading, spacing: AppSpacing.xs) {
                Text(highlight.title)
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textPrimary)

                Text(highlight.description)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
                    .lineSpacing(2)
            }

            Spacer(minLength: 0)
        }
        .padding(AppSpacing.md)
        .cardSurface(cornerRadius: AppCornerRadius.medium)
    }
}

// MARK: - Core Chapters Section (Timeline Style)
private struct CoreChaptersSection: View {
    @ObservedObject private var progress = BookProgressStore.shared
    let chapters: [BookCoreChapter]
    let curriculumOrder: Int
    var onChapterTapped: ((BookCoreChapter) -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Timeline layout
            VStack(spacing: 0) {
                ForEach(Array(chapters.enumerated()), id: \.element.id) { index, chapter in
                    CoreChapterTimelineRow(
                        chapter: chapter,
                        startTimeLabel: startTimeLabel(for: chapter),
                        isLast: index == chapters.count - 1,
                        isCompleted: progress.isCompleted(order: curriculumOrder, core: chapter.number),
                        onTapped: {
                            onChapterTapped?(chapter)
                        }
                    )
                }
            }
        }
    }

    /// Where this core starts within the single book narration ("M:SS", "H:MM:SS" past an hour,
    /// the player's own clock), or nil if the book has no narration yet. Shown under the core
    /// number in the timeline. The start is already rounded DOWN into the silence before the
    /// core (gen_book_audio_swift.py), so it is shown as is.
    private func startTimeLabel(for chapter: BookCoreChapter) -> String? {
        guard let secs = BookAudioInfo.byOrder[curriculumOrder]?.coreStartSeconds[chapter.number] else {
            return nil
        }
        return AudioClock.label(seconds: secs)
    }
}

// MARK: - Core Chapter Timeline Row
private struct CoreChapterTimelineRow: View {
    let chapter: BookCoreChapter
    var startTimeLabel: String? = nil
    let isLast: Bool
    let isCompleted: Bool
    var onTapped: (() -> Void)?

    private let completedColor = Color(lightHex: "0F766E", darkHex: "2DD4BF") // Teal color for completed
    /// An unfinished core's number and ring. An opaque text token, never a faded teal: at 50% the
    /// number measured 2.08:1 light / 3.26:1 dark on the page (2026-12-21). Done vs not done stays
    /// a filled-vs-outline difference.
    private let uncompletedColor = AppColors.textMuted
    /// The same teal as a FILL carrying `textOnAccent`. `completedColor` lightens to
    /// #2DD4BF in dark, where white on it is 1.86:1 — the `*Fill` contract (one value,
    /// both modes) applies to an ad-hoc colour exactly as it does to a palette token.
    private let completedFill = Color(lightHex: "0F766E", darkHex: "0F766E")
    private let lineColor = Color(lightHex: "0F766E", darkHex: "2DD4BF").opacity(0.5) // Subtle dark line
    private let badgeSize: CGFloat = 32

    var body: some View {
        Button(action: { onTapped?() }) {
            HStack(alignment: .top, spacing: AppSpacing.lg) {
                // Timeline column: number badge, its start timestamp, then the connecting line.
                VStack(spacing: AppSpacing.xxs) {
                    // Number badge - filled or outline based on completion
                    ZStack {
                        if isCompleted {
                            // Filled badge for completed/current chapters
                            Circle()
                                .fill(completedFill)
                                .frame(width: badgeSize, height: badgeSize)
                        } else {
                            // Outline-only badge for unread chapters
                            Circle()
                                .strokeBorder(uncompletedColor, lineWidth: 1)
                                .frame(width: badgeSize, height: badgeSize)
                        }

                        Text("\(chapter.number)")
                            .font(AppTypography.label).fontWeight(.bold)
                            .foregroundColor(isCompleted ? AppColors.textOnAccent : uncompletedColor)
                    }
                    .frame(width: badgeSize, height: badgeSize)

                    // Where this core starts in the book narration (e.g. "2:37")
                    if let startTimeLabel {
                        Text(startTimeLabel)
                            .font(AppTypography.captionTiny)
                            .monospacedDigit()
                            .foregroundColor(isCompleted ? completedColor : AppColors.textMuted)
                    }

                    // Connecting line fills the remaining height down to the next badge
                    if !isLast {
                        Rectangle()
                            .fill(lineColor)
                            .frame(width: 1)
                            .frame(maxHeight: .infinity)
                    }
                }
                .frame(width: 44)

                // Content column
                VStack(alignment: .leading, spacing: AppSpacing.xs) {
                    HStack {
                        Text(chapter.title)
                            .font(AppTypography.bodyEmphasis)
                            .foregroundColor(AppColors.textPrimary)

                        Spacer()

                        // Chevron indicator
                        Image(systemName: "chevron.right")
                            .font(AppTypography.iconXS).fontWeight(.semibold)
                            .foregroundColor(AppColors.textMuted)
                            .accessibilityHidden(true)
                    }

                    Text(chapter.description)
                        .font(AppTypography.bodySmall)
                        .foregroundColor(AppColors.textSecondary)
                        .lineSpacing(4)
                        .fixedSize(horizontal: false, vertical: true)
                        .multilineTextAlignment(.leading)
                }
                .padding(.bottom, isLast ? 0 : AppSpacing.xxl)
            }
            // On the ROW, not on the content column: the timeline column is a
            // 44pt frame plus 16pt of HStack spacing, so a shape on the inner
            // VStack would leave the numbered chapter badge — the most obvious
            // thing to press — dead.
            .contentShape(Rectangle())
        }
        .buttonStyle(PlainButtonStyle())
        // The filled badge is the only sign a core is done, and VoiceOver cannot see a fill.
        .accessibilityValue(isCompleted ? "Completed" : "Not completed")
    }
}

// MARK: - Discussion Section
private struct DiscussionSection: View {
    let discussions: [BookDiscussion]

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Header
            HStack {
                Text("Discussion")
                    .font(AppTypography.headingSmall)
                    .foregroundColor(AppColors.textPrimary)

                Spacer()

                Button(action: {}) {
                    Text("See All")
                        .font(AppTypography.bodySmallEmphasis)
                        .foregroundColor(AppColors.accentCyan)
                }
                .buttonStyle(PlainButtonStyle())
            }

            // Discussion cards
            VStack(spacing: AppSpacing.md) {
                ForEach(discussions) { discussion in
                    DiscussionCard(discussion: discussion)
                }
            }
        }
    }
}

// MARK: - Discussion Card
private struct DiscussionCard: View {
    let discussion: BookDiscussion

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            // Header with avatar, name, date, and rating
            HStack(spacing: AppSpacing.md) {
                // Avatar
                ZStack {
                    Circle()
                        .fill(
                            LinearGradient(
                                // `.fill`: an opaque avatar circle carrying an initial in
                                // `textOnAccent`. Both stops are opaque, so the clamp's
                                // certification survives compositing.
                                colors: discussion.authorAvatarGradient.map {
                                    Color(themedHex: $0, role: .fill, fallback: AppColors.primaryFill)
                                },
                                startPoint: .topLeading,
                                endPoint: .bottomTrailing
                            )
                        )
                        .frame(width: 36, height: 36)

                    Text(discussion.authorName.prefix(1))
                        .font(AppTypography.bodySmall).fontWeight(.bold)
                        .foregroundColor(AppColors.textOnAccent)
                }

                // Name and date
                VStack(alignment: .leading, spacing: 2) {
                    Text(discussion.authorName)
                        .font(AppTypography.bodySmallEmphasis)
                        .foregroundColor(AppColors.textPrimary)

                    Text(discussion.formattedDate)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                }

                Spacer()

                // Star rating
                HStack(spacing: 2) {
                    ForEach(1...5, id: \.self) { star in
                        Image(systemName: star <= discussion.rating ? "star.fill" : "star")
                            .font(AppTypography.iconTiny)
                            .foregroundColor(star <= discussion.rating ? AppColors.caution : AppColors.textMuted)
                    }
                }
            }

            // Content
            Text(discussion.content)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .lineSpacing(3)
        }
        .padding(AppSpacing.lg)
        .cardSurface(cornerRadius: AppCornerRadius.large)
    }
}

// MARK: - Mini Header
// Sticky top bar pinned over the scroll content. Its icon layout/sizing/positions mirror the hero
// section's nav row exactly (chevron left; bookmark + share right; 44pt tap targets; same paddings)
// so that as the hero nav scrolls away and this fades in, it reads as the SAME bar simply gaining a
// solid background — no visual jump and no title (matches the screen's top bar). The background
// ignores the top safe area so it covers the status bar while content scrolls underneath.
private struct BookDetailMiniHeader: View {
    /// How far the bar has faded in (0...1).
    let opacity: Double
    let isBookmarked: Bool
    let onBackTapped: () -> Void
    let onBookmarkTapped: () -> Void
    let onShareTapped: () -> Void

    var body: some View {
        HStack {
            // Back button
            // `.contentShape` after each 44-pt frame: a button is hit only where its label draws,
            // so without it only the glyph itself answered a tap.
            Button(action: onBackTapped) {
                Image(systemName: "chevron.left")
                    .font(AppTypography.iconMedium).fontWeight(.semibold)
                    .foregroundColor(AppColors.textPrimary)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(PlainButtonStyle())

            Spacer()

            // Actions
            HStack(spacing: AppSpacing.md) {
                Button(action: onBookmarkTapped) {
                    Image(systemName: isBookmarked ? "bookmark.fill" : "bookmark")
                        .font(AppTypography.iconMedium).fontWeight(.medium)
                        .foregroundColor(isBookmarked ? AppColors.primaryBlue : AppColors.textPrimary)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(PlainButtonStyle())
                .accessibilityLabel(isBookmarked ? "Remove bookmark" : "Bookmark")

                Button(action: onShareTapped) {
                    Image(systemName: "square.and.arrow.up")
                        .font(AppTypography.iconMedium).fontWeight(.medium)
                        .foregroundColor(AppColors.textPrimary)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(PlainButtonStyle())
            }
        }
        .padding(.horizontal, AppSpacing.md)
        .padding(.top, AppSpacing.sm)
        .background(
            AppColors.background
                .shadow(color: AppColors.shadowAmbient, radius: 4, y: 2)
                .ignoresSafeArea(edges: .top)
                // A faint bar lets a tap on its blank part through to the hero beneath it; a
                // solid one keeps the page under it from taking taps.
                .allowsHitTesting(opacity > 0.5)
        )
    }
}

// MARK: - Safe Array Subscript
private extension Array {
    subscript(safe index: Int) -> Element? {
        indices.contains(index) ? self[index] : nil
    }
}

// MARK: - Preview
#Preview {
    @Previewable @StateObject var audioManager = AudioManager.shared

    BookDetailView(book: LibraryBook.sampleData[0])
        .environmentObject(audioManager)
}
