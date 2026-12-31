//
//  InvestorJourneyView.swift
//  ios
//
//  The Investor Journey - Full learning journey screen from Novice to Master
//

import SwiftUI

struct InvestorJourneyView: View {
    @StateObject private var viewModel = InvestorJourneyViewModel()
    @Environment(\.dismiss) private var dismiss
    private let scrollToNextLesson: Bool
    @Namespace private var lessonNamespace

    // Its OWN ChatViewModel, like every other .aiChatCover host: sharing the Wiser tab's
    // resumable thread would clobber it. Caller-owned so "resume last conversation" works.
    @StateObject private var chatViewModel = ChatViewModel()
    @State private var showChat = false
    /// The open lesson reached its last card. Only then does closing it count as a good moment.
    @State private var lessonFinished = false
    @State private var reviewTrigger = 0
    /// Chosen on a lesson's last card, opened once that lesson's cover is gone. Never swapped under
    /// the open cover: both lessons share one narrator, and the old one stops it as it leaves.
    @State private var nextLessonTitle: String?
    /// The lesson this page was opened for (picked in Wiser's search). Cleared as it opens, so
    /// that closing it leaves the learner here instead of opening it again.
    @State private var requestedLesson: String?

    init(scrollToNextLesson: Bool = false, openLesson: String? = nil) {
        self.scrollToNextLesson = scrollToNextLesson
        _requestedLesson = State(initialValue: openLesson)
    }

