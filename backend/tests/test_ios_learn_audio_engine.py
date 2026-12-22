"""The Learn audio engine, its stores and the screens around it (deep check, 2026-12-19).

There is no XCTest target, so these are source scans: comment-stripped, bounded to one declaration,
and every guard is proven by `test_every_guard_kills_its_mutation`, which breaks an in-memory copy
of the source the way the bug would and expects the guard to fail with its own message.

What they pin, in one line each: a retry never brings back a book the listener closed, paused or
replaced; a pause during a phone call sticks; Play after a pause carries on instead of restarting
the core; a narration heard from anywhere in the app counts; a Pro listener is never shown a lock
for a plan the app has not read yet; a cover shows the player it hides.

Hermetic: reads files only.
"""
import re
from pathlib import Path

import pytest

IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"

FILES = {
    "audio": "Services/AudioManager.swift",
    "voice": "Services/AIVoiceManager.swift",
    "recorder": "Services/LearnListeningRecorder.swift",
    "app": "iosApp.swift",
    "cache": "Core/Services/LearnAudioCache.swift",
    "urls": "Core/Services/BookAudioURLStore.swift",
    "entitlement": "Core/Services/LearnAudioEntitlement.swift",
    "state": "Core/State/AppState.swift",
    "book": "Views/Screens/BookDetailView.swift",
    "core": "Views/Screens/BookCoreDetailView.swift",
    "article": "Views/Screens/MoneyMoveArticleDetailView.swift",
    "article_model": "Models/MoneyMoveArticleModels.swift",
    "learn": "Views/Screens/LearnView.swift",
    "moves": "Views/Screens/MoneyMovesDetailView.swift",
    "library": "Views/Screens/BookLibraryView.swift",
    "player": "Views/Screens/FullScreenAudioPlayer.swift",
    "mini": "Views/Molecules/GlobalMiniPlayer.swift",
    "overlay": "Views/Modifiers/GlobalAudioOverlay.swift",
    "moves_store": "Services/MoneyMovesContentStore.swift",
    "journey_store": "Services/JourneyContentStore.swift",
    "bookmark": "Views/Atoms/BookmarkButton.swift",
    "theme": "Views/Screens/ThemeDetailView.swift",
    "signal": "Views/Screens/SignalTickerDetailView.swift",
    "club": "Views/Screens/TrillionClubDetailView.swift",
    "alerts": "Views/Modifiers/AlertDestinationCover.swift",
    "home": "Views/Screens/HomeDashboardView.swift",
    "search": "Views/Screens/SearchView.swift",
    "tabs": "ContentView.swift",
    "learn_models": "Models/LearnModels.swift",
    "progress": "Services/BookProgressStore.swift",
    "episode_model": "Models/AudioPlayerModels.swift",
    "network": "Core/Services/NetworkMonitor.swift",
    "analytics": "Core/Services/Analytics.swift",
    "chat_vm": "ViewModels/ChatViewModel.swift",
    "play_button": "Views/Atoms/PlayAudioButton.swift",
    "bookmarks": "Services/BookmarkStore.swift",
    "cover": "Views/Atoms/BookCoverImage.swift",
    "library_card": "Views/Molecules/LibraryBookCard.swift",
    "education_card": "Views/Molecules/EducationBookCard.swift",
    "read_along": "Views/Molecules/ReadAlongBlockView.swift",
    "artwork_thumb": "Views/Atoms/AudioArtworkThumbnail.swift",
    "island": "Views/Molecules/AudioStatusIsland.swift",
    "app_error": "Core/Utilities/AppError.swift",
}


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        if line.lstrip().startswith("//"):
            continue
        m = re.search(r"\s//", line)
        if m and line[: m.start()].count('"') % 2 == 0:
            line = line[: m.start()]
        out.append(line)
    return "\n".join(out)


def _sources() -> dict[str, str]:
    out = {}
    for key, rel in FILES.items():
        path = IOS / rel
        assert path.exists(), f"{path} is missing — its guards would pass on nothing"
        out[key] = _strip_comments(path.read_text(encoding="utf-8"))
    return out


def _block(src: str, anchor: str) -> str:
    """The brace-balanced block opening at the first `{` after `anchor`."""
    at = src.find(anchor)
    assert at >= 0, f"`{anchor}` not found"
    start = src.index("{", at)
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start: i + 1]
    raise AssertionError(f"unbalanced braces after `{anchor}`")


def _blocks(src: str, anchor: str) -> list[str]:
    """Every brace-balanced block opening after an occurrence of `anchor`."""
    return [_block(src[m.start():], anchor) for m in re.finditer(re.escape(anchor), src)]


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src)


def _order(body: str, *parts: str, why: str) -> None:
    at = -1
    for part in parts:
        nxt = body.find(part, at + 1)
        assert nxt > at, f"{why} (`{part}` is missing or out of order)"
        at = nxt


# ── The engine ───────────────────────────────────────────────────────────────

def every_playback_action_moves_the_generation(s):
    for fn in ("func load(", "private func begin(", "func resume()", "private func pauseEngine()",
               "func pauseForExternalAudio()", "func stop()"):
        assert "playbackGeneration &+= 1" in _block(s["audio"], fn), (
            f"`{fn}` no longer moves the generation: a late URL retry would act on it")


def a_late_retry_checks_before_it_acts(s):
    body = _block(s["audio"], "private func handlePlaybackFailure(")
    assert "let generation = playbackGeneration" in body
    task = _block(body, "Task { @MainActor in")
    _order(task, "await self.refreshedURL(for: episode)",
           "let isStillHere = self.currentEpisode?.id == episode.id && self.player == nil",
           "let isWaiting = isStillHere && self.isBuffering",
           "let isUntouched = isStillHere && !wasStarted && self.playbackGeneration == generation",
           "guard isWaiting || isUntouched else", "self.surfacePlaybackFailure(error)",
           "if isWaiting {", "self.begin(", "self.load(",
           why="a URL refresh that finished late brings back a book its listener closed or paused")
    assert "startAt: self.currentTime" in task, "a scrub made during the refresh is undone"
    assert "self.play(" not in task, "the automatic retry is counted as a second play"


def play_during_a_url_refresh_waits_for_it(s):
    fail = _block(s["audio"], "private func handlePlaybackFailure(")
    _order(fail, "refreshingEpisodeID = episode.id", "Task { @MainActor in",
           "await self.refreshedURL(for: episode)",
           "if self.refreshingEpisodeID == episode.id { self.refreshingEpisodeID = nil }",
           "let isWaiting", why="Play stays on a spinner after the refresh, or never waits for it")
    body = _block(s["audio"], "func resume()")
    wait = _block(body, "if player == nil, refreshingEpisodeID == episode.id")
    _order(wait, "playbackState = .loading", "hasStartedPlayback = true", "return",
           why="pause then Play during a refresh rebuilds on the dead URL and ends in an error")
    _order(body, "playbackGeneration &+= 1", "seek(to: 0)", "refreshingEpisodeID == episode.id",
           "preparePlayer(url: url)", why="the wait comes after the player was rebuilt")


def an_automatic_retry_is_nobodys_choice(s):
    for fn in ("func load(", "private func begin("):
        assert "if !isAutomaticRetry { playbackGeneration &+= 1 }" in _block(s["audio"], fn), (
            f"`{fn}`: a retry cancels the Listen tap still waiting for another book's URL")
    task = _block(_block(s["audio"], "private func handlePlaybackFailure("), "Task { @MainActor in")
    assert task.count("isAutomaticRetry: true") == 2, "both restarts must say so"
    assert s["audio"].count("isAutomaticRetry: true") == 2, "a person's tap must move the generation"


def a_failure_is_said_where_there_is_no_room_for_it(s):
    body = _block(s["audio"], "private func surfacePlaybackFailure(")
    toast = _block(body, "if hasStartedPlayback, currentEpisode != nil, !smallControlScreens.isEmpty")
    assert "reportMutationFailure(" in toast
    overlay = _block(s["overlay"], "func body(content: Content) -> some View")
    for hook, call in ((".onAppear", "setSmallControlScreen(isActiveTab, token: token)"),
                       (".onChange(of: isActiveTab)", "setSmallControlScreen(active, token: token)")):
        assert f"if !showBottomMiniPlayer {{ audioManager.{call} }}" in _block(overlay, hook), (
            "a book or article whose narration fails goes back to Listen without a word")
    assert "setSmallControlScreen(false, token: token)" in _block(overlay, ".onDisappear")
    assert "smallControlScreens" not in _block(s["audio"], "func stop()"), (
        "stopping one clip silences the next failure on the screen still showing")


def a_stock_in_a_cover_can_show_that_notice(s):
    for key, anchor in (("home", ".fullScreenCover(item: $selectedTicker)"),
                        ("theme", ".fullScreenCover(item: $selectedTicker)"),
                        ("club", ".fullScreenCover(item: $selectedTicker)"),
                        ("signal", ".fullScreenCover(item: $selectedTicker)"),
                        ("search", ".fullScreenCover(item: $viewModel.selectedSearchSelection)"),
                        ("tabs", "}) { report in")):
        src = s[key]
        at = src.index(anchor) + (anchor.rindex("{") if "{" in anchor else 0)
        cover = _block(src[at:], "{")
        host = _flat(cover[cover.index("NavigationStack"):])
        # The host reads both keys, so it sits INSIDE them.
        _order(host, ".errorPresentationHost()", ".environment(appState)",
               ".environment(\\.appState, appState)",
               why=f"{key}: the toast is drawn by the root, behind this cover")


def a_player_on_a_replaced_url_moves_to_the_new_one(s):
    body = _block(s["audio"], "private func handlePlaybackFailure(")
    at = body.index("failedURL != url")
    assert "failedURL != nil &&" in body[:at], "no asset to compare means nothing is known"
    _order(body, "failedURL != url", "preparePlayer(url: url)", "seekPreparedPlayer(to: currentTime)",
           "didRetryAfterURLRefresh", why="it must run before the refresh, which finds nothing newer")


def a_cover_over_a_stock_still_has_a_player(s):
    overlay = s["overlay"]
    allows = _block(overlay, "private var allowsMiniPlayer: Bool")
    assert "isInsideModalPresentation == true || !audioManager.isCompactMode" in allows
    assert overlay.count("&& allowsMiniPlayer") == 2, "the inset and the player must agree"
    bar = _block(overlay, "private struct NavigationBarStandDown: ViewModifier")
    assert "if isOffered" in bar and overlay.count(".toolbar(") == 1, (
        "every host gets a second opinion about the navigation bar it hides itself")


def a_finished_request_is_never_joined(s):
    for key in ("moves_store", "journey_store"):
        body = _block(s[key], "func prefetch() async")
        task = _block(body, "let task = Task")
        _order(task, "await self.loadRemote()", "self.prefetchTask = nil",
               why=f"{FILES[key]}: a forced refresh joins a finished request and fetches nothing")
        assert body.count("prefetchTask = nil") == 1, "a late caller wipes a newer request"


def only_a_failed_mirror_is_deleted(s):
    body = _block(s["audio"], "private func handlePlaybackFailure(")
    local = _block(body, "if failedLocalMirror")
    assert "LearnAudioCache.shared.invalidate(url)" in local
    assert body.count("LearnAudioCache.shared.invalidate(") == 1, (
        "a dropped STREAM deletes the complete copy just downloaded beside it")
    voice = _block(s["voice"], "private func handleClipLoadFailed()")
    at = voice.find("LearnAudioCache.shared.invalidate(")
    assert 0 <= voice.find("if failedLocalMirror") < at, (
        "a dropped lesson stream deletes its downloaded copy")


def the_users_pause_drops_the_call_latch_and_the_systems_keeps_it(s):
    pause = _block(s["audio"], "    func pause()")
    assert "wasPlayingBeforeInterruption = false" in pause and "pauseEngine()" in pause
    handler = _block(s["audio"], "private func handleInterruption(")
    began = handler[handler.index("case .began:"):handler.index("case .ended:")]
    assert "let wasActive = isPlaying || isBuffering" in began, (
        "a clip still buffering when the call arrives is stuck in `.loading` after it")
    assert "pauseEngine()" in began and not re.search(r"(?<!\w)pause\(\)", began), (
        "the interruption must use the engine pause: `pause()` clears the latch just set")
    for fn in ("func pauseForExternalAudio()", "func stop()", "private func begin("):
        assert "wasPlayingBeforeInterruption = false" in _block(s["audio"], fn), (
            f"`{fn}` leaves the latch set: the book starts by itself when the call ends")


def losing_the_headphones_pauses_a_buffering_clip(s):
    body = _block(s["audio"], "private func handleRouteChange(")
    assert "reason == .oldDeviceUnavailable, isPlaying || isBuffering" in body, (
        "a clip still buffering starts out of the speaker")


def play_at_the_end_moves_the_player_too(s):
    body = _block(s["audio"], "func resume()")
    assert "currentTime >= duration - 0.5 { seek(to: 0) }" in body, (
        "only the published time is reset: 0:00 on screen over an item with nothing left to play")
    assert "if isPlaybackErrored { didRetryAfterURLRefresh = false }" in body, (
        "after one failed refresh the retry button replays the same expired URL for good")


def a_speed_picked_while_buffering_is_applied(s):
    body = _block(s["audio"], "private func updatePlaybackSpeed(")
    assert "playbackState == .playing || playbackState == .loading" in body, (
        "the audio keeps the old speed under a label showing the new one")


def end_of_episode_sleep_lets_the_episode_end(s):
    body = _block(s["audio"], "private func startSleepTimer()")
    branch = _block(body, "if self.sleepTimer == .endOfEpisode")
    assert re.search(r"self\.sleepTimerRemaining = self\.remainingTime\s*return\s*\}", branch), (
        "the timer pauses at a rounded-down zero: the clip never ends and is never complete")


def a_jump_is_announced_before_the_playhead_moves(s):
    for fn in ("func load(", "private func begin(", "func seek(to time:"):
        body = _block(s["audio"], fn)
        assert 0 <= body.find("seekEpoch &+= 1") < body.find("currentTime = "), (
            f"`{fn}`: the recorder sees the jump as listening and completes the cores it skipped")


def pressing_play_twice_is_one_episode(s):
    body = _block(s["audio"], "func hasMovedOn(since generation:")
    assert "guard playbackGeneration != generation else { return false }" in body
    assert "currentEpisode?.id != episode.id || hasActiveEpisode" in body, (
        "a slow Listen tap starts this book over whatever was started since")


