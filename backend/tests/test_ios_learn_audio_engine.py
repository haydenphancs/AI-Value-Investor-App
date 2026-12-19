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


def test_every_guard_but_the_listed_ones_has_a_mutation():
    unproven = set(GUARDS) - {m[0] for m in MUTATIONS}
    assert unproven == {"a_switched_account_gets_its_plan_back"}, unproven