    var body: some View {
        ZStack {
            // Background
            AppColors.background
                .ignoresSafeArea()

            // Main content
            VStack(spacing: 0) {
                // Header
                InvestorJourneyHeader(
                    completedLessons: viewModel.totalLessonsCompleted,
                    totalLessons: viewModel.totalLessons,
                    onBackTapped: {
                        dismiss()
                    }
                )

                // Scrollable content
                ScrollViewReader { proxy in
                    ScrollView(showsIndicators: false) {
                        // A plain VStack, NOT LazyVStack - see HomeDashboardView.content for the full write-up.
                        // The direct children here are a fixed, hand-written list, so laziness bought nothing,
                        // while a lazy stack whose child RESIZES IN PLACE re-walks its predecessor chain and can
                        // wedge the main thread at 100% inside LazySubviewPlacements -> _ViewList_Node.applyNodes.
                        //
                        // Four `if let getLevelProgress(...)` sections populate from JourneyProgressStore.hydrate().
                        // NOTE: renders LessonImageSlot (AsyncImage) eagerly now - bounded at 27 lessons, measured.
                        //
                        // Sections are identified by their LEVEL, never `LevelProgress.id`: that UUID is new
                        // on every rebuild, which recreated each section (its lesson row jumped back to
                        // lesson 1 after every lesson) and left the scroll below aiming at a dead id.
                        VStack(spacing: AppSpacing.xxl) {
                            // Level 1: Foundation
                            if let foundationLevel = viewModel.getLevelProgress(for: .foundation) {
                                InvestorJourneyLevelSection(
                                    levelProgress: foundationLevel,
                                    onLessonTap: { lesson in
                                        viewModel.selectLesson(lesson)
                                    }
                                )
                                .id(foundationLevel.level)
                            }

                            // Level 2: Analysis
                            if let analysisLevel = viewModel.getLevelProgress(for: .analysis) {
                                InvestorJourneyLevelSection(
                                    levelProgress: analysisLevel,
                                    onLessonTap: { lesson in
                                        viewModel.selectLesson(lesson)
                                    }
                                )
                                .id(analysisLevel.level)
                            }

                            // Chat with book prompt (between Level 2 and 3)
                            ChatWithBookPromptCard(
                                bookTitle: viewModel.deepDiveBook.title
                            ) {
                                handleChatWithBook()
                            }
                            .padding(.horizontal, AppSpacing.lg)

                            // Level 3: Strategies
                            if let strategiesLevel = viewModel.getLevelProgress(for: .strategies) {
                                InvestorJourneyLevelSection(
                                    levelProgress: strategiesLevel,
                                    onLessonTap: { lesson in
                                        viewModel.selectLesson(lesson)
                                    }
                                )
                                .id(strategiesLevel.level)
                            }

                            // Level 4: Mastery
                            if let masteryLevel = viewModel.getLevelProgress(for: .mastery) {
                                InvestorJourneyLevelSection(
                                    levelProgress: masteryLevel,
                                    onLessonTap: { lesson in
                                        viewModel.selectLesson(lesson)
                                    }
                                )
                                .id(masteryLevel.level)
                            }

                            // Study Schedule section
                            // ⚠️ The Study Schedule section is intentionally NOT rendered.
                            // Every control in it was inert: both time rows were empty
                            // closures with a "show time picker" comment, and the section
                            // wrote straight through a `@Binding`, so
                            // `InvestorPathViewModel.updateMorningSessionTime` /
                            // `updateReviewTime` / `toggleDailyReminder` were never called
                            // and `saveSchedule()` never ran — the toggle reset to its
                            // default the moment the `@StateObject` was recreated.
                            //
                            // "Daily Reminder" is the part that made this worse than dead
                            // UI: it promises a notification, and there is no such kind in
                            // `notification_kinds.py` (9 kinds, none of them a study
                            // reminder), so nothing could ever have been scheduled. Adding
                            // one is a feature with a registry entry, a preference key, a
                            // sender and a settings toggle — not a bug fix. The organism
                            // and the ViewModel methods are left in place, ready for it.

                            // Inspirational quote
                            InvestorQuoteCard(quote: viewModel.quote)
                                .padding(.horizontal, AppSpacing.lg)

                            // Bottom padding for safe area
                            Color.clear.frame(height: AppSpacing.xxxl)
                        }
                        .padding(.top, AppSpacing.md)
                    }
                    .refreshable {
                        await viewModel.refresh()
                    }
                    // Room for the floating mini player, so the quote card scrolls clear of it.
                    .miniPlayerSafeArea()
                    .onAppear {
                        guard scrollToNextLesson else { return }
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) {
                            // Read HERE, not before the delay: a rebuild in between can move it.
                            guard let nextLevel = nextLessonLevel else { return }
                            withAnimation {
                                proxy.scrollTo(nextLevel, anchor: .top)
                            }
                        }
                    }
                }
            }

            // Loading overlay
            if viewModel.isLoading {
                LoadingOverlay()
            }
        }
        .navigationBarHidden(true)
        // Narrow: the lesson rows scroll sideways.
        .backSwipe(edgeWidth: BackSwipe.narrowEdgeWidth) { dismiss() }
        .aiChatCover(isPresented: $showChat, viewModel: chatViewModel)
        .task { await openRequestedLesson() }
        // A PUSH that Learn keeps on a widget or push tap, so Learn's reset never reaches these
        // two covers: without its own, the tap would land underneath the lesson or the chat.
        .onPresentationReset {
            requestedLesson = nil
            showChat = false
            nextLessonTitle = nil   // the tap asked for another screen, not for a lesson
            viewModel.showLessonStory = false
        }
        // The lesson chat belongs to the account that opened it (auth.md §7, security audit
        // ISO-1): a sign-out or an account switch closes it and drops its thread and history.
        .reloadOnIdentityChange { _ in
            showChat = false
            chatViewModel.resetForIdentityChange()
        }
        .fullScreenCover(isPresented: $viewModel.showLessonStory, onDismiss: {
            viewModel.lessonStoryDidClose()
            lessonFinished = false
            if let title = nextLessonTitle {
                nextLessonTitle = nil
                viewModel.selectLesson(titled: title)
                return   // the moment to ask for a rating is when the learner stops
            }
            if ReviewPromptStore.shared.takeFreshMoment() { reviewTrigger += 1 }
        }) {
            if let lesson = viewModel.selectedLesson {
                LessonTopicCardView(
                    storyContent: viewModel.getStoryContent(for: lesson),
                    onDismiss: {
                        if lessonFinished { ReviewPromptStore.shared.noteMoment() }
                        viewModel.dismissLessonStory()
                    },
                    onCTATapped: { destination in
                        // `handleCTANavigation` closes the lesson itself, once the chat is seeded.
                        handleCTANavigation(destination, lessonTitle: lesson.title)
                    },
                    onLessonCompleted: {
                        viewModel.markSelectedLessonCompleted()
                        lessonFinished = true
                    },
                    onAskAI: {
                        handleAskAboutLesson(lesson)
                    },
                    nextLessonTitle: viewModel.nextLessonTitle(after: lesson),
                    onNextLesson: {
                        nextLessonTitle = viewModel.nextLessonTitle(after: lesson)
                        if lessonFinished { ReviewPromptStore.shared.noteMoment() }
                        viewModel.dismissLessonStory()
                    }
                )
            }
        }
        .reviewPrompt(after: reviewTrigger)
    }

    /// Opens the lesson this page was opened for, once the page has slid in. A title the server has
    /// dropped since opens nothing: the page itself is still the right place to look for it.
    private func openRequestedLesson() async {
        guard requestedLesson != nil else { return }
        try? await Task.sleep(for: .seconds(0.6))
        // Left already, or a tap in the meantime asked for something else.
        guard !Task.isCancelled, let title = requestedLesson else { return }
        requestedLesson = nil
        guard !viewModel.showLessonStory, !showChat else { return }
        viewModel.selectLesson(titled: title)
    }

    /// The level holding the first unfinished lesson — where "Resume Lessons" lands.
    private var nextLessonLevel: JourneyLevel? {
        viewModel.levels.first { $0.firstIncompleteLessonId != nil }?.level
    }

    /// Seeds the shared chat from an open lesson, then swaps the lesson for the chat.
    ///
    /// An earlier Journey chat may still be answering, and then the seed is refused. The chat opens
    /// anyway, on that answer, with the new question waiting in its input (`refusedQuestion`).
    /// Resetting the chat first threw the running answer away: the server saves a question and its
    /// answer together at the end, so an abandoned one is in no history.
    private func openChatFromLesson(seed: () -> Bool) {
        if !seed() {
            print("ℹ️ [InvestorJourneyView] an earlier answer is still running; the question waits in the input")
        }
        viewModel.dismissLessonStory()
        showChat = true
    }

    /// Seeds a chat about the Journey's deep-dive book.
    ///
    /// Replaces a `print()` that shipped as a dead button. Reads the title from the
    /// ViewModel so the card's label and this seed cannot drift apart.
    private func handleChatWithBook() {
        let book = viewModel.deepDiveBook
        // OPENS the chat, empty and grounded — no auto-sent question. Unlike the seeding
        // path there is no in-flight guard to lose to: preparing always takes, and it
        // deliberately replaces whatever the shared view model was holding, because that is
        // what tapping this card asks for. An answer still being written is dropped (and its
        // credit returned); a finished one is in history.
        guard let library = LibraryBook.sampleData.first(
            where: { $0.curriculumOrder == book.curriculumOrder }
        ) else {
            chatViewModel.prepareGroundedConversation()
            showChat = true
            return
        }
        chatViewModel.prepareGroundedConversation(
            context: library.studyGuideContext(),
            contextType: .book,
            referenceId: String(library.curriculumOrder)
        )
        showChat = true
    }

    /// Seeds a chat grounded on the lesson just finished.
    ///
    /// ⚠️ The reference is the lesson TITLE, not `lesson.id`: that id is a client-side
    /// `UUID()` regenerated on every launch and unknown to the backend, so sending it
    /// would never resolve. `ChatContextResolver._resolve_journey_lesson` matches on the
    /// backend id OR the title, and the title is the only value both sides share.
    ///
    /// This is the FIRST caller of `.journeyLesson`. The backend branch has been built,
    /// tested and deployed all along with nothing on iOS ever sending it.
    private func handleAskAboutLesson(_ lesson: Lesson) {
        // `context:` is a deliberate fallback, not redundancy. The backend resolves the
        // grounding block from the LIVE journey catalog; if that is unseeded or degrades to
        // `lessons: []`, `_resolve_journey_lesson` returns None and `resolve` falls back to
        // `client_context`. Without this the model would receive nothing while the UI still
        // showed a "Grounded on Lesson" chip — an answer that overclaims what it read.
        openChatFromLesson {
            // Already asked: show that answer. The same question again is another credit for nothing.
            if chatViewModel.isAnswering(contextType: .journeyLesson, referenceId: lesson.title) {
                return true
            }
            return chatViewModel.startNewConversation(
                firstMessage: "Explain \"\(lesson.title)\" in simple terms.",
                context: "The user just finished the lesson \"\(lesson.title)\". \(lesson.description)",
                contextType: .journeyLesson,
                referenceId: lesson.title
            )
        }
    }

    /// Acts on the lesson-completion CTA.
    ///
    /// Every arm of this used to be a bare `print()`, so in release the lesson simply closed
    /// and the advertised destination was never reached — the same dead-button class that was
    /// already fixed once for the deep-dive book card and left in place here.
    ///
    /// All six route into Cay AI rather than to another tab, deliberately. There is no
    /// cross-tab navigation affordance in the app (the tab selection is `@State` in
    /// `ContentView`, not routable from a Learn sub-screen), and two of the destinations name
    /// features that do not exist at all — there is no quiz engine and no video player. Chat
    /// is a real, reachable destination that is already wired on this screen, and it can
    /// genuinely do each of these things. Seeds are written so the answer continues the
    /// lesson rather than restating it.
    private func handleCTANavigation(_ destination: LessonCTADestination, lessonTitle: String?) {
        let lesson = lessonTitle.map { " I just finished the lesson \"\($0)\"." } ?? ""
        let seed: String
        switch destination {
        case .analyzeStock:
            seed = "Walk me through how to analyse a stock, step by step.\(lesson)"
        case .viewPortfolio:
            seed = "How should I think about reviewing a portfolio as a whole?\(lesson)"
        case .practiceQuiz:
            seed = lessonTitle.map { "Quiz me on \"\($0)\" — ask me one question at a time." }
                ?? "Quiz me on what I have been learning — one question at a time."
        case .readArticle(let articleId):
            seed = "Explain the key ideas in \"\(articleId)\".\(lesson)"
        case .watchVideo(let videoId):
            seed = "Explain \"\(videoId)\" to me.\(lesson)"
        case .custom(let action):
            seed = "\(action)\(lesson)"
        }
        openChatFromLesson { chatViewModel.startNewConversation(firstMessage: seed) }
    }
}

#Preview {
    InvestorJourneyView()
        .environment(AppState())   // `.reloadOnIdentityChange` reads @Environment(AppState.self)
}