def the_system_controls_go_to_the_open_lesson(s):
    audio = s["audio"]
    remote = _block(audio, "private func handleRemoteTransport(")
    _order(remote, "if lessonOwnsRemote", "lessonTransport.send(command)", "return", "switch command",
           why="a headphone press during a lesson resumes the paused book over it")
    setup = _block(audio, "private func setupRemoteCommands()")
    for command, arg in (("playCommand", ".play"), ("pauseCommand", ".pause"),
                         ("togglePlayPauseCommand", ".toggle")):
        target = _block(setup, f"center.{command}.addTarget")
        assert f"handleRemoteTransport({arg})" in target, f"{command} bypasses the lesson hand-off"
    assert "guard !lessonOwnsRemote" in _block(audio, "private func handleRemoteSeek("), (
        "a skip inside a lesson moves the paused book behind it")
    ended = _block(audio, "func lessonNarrationEnded(")
    assert "guard lessonNowPlaying?.id == id" in ended, "an old lesson closing ends a newer one"
    assert "!isPlaying && !isBuffering" in _block(audio, "private var lessonOwnsRemote: Bool")


# ── Progress from listening ──────────────────────────────────────────────────

def listening_is_recorded_once_and_everywhere(s):
    assert "LearnListeningRecorder.shared.start()" in _block(s["app"], "init()"), (
        "the recorder is never started: nothing heard is ever recorded")
    for key in ("book", "core", "article"):
        for call in ("markListenedThrough(", "playbackDidComplete"):
            assert call not in s[key], f"{FILES[key]} records listening itself again ({call})"
    move = _block(s["recorder"], "private func playheadMoved(")
    _order(move, "guard !audio.endReachedBySeek", "markListenedThrough(", "seekEpoch: audio.seekEpoch",
           why="dragging to the end completes a book nobody heard")
    done = _block(s["recorder"], "private func narrationFinished(")
    assert "article(forSlug: episode.sourceId) != nil" in done, (
        "an article without a slug is completed under a UUID the server does not know")


def an_end_reached_by_dragging_completes_nothing(s):
    seek = _block(s["audio"], "func seek(to time:")
    assert "clamped - currentTime > Self.endSeekMinimumJump" in seek
    assert seek.find("endReachedBySeek = landsAtEnd") < seek.find("currentTime = clamped"), (
        "the size of the jump is measured after the playhead moved, so it is always zero")
    done = _block(s["audio"], "private func handlePlaybackComplete()")
    assert done.find("currentTime = duration") < done.find("endReachedBySeek = false"), (
        "the flag is dropped before the last playhead change reads it")


# ── Stores ───────────────────────────────────────────────────────────────────

def a_restart_by_the_engine_forgets_no_drag(s):
    assert "if !isAutomaticRetry { endReachedBySeek = false }" in _block(s["audio"], "private func begin("), (
        "a drag to the end while the URL was refreshing completed the book")


def a_late_url_answer_cannot_cross_sessions(s):
    assert "epoch &+= 1" in _block(s["urls"], "func reset()")
    load = _block(s["urls"], "private func load()")
    assert "if started == epoch { inFlight = nil }" in load, "an old loader clears the new request"
    fetch = _block(s["urls"], "private func fetch(epoch started: Int)")
    _order(fetch, "await APIClient.shared.request(", "guard started == epoch else { return }",
           "urls = next", why="the last account's signed URLs land in the next account's store")


def clearing_the_cache_stops_what_is_still_downloading(s):
    purge = _block(s["cache"], "func purgeAll()")
    _order(purge, "purgeGeneration &+= 1", "entry.task.cancel()", "inFlight.removeAll()",
           why="a paid book finishing its download reappears after Clear Cache")
    warm = _block(s["cache"], "func warm(")
    assert "guard generation == self.purgeGeneration else" in warm
    assert "removeItem(at: file)" in warm


def an_unread_plan_is_not_a_locked_one(s):
    update = _block(s["entitlement"], "func update(tier:")
    assert update.find("tierIsKnown = true") < update.find("guard unlocked != isUnlocked"), (
        "a Free account returns early and is never known, so it never sees the plan sheet")
    ended = _block(s["entitlement"], "func lockForEndedSession()")
    _order(ended, "update(tier: .free)", "tierIsKnown = false", why="the next account starts 'known'")
    refuse = _block(s["entitlement"], "func refuseIfLocked(")
    _order(refuse, "guard tierIsKnown else", "requestSignIn(", "upgradeRequested",
           why="a Pro listener on a slow connection is offered the plan they already pay for")
    discard = _block(s["state"], "func discardDataForEndedSession()")
    assert "LearnAudioEntitlement.shared.lockForEndedSession()" in discard


def a_session_that_ended_is_never_revived(s):
    settle = _block(s["state"], "func establishAuthenticatedSession(")
    guard = settle.find("guard identity == identityGeneration else")
    assert 0 <= guard < settle.find("auth.status = .authenticated"), (
        "a sign-out during the guest claim is answered by publishing `.authenticated`")
    refresh = _block(s["state"], "func refreshProfile()")
    _order(refresh, "await fetchCurrentUserNoRetry()", "guard isStillSignedIn(as: identity)",
           "applyProfile(profile)", why="a late profile re-applies the ended account's plan")


def a_switched_account_gets_its_plan_back(s):
    state = s["state"]
    at = state.index("LearnAudioEntitlement.shared.update(tier: user.tier)",
                     state.index("func establishAuthenticatedSession("))
    before = state[:at]
    assert before.rfind("discardDataForEndedSession()") > before.rfind("func "), (
        "the plan is applied before the discard locks it: a paying account arrives to a lock")


# ── Book and article screens ─────────────────────────────────────────────────

def play_after_a_pause_carries_on(s):
    for key, tap in (("book", "handlePlayTapped()"), ("core", "handleDirectPlay()")):
        src = s[key]
        resume = _block(src, "private var canResumeInPlace: Bool")
        for part in ("playbackState == .paused", "hasActiveEpisode",
                     "currentTime < audioManager.duration - 0.5"):
            assert part in resume, f"{FILES[key]}: canResumeInPlace lost `{part}`"
        body = _block(src, f"private func {tap}")
        gate = re.search(r"if (?:showsPause|isThisCoreAudioPlaying) \|\| canResumeInPlace \{", body)
        assert gate, f"{FILES[key]}: Play after a pause starts the core over"
        assert "togglePlayPause()" in _block(body, gate.group(0))
        assert gate.start() < body.index("book.playableAudioEpisode()"), FILES[key]


def a_slow_listen_tap_never_steals_the_player(s):
    for key, tap in (("book", "handlePlayTapped()"), ("core", "handleDirectPlay()")):
        body = _block(s[key], f"private func {tap}")
        _order(body, "let generation = audioManager.playbackGeneration", "book.playableAudioEpisode()",
               "guard !audioManager.hasMovedOn(since: generation", "audioManager.play(episode",
               why=f"{FILES[key]}: a slow URL starts this book over what was chosen since")


def the_highlight_is_one_activation_per_paragraph(s):
    section = _block(s["core"], "var activeReadAlongSection")
    assert "ReadAlongText.activeIndex(block.sentences, t) != nil" in section, (
        "the strict sentence test goes nil in every pause and re-scrolls the page after each one")


def only_listening_turns_the_page(s):
    body = _block(s["core"], "private func autoAdvanceReading(to new:")
    assert "previous.seekEpoch == audioManager.seekEpoch" in body, "a scrub turns the page"
    assert "audioManager.isPlaying" not in body, (
        "a merged step that arrives after a pause moves the baseline and the page never catches up")
    assert "2.0" not in body, "the 2-second step limit is back: a locked phone leaves the page behind"


def every_completion_step_does_something(s):
    src = s["core"]
    steps = set(re.findall(r"case (\w+)", _block(src, "private enum CoreCompletionStep").split("var title")[0]))
    assert steps == {"completeAndContinue", "complete", "finishBook", "nextCore", "goToCore", "backToTop"}
    tap = _block(src, "CoreCompletionButton(step: completionStep)")
    for step in steps:
        assert f".{step}" in tap, f"the button for `{step}` does nothing"
    assert "default:" not in tap
    for call in ("handleCoreCompletion()", "navigateToNextCore()", "jumpReadingToCore(number)",
                 "scrollToTop("):
        assert call in tap, call


def an_article_is_known_by_its_slug(s):
    src = s["article"]
    assert "shown.slug.isEmpty ? shown.id.uuidString : shown.slug" in src
    episode = _block(src, "private var audioEpisode: AudioEpisode")
    assert 'id: "article-\\(narrationKey)"' in episode and "sourceId: narrationKey" in episode, (
        "ids change on every content refresh: the article being read is no longer 'playing'")


def an_article_unlocked_while_open_gets_its_narration(s):
    src = s["article"]
    assert '.task(id: "\\(shown.slug)|\\(entitlement.isUnlocked)")' in src, (
        "buying the plan on an open article leaves a dead Listen button")
    assert "@ObservedObject private var entitlement = LearnAudioEntitlement.shared" in src
    body = _block(src, "private func loadNarrationIfMissing() async")
    _order(body, "let slug = shown.slug", "await store.forceRefresh()", "guard shown.slug == slug",
           "adoptNarration(from: fresh)", why="the answer lands on a Related Article opened since")
    adopt = _block(src, "private func adoptNarration(")
    assert "var updated = shown" in adopt, "a wholesale swap throws the reader back to the top"
    assert "fresh.sections.map(\\.title) == updated.sections.map(\\.title)" in adopt
    assert ".play(" not in body + adopt, "audio starts by itself"


def an_article_chat_never_starts_blind(s):
    send = s["article"][s["article"].index("chatViewModel.startNewConversation("):]
    send = send[:send.index("showAIChat = true")]
    assert "context: shown.groundingText" in send, (
        "a bundled article the server retired opens a chat that knows nothing about it")
    text = _block(s["article_model"], "var groundingText: String")
    assert "text.prefix(Self.groundingBudget)" in text
    for part in ("keyHighlights", "section.title", ".paragraph", ".bulletList", ".quote", ".callout"):
        assert part in text, part


def a_failure_in_a_cover_is_seen(s):
    for key in ("book", "core", "article"):
        assert ".errorPresentationHost()" in s[key], (
            f"{FILES[key]}: the message is drawn behind the cover and the tap looks dead")
    for key, n in (("learn", 2), ("library", 1), ("moves", 1)):
        covers = re.findall(
            r"(?:BookDetailView\(book: book\)|MoneyMoveArticleDetailView\(article: article\))"
            r"\s*\.environmentObject\(audioManager\)"
            r"\s*\.environment\(appState\)\s*\.environment\(\\\.appState, appState\)", s[key])
        assert len(covers) == n, f"{FILES[key]}: a cover reads a throwaway AppState"


# ── The player on screen ─────────────────────────────────────────────────────

def a_cover_draws_the_player_it_hides(s):
    for key, n in (("theme", 1), ("signal", 2), ("club", 2), ("alerts", 2)):
        assert s[key].count(".globalAudioOverlay(token:") == n, (
            f"{FILES[key]}: audio plays on under a cover with no way to stop it")


def a_cancelled_drag_lets_go(s):
    for key in ("mini", "player"):
        assert "@GestureState private var isDragActive = false" in s[key]
        change = _block(s[key], ".onChange(of: isDragActive)")
        assert "dragOffset = 0" in change, f"{FILES[key]}: the player stays where the call cut the drag"
    slider = _block(s["player"], "struct AudioProgressSlider: View")
    assert "let width = max(1, geometry.size.width)" in slider, "a zero width seeks to NaN"
    assert "isDragging = false" in _block(slider, ".onChange(of: isTouching)")


def the_bookmark_is_a_real_target(s):
    src = s["bookmark"]
    assert "width: HitSlop.minimumTarget, height: HitSlop.minimumTarget" in src
    assert ".contentShape(Rectangle())" in src and ".accessibilityLabel(" in src


def the_library_header_keeps_the_ring_clear(s):
    card = _block(s["library"], "private struct ProgressDashboardCard: View")
    assert card.find("ProgressBadgePill(count:") < card.find("ProgressRingView("), (
        "the trophy pill is drawn after (over) the ring again")
    assert "ZStack(alignment: .topTrailing)" not in card
    assert "(progress * 100).rounded()" in s["library"], "2 of 7 books reads 28%, not 29%"


# ── Books deep check, 2026-12-21: the player, the reader and the book page ───────

def a_failed_narration_never_shows_the_systems_words(s):
    body = _block(s["audio"], "private func surfacePlaybackFailure(")
    assert "let appError = Self.narrationFailure(error)" in body, (
        "the player and the toast show AVFoundation's own sentence instead of an action")
    mapper = _block(s["audio"], "private static func narrationFailure(")
    assert "case .noConnection, .timeout:" in mapper and "return mapped" in mapper, (
        "an offline listener is no longer told to check the connection")
    assert "NSUnderlyingErrorKey" in mapper, "AVFoundation wraps the network error: only its top layer is read"
    assert re.search(r"return \.unknown\(message: narrationStoppedMessage\)\s*\}$", mapper), (
        "anything but a connection problem shows the system's words again")
    assert 'static let narrationStoppedMessage = "Playback stopped. Tap to retry."' in s["audio"]


def a_sleep_countdown_counts_playing_and_stalled_time(s):
    body = _block(s["audio"], "private func startSleepTimer()")
    _order(body, "if self.sleepTimer == .endOfEpisode",
           "guard self.playbackState == .playing || self.playbackState == .loading else { return }",
           "self.sleepTimerRemaining -= 1", "self.pause()",
           why="a minute timer counts with nothing to play, or freezes through a stall and lets a stream "
               "that recovers after the deadline narrate on (2026-12-21)")
    # A pause and a failure suspend the timer itself; that is why the tick need not exclude them.
    for fn in ("private func pauseEngine()", "private func surfacePlaybackFailure("):
        assert "stopSleepTimer()" in _block(s["audio"], fn), f"{fn} burns the sleep countdown"


def a_finished_narration_does_not_burn_the_sleep_timer(s):
    body = _block(s["audio"], "private func handlePlaybackComplete()")
    parked = _block(body, "playNext()")   # the branch that parks at the end
    assert "playbackState = .paused" in parked
    assert "stopSleepTimer()" in parked, (
        "a minute timer runs on after the narration ends, then switches itself off unseen")


def a_failed_book_says_resume(s):
    src = s["book"]
    failed = _block(src, "private var failedHere: Bool")
    for part in ("audioManager.currentEpisode?.id == bookAudioEpisode.id", "audioManager.hasActiveEpisode",
                 "audioManager.playbackErrorMessage != nil",
                 "audioManager.currentTime < audioManager.duration - 0.5"):
        assert part in failed, f"failedHere lost `{part}`"
    label = _block(src, "private var buttonLabel: String")
    assert re.search(r'\} else if failedHere \{\s*return "Resume"', label), (
        "after a failure the row says 'Continue Core N' while the tap resumes mid-book")
    _order(label, "canResumeInPlace", "failedHere", "isMastered", "hasProgress",
           why="a failed book is labelled by its progress, not by what the tap does")
    tap = _block(src, "private func handlePlayTapped()")
    assert "let startAt = failedHere ? audioManager.currentTime : resumeStartSeconds" in tap
    assert "let failedHere" not in tap, "the label and the tap read two definitions again"


