"""Investor Journey deep check, 2026-12-20: the iOS half, as source scans (there is no XCTest target).

The rules that can run are executed in `test_ios_lesson_narration_policy.py`. This file pins that the
views, stores and chat really use them. Every check is also run against a broken copy of the source
(`MUTANTS`), so none of them can pass on nothing.
"""
import re
from pathlib import Path

import pytest

IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
FILES = {
    "store": "Services/JourneyContentStore.swift",
    "voice": "Services/AIVoiceManager.swift",
    "cache": "Core/Services/LearnAudioCache.swift",
    "ended": "Services/EndedLearnProgress.swift",
    "state": "Core/State/AppState.swift",
    "story": "Views/Organisms/LessonTopicCardView.swift",
    "row": "Views/Organisms/InvestorJourneyLevelSection.swift",
    "card": "Views/Molecules/LessonCard.swift",
    "content": "Views/Molecules/LessonContentCard.swift",
    "done": "Views/Molecules/LessonCompletionCard.swift",
    "item": "Views/Molecules/JourneyItemRow.swift",
    "step": "Views/Atoms/JourneyStepIndicator.swift",
    "bar": "Views/Atoms/LessonStoryProgressBar.swift",
    "badge": "Views/Atoms/LessonStatusBadge.swift",
    "section": "Views/Organisms/InvestorJourneySection.swift",
    "journey": "Views/Screens/InvestorJourneyView.swift",
    "learn": "Views/Screens/LearnView.swift",
    "learnvm": "ViewModels/LearnViewModel.swift",
    "vm": "ViewModels/InvestorPathViewModel.swift",
    "chat": "ViewModels/ChatViewModel.swift",
    "screen": "Views/Screens/AIChatScreen.swift",
    "subject": "Models/ChatConversationModels.swift",
}


def _code(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return " ".join(re.sub(r"(^|\s)//.*$", r"\1", text, flags=re.M).split())


def _sources() -> dict[str, str]:
    return {k: _code((IOS / p).read_text()) for k, p in FILES.items()}


def _block(src: str, anchor: str) -> str:
    start = src.index("{", src.index(anchor) + len(anchor) - 1)
    depth = 0
    for i in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start:i + 1]
    raise AssertionError(f"unbalanced after {anchor}")


def _order(body: str, *parts: str) -> None:
    at = -1
    for part in parts:
        found = body.find(part, at + 1)
        assert found > at, f"missing or out of order: {part}"
        at = found


# ── The sound of a lesson ────────────────────────────────────────────────────

def narration_is_looked_up_when_the_card_starts(s):
    body = _block(s["story"], "private func startReadingCurrentCard()")
    _order(body, "JourneyContentStore.shared.narration(", "voiceManager.playClip(named: clip",
           "readAlong: narration.readAlong")
    assert "currentCard.audioClip" not in body and "currentCard.readAlongWords" not in body
    assert "lessonTitle: lesson.title" in s["vm"], "the lookup has no key"
    fn = _block(s["store"], "func narration(forLessonTitled title: String?, card: LessonTopicCard)"
                            " -> (clip: String?, readAlong: [ReadAlongWord]?)")
    assert "$0.audioText == text" in fn, "a reworded card would play a recording of other words"
    assert "clip == stored.audioClip" in fn and "return (clip, stored.readAlongWords)" in fn, (
        "timings belong to one recording: never a clip from here with timings from there")


def a_refresh_never_swaps_good_urls_for_dead_ones(s):
    body = _block(s["store"], "private func loadRemote() async")
    assert "LessonClipURL.merged(incoming: card.audioUrl, held: same)" in body
    assert "LessonClipURL.replacement(for: stale" in _block(s["store"], "func refreshedClipURL(matching stale: String) -> String?")


def old_content_is_fetched_again(s):
    body = _block(s["store"], "func prefetch() async")
    assert "Date().timeIntervalSince(loadedAt) > Self.maxContentAge" in body
    assert "if !loaded.isEmpty { loadedAt = Date() }" in s["store"]
    hours = int(re.search(r"maxContentAge: TimeInterval = (\d+) \* 3600", s["store"]).group(1))
    assert hours <= 16, "a served signature has at least 18 h left, less the fallback's older ones"


def a_repeated_title_opens_the_row_it_lists(s):
    body = _block(s["store"], "private func loadRemote() async")
    _order(body, "Self.readingOrder(", "for lesson in rows", "!story.cards.isEmpty else { continue }",
           "guard loaded[lesson.title] == nil else", "loaded[lesson.title] = ")


