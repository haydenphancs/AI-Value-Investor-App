//
//  ThinkingProcessCard.swift
//  ios
//
//  Molecule: the "thinking" card shown at the top of a Cay AI answer.
//
//  ONE LINE, ONE HEIGHT (owner, 2026-12-21: "only show out the title ... when it's thinking,
//  keep the height of the card, just change the title only, so, title 1 to title 2 to title n
//  ... no need to show all the title out after all."). While the answer is being made the card
//  is a single row — a spinner and the step that runs NOW — and that line crossfades from one
//  step to the next in place. The model's reasoning text is never drawn: only its step TITLES
//  ("Analyzing Salesforce's margins"), and only the latest complete one. When the answer is
//  done the same row reads "Done in Xs · N sources"; it opens to the source pills (and only
//  to them) when there are any. No list of titles, before or after.
//
//  What the line says while active, ranked: "Searching the web…", then the live step from the
//  `status` frame ("Checking company financials…", "Reading 3 sources…", "Writing the
//  answer…"), then the latest reasoning title, then the last stage, then "Thinking…".
//
//  Report chat's live web search adds a "Searching the web…" header while the search runs, a
//  small "Web search" badge on the finished header, and web source pills that open the
//  article. The card never presents anything itself — a tap hands the URL to `onOpenSource`,
//  and the chat screen shows it in an in-app browser sheet.
//

import SwiftUI

struct ThinkingProcessCard: View {
    let thinking: ChatThinking
    var sources: [ChatSource] = []
    /// Opens a web source's article (the chat screen's in-app browser). nil → web pills render
    /// as plain labels, never as a button that does nothing.
    var onOpenSource: ((URL) -> Void)? = nil

    /// Only the FINISHED card opens, and only to its source pills.
    @State private var isExpanded = false
    /// The header's crossfade between steps becomes an instant swap.
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    /// The row's height, the same while thinking and once done, so the card never jumps when a
    /// longer or shorter step replaces the one before it. Scales with the text size.
    @ScaledMetric(relativeTo: .caption) private var rowHeight: CGFloat = 20

    /// The web search is running right now. Takes priority over "Thinking…" in the header.
    private var isSearchingWeb: Bool {
        thinking.isActive && thinking.webSearchState == .searching
    }

    /// The finished answer used web results → the header carries the "Web search" badge.
    private var showsWebSearchBadge: Bool {
        !thinking.isActive && thinking.webSearchState == .done
    }

    /// The pills the user can actually see. The server's stored `source_count` does not count
    /// the live web pills, so once pills are on the card their count wins.
    private var visibleSourceCount: Int {
        sources.isEmpty ? (thinking.sourceCount ?? 0) : sources.count
    }

    private var sourcesText: String? {
        let n = visibleSourceCount
        return n > 0 ? "\(n) source\(n == 1 ? "" : "s")" : nil
    }

    /// The finished card opens to its pills; the working card is one line and never opens.
    private var canExpand: Bool {
        !thinking.isActive && !sources.isEmpty
    }

    /// The step the model is on, from its reasoning: the latest COMPLETE "**title**" line. A
    /// title still arriving never flashes half-written; the text under a title is never shown.
    private var currentTitle: String? {
        ReasoningMarkup.latestTitle(thinking.reasoning)
    }

    /// While active, ranked: the web search, then the live step, then the model's latest step
    /// title, then the last stage, then "Thinking…". Done: "Done in Xs · N sources".
    private var headerText: String {
        if thinking.isActive {
            if isSearchingWeb { return "Searching the web…" }
            if let step = thinking.liveStatus { return step.headerText }
            if let title = currentTitle { return title.hasSuffix("…") ? title : "\(title)…" }
            return thinking.stages.last ?? "Thinking…"
        }
        let done = "Done in \(thinking.elapsedSeconds)s"
        // With the badge, the source count is drawn after it instead (see `header`).
        if showsWebSearchBadge { return done }
        return sourcesText.map { "\(done) · \($0)" } ?? done
    }

    /// Each step crossfades into the next; under Reduce Motion it swaps at once.
    private var headerTransition: ContentTransition {
        reduceMotion ? .identity : .opacity
    }

    private var headerAnimation: Animation? {
        reduceMotion ? nil : .easeInOut(duration: 0.2)
    }