def a_core_switch_never_inherits_the_spinner(s):
    header = _block(s["core"], "private struct CoreDetailHeaderSection: View")
    assert "@State private var preparingCore: Int?" in header
    assert "private var isPreparingAudio: Bool { preparingCore == content.chapterNumber }" in header, (
        "the spinner belongs to the header, not the core: Next shows it on a core nobody tapped")
    tap = _block(header, "private func handleDirectPlay()")
    _order(tap, "playTapToken &+= 1", "let token = playTapToken", "preparingCore = content.chapterNumber",
           "defer { if token == playTapToken { preparingCore = nil } }", "book.playableAudioEpisode()",
           "guard token == playTapToken else { return }",
           "guard !audioManager.hasMovedOn(since: generation, from: episode) else { return }",
           "audioManager.play(episode",
           why="a slow URL for the core left behind plays it over the core tapped since")
    assert tap.count("guard token == playTapToken else { return }") == 3, (
        "a stale tap's failure or plan sheet lands over the core tapped since")


def a_lapsed_plan_gets_the_plan_sheet(s):
    urls = s["urls"]
    _order(urls, "audioLocked = response.audioLocked",
           "if response.audioLocked && LearnAudioEntitlement.shared.isUnlocked {", "signalStaleTier()",
           why="a plan that ended elsewhere keeps the app's paid tier: every Listen tap fails as an outage")
    signal = _block(urls, "private func signalStaleTier()")
    assert "Self.staleTierSignalInterval" in signal, "a server that keeps disagreeing loops the refresh"
    assert "NotificationCenter.default.post(name: .caydexEntitlementChanged, object: nil)" in signal
    assert re.search(r"forName: \.caydexEntitlementChanged.{0,200}?await self\?\.refreshEntitlement\(\)",
                     s["state"], re.S), "nothing re-reads the plan on that signal"
    assert re.search(r"lastLoadedAt = nil\s*audioLocked = false", urls), (
        "a failed fetch keeps an earlier 'locked': an outage opens the plan sheet")
    play = _block(s["learn_models"], "func playableAudioEpisode() async throws -> AudioEpisode")
    _order(play, "await BookAudioURLStore.shared.url(for: curriculumOrder)",
           "if BookAudioURLStore.shared.audioLocked { throw PlayableAudioFailure.locked }",
           "throw PlayableAudioFailure.urlUnavailable", why="a plan refusal is reported as a connection error")
    for key, tap in (("book", "handlePlayTapped()"), ("core", "handleDirectPlay()")):
        body = _block(s[key], f"private func {tap}")
        locked = _block(body, "catch LibraryBook.PlayableAudioFailure.locked")
        assert "entitlement.requestUpgradeForRefusedNarration()" in locked, f"{FILES[key]}: a lapsed plan gets a toast"
        assert "reportMutationFailure" not in locked, FILES[key]
    assert "upgradeRequested.send()" in _block(s["entitlement"], "func requestUpgradeForRefusedNarration()"), (
        "the plan sheet is never raised: nothing presents it")


def the_reader_opens_on_the_paragraph_being_read(s):
    core = s["core"]
    appears = [_block(core[m.start():], ".onAppear") for m in re.finditer(r"\.onAppear \{", core)]
    assert any("guard let target = narratedScrollTarget else { return }" in a
               and "showNarratedSection(target, scrollProxy)" in a for a in appears), (
        "a core opened mid-narration sits at its top until the next paragraph begins")
    switches = [_block(core[m.start():], ".onChange(of: currentContent.chapterNumber)")
                for m in re.finditer(r"\.onChange\(of: currentContent\.chapterNumber\)", core)]
    switch = [b for b in switches if "scrollToTop(scrollProxy)" in b]
    assert len(switch) == 1, "the in-reader core switch is gone"
    _order(switch[0], "let target = narratedScrollTarget", "if let target {", "showNarratedSection(target, scrollProxy)",
           "} else {", "scrollToTop(scrollProxy)",
           why="the player's Read lands on the top of the core, not the paragraph being read")
    target = _block(core, "private var narratedScrollTarget: (id: String, anchor: UnitPoint)?")
    assert "guard audioManager.isPlaying else { return nil }" in target, "a paused book still moves the page"
    assert "guard idx != readAlongBySection.keys.min() else { return nil }" in target, (
        "the first paragraph is centred and pushes the core's title off screen")
    show = _block(core, "private func showNarratedSection(")
    _order(show, "beginProgrammaticScroll(settleAfter: 0.6)", "DispatchQueue.main.async",
           "proxy.scrollTo(target.id, anchor: target.anchor)",
           why="the scroll runs before the swapped core's rows exist, or trips the player hide")
    # Play pressed on a page already open, and the player's Read for the core already open
    # (2026-12-21): neither changes a value the follows above key on. Only from `.paused`: a stall
    # that recovers comes from `.loading` and must not pull back a reader who scrolled away.
    resumed = _block(core, ".onChange(of: audioManager.playbackState) { old, new in")
    assert ("guard old == .paused, new == .playing, let target = narratedScrollTarget else { return }" in resumed
            and "showNarratedSection(target, scrollProxy)" in resumed), (
        "Play on a page already open leaves it where it was until the next paragraph")
    jump = _block(core, "private func jumpReadingToCore(")
    _order(jump, "guard number != currentContent.chapterNumber else {", "followRequest &+= 1", "return",
           "guard let chapter = allCores.first", why="the player's Read for the core already open does nothing")
    asked = _block(core, ".onChange(of: followRequest)")
    _order(asked, "guard let target = narratedScrollTarget else { return }", "showNarratedSection(target, scrollProxy)",
           why="a Read for the core already open is never answered")


def the_spoken_action_plan_is_followed(s):
    core = s["core"]
    plan = _block(core, "private var isNarratingActionPlan: Bool")
    for part in ("info.coreStartSeconds[currentContent.chapterNumber + 1].map(Double.init)",
                 "?? Double(info.totalSeconds)", "return t >= lastEnd && t < end"):
        assert part in plan, f"isNarratingActionPlan lost `{part}`"
    anchor = _block(core, "private var planAnchorIndex: Int?")
    assert "sections[plan - 1].type == .heading, readAlongBySection[plan - 1] == nil" in anchor
    assert '.id("coreSection-\\(index)")' in core, "the plan's heading has no id: the scroll goes nowhere"
    change = _block(core, ".onChange(of: isNarratingActionPlan)")
    assert "guard narrating, audioManager.isPlaying, let anchor = planAnchorIndex else { return }" in change
    assert 'scrollProxy.scrollTo("coreSection-\\(anchor)", anchor: Self.planScrollAnchor)' in change, (
        "the page sits on the last paragraph while the voice reads the cards below it")
    target = _block(core, "private var narratedScrollTarget: (id: String, anchor: UnitPoint)?")
    assert "if isNarratingActionPlan, let anchor = planAnchorIndex {" in target


def a_finished_core_is_counted(s):
    store = s["progress"]
    mark = _block(store, "func markCompleted(order: Int, core: Int, bookCores: [Int])")
    _order(mark, "guard !completed.contains(k) else { return }", "completed.insert(k)",
           'Analytics.shared.track(.lessonCompleted, ["kind": .string("book_core")])',
           why="a finished core is the one Learn completion the funnel never sees, or a repeat counts twice")
    for fn in ("func restoreCompleted(", "private func merge("):
        assert "Analytics" not in _block(store, fn), f"`{fn}` replays completions as new ones"


def every_narration_clock_is_the_players(s):
    audio = s["audio"]
    assert "AudioClock.remainingSeconds(duration: duration, currentTime: currentTime)" in _block(
        audio, "var displayRemainingSeconds: Int")
    assert '"-" + AudioClock.label(seconds: displayRemainingSeconds)' in _block(audio, "var formattedRemainingTime: String"), (
        "elapsed + remaining adds up to one second less than the book")
    assert "AudioClock.label(seconds: displayRemainingSeconds)" in _block(audio, "var formattedRemainingClock: String")
    for prop, arg in (("var formattedCurrentTime: String", "currentTime"), ("var formattedDuration: String", "duration")):
        assert f"AudioClock.label({arg})" in _block(audio, prop), prop
    assert "func formatTime" not in audio, "a second clock in the player"
    assert "max(0, duration - currentTime)" in _block(audio, "var remainingTime: TimeInterval"), (
        "the sleep timer's exact remaining time was rounded")
    assert "audioManager.formattedRemainingClock" in _block(s["mini"], "private func formatRemainingTime()"), (
        "the mini player keeps its own clock: 62:10 beside the player's 1:02:10, and a NaN traps")
    assert "AudioClock.label(seconds: bookAudioInfo?.totalSeconds ?? audioDurationSeconds)" in _block(
        s["learn_models"], "var formattedAudioDuration: String"), "book 10 reads 62:10 beside the player's 1:02:10"
    assert "AudioClock.label(seconds: secs)" in _block(s["book"], "private func startTimeLabel(")
    assert "AudioClock.label(duration)" in _block(s["episode_model"], "var formattedDuration: String")


# ── Round two (2026-12-21) ───────────────────────────────────────────────────────────────────────

def a_failed_copy_streams_on_or_stands_down(s):
    fail = _block(s["audio"], "private func handlePlaybackFailure(")
    mirror = _block(fail, "if failedLocalMirror {")
    _order(mirror, "LearnAudioCache.shared.invalidate(url)",
           "if LearnAudioCache.shared.cachedFile(for: url) == nil {", "if hasStartedPlayback {",
           "preparePlayer(url: url)", "seekPreparedPlayer(to: currentTime)", "if wasActive {",
           "activateAudioSession()", "player?.playImmediately(", "playbackState = .playing",
           "} else {", "teardownPlayer()", "stopPlaybackTimer()", "return",
           why="a failed copy on the phone spent the one URL refresh before the stream was ever tried")
    gone = _block(mirror, "if LearnAudioCache.shared.cachedFile(for: url) == nil {")
    assert "didRetryAfterURLRefresh" not in gone, "the failed copy spends the URL refresh"
    prepared = gone[gone.index("} else {"):]
    assert "playImmediately" not in prepared and "activateAudioSession" not in prepared, (
        "a merely PREPARED copy that failed starts reading the book aloud")


def a_media_server_restart_keeps_the_copy_and_the_refresh(s):
    audio = s["audio"]
    fail = _block(audio, "private func handlePlaybackFailure(")
    _order(fail, "if Self.isMediaServicesReset(error) {", "if !didRebuildAfterMediaReset {",
           "didRebuildAfterMediaReset = true", "rebuildAfterMediaServicesReset()", "surfacePlaybackFailure(error)",
           "return", "LearnAudioCache.shared.invalidate(url)", "didRetryAfterURLRefresh = true",
           why="a media-server restart deleted the complete copy as corrupt and spent the URL refresh")
    check = _block(audio, "private static func isMediaServicesReset(")
    for part in ("AVFoundationErrorDomain", "AVError.Code.mediaServicesWereReset.rawValue", "NSUnderlyingErrorKey",
                 "depth < 8"):
        assert part in check, f"isMediaServicesReset lost `{part}`"
    rebuild = _block(audio, "private func rebuildAfterMediaServicesReset()")
    _order(rebuild, "let wasActive = isPlaying || isBuffering", "let at = currentTime", "isSessionActive = false",
           "preparePlayer(url: url)", "seekPreparedPlayer(to: at, countsAsJump: false)", "if wasActive { pauseEngine() }",
           why="the rebuilt player plays on by itself (maybe out of the speaker), or the restart counts as a jump")
    for verb in ("playImmediately", "resume()", "invalidate("):
        assert verb not in rebuild, f"the media-reset rebuild calls `{verb}`"
    observers = _block(audio, "private func setupAudioSessionInterruptionObservers()")
    assert "AVAudioSession.mediaServicesWereResetNotification" in observers
    assert "self?.rebuildAfterMediaServicesReset()" in observers
    ready = _block(audio, "private func handleItemStatusChange(")
    assert "didRebuildAfterMediaReset = false" in ready, "a later restart is reported instead of rebuilt"


def a_landed_copy_takes_over_a_stream_at_the_same_place(s):
    audio = s["audio"]
    swap = _block(audio, "private func swapToLocalCopyIfLanded() -> Bool")
    _order(swap, "!streaming.isFileURL", "LearnAudioCache.shared.cachedFile(for: url) != nil", "let at = currentTime",
           "preparePlayer(url: url)", "seekPreparedPlayer(to: at, countsAsJump: false)", "return true",
           why="a landed copy is never taken over, or the hand-over counts as a jump")
    _order(_block(audio, "func resume()"), "hasStartedPlayback = true", "_ = swapToLocalCopyIfLanded()", "if let player {",
           why="Play after a pause stays on the stream although the whole file is on the phone")
    status = _block(audio, "private func handleTimeControlStatusChange(")
    waiting = status[status.index("case .waitingToPlayAtSpecifiedRate:"): status.index("case .playing:")]
    _order(waiting, "if playbackState == .playing { playbackState = .loading }",
           "if playbackState == .loading, swapToLocalCopyIfLanded() {", "player?.playImmediately(",
           "playbackState = .playing", why="a stalled stream waits on the network with the whole file on the phone")
    seek = _block(audio, "private func seekPreparedPlayer(to time: TimeInterval, countsAsJump: Bool = true)")
    assert "if countsAsJump { seekEpoch &+= 1 }" in seek


def the_lock_screen_art_is_one_small_bitmap(s):
    art = _block(s["audio"], "private func artwork(for episode: AudioEpisode) -> MPMediaItemArtwork?")
    assert "format.scale = 2" in art and "UIGraphicsImageRenderer(size: size, format: format)" in art, (
        "the artwork renders at the screen's scale: an 1800 px, ~12 MiB bitmap per narration")
    assert "artworkCache = [episode.id: artwork]" in art, "every narration's artwork stays in memory for good"


