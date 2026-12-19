//
//  LearnListeningRecorder.swift
//  ios
//
//  Turns listening into progress: a book core is complete once the narration plays past it, and a
//  Money Moves article once its narration reaches the end.
//
//  ONE observer for the whole app, started at launch. The book and article screens used to do this
//  themselves, each while it was on screen, so anything heard after closing the screen (which is what
//  the mini player is for) was never recorded: a book played to its end from Home still offered
//  "Continue Core 1", and the same listening with the book open marked every core.
//
//  The screens now only REACT (`didCompleteCores`, `BookProgressStore.didFinishBook`).
//

import Combine
import SwiftUI

@MainActor
final class LearnListeningRecorder {
    static let shared = LearnListeningRecorder()

    /// Cores the narration has just completed, for the one-shot haptic on an open book screen.
    struct CompletedCores {
        let id: Int
        let curriculumOrder: Int
        let cores: [Int]
    }

    let didCompleteCores = PassthroughSubject<CompletedCores, Never>()

    private var cancellables: Set<AnyCancellable> = []
    /// The last playhead seen, and the episode it belonged to.
    private var last: (episodeId: String, time: Double)?
    private var eventCount = 0
    private var acknowledgedEvent = 0

    private init() {}

    /// Called once from `iosApp.init`. Safe to call again.
    func start() {
        guard cancellables.isEmpty else { return }
        let audio = AudioManager.shared
        // No `receive(on:)`: both are sent on the main actor, and a sample delivered a turn later
        // would be judged against a `seekEpoch` from after the jump it describes.
        audio.$currentTime
            .sink { [weak self] time in self?.playheadMoved(to: time) }
            .store(in: &cancellables)
        audio.playbackDidComplete
            .sink { [weak self] episode in self?.narrationFinished(episode) }
            .store(in: &cancellables)
    }

    /// Only the first screen to ask gets `true`: the reader is presented over the book screen, both
    /// are listening, and one finished core is one tap on the wrist.
    func claimFeedback(for event: CompletedCores) -> Bool {
        guard event.id > acknowledgedEvent else { return false }
        acknowledgedEvent = event.id
        return true
    }

    // MARK: - Recording

    /// `time` is the value being published: `@Published` fires in `willSet`, so
    /// `AudioManager.currentTime` still holds the previous one here.
    private func playheadMoved(to time: Double) {
        let audio = AudioManager.shared
        guard let episode = audio.currentEpisode,
              let order = episode.bookCurriculumOrder,
              let info = BookAudioInfo.byOrder[order] else {
            last = nil
            return
        }
        // A new episode has nothing to continue from: its first sample only sets the baseline.
        let from = last?.episodeId == episode.id ? (last?.time ?? time) : time
        last = (episode.id, time)
        // A drag that landed on the very end is not listening (see `AudioManager.endReachedBySeek`).
        guard !audio.endReachedBySeek else { return }

        var newly: [Int] = []
        withAnimation(.spring(response: 0.3, dampingFraction: 0.7)) {
            newly = BookProgressStore.shared.markListenedThrough(
                order: order, from: from, to: time,
                coreStarts: info.coreStartSeconds, totalSeconds: info.totalSeconds,
                seekEpoch: audio.seekEpoch, bookCores: roster(order))
        }
        announce(order: order, cores: newly)
    }

    private func narrationFinished(_ episode: AudioEpisode) {
        if let order = episode.bookCurriculumOrder {
            // The file reached its end, so the last core is done even if the final tick fell short.
            let cores = roster(order)
            guard let final = cores.max(),
                  !BookProgressStore.shared.isCompleted(order: order, core: final) else { return }
            withAnimation(.spring(response: 0.3, dampingFraction: 0.7)) {
                BookProgressStore.shared.markCompleted(order: order, core: final, bookCores: cores)
            }
            announce(order: order, cores: [final])
        } else if episode.category == .moneyMoves,
                  MoneyMovesContentStore.shared.article(forSlug: episode.sourceId) != nil {
            // `sourceId` is the slug. An article without one carries a local UUID there, which is
            // not a key the server knows, hence the lookup.
            MoneyMovesProgressStore.shared.markCompleted(slug: episode.sourceId)
        }
    }

    private func roster(_ order: Int) -> [Int] {
        (BookCoreChapter.listsByOrder[order] ?? []).map(\.number)
    }

    private func announce(order: Int, cores: [Int]) {
        guard !cores.isEmpty else { return }
        eventCount += 1
        didCompleteCores.send(CompletedCores(id: eventCount, curriculumOrder: order, cores: cores))
    }
}