    /// One spoken line for the header, so VoiceOver reads the badge as words rather than as
    /// "Done in 5s, dot, Web search, dot, 3 sources".
    private var headerAccessibilityLabel: String {
        guard showsWebSearchBadge else { return headerText }
        return ([headerText, "Web search"] + [sourcesText].compactMap { $0 }).joined(separator: ", ")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if canExpand {
                Button {
                    withAnimation(.easeInOut(duration: 0.22)) { isExpanded.toggle() }
                } label: {
                    header
                }
                .buttonStyle(.plain)
                .accessibilityLabel(headerAccessibilityLabel)
                .accessibilityHint(isExpanded ? "Hides the sources" : "Shows the sources")
            } else {
                header
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(headerAccessibilityLabel)
                    // The working line changes every few seconds; VoiceOver reads the newest
                    // step when focused instead of a stale one.
                    .accessibilityAddTraits(thinking.isActive ? .updatesFrequently : [])
            }

            if canExpand && isExpanded {
                expandedBody
                    // ⚠️ `.opacity` ALONE — do not put `.move(edge: .top)` back.
                    // This content is revealed at the BOTTOM of a clipped container, so a top-edge move
                    // starts it offset UPWARD by its own height and slides it down THROUGH everything
                    // above it, translucent the whole way. On the Daily Scanners card that meant the
                    // leaderboard swept across the card's own header, hero and CTA, and was reported from
                    // TestFlight as "words coming from the background ... looks like a bug".
                    // A fade moves nothing and cannot overlap anything.
                    // (Genuinely top-anchored things — the report's refresh-failure banner, pinned to the top
                    // of a screen — are the opposite case and keep their `.move(edge: .top)`.)
                    .transition(.opacity)
            }
        }
        .padding(10)
        .background(AppColors.textPrimary.opacity(0.035))
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .stroke(AppColors.primaryBlue.opacity(thinking.isActive ? 0.28 : 0.10), lineWidth: 1)
        )
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .onAppear {
            // A bubble whose first frame was the search's start appears already searching, and
            // `onChange` never sees that transition.
            if isSearchingWeb {
                AccessibilityNotification.Announcement("Searching the web").post()
            }
        }
        // VoiceOver hears the web search start and finish — and nothing else: a spoken line
        // per data step would talk over the answer.
        .onChange(of: thinking.webSearchState) { old, new in
            if let line = Self.webSearchAnnouncement(from: old, to: new) {
                AccessibilityNotification.Announcement(line).post()
            }
        }
    }

    /// The one spoken line for a web-search transition, or nil. Started: entering `.searching`.
    /// Finished: leaving it for `.done` / `.skipped` (a cleared state is a lost frame or a
    /// fallback, not a finish the user should hear).
    private static func webSearchAnnouncement(
        from old: ChatThinking.WebSearchState?, to new: ChatThinking.WebSearchState?
    ) -> String? {
        switch (old, new) {
        case (let before, .searching?) where before != .searching:
            return "Searching the web"
        case (.searching?, .done?):
            return "Web search finished"
        case (.searching?, .skipped?):
            return "Web search didn't run"
        default:
            return nil
        }
    }

    private var header: some View {
        HStack(spacing: AppSpacing.sm) {
            if thinking.isActive {
                ProgressView()
                    .controlSize(.small)
                    .tint(AppColors.primaryBlue)
            } else {
                Image(systemName: "checkmark.circle.fill")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundColor(AppColors.primaryBlue)
            }
            if isSearchingWeb {
                Image(systemName: "globe")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundColor(AppColors.primaryBlue)
            }
            Text(headerText)
                .font(AppTypography.captionEmphasis)
                .foregroundColor(thinking.isActive ? AppColors.textSecondary : AppColors.textMuted)
                // ONE line, always: a long step title is cut with "…" rather than wrapping,
                // which is what keeps the card's height fixed while the titles change.
                .lineLimit(1)
                .truncationMode(.tail)
                .layoutPriority(1)
                .contentTransition(headerTransition)
                .animation(headerAnimation, value: headerText)
            if showsWebSearchBadge {
                webSearchBadge
            }
            Spacer(minLength: 6)
            if canExpand {
                Image(systemName: "chevron.down")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundColor(AppColors.textMuted)
                    .rotationEffect(.degrees(isExpanded ? 180 : 0))
            }
        }
        // The same height working and done: the spinner is a little taller than the check
        // mark, so the row is pinned to the taller of the two.
        .frame(minHeight: rowHeight)
        .contentShape(Rectangle())
    }

    /// "· [globe Web search] · 3 sources" after "Done in Xs". The badge is the answer's marker
    /// that third-party pages were read, so it never truncates; the source count may.
    private var webSearchBadge: some View {
        HStack(spacing: AppSpacing.xs) {
            Text("·")
                .font(AppTypography.captionEmphasis)
                .foregroundColor(AppColors.textMuted)
            TintedTagBadge(
                text: "Web search",
                color: AppColors.primaryBlue,
                systemImage: "globe",
                font: AppTypography.captionSmallEmphasis
            )
            .fixedSize()
            if let sourcesText {
                Text("· \(sourcesText)")
                    .font(AppTypography.captionEmphasis)
                    .foregroundColor(AppColors.textMuted)
                    .lineLimit(1)
            }
        }
    }

    /// The finished card, opened: its source pills — grounding pills first, then web pills
    /// (the server's order). Never the reasoning, never a list of step titles.
    private var expandedBody: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            if !sources.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: AppSpacing.xs) {
                        ForEach(sources) { source in
                            if source.isWeb {
                                webSourcePill(source)
                            } else {
                                sourcePill(source)
                            }
                        }
                    }
                }
            }
        }
        .padding(.top, AppSpacing.sm)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// A grounding pill: what the answer read on this screen, or data it was built from. Not a link.
    private func sourcePill(_ source: ChatSource) -> some View {
        HStack(spacing: 3) {
            Image(systemName: "doc.text.magnifyingglass")
                .font(.system(size: 9, weight: .semibold))
            Text(source.detail.map { "\(source.label) · \($0)" } ?? source.label)
                .font(AppTypography.captionSmall)
                .lineLimit(1)
        }
        .foregroundColor(AppColors.primaryBlue)
        .padding(.horizontal, AppSpacing.sm)
        .padding(.vertical, 3)
        // Opaque, not `primaryBlue.opacity(0.12)` (4.37:1 in light even on white —
        // test_ios_theme_parity §6c). The blue stroke still draws the pill's edge.
        .background(Capsule().fill(AppColors.cardBackgroundLight))
        .overlay(Capsule().stroke(AppColors.primaryBlue.opacity(0.28), lineWidth: 1))
    }

    /// A web source: a link into the in-app browser when the pill carries a safe https address
    /// (`ChatSource.webURL`) AND the screen can open it; otherwise the same capsule as a plain
    /// label, so nothing that looks tappable is dead.
    @ViewBuilder
    private func webSourcePill(_ source: ChatSource) -> some View {
        if let url = source.webURL, let onOpenSource {
            Button {
                onOpenSource(url)
            } label: {
                webPillLabel(source, isLink: true)
            }
            .buttonStyle(.plain)
            .accessibilityLabel(source.webAccessibilityLabel)
            .accessibilityHint("Opens the article in an in-app browser")
            .accessibilityAddTraits(.isLink)
        } else {
            webPillLabel(source, isLink: false)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(source.webAccessibilityLabel)
        }
    }

    /// Globe, "Publisher · Oct 1, 2026", and an outward arrow only on a link. Same text-role ink
    /// and capsule as the grounding pill; the globe and the arrow are what set it apart.
    private func webPillLabel(_ source: ChatSource, isLink: Bool) -> some View {
        let publisher = source.webPublisherName ?? "Web"
        let text = source.publishedDisplay.map { "\(publisher) · \($0)" } ?? publisher
        return HStack(spacing: 3) {
            Image(systemName: "globe")
                .font(.system(size: 9, weight: .semibold))
            Text(text)
                .font(AppTypography.captionSmall)
                .lineLimit(1)
            if isLink {
                Image(systemName: "arrow.up.right")
                    .font(.system(size: 8, weight: .bold))
            }
        }
        .foregroundColor(AppColors.primaryBlue)
        .padding(.horizontal, AppSpacing.sm)
        .padding(.vertical, 3)
        // Opaque, not `primaryBlue.opacity(0.12)` (4.37:1 in light even on white —
        // test_ios_theme_parity §6c). The blue stroke still draws the pill's edge.
        .background(Capsule().fill(AppColors.cardBackgroundLight))
        .overlay(Capsule().stroke(AppColors.primaryBlue.opacity(0.28), lineWidth: 1))
    }
}