def a_narration_resumes_where_it_was_left(s):
    audio = s["audio"]
    key = _block(audio, "static func resumeKey(for episode: AudioEpisode) -> String?")
    assert 'return "book:\\(order):\\(BookAudioInfo.byOrder[order]?.audioFile ?? "")"' in key, (
        "a book's place outlives its recording: a re-recording that keeps the whole-second length "
        "(book 8, r2 -> r3) resumes seconds into other words")
    assert "episode.bookCurriculumOrder" in key
    assert '"article:\\(episode.sourceId)"' in key
    assert "episode.id" not in key, "a book's id is new on every launch: its place would never be found again"
    saved = _block(audio, "func savedResumePoint(for episode: AudioEpisode) -> TimeInterval?")
    _order(saved, "Self.resumeKey(for: current) == key, hasStartedPlayback",
           "return Self.usableResumePoint(currentTime, duration: duration)",
           "guard let entry = resumePoints[key], entry.count == 3,",
           "abs(entry[1] - episode.duration) < 0.5 else { return nil }",
           "Self.usableResumePoint(entry[0], duration: episode.duration)",
           why="a merely prepared book hides its saved place behind the 0:00 playhead, or a place saved in "
               "another recording (a re-recorded book, a re-narrated article) seeks into other words")
    usable = _block(audio, "nonisolated private static func usableResumePoint(")
    assert "t.isFinite, t >= 1" in usable and "t >= duration - endSeekWindow" in usable, (
        "a place inside the drag-to-end window replays the end and marks it heard")
    assert "nonisolated private static let endSeekWindow: TimeInterval = 1" in audio
    save = _block(audio, "func saveResumePoint()")
    _order(save, "hasStartedPlayback", "episode.id != finishedEpisodeID",
           "Self.usableResumePoint(currentTime, duration: duration)",
           "resumePoints[key] = [t, episode.duration, Date().timeIntervalSince1970]", "Self.resumePointsLimit",
           "($0.value.last ?? 0) < ($1.value.last ?? 0)",
           "UserDefaults.standard.set(resumePoints, forKey: Self.resumePointsKey)",
           why="a finished narration writes its end back, a place forgets its recording, or the map grows "
               "without bound (eviction reads savedAt, the LAST element)")
    resume = _block(audio, "func resume()")
    assert "savedResumePoint" not in resume, (
        "a Lock Screen Play on the reader's prepared book jumps to the saved place in ANY core, under "
        "another core's text: the prepared start is the screen's (`load(_:startAt:)`)")
    _order(resume, "if !hasStartedPlayback {", "Analytics.shared.track(.audioPlayed",
           "if duration > 0, currentTime >= duration - 0.5 { seek(to: 0) }", "hasStartedPlayback = true",
           why="a prepared episode's first Play is not where its listening starts")
    _order(_block(audio, "func load("), "let start = startAt.isFinite ? max(0, startAt) : 0", "seekEpoch &+= 1",
           "currentTime = start", "hasStartedPlayback = false", "preparePlayer(url: url)", "seekPreparedPlayer(to: start)",
           why="the prepared book waits at 0:00, and a Lock Screen Play starts core 1 under another core's text")
    _order(_block(audio, "func parkPrepared(_ episode: AudioEpisode, at start: TimeInterval)"),
           "guard currentEpisode?.id == episode.id, !hasStartedPlayback,", "seek(to: start)",
           why="turning the reader's page moves a narration the listener already started")
    unload = _block(audio, "func unloadPrepared(_ episode: AudioEpisode)")
    _order(unload, "guard currentEpisode?.id == episode.id, !hasStartedPlayback else { return }", "teardownPlayer()",
           "currentEpisode = nil", "playbackState = .idle",
           why="a book prepared for a closed reader still answers a Lock Screen Play, or a started one is torn down")
    for kept in ("playbackGeneration", "saveResumePoint", "addToHistory", "compactReasons", "deactivateAudioSession",
                 "sleepTimer"):
        assert kept not in unload, (
            f"letting go of a prepared book touches `{kept}`: a Play tapped as the reader closed reads as moved on, "
            "or the unload does a full stop's work")
    assert set(re.findall(r"\b(\w+)\s*\(", unload)) == {"stopPlaybackTimer", "teardownPlayer"}, (
        "letting go of a prepared book calls more than the timer stop and the player teardown: a pause or a stop "
        "moves the generation, and a Play tapped as the reader closed is dropped")
    assert "self.load(retried, startAt: self.currentTime, isAutomaticRetry: true)" in _block(
        audio, "private func handlePlaybackFailure("), "a prepared book's URL refresh sends it back to 0:00"
    for fn in ("func load(", "private func begin("):
        _order(_block(audio, fn), "saveResumePoint()", "finishedEpisodeID = nil", "teardownPlayer()",
               why=f"`{fn}` drops the outgoing narration's place, or saves it after the playhead moved")
    for fn in ("private func pauseEngine()", "func stop()"):
        assert "saveResumePoint()" in _block(audio, fn), f"`{fn}` drops the narration's place"
    observers = _block(audio, "private func setupObservers()")
    assert "UIApplication.didEnterBackgroundNotification" in observers and "self?.saveResumePoint()" in observers, (
        "a narration playing when iOS ends the app loses its place")
    merge = observers.index(".merge(with: NotificationCenter.default.publisher(for: UIApplication.willTerminateNotification))")
    head = observers.rindex("NotificationCenter.default.publisher(for: UIApplication.didEnterBackgroundNotification)", 0, merge)
    lifecycle = observers[head: observers.index(".store(in: &cancellables)", merge)]
    sink = _block(lifecycle, ".sink")
    assert "self?.saveResumePoint()" in sink, "a narration playing when iOS ends the app loses its place"
    assert _flat(lifecycle).strip() == (
        "NotificationCenter.default.publisher(for: UIApplication.didEnterBackgroundNotification) "
        ".merge(with: NotificationCenter.default.publisher(for: UIApplication.willTerminateNotification)) "
        ".sink { [weak self] _ in self?.saveResumePoint() }"), (
        "the background/willTerminate save is delayed, debounced or re-dispatched, and the process exits before it runs")
    for hop in ("Task", "DispatchQueue", ".async", "RunLoop", "OperationQueue", ".perform"):
        assert hop not in save, f"the save itself is deferred ({hop}): the process exits before it writes"
    assert _flat(save).endswith("} UserDefaults.standard.set(resumePoints, forKey: Self.resumePointsKey) }"), (
        "the save's write is no longer its last, synchronous statement")
    tick = _block(audio, "private func preparePlayer(url: URL)")
    assert "Self.resumeSaveInterval" in tick and "self.saveResumePoint()" in tick
    assert "forgetResumePoint(for: episode)" in _block(audio, "private func handlePlaybackComplete()"), (
        "a finished narration resumes a tick before its end")
    place = _block(s["book"], "private var savedPlaceInResumeCore: TimeInterval?")
    _order(place, "guard !isMastered else { return nil }",
           "book.resumePoint(audioManager.savedResumePoint(for: bookAudioEpisode), inCore: resumeCoreNumber)",
           why="Continue Core N starts the core over after another narration played")
    _order(_block(s["book"], "private var resumeStartSeconds: TimeInterval"), "if isMastered { return 0 }",
           "savedPlaceInResumeCore ?? TimeInterval(book.coreStartSeconds(resumeCoreNumber) ?? 0)",
           why="the row's start and its label read different places")
    assert "} else if hasProgress || savedPlaceInResumeCore != nil {" in _block(
        s["book"], "private var buttonLabel: String"), 'a first listen stopped in core 1 resumes under "Listen Now"'
    direct = _flat(_block(s["core"], "private func handleDirectPlay()"))
    assert ("book.narrationStart(ofCore: content.chapterNumber, saved: audioManager.savedResumePoint(for: bookEpisode))"
            in direct), "the core's own play button starts the core over"
    start = _block(s["learn_models"], "func narrationStart(ofCore coreNumber: Int, saved: TimeInterval?) -> TimeInterval")
    assert "resumePoint(saved, inCore: coreNumber) ?? TimeInterval(coreStartSeconds(coreNumber) ?? 0)" in start, (
        "the core's Play and the reader's warm start start in different places")
    warm = _block(s["core"], "private func ensureBookEpisodeLoaded()")
    _order(warm, "if audioManager.currentEpisode?.id == currentAudioEpisode.id {",
           "audioManager.parkPrepared(currentAudioEpisode, at: readerNarrationStart)", "return",
           "guard !audioManager.hasActiveEpisode else { return }", "warmStartTask?.cancel()", "warmStartTask = Task {",
           "guard let episode = try? await book.playableAudioEpisode() else { return }",
           "guard !Task.isCancelled else { return }",
           "audioManager.parkPrepared(episode, at: readerNarrationStart)",
           "audioManager.load(episode, startAt: readerNarrationStart)",
           why="the prepared book stays parked at the core it was opened on while the reader turns pages, or a "
               "lookup that answers after the reader closed prepares the book behind it")
    # The reader's OWN modifier chain: what follows its ZStack. Inside the ZStack are the ScrollViewReader,
    # whose handlers of the same names act only while a narration plays, and header views that exist only
    # at some scroll offsets: a call moved into either passed a scan of the whole file, or of the body.
    body = _block(s["core"], "var body: some View {")
    stack = _block(body, "ZStack(alignment: .top) {")
    own = body[body.index(stack) + len(stack):]
    closing = _blocks(own, ".onDisappear {")
    assert len(closing) == 1 and _flat(closing[0]) == (
        "{ bookFinishedCancellable?.cancel() bookFinishedCancellable = nil warmStartTask?.cancel() "
        "warmStartTask = nil audioManager.unloadPrepared(currentAudioEpisode) }"), (
        "the book stays prepared after the reader closes: a Lock Screen or headphone Play starts a core nobody "
        "is reading and writes over the saved place")
    for trigger in (".onAppear {", ".onChange(of: currentContent.chapterNumber) {"):
        found = _blocks(own, trigger)
        assert len(found) == 1 and _flat(found[0]).startswith("{ ensureBookEpisodeLoaded()"), (
            f"the reader's own `{trigger}` no longer prepares or re-parks the book first thing and unconditionally: "
            "a reader opened with nothing playing, or a page turned, leaves a Lock Screen Play on another core")
    assert ("book.narrationStart(ofCore: currentContent.chapterNumber, saved: audioManager.savedResumePoint(for: "
            "currentAudioEpisode))") in _flat(_block(s["core"], "private var readerNarrationStart: TimeInterval")), (
        "the warm start parks somewhere the page on screen does not start")
    point = _block(s["learn_models"], "func resumePoint(_ saved: TimeInterval?, inCore coreNumber: Int) -> TimeInterval?")
    assert "saved >= TimeInterval(start), saved < TimeInterval(end)" in point, "a place in another core plays the wrong core"
    button = s["play_button"]
    assert button.count("audioManager.play(episode, startAt: audioManager.savedResumePoint(for: episode) ?? 0)") == 2, (
        "an article starts over at 0:00")
    discard = _block(s["state"], "private func discardDataForEndedSession() {")
    _order(discard, "LearnAudioCache.shared.purgeAll()", "AudioManager.shared.clearResumePointsForEndedSession()",
           why="the next account on the phone resumes this one's books")


def an_old_recording_leaves_the_phone(s):
    cache = s["cache"]
    assert "dropObsoleteBookMirrors()" in _block(cache, "private init()"), "old recordings stay on the phone for good"
    sweep = _block(cache, "private func dropObsoleteBookMirrors()")
    assert 'let prefix = Self.filename(for: "book-media/audio/")' in sweep
    assert 'BookAudioInfo.byOrder.values.map { Self.filename(for: "book-media/audio/\\($0.audioFile)") }' in sweep
    assert "guard name.hasPrefix(prefix), !current.contains(name), !busy.contains(name) else { continue }" in sweep, (
        "the sweep reaches past BOOK copies (Journey's offline fallback reads its own) or deletes this build's")


_BACKGROUND_OPS = (("urls", "book_audio_urls"), ("urls", "book_audio_revision"), ("progress", "book_progress_hydrate"),
                   ("progress", "book_progress_push"), ("bookmarks", "book_bookmark_hydrate"),
                   ("bookmarks", "book_bookmark_push"), ("bookmarks", "book_bookmark_remove"),
                   ("cache", "learn_audio_warm"))


def a_failing_background_sync_is_counted_once(s):
    once = _block(s["analytics"], "private func enqueueBackgroundFailureOnce(op: String, code: String)")
    _order(once, 'guard reportedBackgroundOps.insert("\\(op)|\\(code)").inserted else { return }',
           "enqueue(.backgroundSyncFailed,",
           why="every failure of a retrying loop is its own event, or one kind of failure hides another")
    gate = _block(s["app_error"], "func isReportableBackgroundFailure(raw error: Error) -> Bool")
    _order(gate, "if let apiError = error as? APIError, case .authRequired = apiError { return false }",
           "return !isExpectedOffline",
           why="a refusal that never left the phone (no session armed) is reported as a failing route")
    assert _flat(gate) == ("{ if let apiError = error as? APIError, case .authRequired = apiError { return false } "
                           "return !isExpectedOffline }"), (
        "the gate excuses more than the pre-flight refusal: a server's 401 AUTH_REQUIRED (the request left the "
        "phone) goes unreported again")
    for key in ("urls", "progress", "bookmarks"):
        src = s[key]
        at = 0
        while (at := src.find("code: appError.analyticsCode)", at + 1)) != -1:
            line_start = src.rfind("\n", 0, src.rfind("\n", 0, at))
            assert src[line_start:at].strip().startswith("if appError.isReportableBackgroundFailure(raw: error) {"), (
                f"{FILES[key]}: a background failure is reported without `isReportableBackgroundFailure`")
    fetch = _block(s["urls"], "private func fetch(epoch started: Int) async")
    _order(fetch, "} else if !next.isEmpty {", "} else if mismatched.isEmpty {", '"empty_unlocked"',
           why="an answer whose every book is another recording is also reported as an empty one")
    warm = _block(s["cache"], "func warm(_ remote: URL, unmeteredOnly: Bool = false)")
    assert "if let outcome, outcome != Self.expectedStop {" in warm
    persist = _block(s["cache"], "nonisolated private static func persist(")
    _order(persist, "?.code == .cancelled { return expectedStop }", "networkUnavailableReason != nil {",
           "return expectedStop", "routineOfflineCodes.contains(code) ? expectedStop :",
           why="a purge, a metered stop or a routine offline blip is reported as a failing warm")
    for key, op in _BACKGROUND_OPS:
        calls = re.findall(r'trackBackgroundFailureOnce\(\s*op: "' + op + r'",\s*code: ([^\n]*?)\)\s*\n', s[key])
        assert calls, f"{FILES[key]} no longer reports `{op}`"
        for code in calls:
            fixed = re.fullmatch(r'"[a-z_]+"|appError\.analyticsCode|outcome|'
                                 r'response\.temporarilyUnavailable \? "[a-z_]+" : "[a-z_]+"', code.strip())
            assert fixed, f"`{op}` reports `{code}`: analytics codes are fixed words, never error text"


