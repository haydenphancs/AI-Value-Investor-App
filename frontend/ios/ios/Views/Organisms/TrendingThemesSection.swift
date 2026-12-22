//
//  TrendingThemesSection.swift
//  ios
//
//  Organism: the "Emerging Frontiers" carousel. Tiles are grouped into columns
//  of two (a vertical pair); the columns scroll horizontally, so one swipe moves
//  a whole column — both stacked cards — at once.
//
//  It starts at the first theme and STOPS at the last (owner, 2026-12-20: "i don't want to
//  scroll forever"). Until then it looped, over several copies of the strip.
//
//  ⚠️ Never `.scrollPosition(id:)` here: it writes its binding back DURING layout, and on Home
//  that froze the main thread (see DailyScannersSection). It is banned app-wide by
//  test_ios_collapse_scroll_guards.py.
//

import SwiftUI

struct TrendingThemesSection: View {
    let themes: [TrendingTheme]
    /// The tapped theme and its card's decoded hero (nil while it loads or after a failure), so
    /// the theme's page paints that same photo at once instead of fetching it again.
    var onThemeTap: ((TrendingTheme, UIImage?) -> Void)? = nil

    /// Decoded hero bitmaps keyed by URL.
    @State private var heroes: [String: UIImage] = [:]
    private static let columnSpacing: CGFloat = 12
    /// ~2× a tile's widest band at 3× scale, so the cover-crop never upsamples.
    private static let heroMaxPixelSize: CGFloat = 720
    /// The longest an arrived hero waits for the rest of its batch (see `loadHeroes`).
    private static let heroFlushInterval: Duration = .milliseconds(150)

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Header (padded; the carousel below bleeds to the screen edges).
            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
                    Text("Emerging Frontiers")
                        .font(AppTypography.heading)
                        .foregroundColor(AppColors.textPrimary)
                    Spacer(minLength: 0)
                    // One date for the whole section: every theme is reviewed in the same
                    // monthly run, so repeating it on eight cards would be noise.
                    if let reviewed = themes.compactMap(\.reviewedOn).max() {
                        Text("Updated \(ThemeReviewDate.short(reviewed))")
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textMuted)
                            .lineLimit(1)
                    }
                }

                Text("The industries shaping the next decade")
                    .font(AppTypography.labelSmall)
                    .foregroundColor(AppColors.textMuted)
                    .padding(.top, 4)
                    .padding(.bottom, 13)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, AppSpacing.lg)

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(alignment: .top, spacing: Self.columnSpacing) {
                    // Keyed by SLOT, never by `TrendingTheme.id`: that is a fresh UUID on every
                    // Home refresh, which would rebuild every tile once a minute.
                    ForEach(Array(stride(from: 0, to: themes.count, by: 2)), id: \.self) { first in
                        column(startingAt: first)
                            // Each column is one of two that fill the row, so a swipe advances
                            // a full column (both stacked cards) at a time.
                            .containerRelativeFrame(.horizontal) { length, _ in
                                (length - 2 * AppSpacing.lg - Self.columnSpacing) / 2
                            }
                    }
                }
                .scrollTargetLayout()
            }
            .scrollTargetBehavior(.viewAligned)
            .contentMargins(.horizontal, AppSpacing.lg, for: .scrollContent)
        }
        .task(id: heroKey) { await loadHeroes() }
    }

    // MARK: - Columns

    private func column(startingAt first: Int) -> some View {
        VStack(spacing: 12) {
            ForEach(first..<min(first + 2, themes.count), id: \.self) { index in
                let theme = themes[index]
                TrendingThemeTile(theme: theme, hero: .shared(heroImage(for: theme))) {
                    // Read at tap time: a hero that landed after this column was built still
                    // travels. A read only — `heroes` is written by `publishHeroes` alone.
                    onThemeTap?(theme, heroImage(for: theme))
                }
            }
        }
    }

    // MARK: - Hero images (one fetch + one display-sized decode per theme)

    private var heroURLs: [URL] {
        let unique = Set(themes.compactMap { theme -> String? in
            guard let s = theme.imageUrl, s.hasPrefix("http"), URL(string: s) != nil else { return nil }
            return s
        })
        return unique.sorted().compactMap(URL.init(string:))
    }

    /// The `.task` identity: a Home refresh with the same images does not reload them. While
    /// an image is still missing, the key also carries this refresh's theme id — a fresh UUID
    /// every Home refresh — so a failed hero retries once a minute, as the per-tile AsyncImage
    /// it replaced did; before that, one failed fetch left a gradient until the next launch.
    /// Once every hero has loaded the key stops changing.
    private var heroKey: String {
        let urls = heroURLs
        let base = urls.map(\.absoluteString).joined(separator: "|")
        let complete = urls.allSatisfy { heroes[$0.absoluteString] != nil }
        return complete ? base : base + "#" + (themes.first.map { $0.id.uuidString } ?? "")
    }

    private func heroImage(for theme: TrendingTheme) -> UIImage? {
        guard let s = theme.imageUrl else { return nil }
        return heroes[s]
    }

    /// Fetch every missing hero in parallel and publish them in BATCHES. Each `heroes` write
    /// re-renders the whole strip, and writing once per arrival did that 8 times in a
    /// row at cold launch (Sentry CAYDEX-APPLE-IOS-T, a 2-2.8 s non-fully-blocked hang). Now
    /// what has arrived is published at most every `heroFlushInterval`, and once when the last
    /// load ends — so a fast set lands in ONE write, and a slow or failed hero holds the others
    /// back by at most one interval.
    private func loadHeroes() async {
        let missing = heroURLs.filter { heroes[$0.absoluteString] == nil }
        guard !missing.isEmpty else { return }
        let maxPixelSize = Self.heroMaxPixelSize
        let flushInterval = Self.heroFlushInterval
        // A `nil` child result is the flush tick; anything else is one finished load.
        await withTaskGroup(of: (key: String, image: UIImage?)?.self) { group in
            for url in missing {
                group.addTask {
                    (key: url.absoluteString,
                     image: await DownsampledImageLoader.shared.image(at: url, maxPixelSize: maxPixelSize))
                }
            }
            group.addTask { await Self.flushTick(after: flushInterval) }
            var outstanding = missing.count
            var arrived: [String: UIImage] = [:]
            for await event in group {
                if let loaded = event {
                    outstanding -= 1
                    // A failure leaves the accent gradient; the loader already logged it.
                    if let image = loaded.image { arrived[loaded.key] = image }
                    if outstanding == 0 {
                        // Every load is done: stop the pending tick instead of waiting it out.
                        group.cancelAll()
                        break
                    }
                } else {
                    publishHeroes(&arrived)
                    // Once cancelled (a new `heroKey`), a tick would return at once and spin;
                    // the rest is published when the group ends.
                    if !Task.isCancelled {
                        group.addTask { await Self.flushTick(after: flushInterval) }
                    }
                }
            }
            publishHeroes(&arrived)
        }
    }

    /// The coalescing window's tick. Returns early (still `nil`) when the group is cancelled.
    nonisolated private static func flushTick(after interval: Duration) async -> (key: String, image: UIImage?)? {
        try? await Task.sleep(for: interval)
        return nil
    }

    /// ONE `heroes` write for everything that has arrived since the last one; none when nothing has.
    private func publishHeroes(_ arrived: inout [String: UIImage]) {
        guard !arrived.isEmpty else { return }
        heroes.merge(arrived) { _, new in new }
        arrived.removeAll()
    }
}

#Preview {
    TrendingThemesSection(themes: MockHomeRepository.themes)
        .padding(.vertical)
        .background(AppColors.background)
}