def no_missing_picture_box_offline(s):
    assert "&& UIImage(named: name) != nil) ? name : nil" in _block(s["store"], "private func applyBundled(")


def a_failed_clip_tries_the_cheap_ways_first(s):
    body = _block(s["voice"], "private func handleClipLoadFailed()")
    _order(body, "guard isPlaying else", "triedRecoveries.insert(.stream)",
           "refreshedClipURL(matching: name)", "triedRecoveries.insert(.storedURL)",
           "LessonNarrationPolicy.mayRefresh(", "triedRecoveries.insert(.refresh)", "forceRefresh()")
    assert "playClip(" not in body, "playClip gives a new budget: a dead clip would loop for ever"
    play = _block(s["voice"], "func playClip(")
    assert "triedRecoveries = []" in play and "startClip(" in play
    assert "triedRecoveries = []" not in _block(s["voice"], "private func startClip(")


def an_offline_lesson_finds_its_stored_clips(s):
    start = _block(s["voice"], "private func startClip(")
    _order(start, 'withExtension: "m4a")', "LearnAudioCache.shared.cachedJourneyClip(named: name)")
    assert "invalidateJourneyClip(named: failedName)" in _block(s["voice"], "private func handleClipLoadFailed()")
    assert 'return "journey-media/audio/\\(name).m4a"' in s["cache"]


def silence_is_shown_as_loading(s):
    waiting = _block(s["voice"], "private func updateBuffering()")
    assert "isPlaying" in waiting and ".waitingToPlayAtSpecifiedRate" in waiting
    assert "isRecoveringClip" in waiting
    assert "isPlaying = false" not in waiting, "pausing a loading clip relies on isPlaying"
    timeout = _block(s["voice"], "private func armFirstSoundTimeout()")
    for part in ("self.playbackGeneration == generation", "self.isPlaying", "<= 0"):
        assert part in timeout, part
    teardown = _block(s["voice"], "private func teardownPlayer()")
    assert "stallObserver?.invalidate()" in teardown and "firstSoundTask?.cancel()" in teardown
    assert "isRecoveringClip" in _block(s["voice"], "case .began:") if "case .began: {" in s["voice"] else True
    assert re.search(r"wasPlayingBeforeInterruption = isPlaying && \([^)]*isRecoveringClip\)", s["voice"])


def voiceover_gets_one_voice_and_a_position(s):
    appear = _block(s["story"], ".onAppear")
    _order(appear, "if UIAccessibility.isVoiceOverRunning { narrationMuted = true }", "startReadingCurrentCard()")
    assert "voiceOver: UIAccessibility.isVoiceOverRunning" in _block(s["story"], "private func armAutoAdvanceIfWanted(")
    assert '.accessibilityValue("Card \\(min(currentIndex + 1, totalCount)) of \\(totalCount)")' in s["bar"]
    completed = s["badge"][s["badge"].index("case .completed:"):s["badge"].index("case .upNext:")]
    assert ".accessibilityLabel(status.rawValue)" in completed


def a_touch_moves_one_card(s):
    end = _block(s["story"], "private func handleDragEnd(")
    assert "LessonNarrationPolicy.swipe(" in end and "startIndex: startIndex" in end
    assert "dragStart?.location != value.startLocation" in s["story"]
    assert "acceptsForwardTap(sinceAutoAdvance:" in _block(s["story"], "private func tapZones(")
    _order(_block(s["story"], "private func scheduleAutoAdvance("), "lastAutoAdvance = Date()", "goToNext()")


# ── Progress ─────────────────────────────────────────────────────────────────