def a_recording_being_updated_is_not_blamed_on_the_network(s):
    play = _block(s["learn_models"], "func playableAudioEpisode() async throws -> AudioEpisode")
    _order(play, "throw PlayableAudioFailure.locked", "BookAudioURLStore.shared.revisionMismatch.contains(curriculumOrder)",
           "throw PlayableAudioFailure.notOnServerYet", "throw PlayableAudioFailure.urlUnavailable",
           why='a recording the server is still updating says "check your connection"')
    urls = s["urls"]
    assert "@Published private(set) var revisionMismatch: Set<Int> = []" in urls
    assert "revisionMismatch = []" in _block(urls, "func reset()"), "one account's mismatch outlives its session"
    fetch = _block(urls, "private func fetch(epoch started: Int) async")
    _order(fetch, "mismatched.insert(book.curriculumOrder)", "revisionMismatch = mismatched",
           why="a mismatch is never recorded, or never cleared by a fetch that answers")


def a_book_copy_waits_for_wifi(s):
    _order(_block(s["audio"], "private func warmCacheIfWorthwhile()"),
           "guard NetworkMonitor.shared.isMetered == false else { return }", "pendingWarmURL = nil",
           "LearnAudioCache.shared.warm(url, unmeteredOnly: true)",
           why="a 13-43 MB book downloads a second time over cellular")
    _order(_block(s["cache"], "func warm(_ remote: URL, unmeteredOnly: Bool = false)"), "if unmeteredOnly {",
           "request.allowsExpensiveNetworkAccess = false", "request.allowsConstrainedNetworkAccess = false",
           "URLSession.shared.downloadTask(with: request)", why="Wi-Fi lost mid-download finishes the book on cellular")
    net = s["network"]
    assert "private(set) var isMetered: Bool?" in net, "an unknown network must read as metered (nil), never as Wi-Fi"
    assert "let metered = path.isExpensive || path.isConstrained" in _block(net, "monitor.pathUpdateHandler = {")
    assert "isMetered = metered" in _block(net, "private func apply(isOnline satisfied: Bool, isMetered metered: Bool)")


def a_new_account_never_inherits_the_last_ones_device_data(s):
    state = s["state"]
    assert 'static let deviceStoresOwnerKey = "session.deviceStoresOwner"' in state
    uses = sorted(line.strip() for line in state.splitlines() if "deviceStoresOwnerKey" in line)
    assert uses == sorted([
        'static let deviceStoresOwnerKey = "session.deviceStoresOwner"',
        "if let userId { UserDefaults.standard.set(userId, forKey: Self.deviceStoresOwnerKey) }",
        "if let stamp = UserDefaults.standard.string(forKey: Self.deviceStoresOwnerKey), !stamp.isEmpty {",
        "UserDefaults.standard.removeObject(forKey: Self.deviceStoresOwnerKey)",
    ]), ("the device-stores stamp gained a writer or a reader: an account whose fan-out never ran (a sign-in "
         "adopted without its profile) can be named the owner of the stores and of the parked push")
    auth = _block(state, "private func onAuthenticated(userId: String? = nil, identity: Int) async")
    assert _flat(_block(state, "private var deviceStoresOwner: String? {")) == (
        "{ if let recorded = stampOrLaunchOwner { return recorded } "
        "guard let adopted = adoptedSessionOwner, !adopted.isEmpty else { return nil } return adopted }"), (
        "a sign-in adopted without its profile outranks the stamp or the launch credential, or names nobody")
    assert _flat(_block(state, "private var stampOrLaunchOwner: String? {")) == (
        "{ if let stamp = UserDefaults.standard.string(forKey: Self.deviceStoresOwnerKey), !stamp.isEmpty "
        "{ return stamp } guard let subject = launchCredentialRead?.subject, !subject.isEmpty else { return nil } "
        "return subject }"), (
        "the stored credential outranks the stamp (an account whose fan-out never ran is taken for the owner of "
        "another account's stores), or the parked push's owner can be a sign-in adopted without its profile")
    assert _flat(_block(state, "private var lastAuthenticatedUserId: String?")) == (
        "{ didSet { guard lastAuthenticatedUserId == nil else { return } let ended = oldValue ?? deviceStoresOwner "
        "endingSessionOwner = ended if let pushOwner = oldValue ?? stampOrLaunchOwner "
        "{ endedSessionUserId = pushOwner } } }"), (
        "a session end in a process that authenticated nobody credits the stores to another account, the Learn "
        "keep falls back to an account whose session ended earlier, or a sign-in adopted without its profile "
        "(which never registered this phone for pushes) is named the owner of the previous account's alerts")
    for fn in ("func signOut() {", "private func endSessionForDeadCredential() {"):
        _order(_block(state, fn), "lastAuthenticatedUserId = nil", "discardDataForEndedSession()",
               why=f"`{fn}` discards before naming whose session ended: the stamp is gone by then, so the Learn "
                   "keep files the stores under nobody, or the account-switch branch runs")
    _order(_block(state, "private func settleSessionWithoutProfile("),
           "discardAdoptedSession(epoch: failure.epoch)", "return false",
           "if adoptedSessionOwner == nil, let account = failure.accountId, !account.isEmpty {",
           "adoptedSessionOwner = account", "await enterRestoringWindow(generation: generation)",
           why="a sign-in adopted without its profile names no owner (its lessons are kept for an account whose "
               "session ended before it), a later one renames stores holding the first one's work, or it is named "
               "only after the await a session end can land in")
    _order(_block(state, "private func discardDataForEndedSession() {"),
           "EndedLearnProgress.keep(for: lastAuthenticatedUserId ?? endingSessionOwner)", "endingSessionOwner = nil",
           "launchCredentialRead = nil", "adoptedSessionOwner = nil",
           why="the Learn keep names an account whose session ended earlier, or a sign-in adopted without its "
               "profile still names the owner of stores that were just emptied")
    _order(auth, "if lastAuthenticatedUserId == nil, let userId, let owner = deviceStoresOwner,",
           "owner.lowercased() != userId.lowercased() {", "lastAuthenticatedUserId = owner",
           "if let userId, let previous = lastAuthenticatedUserId, previous != userId {", "discardDataForEndedSession()",
           "lastAuthenticatedUserId = userId", "UserDefaults.standard.set(userId, forKey: Self.deviceStoresOwnerKey)",
           why="a second account signing in on a phone (or a restored backup) inherits the first one's books and bookmarks")
    discard = _block(state, "private func discardDataForEndedSession() {")
    _order(discard, "if lastAuthenticatedUserId == nil {", "AppleSignInStore.clearForEndedSession()",
           "TermsAcceptanceRecorder.shared.clearForEndedSession()", "} else {", "AppleSignInStore.clearPendingName()",
           "UserDefaults.standard.removeObject(forKey: Self.deviceStoresOwnerKey)",
           why="an account switch drops the incoming account's Apple link and queued Terms acceptance")


def a_reconnecting_account_is_never_asked_to_sign_in(s):
    handle = _block(s["state"], "func handleError(_ error: Error)")
    at = handle.index("case .signInRequired:")
    arm = handle[at: handle.index("default:", at)]
    _order(arm, "if hasUnusedStoredCredential {", 'Task { await restoreSessionIfNeeded(trigger: "handleError") }',
           'showToast("Reconnecting your account…", type: .info)', "return",
           "if auth.status == .authenticated { return }", "currentError = appError",
           why="a refused question asked a user the app had just called signed in to sign in again")
    chat = _block(s["chat_vm"], "private func reportTurnFailure(_ error: Error)")
    _order(chat, "if case .signInRequired = appError, let appState,",
           "appState.hasUnusedStoredCredential || appState.auth.status == .authenticated {",
           'errorMessage = "Reconnecting your account. Send your question again in a moment."',
           "appState?.handleError(error)", why='the chat banner says "Sign in" to someone who is signed in')


def the_book_cards_open_for_voiceover(s):
    cover = s["cover"]
    assert ".accessibilityIgnoresInvertColors()" in cover, "Smart Invert turns every cover into its negative"
    assert cover.count("role: .fill, fallback: AppColors.primaryFill)") == 2 and "Color(hex:" not in cover, (
        "a server cover colour reaches the white title unclamped")
    for key, prop in (("library_card", "onOpen"), ("education_card", "onTap")):
        card = s[key]
        assert ".lineLimit(3) .fixedSize(horizontal: false, vertical: true)" in _flat(card), (
            f"{FILES[key]}: long titles lose their end at the larger Text Sizes")
        assert f".accessibilityAddTraits({prop} == nil ? [] : .isButton)" in card, f"{FILES[key]}: not a button to VoiceOver"
        assert f".accessibilityAction {{ {prop}?() }}" in card, f"{FILES[key]}: VoiceOver cannot open the book"
    assert "onOpen: { selectedBook = book }" in s["library"], "the library never hands its cards the open action"
    assert '.accessibilityLabel("Completed")' in s["library_card"], "the completed badge is a bare checkmark"
    progress = _flat(s["library"])
    assert (".accessibilityElement(children: .combine) .accessibilityAddTraits(.isButton) "
            '.accessibilityHint("Opens your bookmarked book") .accessibilityAction { onOpenBookmarked?() }') in progress
    assert ('Image(systemName: "chevron.right") .font(AppTypography.iconTiny) .opacity(0.8) '
            ".accessibilityHidden(true)") in progress, "the combined button reads its chevron's symbol name"


def the_book_page_says_what_it_shows(s):
    book = s["book"]
    row = _block(book, "private struct CoreChapterTimelineRow: View")
    assert '.accessibilityValue(isCompleted ? "Completed" : "Not completed")' in row
    assert "private let uncompletedColor = AppColors.textMuted" in row, "an unread core's number is under 3:1"
    assert ".accessibilityAddTraits(selectedTab == tab ? .isSelected : [])" in _block(
        book, "private struct BookDetailTabSelector: View"), "VoiceOver cannot tell Core from About"
    for bar in ("private struct BookDetailMiniHeader: View", "private struct BookDetailHeroSection: View"):
        header = _flat(_block(book, bar))
        assert header.count(".frame(width: 44, height: 44) .contentShape(Rectangle()) } .buttonStyle(PlainButtonStyle())") == 3, (
            f"`{bar}`: a button is hit only on its glyph, not its 44-pt frame")
    listen = _flat(_block(book, "Button(action: handlePlayTapped) {"))
    assert listen.endswith("} .contentShape(Rectangle()) }"), "the Listen button answers only where its disc and words draw"
    assert ("BookDetailMiniHeader( opacity: headerOpacity, isBookmarked: isBookmarked, onBackTapped: { dismiss() }, "
            "onBookmarkTapped: { bookmarks.toggle(book.title) }, onShareTapped: { showShareSheet = true } ) "
            ".opacity(headerOpacity) .allowsHitTesting(headerOpacity > 0) " in _flat(book)), (
        "the fading header's drawn buttons refuse taps while the hero's have slid away, or its blank part is told "
        "another opacity than it draws at")
    assert ".ignoresSafeArea(edges: .top) .allowsHitTesting(opacity > 0.5) )" in _flat(
        _block(book, "private struct BookDetailMiniHeader: View")), "a faint header's blank part swallows taps meant for the hero"
    assert ".cornerRadius(AppCornerRadius.pill) .contentShape(Capsule())" in _flat(
        _block(book, "private struct BookDetailTabSelector: View")), "an unselected tab answers only on its word"
    assert ".accessibilityIgnoresInvertColors()" in _block(book, "private struct BookDetailCoverImage: View"), (
        "Smart Invert keeps the cover's colours but inverts its glow")
    assert book.count('.accessibilityLabel(isBookmarked ? "Remove bookmark" : "Bookmark")') >= 2


def the_reader_respects_voiceover_and_reduce_motion(s):
    core = s["core"]
    header = _block(core, "private struct CoreDetailHeaderSection: View")
    _order(header, "Text(content.chapterTitle)", ".accessibilityAddTraits(.isHeader)", ".accessibilityFocused(titleFocus)",
           why="the chapter title is no heading, or Back to Top cannot land VoiceOver on it")
    assert ".accessibilityLabel(playButtonLabel)" in header
    label = _block(core, "private var playButtonLabel: String")
    assert "entitlement.isLocked(bookEpisode)" in label and "isPreparingAudio" in label, (
        'the play button says "Play this core" over a lock and over a spinner')
    assert ".accessibilityAddTraits(.isHeader)" in _block(core, "private struct CoreHeadingView: View")
    assert ".accessibilityAddTraits(.isHeader)" in _block(s["read_along"], "if block.isHeading {")
    _order(core[core.index("case .backToTop:"):], "scrollToTop(scrollProxy)", "isTitleFocused = true",
           why="Back to Top leaves VoiceOver at the bottom of the page")
    _order(_block(core, "private func followScroll(_ scroll: () -> Void)"), "if reduceMotion {",
           "transaction.disablesAnimations = true", "withTransaction(transaction, scroll)",
           why="the page slides by itself at every narrated paragraph under Reduce Motion")
    assert core.count("followScroll {") >= 2, "a narration follow scrolls outside `followScroll`"
    _order(_block(core, "private func autoAdvanceReading(to new: Double)"),
           "guard !UIAccessibility.isVoiceOverRunning else { return }", "jumpReadingToCore(",
           why="the page turns under VoiceOver at every core boundary, talking over the narrator")
    glow = _block(s["artwork_thumb"], "struct AudioArtworkLarge: View")
    assert "isAnimating = !reduceMotion" in glow and "isAnimating = !reduce" in glow, "the glow pulses under Reduce Motion"
    bar = _block(s["island"], "private struct WaveformBar: View")
    assert "guard !reduceMotion else {" in _block(bar, "private func animateBar()"), "the waveform bounces under Reduce Motion"



def a_seek_completion_clears_only_its_own_guard(s):
    audio = s["audio"]
    assert "private var seekToken: UInt64 = 0" in audio
    for fn, target in (("func seek(to time: TimeInterval)", "clamped"),
                       ("private func seekPreparedPlayer(to time: TimeInterval, countsAsJump: Bool = true)", "time")):
        body = _block(audio, fn)
        _order(body, f"pendingSeekTarget = {target}", "seekToken &+= 1", "let token = seekToken",
               "guard let self, finished, self.seekToken == token else { return }", "self.pendingSeekTarget = nil",
               why=f"`{fn}`: an outgoing player's late seek clears the new player's guard, and its first "
                   "tick publishes 0:00, marking every earlier core heard")
        assert "self.pendingSeekTarget ==" not in body, f"`{fn}` matches a seek by its target again"