#Preview {
    ScrollView {
        VStack(alignment: .leading, spacing: 20) {
            // Thinking: the latest complete step title, one line — "Weighing growth against
            // the balance sheet…". The half-arrived title after it is not shown yet.
            ThinkingProcessCard(
                thinking: ChatThinking(stages: [], sourceCount: 0, elapsedMs: nil,
                                       reasoning: "**Reviewing recent revenue growth**\n\n**Weighing growth against the balance sheet**\n\n**Checking the cash")
            )
            // Live step, a Caydex data tool running: "Checking company financials…" — it
            // outranks the step title while the tool runs.
            ThinkingProcessCard(
                thinking: ChatThinking(stages: [], sourceCount: 0, elapsedMs: nil,
                                       reasoning: "**Looking at the balance sheet**\n\n",
                                       liveStatus: .caydexData(label: "Checking company financials"))
            )
            // Live step, a tool this build has no label for: "Reading Caydex data…".
            ThinkingProcessCard(
                thinking: ChatThinking(stages: [], sourceCount: 0, elapsedMs: nil,
                                       liveStatus: .caydexData(label: "Reading Caydex data"))
            )
            // Live step after the search: "Reading 3 sources…".
            ThinkingProcessCard(
                thinking: ChatThinking(stages: ["Searching the web"], sourceCount: 3, elapsedMs: nil,
                                       webSearchState: .done, liveStatus: .readingSources(count: 3)),
                sources: [ChatSource(label: "Web", detail: "Example News", kind: "web",
                                     title: "Company outlines its product roadmap",
                                     url: "https://www.example.com/articles/roadmap",
                                     publishedAt: "2026-10-01")],
                onOpenSource: { _ in }
            )
            // Live step, the answer streaming: "Writing the answer…".
            ThinkingProcessCard(
                thinking: ChatThinking(stages: ["Checking company financials"], sourceCount: 1,
                                       elapsedMs: nil, liveStatus: .writing),
                sources: [ChatSource(label: "Cay research report", detail: "AAPL")]
            )
            // Active, web search running: the header reads "Searching the web…" — it outranks a
            // live step still set from before the search.
            ThinkingProcessCard(
                thinking: ChatThinking(stages: [], sourceCount: 0, elapsedMs: nil,
                                       webSearchState: .searching,
                                       liveStatus: .caydexData(label: "Checking company financials"))
            )
            // Active, web search running: the header reads "Searching the web…".
            ThinkingProcessCard(
                thinking: ChatThinking(stages: ["Consulting the report"], sourceCount: 1,
                                       elapsedMs: nil, webSearchState: .searching),
                sources: [ChatSource(label: "Cay research report", detail: "AAPL")]
            )
            // Done with web pills: "Done in 7s · Web search · 4 sources", tap to open the pills.
            // Sample sources only: reserved example.com hosts, no figures in any title.
            ThinkingProcessCard(
                thinking: ChatThinking(stages: ["Consulting the report", "Searching the web"],
                                       sourceCount: 4, elapsedMs: 7100, webSearchState: .done),
                sources: [
                    ChatSource(label: "Cay research report", detail: "AAPL"),
                    // Tappable: publisher, date and an https link.
                    ChatSource(label: "Web", detail: "Example News", kind: "web",
                               title: "Company outlines its product roadmap",
                               url: "https://www.example.com/articles/roadmap",
                               publishedAt: "2026-10-01"),
                    // No publisher name and no date: falls back to the host.
                    ChatSource(label: "Web", detail: nil, kind: "web",
                               title: "Industry overview",
                               url: "https://news.example.org/industry-overview",
                               publishedAt: nil),
                    // A non-https address: a plain label, never a link.
                    ChatSource(label: "Web", detail: "Example Blog", kind: "web",
                               title: "Not a link",
                               url: "javascript:void(0)",
                               publishedAt: "2026-09-30")
                ],
                onOpenSource: { _ in }
            )
            // Done, web search used: "Done in 5s · Web search · 2 sources".
            ThinkingProcessCard(
                thinking: ChatThinking(stages: [], sourceCount: 1, elapsedMs: 5200,
                                       reasoning: "Compared the report with recent coverage.",
                                       webSearchState: .done),
                sources: [ChatSource(label: "Cay research report", detail: "AAPL"),
                          ChatSource(label: "Web", detail: "Example News", kind: "web",
                                     title: "Company outlines its product roadmap",
                                     url: "https://www.example.com/articles/roadmap",
                                     publishedAt: "2026-10-01")],
                onOpenSource: { _ in }
            )
            // Done, no web search (unchanged).
            ThinkingProcessCard(
                thinking: ChatThinking(stages: ["Reading AAPL's data", "Reviewing the sources",
                                                "Writing your answer"], sourceCount: 2, elapsedMs: 4200),
                sources: [ChatSource(label: "Cay research report", detail: "AAPL"),
                          ChatSource(label: "SEC filing", detail: "MD&A")]
            )
        }
        .padding()
    }
    .background(AppColors.background)
}