def offline_lessons_survive_a_sign_out_for_their_owner_only(s):
    ended = _block(s["state"], "private func discardDataForEndedSession()")
    _order(ended, "LearnIdentityEpoch.bump()", "if !endingDeletedAccount {",
           "EndedLearnProgress.keep(for: lastAuthenticatedUserId ?? endingSessionOwner)",
           "BookProgressStore.shared.reset()", "JourneyProgressStore.shared.reset()")
    # Only the keep is skipped for a deleted account: its stores are reset like any other.
    skipped = _block(ended, "if !endingDeletedAccount")
    assert "EndedLearnProgress.keep(" in skipped and "reset()" not in skipped, (
        "a deleted account's Learn stores are no longer reset")
    # One entry per account (2026-12-21): a second account's sign-out or deletion used to overwrite or
    # erase the first account's never-uploaded completions.
    _order(_block(s["ended"], "static func restore(for userId: String)"),
           "guard let saved = all.removeValue(forKey: userId) else { return }",
           "restoreCompleted(saved.lessons)", "restoreCompleted(saved.cores)", "save(all)")
    keep = _block(s["ended"], "static func keep(for userId: String?)")
    assert "lessons.union(earlier?.lessons ?? [])" in keep and "cores.union(earlier?.cores ?? [])" in keep, (
        "a second session end of the same account replaces the first one's work")
    drop = _block(s["ended"], "static func drop(for userId: String?)")
    assert "all.removeValue(forKey: userId)" in drop and "removeObject" not in drop, (
        "one account's deletion erases every account's kept set")
    assert "Bookmark" not in s["ended"] and "MoneyMoves" not in s["ended"], "those can be un-marked"
    _order(s["state"], "EndedLearnProgress.restore(for: userId) }",
           "PortfolioDigestScheduleSync.shared.sessionReady()", "hydrateLearnStores()")
    # A deleted account's progress is never kept, not even for a moment (2026-12-21): at the cap of
    # four, keeping it evicted the oldest OTHER account's entry before the drop ran. The flag is set
    # only around the deletion's own sign-out. The id falls back to a session that already ended
    # while the DELETE was out (an Apple revoke can land first).
    _order(_block(s["state"], "func signOutAfterAccountDeletion()"),
           "let deletedUserId = lastAuthenticatedUserId ?? user.profile?.id ?? endedSessionUserId",
           "endingDeletedAccount = true", "SocialSignInService.disconnectGoogleGrant()", "signOut()",
           "endingDeletedAccount = false", "EndedLearnProgress.drop(for: deletedUserId)")
    assert s["state"].count("endingDeletedAccount = true") == 1, "the keep is skipped outside a deletion"


def pulling_down_syncs_progress_too(s):
    body = _block(s["vm"], "func refresh() async")
    _order(body, "JourneyContentStore.shared.forceRefresh()", "JourneyProgressStore.shared.hydrate()",
           "await (content, completed)", "rebuildJourney()")


def the_catalogue_does_not_wait_behind_progress(s):
    body = _block(s["learn"], ".task(id: isActiveTab)")
    _order(body, "guard isActiveTab else", "async let journeyContent", "JourneyProgressStore.shared.hydrate()",
           "await journeyContent")


# ── The screens ──────────────────────────────────────────────────────────────

def the_row_opens_at_the_next_lesson(s):
    assert "levelProgress.lessons.first { $0.status != .completed }?.title" in s["row"]
    assert ".scrollPosition(" not in s["row"], "banned: it fights every later layout"
    assert "scrollToNext(proxy)" in _block(s["row"], ".onAppear")
    assert "scrollToNext(proxy)" in _block(s["row"], ".onChange(of: nextTitle)")
    assert "proxy.scrollTo(nextTitle, anchor: Self.cardAnchor)" in s["row"]


def a_lesson_card_shows_all_its_words(s):
    body = _block(s["card"], "struct LessonCard: View")
    title = body.index("Text(lesson.title)")
    assert ".lineLimit(3)" in body[title:title + 220]
    assert ".lineLimit" not in body[body.index("Text(lesson.description)"):], "ten descriptions were cut"
    _order(body, ".frame(width: 160)", "minHeight: 150, maxHeight: .infinity")
    assert ".fixedSize(horizontal: false, vertical: true) .padding(" in s["row"], "one line of height, then cut"
    assert ".opacity(" not in body, "11pt text at 80% is under 4.5:1"
    assert body.index("LessonCategoryBadge(") < title and "HStack(alignment: .top" not in body[:title]


def lesson_words_follow_the_phone_text_size(s):
    fits = _block(s["content"], "ViewThatFits(in: .vertical)")
    assert fits.count("card(") == 3 and fits.count("keepsFullText: false") == 1
    assert "AppTypography.scaledSize(20, .body, maxScale: AppTypography.readingCap)" in s["content"]
    assert "ScrollView" not in s["content"], "the strips and the swipe own the gestures"


def the_last_card_fits_and_goes_on(s):
    assert re.search(r"ViewThatFits\(in: \.vertical\) \{ content ScrollView", s["done"])
    assert s["done"].count("minHeight: 44).contentShape(Rectangle())".replace(").", ") .")) == 2
    title = s["done"][s["done"].index("Text(title)"):][:240]
    assert ".multilineTextAlignment(.center)" in title
    nxt = _block(s["vm"], "func nextLessonTitle(after lesson: Lesson) -> String?")
    assert "$0.title != lesson.title && !progress.isCompleted($0.title)" in nxt
    closed = _block(s["journey"], "isPresented: $viewModel.showLessonStory, onDismiss: {"[:-1])
    _order(closed, "viewModel.lessonStoryDidClose()", "nextLessonTitle = nil", "viewModel.selectLesson(titled: title)")
    assert "nextLessonTitle = nil" in _block(s["journey"], ".onPresentationReset")