def the_player_controls_answer_on_their_whole_frame(s):
    player = s["player"]
    main = _flat(_block(player, "private var controlsSection: some View"))
    assert main.count(".frame(width: 56, height: 56) .contentShape(Rectangle())") == 2, "the ±15 s skips answer only on their glyph"
    extra = _flat(_block(player, "private var secondaryControlsSection: some View"))
    assert extra.count(".frame(width: 56) .frame(minHeight: HitSlop.minimumTarget) .contentShape(Rectangle())") == 4, (
        "Speed, Read, Sleep or Share answers only where its glyph and caption draw, or on less than 44 pt")
    assert '.frame(width: 44, height: 44) .contentShape(Rectangle()) } .accessibilityLabel("Minimize player")' in _flat(
        player), "Minimize answers only on its chevron"

GUARDS = {f.__name__: f for f in (
    every_playback_action_moves_the_generation, a_late_retry_checks_before_it_acts,
    play_during_a_url_refresh_waits_for_it, an_automatic_retry_is_nobodys_choice,
    a_failure_is_said_where_there_is_no_room_for_it, a_cover_over_a_stock_still_has_a_player, a_stock_in_a_cover_can_show_that_notice,
    a_player_on_a_replaced_url_moves_to_the_new_one, a_restart_by_the_engine_forgets_no_drag,
    a_finished_request_is_never_joined,
    only_a_failed_mirror_is_deleted, the_users_pause_drops_the_call_latch_and_the_systems_keeps_it,
    losing_the_headphones_pauses_a_buffering_clip, play_at_the_end_moves_the_player_too,
    a_speed_picked_while_buffering_is_applied, end_of_episode_sleep_lets_the_episode_end,
    a_jump_is_announced_before_the_playhead_moves, pressing_play_twice_is_one_episode,
    the_system_controls_go_to_the_open_lesson, listening_is_recorded_once_and_everywhere,
    an_end_reached_by_dragging_completes_nothing, a_late_url_answer_cannot_cross_sessions,
    clearing_the_cache_stops_what_is_still_downloading, an_unread_plan_is_not_a_locked_one,
    a_session_that_ended_is_never_revived, a_switched_account_gets_its_plan_back,
    play_after_a_pause_carries_on, a_slow_listen_tap_never_steals_the_player,
    the_highlight_is_one_activation_per_paragraph, only_listening_turns_the_page,
    every_completion_step_does_something, an_article_is_known_by_its_slug,
    an_article_unlocked_while_open_gets_its_narration, an_article_chat_never_starts_blind, a_failure_in_a_cover_is_seen,
    a_cover_draws_the_player_it_hides, a_cancelled_drag_lets_go, the_bookmark_is_a_real_target,
    the_library_header_keeps_the_ring_clear,
    a_failed_narration_never_shows_the_systems_words, a_sleep_countdown_counts_playing_and_stalled_time,
    a_finished_narration_does_not_burn_the_sleep_timer, a_failed_book_says_resume,
    a_core_switch_never_inherits_the_spinner, a_lapsed_plan_gets_the_plan_sheet,
    the_reader_opens_on_the_paragraph_being_read, the_spoken_action_plan_is_followed,
    a_finished_core_is_counted, every_narration_clock_is_the_players,
    a_failed_copy_streams_on_or_stands_down, a_media_server_restart_keeps_the_copy_and_the_refresh,
    a_landed_copy_takes_over_a_stream_at_the_same_place, the_lock_screen_art_is_one_small_bitmap,
    a_narration_resumes_where_it_was_left, an_old_recording_leaves_the_phone,
    a_failing_background_sync_is_counted_once, a_recording_being_updated_is_not_blamed_on_the_network,
    a_book_copy_waits_for_wifi, a_new_account_never_inherits_the_last_ones_device_data,
    a_reconnecting_account_is_never_asked_to_sign_in, the_book_cards_open_for_voiceover,
    the_book_page_says_what_it_shows, the_reader_respects_voiceover_and_reduce_motion,
    a_seek_completion_clears_only_its_own_guard, the_player_controls_answer_on_their_whole_frame,
)}


@pytest.mark.parametrize("guard", sorted(GUARDS))
def test_guard_holds(guard):
    GUARDS[guard](_sources())


# (guard, file, anchor inside which to mutate or "", old, new). `old` must still be there, so a
# mutation that stopped applying fails loudly instead of proving nothing.
MUTATIONS = [
    ("every_playback_action_moves_the_generation", "audio", "func stop()", "playbackGeneration &+= 1", ""),
    ("every_playback_action_moves_the_generation", "audio", "func pauseForExternalAudio()", "playbackGeneration &+= 1", ""),
    ("a_late_retry_checks_before_it_acts", "audio", "private func handlePlaybackFailure(", " && self.playbackGeneration == generation", ""),
    ("a_late_retry_checks_before_it_acts", "audio", "private func handlePlaybackFailure(", "guard isWaiting || isUntouched else", "guard isStillHere else"),
    ("play_during_a_url_refresh_waits_for_it", "audio", "func resume()", "if player == nil, refreshingEpisodeID == episode.id {", "if false {"),
    ("play_during_a_url_refresh_waits_for_it", "audio", "private func handlePlaybackFailure(", "if self.refreshingEpisodeID == episode.id { self.refreshingEpisodeID = nil }", ""),
    ("an_automatic_retry_is_nobodys_choice", "audio", "private func begin(", "if !isAutomaticRetry { playbackGeneration &+= 1 }", "playbackGeneration &+= 1"),
    ("an_automatic_retry_is_nobodys_choice", "audio", "private func handlePlaybackFailure(", "startAt: self.currentTime, isAutomaticRetry: true", "startAt: self.currentTime"),
    ("a_failure_is_said_where_there_is_no_room_for_it", "audio", "private func surfacePlaybackFailure(", "!smallControlScreens.isEmpty", "isCompactMode"),
    ("a_failure_is_said_where_there_is_no_room_for_it", "overlay", "", "if !showBottomMiniPlayer { audioManager.setSmallControlScreen(isActiveTab, token: token) }", ""),
    ("a_stock_in_a_cover_can_show_that_notice", "search", "", ".errorPresentationHost()", ""),
    ("a_stock_in_a_cover_can_show_that_notice", "tabs", "", ".errorPresentationHost()", ""),
    ("a_player_on_a_replaced_url_moves_to_the_new_one", "audio", "", "|| (failedURL != nil && failedURL != url)", ""),
    ("a_restart_by_the_engine_forgets_no_drag", "audio", "private func begin(", "if !isAutomaticRetry { endReachedBySeek = false }", "endReachedBySeek = false"),
    ("a_cover_over_a_stock_still_has_a_player", "overlay", "", "isInsideModalPresentation == true || ", ""),
    ("a_cover_over_a_stock_still_has_a_player", "overlay", "", "if isOffered {", "if true {"),
    ("a_finished_request_is_never_joined", "moves_store", "func prefetch() async", "self.prefetchTask = nil", ""),
    ("a_finished_request_is_never_joined", "journey_store", "func prefetch() async", "self.prefetchTask = nil", ""),
    ("only_listening_turns_the_page", "core", "private func autoAdvanceReading(", "guard let previous,", "guard audioManager.isPlaying, let previous,"),
    ("a_late_retry_checks_before_it_acts", "audio", "private func handlePlaybackFailure(", "startAt: self.currentTime", "startAt: 0"),
    ("only_a_failed_mirror_is_deleted", "audio", "private func handlePlaybackFailure(", "if failedLocalMirror {", "if true {"),
    ("the_users_pause_drops_the_call_latch_and_the_systems_keeps_it", "audio", "private func handleInterruption(", "{ pauseEngine() }", "{ pause() }"),
    ("the_users_pause_drops_the_call_latch_and_the_systems_keeps_it", "audio", "    func pause()", "wasPlayingBeforeInterruption = false", ""),
    ("losing_the_headphones_pauses_a_buffering_clip", "audio", "private func handleRouteChange(", " || isBuffering", ""),
    ("play_at_the_end_moves_the_player_too", "audio", "func resume()", "{ seek(to: 0) }", "{ currentTime = 0 }"),
    ("play_at_the_end_moves_the_player_too", "audio", "func resume()", "if isPlaybackErrored { didRetryAfterURLRefresh = false }", ""),
    ("a_speed_picked_while_buffering_is_applied", "audio", "private func updatePlaybackSpeed(", " || playbackState == .loading", ""),
    ("end_of_episode_sleep_lets_the_episode_end", "audio", "private func startSleepTimer()", "self.sleepTimerRemaining = self.remainingTime\n                    return", "self.sleepTimerRemaining = self.remainingTime"),
    ("a_jump_is_announced_before_the_playhead_moves", "audio", "private func begin(", "seekEpoch &+= 1", ""),
    ("pressing_play_twice_is_one_episode", "audio", "func hasMovedOn(", " || hasActiveEpisode", ""),
    ("the_system_controls_go_to_the_open_lesson", "audio", "private func setupRemoteCommands()", "handleRemoteTransport(.play)", "resume()"),
    ("the_system_controls_go_to_the_open_lesson", "audio", "private func handleRemoteSeek(", "!lessonOwnsRemote, ", ""),
    ("listening_is_recorded_once_and_everywhere", "app", "", "LearnListeningRecorder.shared.start()", ""),
    ("listening_is_recorded_once_and_everywhere", "recorder", "private func playheadMoved(", "guard !audio.endReachedBySeek else { return }", ""),
    ("listening_is_recorded_once_and_everywhere", "article", "", "var body: some View {", "let x = audioManager.playbackDidComplete\n    var body: some View {"),
    ("an_end_reached_by_dragging_completes_nothing", "audio", "func seek(to time:", "seekEpoch &+= 1", "seekEpoch &+= 1; currentTime = clamped"),
    ("a_late_url_answer_cannot_cross_sessions", "urls", "private func fetch(", "guard started == epoch else { return }", ""),
    ("a_late_url_answer_cannot_cross_sessions", "urls", "private func load()", "if started == epoch { inFlight = nil }", "inFlight = nil"),
    ("clearing_the_cache_stops_what_is_still_downloading", "cache", "func purgeAll()", "entry.task.cancel()", ""),
    ("clearing_the_cache_stops_what_is_still_downloading", "cache", "func warm(", "generation == self.purgeGeneration", "true"),
    ("an_unread_plan_is_not_a_locked_one", "entitlement", "func lockForEndedSession()", "tierIsKnown = false", ""),
    ("an_unread_plan_is_not_a_locked_one", "entitlement", "func refuseIfLocked(", "guard tierIsKnown else", "guard true else"),
    ("an_unread_plan_is_not_a_locked_one", "state", "func discardDataForEndedSession()", "lockForEndedSession()", "update(tier: .free)"),
    ("a_session_that_ended_is_never_revived", "state", "func establishAuthenticatedSession(", "guard identity == identityGeneration else", "guard true else"),
    ("a_session_that_ended_is_never_revived", "state", "func refreshProfile()", "guard isStillSignedIn(as: identity) else { return }", ""),
    ("play_after_a_pause_carries_on", "book", "private func handlePlayTapped()", " || canResumeInPlace", ""),
    ("play_after_a_pause_carries_on", "core", "private var canResumeInPlace: Bool", "&& audioManager.currentTime < audioManager.duration - 0.5", ""),
    ("a_slow_listen_tap_never_steals_the_player", "core", "private func handleDirectPlay()", "guard !audioManager.hasMovedOn(since: generation, from: episode) else { return }", ""),
    ("the_highlight_is_one_activation_per_paragraph", "core", "var activeReadAlongSection", "ReadAlongText.activeIndex(block.sentences, t) != nil", "block.sentences.contains { $0.start <= t && t < $0.end }"),
    ("only_listening_turns_the_page", "core", "private func autoAdvanceReading(", "previous.seekEpoch == audioManager.seekEpoch, ", ""),
    ("every_completion_step_does_something", "core", "", "scrollToTop(scrollProxy)", "break"),
    ("an_article_is_known_by_its_slug", "article", "private var audioEpisode", "sourceId: narrationKey", "sourceId: shown.id.uuidString"),
    ("an_article_unlocked_while_open_gets_its_narration", "article", "", "|\\(entitlement.isUnlocked)", ""),
    ("an_article_unlocked_while_open_gets_its_narration", "article", "private func loadNarrationIfMissing()", "guard shown.slug == slug else { return }", ""),
    ("an_article_chat_never_starts_blind", "article", "", "context: shown.groundingText,", ""),
    ("a_failure_in_a_cover_is_seen", "core", "", ".errorPresentationHost()", ""),
    ("a_failure_in_a_cover_is_seen", "library", "", ".environment(\\.appState, appState)", ""),
    ("a_cover_draws_the_player_it_hides", "theme", "", ".globalAudioOverlay(token:", ".other(token:"),
    ("a_cancelled_drag_lets_go", "mini", ".onChange(of: isDragActive)", "dragOffset = 0", ""),
    ("a_cancelled_drag_lets_go", "player", "struct AudioProgressSlider: View", "max(1, geometry.size.width)", "geometry.size.width"),
    ("the_bookmark_is_a_real_target", "bookmark", "", ".contentShape(Rectangle())", ""),
    ("the_library_header_keeps_the_ring_clear", "library", "", "(progress * 100).rounded()", "progress * 100"),
    ("a_failed_narration_never_shows_the_systems_words", "audio", "private static func narrationFailure(",
     "return .unknown(message: narrationStoppedMessage)", "return AppError.from(error ?? URLError(.unknown))"),
    ("a_failed_narration_never_shows_the_systems_words", "audio", "private func surfacePlaybackFailure(",
     "Self.narrationFailure(error)", "AppError.from(error ?? URLError(.unknown))"),
    ("a_sleep_countdown_counts_playing_and_stalled_time", "audio", "private func startSleepTimer()",
     "guard self.playbackState == .playing || self.playbackState == .loading else { return }", ""),
    ("a_sleep_countdown_counts_playing_and_stalled_time", "audio", "private func startSleepTimer()",
     "guard self.playbackState == .playing || self.playbackState == .loading else { return }",
     "guard self.playbackState == .playing else { return }"),
    ("a_sleep_countdown_counts_playing_and_stalled_time", "audio", "private func pauseEngine()", "stopSleepTimer()", ""),
    ("a_finished_narration_does_not_burn_the_sleep_timer", "audio", "private func handlePlaybackComplete()",
     "stopSleepTimer()\n            currentTime = duration", "currentTime = duration"),
    ("a_failed_book_says_resume", "book", "private var buttonLabel: String", "} else if failedHere {", "} else if false {"),
    ("a_core_switch_never_inherits_the_spinner", "core", "private func handleDirectPlay()",
     "guard token == playTapToken else { return }\n                guard !audioManager.hasMovedOn(since: generation, from: episode)",
     "guard !audioManager.hasMovedOn(since: generation, from: episode)"),
    ("a_core_switch_never_inherits_the_spinner", "core", "", "{ preparingCore == content.chapterNumber }", "{ preparingCore != nil }"),
    ("a_lapsed_plan_gets_the_plan_sheet", "learn_models", "func playableAudioEpisode() async throws -> AudioEpisode",
     "if BookAudioURLStore.shared.audioLocked { throw PlayableAudioFailure.locked }", ""),
    ("a_lapsed_plan_gets_the_plan_sheet", "urls", "",
     "if response.audioLocked && LearnAudioEntitlement.shared.isUnlocked {", "if false {"),
    ("a_lapsed_plan_gets_the_plan_sheet", "core", "private func handleDirectPlay()",
     "entitlement.requestUpgradeForRefusedNarration()", "AppActions.shared.reportMutationFailure(error, action: \"x\")"),
    ("a_lapsed_plan_gets_the_plan_sheet", "entitlement", "func requestUpgradeForRefusedNarration()", "upgradeRequested.send()", ""),
    ("the_reader_opens_on_the_paragraph_being_read", "core", "",
     "guard let target = narratedScrollTarget else { return }\n                showNarratedSection(target, scrollProxy)", ""),
    ("the_reader_opens_on_the_paragraph_being_read", "core", "",
     "let target = narratedScrollTarget\n", "let target: (id: String, anchor: UnitPoint)? = nil\n"),
    ("the_reader_opens_on_the_paragraph_being_read", "core", ".onChange(of: audioManager.playbackState) { old, new in",
     "guard old == .paused, new == .playing, let target", "guard new == .playing, let target"),
    ("the_reader_opens_on_the_paragraph_being_read", "core", "private func jumpReadingToCore(", "followRequest &+= 1\n", ""),
    ("the_reader_opens_on_the_paragraph_being_read", "core", ".onChange(of: followRequest)",
     "showNarratedSection(target, scrollProxy)", "scrollToTop(scrollProxy)"),
    ("the_spoken_action_plan_is_followed", "core", "", '.id("coreSection-\\(index)")', ""),
    ("the_spoken_action_plan_is_followed", "core", "private var isNarratingActionPlan: Bool",
     "return t >= lastEnd && t < end", "return t >= lastEnd"),
    ("a_finished_core_is_counted", "progress", "func markCompleted(order: Int, core: Int, bookCores: [Int])",
     'Analytics.shared.track(.lessonCompleted, ["kind": .string("book_core")])', ""),
    ("every_narration_clock_is_the_players", "audio", "var formattedRemainingTime: String",
     "AudioClock.label(seconds: displayRemainingSeconds)", "AudioClock.label(remainingTime)"),
    ("every_narration_clock_is_the_players", "mini", "private func formatRemainingTime()",
     "audioManager.formattedRemainingClock", "audioManager.formattedRemainingTime"),
    # Round two (2026-12-21).
    ("a_failed_copy_streams_on_or_stands_down", "audio", "private func handlePlaybackFailure(",
     "if LearnAudioCache.shared.cachedFile(for: url) == nil {\n                    if hasStartedPlayback {",
     "if false {\n                    if hasStartedPlayback {"),
    ("a_failed_copy_streams_on_or_stands_down", "audio", "private func handlePlaybackFailure(",
     "                        teardownPlayer()\n                        stopPlaybackTimer()\n                    }\n                    return",
     "                        activateAudioSession()\n                        player?.playImmediately(atRate: 1)\n"
     "                    }\n                    return"),
    ("a_media_server_restart_keeps_the_copy_and_the_refresh", "audio", "private func handlePlaybackFailure(",
     "if Self.isMediaServicesReset(error) {", "if false {"),
    ("a_media_server_restart_keeps_the_copy_and_the_refresh", "audio", "private func rebuildAfterMediaServicesReset()",
     "if wasActive { pauseEngine() }", "if wasActive { player?.playImmediately(atRate: 1) }"),
    ("a_media_server_restart_keeps_the_copy_and_the_refresh", "audio", "private func handleItemStatusChange(",
     "didRebuildAfterMediaReset = false\n", ""),
    ("a_landed_copy_takes_over_a_stream_at_the_same_place", "audio", "func resume()", "_ = swapToLocalCopyIfLanded()\n", ""),
    ("a_landed_copy_takes_over_a_stream_at_the_same_place", "audio", "private func swapToLocalCopyIfLanded() -> Bool",
     "seekPreparedPlayer(to: at, countsAsJump: false)", "seekPreparedPlayer(to: at)"),
    ("a_landed_copy_takes_over_a_stream_at_the_same_place", "audio", "private func handleTimeControlStatusChange(",
     "if playbackState == .loading, swapToLocalCopyIfLanded() {", "if false {"),
    ("the_lock_screen_art_is_one_small_bitmap", "audio", "private func artwork(for episode: AudioEpisode)",
     "artworkCache = [episode.id: artwork]", "artworkCache[episode.id] = artwork"),
    ("the_lock_screen_art_is_one_small_bitmap", "audio", "private func artwork(for episode: AudioEpisode)",
     "format.scale = 2\n", ""),
    ("a_narration_resumes_where_it_was_left", "audio", "static func resumeKey(for episode: AudioEpisode)",
     '"book:\\(order):', '"book:\\(episode.id):'),
    ("a_narration_resumes_where_it_was_left", "audio", "static func resumeKey(for episode: AudioEpisode)",
     ':\\(BookAudioInfo.byOrder[order]?.audioFile ?? "")"', '"'),
    ("a_narration_resumes_where_it_was_left", "audio", "private func pauseEngine()", "saveResumePoint()\n", ""),
    ("a_narration_resumes_where_it_was_left", "audio", "private func handlePlaybackComplete()",
     "forgetResumePoint(for: episode)", "_ = episode"),
    ("a_narration_resumes_where_it_was_left", "audio", "func saveResumePoint()",
     "episode.id != finishedEpisodeID,", ""),
    ("a_narration_resumes_where_it_was_left", "learn_models", "func resumePoint(_ saved: TimeInterval?, inCore",
     "saved >= TimeInterval(start), saved < TimeInterval(end)", "saved >= TimeInterval(start)"),
    ("a_narration_resumes_where_it_was_left", "state", "private func discardDataForEndedSession() {",
     "AudioManager.shared.clearResumePointsForEndedSession()\n", ""),
    ("a_narration_resumes_where_it_was_left", "core", "private func handleDirectPlay()",
     "book.narrationStart(ofCore: content.chapterNumber,", "book.narrationStart(ofCore: 1,"),
    ("a_narration_resumes_where_it_was_left", "learn_models", "func narrationStart(ofCore coreNumber: Int",
     "resumePoint(saved, inCore: coreNumber) ?? ", ""),
    ("a_narration_resumes_where_it_was_left", "core", "private func ensureBookEpisodeLoaded()",
     "            audioManager.parkPrepared(currentAudioEpisode, at: readerNarrationStart)\n", ""),
    ("a_narration_resumes_where_it_was_left", "core", "private func ensureBookEpisodeLoaded()",
     "audioManager.load(episode, startAt: readerNarrationStart)", "audioManager.load(episode)"),
    ("a_narration_resumes_where_it_was_left", "core", "private var readerNarrationStart: TimeInterval",
     "book.narrationStart(ofCore: currentContent.chapterNumber,", "book.narrationStart(ofCore: 1,"),
    ("a_narration_resumes_where_it_was_left", "audio", "func load(", "currentTime = start", "currentTime = 0"),
    ("a_narration_resumes_where_it_was_left", "audio", "func load(", "            seekPreparedPlayer(to: start)\n", ""),
    ("a_narration_resumes_where_it_was_left", "audio", "func parkPrepared(", "!hasStartedPlayback,", ""),
    ("a_narration_resumes_where_it_was_left", "audio", "private func handlePlaybackFailure(",
     "self.load(retried, startAt: self.currentTime, isAutomaticRetry: true)",
     "self.load(retried, isAutomaticRetry: true)"),
    ("a_narration_resumes_where_it_was_left", "audio", "func resume()",
     'Analytics.shared.track(.audioPlayed, ["kind": .string(episode.category.rawValue)])',
     'Analytics.shared.track(.audioPlayed, ["kind": .string(episode.category.rawValue)])\n'
     '            if let saved = savedResumePoint(for: episode) { seek(to: saved) }'),
    ("an_old_recording_leaves_the_phone", "cache", "private func dropObsoleteBookMirrors()",
     "name.hasPrefix(prefix), ", ""),
    ("an_old_recording_leaves_the_phone", "cache", "private init()", "dropObsoleteBookMirrors()\n", ""),
    ("a_failing_background_sync_is_counted_once", "analytics", "private func enqueueBackgroundFailureOnce(",
     'guard reportedBackgroundOps.insert("\\(op)|\\(code)").inserted else { return }\n', ""),
    ("a_failing_background_sync_is_counted_once", "analytics", "private func enqueueBackgroundFailureOnce(",
     'insert("\\(op)|\\(code)")', "insert(op)"),
    ("a_failing_background_sync_is_counted_once", "app_error", "func isReportableBackgroundFailure(raw error: Error) -> Bool",
     "if let apiError = error as? APIError, case .authRequired = apiError { return false }\n", ""),
    ("a_failing_background_sync_is_counted_once", "app_error", "func isReportableBackgroundFailure(raw error: Error) -> Bool",
     "        return !isExpectedOffline",
     "        if case .signInRequired = self { return false }\n        return !isExpectedOffline"),
    ("a_failing_background_sync_is_counted_once", "app_error", "func isReportableBackgroundFailure(raw error: Error) -> Bool",
     "        return !isExpectedOffline",
     "        if let apiError = error as? APIError, apiError.isSignInRequired { return false }\n        return !isExpectedOffline"),
    ("a_failing_background_sync_is_counted_once", "progress", "",
     'if appError.isReportableBackgroundFailure(raw: error) {\n                    Analytics.shared.trackBackgroundFailureOnce(op: "book_progress_push"',
     'if true {\n                    Analytics.shared.trackBackgroundFailureOnce(op: "book_progress_push"'),
    ("a_failing_background_sync_is_counted_once", "urls", "private func fetch(epoch started: Int) async",
     "} else if mismatched.isEmpty {", "} else {"),
    ("a_failing_background_sync_is_counted_once", "cache", "nonisolated private static func persist(",
     "routineOfflineCodes.contains(code) ? expectedStop : ", ""),
    ("a_failing_background_sync_is_counted_once", "bookmarks", "",
     'trackBackgroundFailureOnce(op: "book_bookmark_remove", code: appError.analyticsCode)',
     'trackBackgroundFailureOnce(op: "book_bookmark_remove", code: error.localizedDescription)'),
    ("a_recording_being_updated_is_not_blamed_on_the_network", "learn_models",
     "func playableAudioEpisode() async throws -> AudioEpisode",
     "throw PlayableAudioFailure.notOnServerYet", "throw PlayableAudioFailure.urlUnavailable"),
    ("a_recording_being_updated_is_not_blamed_on_the_network", "urls", "func reset()", "revisionMismatch = []\n", ""),
    ("a_book_copy_waits_for_wifi", "audio", "private func warmCacheIfWorthwhile()",
     "guard NetworkMonitor.shared.isMetered == false else { return }\n", ""),
    ("a_book_copy_waits_for_wifi", "cache", "func warm(_ remote: URL, unmeteredOnly: Bool = false)",
     "request.allowsExpensiveNetworkAccess = false\n", ""),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state",
     "private func onAuthenticated(userId: String? = nil, identity: Int) async",
     "lastAuthenticatedUserId = owner\n", ""),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private func discardDataForEndedSession() {",
     "if lastAuthenticatedUserId == nil {\n            AppleSignInStore.clearForEndedSession()",
     "if true {\n            AppleSignInStore.clearForEndedSession()"),
    ("a_reconnecting_account_is_never_asked_to_sign_in", "state", "func handleError(_ error: Error)",
     '                showToast("Reconnecting your account…", type: .info)\n                return\n', ""),
    ("a_reconnecting_account_is_never_asked_to_sign_in", "chat_vm", "private func reportTurnFailure(_ error: Error)",
     "appState.hasUnusedStoredCredential || appState.auth.status == .authenticated {", "false {"),
    ("the_book_cards_open_for_voiceover", "cover", "", ".accessibilityIgnoresInvertColors()\n", ""),
    ("the_book_cards_open_for_voiceover", "library_card", "", ".accessibilityAction { onOpen?() }", ""),
    ("the_book_cards_open_for_voiceover", "education_card", "", ".lineLimit(3)", ".lineLimit(2)"),
    ("the_book_page_says_what_it_shows", "book", "private struct BookDetailTabSelector: View",
     ".accessibilityAddTraits(selectedTab == tab ? .isSelected : [])", ""),
    ("the_book_page_says_what_it_shows", "book", "private struct CoreChapterTimelineRow: View",
     '.accessibilityValue(isCompleted ? "Completed" : "Not completed")', ""),
    ("the_reader_respects_voiceover_and_reduce_motion", "core", "private func followScroll(",
     "transaction.disablesAnimations = true\n", ""),
    ("the_reader_respects_voiceover_and_reduce_motion", "core", "private func autoAdvanceReading(to new: Double)",
     "guard !UIAccessibility.isVoiceOverRunning else { return }\n", ""),
    ("the_reader_respects_voiceover_and_reduce_motion", "core", "", "isTitleFocused = true\n", ""),
    ("the_reader_respects_voiceover_and_reduce_motion", "island", "private func animateBar()",
     "guard !reduceMotion else {", "if false {"),
    # Round three (2026-12-22): the review of the round-two fixes.
    ("a_narration_resumes_where_it_was_left", "audio", "func savedResumePoint(for episode: AudioEpisode)",
     "abs(entry[1] - episode.duration) < 0.5 else", "true else"),
    ("a_narration_resumes_where_it_was_left", "audio", "func saveResumePoint()",
     "[t, episode.duration, Date().timeIntervalSince1970]", "[t, Date().timeIntervalSince1970]"),
    ("a_narration_resumes_where_it_was_left", "audio", "nonisolated private static func usableResumePoint(",
     "t >= duration - endSeekWindow", "t >= duration - 0.5"),
    ("a_narration_resumes_where_it_was_left", "audio", "private func setupObservers()",
     ".merge(with: NotificationCenter.default.publisher(for: UIApplication.willTerminateNotification))\n",
     ".merge(with: NotificationCenter.default.publisher(for: UIApplication.willTerminateNotification))\n"
     "            .receive(on: DispatchQueue.main)\n"),
    ("a_narration_resumes_where_it_was_left", "book", "private var buttonLabel: String",
     "hasProgress || savedPlaceInResumeCore != nil", "hasProgress"),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state",
     "private func onAuthenticated(userId: String? = nil, identity: Int) async",
     "let owner = deviceStoresOwner,", "let owner = launchCredentialRead?.subject,"),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private var stampOrLaunchOwner: String? {",
     "        if let stamp = UserDefaults.standard.string(forKey: Self.deviceStoresOwnerKey), !stamp.isEmpty {\n"
     "            return stamp\n        }\n", ""),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private var lastAuthenticatedUserId: String?",
     "oldValue ?? deviceStoresOwner", "oldValue ?? launchCredentialRead?.subject"),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private var lastAuthenticatedUserId: String?",
     "            endingSessionOwner = ended\n", ""),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "func signOut() {",
     "lastAuthenticatedUserId = nil\n\n        discardDataForEndedSession()",
     "discardDataForEndedSession()\n        lastAuthenticatedUserId = nil"),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private func endSessionForDeadCredential() {",
     "lastAuthenticatedUserId = nil\n        discardDataForEndedSession()",
     "discardDataForEndedSession()\n        lastAuthenticatedUserId = nil"),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private var deviceStoresOwner: String? {",
     "guard let adopted = adoptedSessionOwner, !adopted.isEmpty else { return nil }\n        return adopted",
     "return nil"),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private func discardDataForEndedSession() {",
     "lastAuthenticatedUserId ?? endingSessionOwner", "lastAuthenticatedUserId ?? endedSessionUserId"),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private func discardDataForEndedSession() {",
     "        adoptedSessionOwner = nil\n", ""),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private func settleSessionWithoutProfile(",
     "if adoptedSessionOwner == nil, let account", "if let account"),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private func settleSessionWithoutProfile(",
     "            adoptedSessionOwner = account\n", ""),
    # Round six (2026-12-22): the review of the round-five fixes.
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private var lastAuthenticatedUserId: String?",
     "oldValue ?? stampOrLaunchOwner", "oldValue ?? deviceStoresOwner"),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private var lastAuthenticatedUserId: String?",
     "if let pushOwner = oldValue ?? stampOrLaunchOwner { endedSessionUserId = pushOwner }",
     "if let ended { endedSessionUserId = ended }"),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private var stampOrLaunchOwner: String? {",
     "        if let stamp = UserDefaults.standard.string(forKey: Self.deviceStoresOwnerKey), !stamp.isEmpty {\n",
     "        if let subject = launchCredentialRead?.subject, !subject.isEmpty { return subject }\n"
     "        if let stamp = UserDefaults.standard.string(forKey: Self.deviceStoresOwnerKey), !stamp.isEmpty {\n"),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private var stampOrLaunchOwner: String? {",
     "guard let subject = launchCredentialRead?.subject, !subject.isEmpty else { return nil }\n        return subject",
     "if let subject = launchCredentialRead?.subject, !subject.isEmpty { return subject }\n"
     "        return adoptedSessionOwner"),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private var deviceStoresOwner: String? {",
     "if let recorded = stampOrLaunchOwner { return recorded }\n"
     "        guard let adopted = adoptedSessionOwner, !adopted.isEmpty else { return nil }\n        return adopted",
     "if let adopted = adoptedSessionOwner, !adopted.isEmpty { return adopted }\n        return stampOrLaunchOwner"),
    ("a_narration_resumes_where_it_was_left", "audio", "func unloadPrepared(_ episode: AudioEpisode)",
     "        stopPlaybackTimer()\n", "        pause()\n        stopPlaybackTimer()\n"),
    ("a_narration_resumes_where_it_was_left", "audio", "func unloadPrepared(_ episode: AudioEpisode)",
     "        playbackState = .idle\n", "        playbackState = .idle\n        stop()\n"),
    ("a_narration_resumes_where_it_was_left", "core", "",
     ".onAppear {\n            ensureBookEpisodeLoaded()\n",
     ".onAppear {\n            if audioManager.isPlaying { ensureBookEpisodeLoaded() }\n"),
    ("a_narration_resumes_where_it_was_left", "core", "",
     ".onChange(of: currentContent.chapterNumber) {\n            ensureBookEpisodeLoaded()\n",
     ".onChange(of: currentContent.chapterNumber) {\n            guard audioManager.isPlaying else { return }\n"
     "            ensureBookEpisodeLoaded()\n"),
    ("a_narration_resumes_where_it_was_left", "core", "",
     "            warmStartTask?.cancel()\n            warmStartTask = nil\n"
     "            audioManager.unloadPrepared(currentAudioEpisode)\n",
     "            if !showAIChat {\n            warmStartTask?.cancel()\n            warmStartTask = nil\n"
     "            audioManager.unloadPrepared(currentAudioEpisode)\n            }\n"),
    # Round seven (2026-12-22): the review of the round-six fixes.
    ("a_narration_resumes_where_it_was_left", "core", "",
     "            warmStartTask?.cancel()\n            warmStartTask = nil\n",
     "            guard !showAIChat else { return }\n            warmStartTask?.cancel()\n            warmStartTask = nil\n"),
    ("a_new_account_never_inherits_the_last_ones_device_data", "state", "private func settleSessionWithoutProfile(",
     "            adoptedSessionOwner = account\n",
     "            adoptedSessionOwner = account\n"
     "            UserDefaults.standard.set(account, forKey: Self.deviceStoresOwnerKey)\n"),
    ("the_book_cards_open_for_voiceover", "library", "", ".accessibilityHidden(true)", ""),
    ("the_book_page_says_what_it_shows", "book", "private struct BookDetailHeroSection: View",
     ".contentShape(Rectangle())", ""),
    ("the_book_page_says_what_it_shows", "book", "private struct BookDetailTabSelector: View",
     ".contentShape(Capsule())", ""),
    ("the_book_page_says_what_it_shows", "book", "private struct BookDetailCoverImage: View",
     ".accessibilityIgnoresInvertColors()", ""),
    ("a_seek_completion_clears_only_its_own_guard", "audio", "func seek(to time: TimeInterval)",
     "self.seekToken == token", "self.pendingSeekTarget == clamped"),
    ("a_seek_completion_clears_only_its_own_guard", "audio",
     "private func seekPreparedPlayer(to time: TimeInterval, countsAsJump: Bool = true)", "seekToken &+= 1\n", ""),
    ("the_player_controls_answer_on_their_whole_frame", "player", "private var controlsSection: some View",
     ".contentShape(Rectangle())", ""),
    ("the_player_controls_answer_on_their_whole_frame", "player", "private var secondaryControlsSection: some View",
     ".contentShape(Rectangle())", ""),
    # Round four (2026-12-22): the review of the round-three fixes.
    ("a_narration_resumes_where_it_was_left", "audio", "private func setupObservers()",
     ".sink { [weak self] _ in self?.saveResumePoint() }",
     ".sink { [weak self] _ in Task { @MainActor [weak self] in self?.saveResumePoint() } }"),
    ("a_narration_resumes_where_it_was_left", "audio", "private func setupObservers()",
     ".sink { [weak self] _ in self?.saveResumePoint() }",
     ".sink { [weak self] _ in DispatchQueue.main.async { self?.saveResumePoint() } }"),
    ("the_book_page_says_what_it_shows", "book", "Button(action: handlePlayTapped) {", ".contentShape(Rectangle())", ""),
    ("the_book_page_says_what_it_shows", "book", "", ".allowsHitTesting(headerOpacity > 0)",
     ".allowsHitTesting(headerOpacity > 0.5)"),
    ("the_book_page_says_what_it_shows", "book", "private struct BookDetailMiniHeader: View",
     ".allowsHitTesting(opacity > 0.5)", ""),
    ("the_book_page_says_what_it_shows", "book", "", "opacity: headerOpacity,", "opacity: 1,"),
    ("a_narration_resumes_where_it_was_left", "audio", "func unloadPrepared(",
     ", !hasStartedPlayback else { return }", " else { return }"),
    ("a_narration_resumes_where_it_was_left", "audio", "func unloadPrepared(", "        currentEpisode = nil\n", ""),
    ("a_narration_resumes_where_it_was_left", "audio", "func unloadPrepared(", "        stopPlaybackTimer()\n",
     "        playbackGeneration &+= 1\n        stopPlaybackTimer()\n"),
    ("a_narration_resumes_where_it_was_left", "core", "private func ensureBookEpisodeLoaded()",
     "            guard !Task.isCancelled else { return }\n", ""),
    ("a_narration_resumes_where_it_was_left", "core", "",
     "            audioManager.unloadPrepared(currentAudioEpisode)\n", ""),
    ("a_narration_resumes_where_it_was_left", "core", "",
     "            warmStartTask?.cancel()\n            warmStartTask = nil\n", ""),
    ("a_narration_resumes_where_it_was_left", "core", "",
     ".onChange(of: currentContent.chapterNumber) {\n            ensureBookEpisodeLoaded()\n        }",
     ".onChange(of: currentContent.chapterNumber) {\n        }"),
    ("a_narration_resumes_where_it_was_left", "core", "",
     ".onAppear {\n            ensureBookEpisodeLoaded()\n\n            ", ".onAppear {\n            "),
    ("a_narration_resumes_where_it_was_left", "audio", "private func setupObservers()",
     "            .sink { [weak self] _ in self?.saveResumePoint() }",
     "            .debounce(for: .milliseconds(50), scheduler: RunLoop.main)\n"
     "            .sink { [weak self] _ in self?.saveResumePoint() }"),
    ("a_narration_resumes_where_it_was_left", "audio", "func saveResumePoint()",
     "        UserDefaults.standard.set(resumePoints, forKey: Self.resumePointsKey)\n",
     "        Task { @MainActor [resumePoints] in UserDefaults.standard.set(resumePoints, forKey: Self.resumePointsKey) }\n"),
    ("the_player_controls_answer_on_their_whole_frame", "player", "private var secondaryControlsSection: some View",
     ".frame(minHeight: HitSlop.minimumTarget)", ""),
]