def the_journey_row_and_colours(s):
    assert ".frame(maxWidth: .infinity, minHeight: 44, alignment: .leading) .contentShape(Rectangle())" in s["item"]
    step = _block(s["step"], "struct JourneyStepIndicator: View")
    for token in ("gainFill", "primaryFill", "textOnFill", "textOnAccent"):
        assert f"AppColors.{token}" in step, token
    assert ".white" not in step


def a_finished_journey_says_so(s):
    assert 'finishedLessons == nil ? "Resume Lessons" : "Review Lessons"' in s["section"]
    assert "completedLevels.contains(level)" in s["section"]
    rebuild = _block(s["learnvm"], "private func rebuildJourney()")
    assert "allLessons.allSatisfy { completed.contains($0.title) } ? allLessons.count : nil" in rebuild
    assert "!level.lessons.isEmpty && level.lessons.allSatisfy" in rebuild


# ── Ask Cay AI ───────────────────────────────────────────────────────────────

def a_failed_question_keeps_its_error(s):
    assert "if !viewModel.hasUnansweredQuestion { viewModel.errorMessage = nil }" in _block(s["screen"], ".onAppear")
    assert "!isAITyping && messages.last?.role == .user" in s["chat"]


def a_held_question_ends_with_its_chat(s):
    prepare = _block(s["chat"], "starterChips: [SuggestionChip] = [] ) ")
    _order(prepare, "dropHeldSend()", "if !messages.isEmpty")
    assert "dropHeldSend()" in _block(s["chat"], "func resetConversation()")
    held = _block(s["chat"], "private func dropHeldSend()")
    assert "pendingConsentSend = nil" in held and "needsAIConsent = false" in held


def every_question_is_counted_once(s):
    assert s["chat"].count("track(.chatSent") == 1
    assert "track(.chatSent" in _block(s["chat"], "private func respond(")


def the_same_question_is_not_paid_twice(s):
    ask = _block(s["journey"], "private func handleAskAboutLesson(")
    _order(ask, "isAnswering(contextType: .journeyLesson, referenceId: lesson.title)", "return true",
           "startNewConversation(")
    fn = _block(s["chat"], "func isAnswering(")
    assert "messages.contains { $0.role == .assistant }" in fn, "a question that failed must be askable again"
    # The lesson's title names the chat on its chip, by the rule the history row uses too.
    assert "case .journeyLesson: return ref" in _block(s["subject"], "func subjectLabel(")
    assert "subjectLabel(referenceId: viewModel.currentReferenceId)" in s["screen"]


CHECKS = [v for k, v in list(globals().items())
          if callable(v) and getattr(v, "__module__", "") == __name__ and not k.startswith("_")]


@pytest.mark.parametrize("check", CHECKS, ids=lambda f: f.__name__)
def test_investor_journey(check):
    check(_sources())