@pytest.mark.parametrize("case", range(len(MUTATIONS)), ids=lambda i: f"{i:02d}-{MUTATIONS[i][0][:40]}")
def test_every_guard_kills_its_mutation(case):
    guard, key, anchor, old, new = MUTATIONS[case]
    sources = _sources()
    src = sources[key]
    scope = _block(src, anchor) if anchor else src
    assert old in scope, f"the mutation no longer applies to {FILES[key]} — re-point it: {old!r}"
    mutated = scope.replace(old, new)
    sources[key] = src.replace(scope, mutated, 1)
    assert sources[key] != src
    with pytest.raises((AssertionError, ValueError)):
        GUARDS[guard](sources)


# Two-site mutants (review 2026-12-22): the call leaves the reader's own modifier chain for a handler
# of the same name inside its ZStack: the ScrollViewReader's (acts only while a narration plays) or the
# sticky header's (exists only once the page has scrolled). Each edit must apply exactly once to the
# comment-stripped source, and the guard must then fail with the message naming that trigger.
_ON_APPEAR = r"own `\.onAppear \{` no longer prepares"
_ON_CORE_CHANGE = r"own `\.onChange\(of: currentContent\.chapterNumber\) \{` no longer prepares"
_ON_CLOSE = r"the book stays prepared after the reader closes"
_STICKY_HEADER = ".opacity(headerOpacity)\n                .zIndex(10)\n"
MOVED_CALLS = [
    ("a_narration_resumes_where_it_was_left", "core", _ON_APPEAR, (
        (".onAppear {\n            ensureBookEpisodeLoaded()\n", ".onAppear {\n"),
        ("guard let target = narratedScrollTarget else { return }\n                showNarratedSection(target, scrollProxy)\n"
         "            }\n            .onChange(of: audioManager.playbackState)",
         "guard let target = narratedScrollTarget else { return }\n                showNarratedSection(target, scrollProxy)\n"
         "                ensureBookEpisodeLoaded()\n            }\n            .onChange(of: audioManager.playbackState)"),
    )),
    ("a_narration_resumes_where_it_was_left", "core", _ON_CORE_CHANGE, (
        (".onChange(of: currentContent.chapterNumber) {\n            ensureBookEpisodeLoaded()\n        }",
         ".onChange(of: currentContent.chapterNumber) {\n        }"),
        ("if let target {\n                    showNarratedSection(target, scrollProxy)\n",
         "if let target {\n                    showNarratedSection(target, scrollProxy)\n"
         "                    ensureBookEpisodeLoaded()\n"),
    )),
    # FIRST statement of the ScrollViewReader's `.onAppear`: only the bound to the reader's own chain sees it.
    ("a_narration_resumes_where_it_was_left", "core", _ON_APPEAR, (
        (".onAppear {\n            ensureBookEpisodeLoaded()\n", ".onAppear {\n"),
        (".onAppear {\n                guard let target = narratedScrollTarget else { return }",
         ".onAppear {\n                ensureBookEpisodeLoaded()\n"
         "                guard let target = narratedScrollTarget else { return }"),
    )),
    ("a_narration_resumes_where_it_was_left", "core", _ON_APPEAR, (
        (".onAppear {\n            ensureBookEpisodeLoaded()\n", ".onAppear {\n"),
        (_STICKY_HEADER, _STICKY_HEADER + "                .onAppear { ensureBookEpisodeLoaded() }\n"),
    )),
    ("a_narration_resumes_where_it_was_left", "core", _ON_CLOSE, (
        ("            warmStartTask?.cancel()\n            warmStartTask = nil\n"
         "            audioManager.unloadPrepared(currentAudioEpisode)\n", ""),
        (_STICKY_HEADER, _STICKY_HEADER + "                .onDisappear {\n                    warmStartTask?.cancel()\n"
         "                    warmStartTask = nil\n                    audioManager.unloadPrepared(currentAudioEpisode)\n"
         "                }\n"),
    )),
]


@pytest.mark.parametrize("case", range(len(MOVED_CALLS)))
def test_a_call_moved_into_a_same_named_handler_is_caught(case):
    guard, key, match, edits = MOVED_CALLS[case]
    sources = _sources()
    src = sources[key]
    for old, new in edits:
        assert src.count(old) == 1, f"the mutation no longer applies to {FILES[key]} — re-point it: {old!r}"
        src = src.replace(old, new)
    sources[key] = src
    with pytest.raises(AssertionError, match=match):
        GUARDS[guard](sources)


def test_every_guard_but_the_listed_ones_has_a_mutation():
    unproven = set(GUARDS) - {m[0] for m in MUTATIONS}
    assert unproven == {"a_switched_account_gets_its_plan_back"}, unproven