MUTANTS = [
    (narration_is_looked_up_when_the_card_starts, "store", "$0.audioText == text", "true"),
    (narration_is_looked_up_when_the_card_starts, "story", "readAlong: narration.readAlong", "readAlong: currentCard.readAlongWords"),
    (a_refresh_never_swaps_good_urls_for_dead_ones, "store", "LessonClipURL.merged(incoming: card.audioUrl, held: same)", "card.audioUrl"),
    (old_content_is_fetched_again, "store", "> Self.maxContentAge", "> .infinity"),
    (a_repeated_title_opens_the_row_it_lists, "store", "guard loaded[lesson.title] == nil else", "guard true else"),
    (no_missing_picture_box_offline, "store", "&& UIImage(named: name) != nil", ""),
    (a_failed_clip_tries_the_cheap_ways_first, "voice", "self.startClip(named: fresh", "self.playClip(named: fresh"),
    (an_offline_lesson_finds_its_stored_clips, "voice", "?? LearnAudioCache.shared.cachedJourneyClip(named: name)", ""),
    (silence_is_shown_as_loading, "voice", "|| isRecoveringClip)", ")"),
    (silence_is_shown_as_loading, "voice", "firstSoundTask?.cancel() firstSoundTask = nil player", "player"),
    (voiceover_gets_one_voice_and_a_position, "story", "if UIAccessibility.isVoiceOverRunning { narrationMuted = true }", ""),
    (voiceover_gets_one_voice_and_a_position, "badge", ".accessibilityLabel(status.rawValue)", ""),
    (a_touch_moves_one_card, "story", "startIndex: startIndex", "startIndex: nil"),
    (a_touch_moves_one_card, "story", "lastAutoAdvance = Date()", ""),
    (offline_lessons_survive_a_sign_out_for_their_owner_only, "ended", "all.removeValue(forKey: userId) else", "all.values.first else"),
    (offline_lessons_survive_a_sign_out_for_their_owner_only, "ended", "lessons.union(earlier?.lessons ?? [])", "lessons"),
    (offline_lessons_survive_a_sign_out_for_their_owner_only, "ended", "guard all.removeValue(forKey: userId) != nil else { return }", "defaults.removeObject(forKey: key)"),
    (offline_lessons_survive_a_sign_out_for_their_owner_only, "state", "EndedLearnProgress.drop(for: deletedUserId)", ""),
    (offline_lessons_survive_a_sign_out_for_their_owner_only, "state",
     "if !endingDeletedAccount { EndedLearnProgress.keep(for: lastAuthenticatedUserId ?? endingSessionOwner) }",
     "EndedLearnProgress.keep(for: lastAuthenticatedUserId ?? endingSessionOwner)"),
    (offline_lessons_survive_a_sign_out_for_their_owner_only, "state", "endingDeletedAccount = true SocialSignInService", "SocialSignInService"),
    (offline_lessons_survive_a_sign_out_for_their_owner_only, "state", "?? user.profile?.id ?? endedSessionUserId", "?? user.profile?.id"),
    (offline_lessons_survive_a_sign_out_for_their_owner_only, "state",
     "BookProgressStore.shared.reset() JourneyProgressStore.shared.reset()", ""),
    (pulling_down_syncs_progress_too, "vm", "JourneyProgressStore.shared.hydrate()", "()"),
    (the_catalogue_does_not_wait_behind_progress, "learn", "async let journeyContent: Void = viewModel.prefetchJourney()", ""),
    (the_row_opens_at_the_next_lesson, "row", ".onChange(of: nextTitle) { _, _ in withAnimation { scrollToNext(proxy) } }", ".onChange(of: nextTitle) { _, _ in }"),
    (a_lesson_card_shows_all_its_words, "card", "Text(lesson.description)", "Text(lesson.description) .lineLimit(3)"),
    (a_lesson_card_shows_all_its_words, "card", ".frame(width: 160) .frame(", ".frame(minWidth: 160, maxWidth: 160, "),
    (lesson_words_follow_the_phone_text_size, "content", "card(font: LessonReadingFont.standard) ", ""),
    (the_last_card_fits_and_goes_on, "journey", "nextLessonTitle = nil viewModel.showLessonStory", "viewModel.showLessonStory"),
    (the_last_card_fits_and_goes_on, "vm", "$0.title != lesson.title && ", ""),
    (the_journey_row_and_colours, "step", "AppColors.textOnFill", ".white"),
    (a_finished_journey_says_so, "section", "completedLevels.contains(level)", "false"),
    (a_failed_question_keeps_its_error, "screen", "if !viewModel.hasUnansweredQuestion { viewModel.errorMessage = nil }", "viewModel.errorMessage = nil"),
    (a_held_question_ends_with_its_chat, "chat", "dropRefusedSeed() dropHeldSend() if", "dropRefusedSeed() if"),
    (every_question_is_counted_once, "chat", "Analytics.shared.track(.chatSent", "Analytics.shared.track(.other"),
    (the_same_question_is_not_paid_twice, "chat", "messages.contains { $0.role == .assistant }", "!messages.isEmpty"),
    (the_same_question_is_not_paid_twice, "subject", "case .journeyLesson: return ref", "case .journeyLesson: return nil"),
]


@pytest.mark.parametrize("check, name, old, new", MUTANTS, ids=[f"{m[0].__name__}-{i}" for i, m in enumerate(MUTANTS)])
def test_each_check_fails_on_a_broken_copy(check, name, old, new):
    s = _sources()
    assert old in s[name], f"stale mutant: {old}"
    s[name] = s[name].replace(old, new)
    with pytest.raises((AssertionError, ValueError)):
        check(s)


def test_every_check_has_a_broken_copy():
    assert {m[0] for m in MUTANTS} == set(CHECKS) and len(CHECKS) >= 20
