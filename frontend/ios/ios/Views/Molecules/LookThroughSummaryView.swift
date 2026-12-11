//
//  LookThroughSummaryView.swift
//  ios
//
//  Molecule: what the diversification score could see inside the portfolio's funds (score v2
//  ETF look-through, 2026-12-10). One `PortfolioLookThrough` in, plain-word lines out:
//
//    * each fund, its share of value and what happened to it — looked through to its sectors
//      and/or its listed top holdings, or shown whole, and why;
//    * "Some funds could not be broken down right now" when the answer is `partial`;
//    * the day the fund details describe;
//    * the directly held tickers also found inside a fund: direct share, share through funds,
//      and the total — "at least" when the real total may be higher (`lowerBound`).
//
//  Facts only. A status or reason this build does not know reads as "Shown whole", never as a
//  split, and a fund kept whole on its name alone is never labelled anything (the server's
//  `shown_whole`). Every percent goes through `DiversificationCard.shareText`, the card's one
//  rounding rule.
//

import SwiftUI

struct LookThroughSummaryView: View {
    let lookThrough: PortfolioLookThrough
    /// The score's `holdingsCount`: a fund is "the whole" book only when it is the one holding.
    var holdingsCount: Int? = nil

    /// Fund rows drawn before the rest are named on one "+N more" line.
    static let maxFundRows = 5
    /// Overlap rows drawn (the server sends at most five).
    static let maxOverlapRows = 5
    /// Fund symbols named on the "+N more" line before it counts the rest.
    static let maxNamedExtraFunds = 6

    static let title = "Inside your funds"
    static let partialNote = "Some funds could not be broken down right now."
    static let overlapTitle = "Also held inside your funds"

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            Text(Self.title)
                .font(AppTypography.captionEmphasis)
                .foregroundColor(AppColors.textSecondary)
                .accessibilityAddTraits(.isHeader)

            if lookThrough.status == .partial {
                caption(Self.partialNote)
            }

            ForEach(Array(lookThrough.funds.prefix(Self.maxFundRows))) { fund in
                fundRow(fund)
            }

            if let more = Self.moreFundsText(lookThrough.funds) {
                caption(more)
            }

            if let asOf = Self.asOfText(lookThrough.funds) {
                caption(asOf)
            }

            if !lookThrough.overlap.isEmpty {
                overlapSection
            }
        }
    }

    // MARK: - Funds

    private func fundRow(_ fund: LookThroughFund) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.xxs) {
            HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
                Text(fund.symbol)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                Spacer(minLength: AppSpacing.sm)
                Text(DiversificationCard.shareText(fund.weight, isWhole: holdingsCount == 1))
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(AppColors.textPrimary)
            }
            Text(Self.statusText(fund))
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .accessibilityElement(children: .combine)
    }

    /// What happened to one fund, from what ACTUALLY happened (its two statuses), never from
    /// the answer's flags: "Looked through: sectors and top 20 holdings", "Shown whole · bond
    /// fund", … An unknown status is not a split.
    static func statusText(_ fund: LookThroughFund) -> String {
        let sectors = fund.sectorsStatus == .split
        let holdings = fund.holdingsStatus == .lookedThrough
        if sectors && holdings {
            return "Looked through: sectors and \(topHoldingsText(fund))"
        }
        if sectors {
            return "Looked through: sectors"
        }
        if holdings {
            return "Looked through: \(topHoldingsText(fund))"
        }
        return wholeText(fund)
    }

    /// "top 20 holdings" when the count read is known, else "top holdings".
    static func topHoldingsText(_ fund: LookThroughFund) -> String {
        if let listed = fund.holdingsListed, listed > 0 {
            return listed == 1 ? "top holding" : "top \(listed) holdings"
        }
        return "top holdings"
    }

    /// A fund that was not looked into, and why. A fund kept whole for its structure
    /// (`shown_whole`) or for a reason this build does not know says only "Shown whole".
    static func wholeText(_ fund: LookThroughFund) -> String {
        // No reason sent but the composition was not read: say so, never a bare "Shown whole".
        var unread: LookThroughFund.Reason? = nil
        if fund.sectorsStatus == LookThroughFund.SectorsStatus.unavailable {
            unread = LookThroughFund.Reason.unavailable
        }
        guard let reason = fund.reason ?? unread else { return "Shown whole" }
        switch reason {
        case .nonEquity:
            return "Shown whole · \(fundKindText(fund.bucket))"
        case .unavailable:
            return "Shown whole · could not be broken down right now"
        case .pending:
            return "Shown whole · details still loading"
        case .notChecked:
            return "Shown whole · not broken down"
        case .noBreakdown:
            return "Shown whole · no breakdown available"
        case .shownWhole, .other:
            return "Shown whole"
        }
    }

    /// The kind of a non-stock fund, from the donut slice it lands in.
    static func fundKindText(_ bucket: String?) -> String {
        guard let bucket else { return "not a stock fund" }
        switch bucket {
        case "Bonds": return "bond fund"
        case "Commodities": return "commodity fund"
        case "Currencies": return "currency fund"
        case DiversificationBreadth.cryptoGroup: return "crypto fund"
        default: return "not a stock fund"
        }
    }

    /// "+3 more funds: SCHD, IWM, VTV" — the funds past the drawn rows, named (up to
    /// `maxNamedExtraFunds`, then "+N"). Nil when every fund has a row.
    static func moreFundsText(_ funds: [LookThroughFund]) -> String? {
        let extra = Array(funds.dropFirst(maxFundRows))
        guard !extra.isEmpty else { return nil }
        let named: [String] = extra.prefix(maxNamedExtraFunds).map(\.symbol)
        let unnamed = extra.count - named.count
        let tail = unnamed > 0 ? " +\(unnamed)" : ""
        let noun = extra.count == 1 ? "fund" : "funds"
        return "+\(extra.count) more \(noun): " + named.joined(separator: ", ") + tail
    }

    // MARK: - As of

    /// "Fund details as of Dec 5" (or "Dec 3 – Dec 5" when the funds describe different days),
    /// from the funds that were actually looked into. Nil when no such day can be read.
    static func asOfText(_ funds: [LookThroughFund]) -> String? {
        let days: [String] = funds
            .filter { $0.sectorsStatus == .split || $0.holdingsStatus == .lookedThrough }
            .compactMap(\.asOf)
            .filter { Self.isoDay.date(from: $0) != nil }
            .sorted()
        guard let first = days.first, let last = days.last,
              let oldest = Self.dayLabel(first), let newest = Self.dayLabel(last) else { return nil }
        if oldest == newest { return "Fund details as of \(oldest)" }
        return "Fund details as of \(oldest) – \(newest)"
    }

    /// "Dec 5" for "2026-12-05", read and written in UTC so the day never shifts with the
    /// phone's time zone. Nil for anything that is not a calendar day.
    static func dayLabel(_ iso: String) -> String? {
        guard let date = Self.isoDay.date(from: iso) else { return nil }
        return Self.shortDay.string(from: date)
    }

    private static let isoDay: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        formatter.dateFormat = "yyyy-MM-dd"
        return formatter
    }()

    private static let shortDay: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        formatter.dateFormat = "MMM d"
        return formatter
    }()

    // MARK: - Overlap

    private var overlapSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            Text(Self.overlapTitle)
                .font(AppTypography.captionEmphasis)
                .foregroundColor(AppColors.textSecondary)
                .padding(.top, AppSpacing.xs)
                .accessibilityAddTraits(.isHeader)
            ForEach(Array(lookThrough.overlap.prefix(Self.maxOverlapRows))) { row in
                overlapRow(row)
            }
        }
    }

    private func overlapRow(_ row: LookThroughOverlap) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.xxs) {
            HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
                Text(row.ticker)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                Spacer(minLength: AppSpacing.sm)
                Text(Self.overlapTotalText(row))
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(AppColors.textPrimary)
                    .multilineTextAlignment(.trailing)
            }
            Text(Self.overlapDetailText(row))
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .accessibilityElement(children: .combine)
    }

    /// "at least 25% in total" when the real total may be higher, else "25% in total".
    static func overlapTotalText(_ row: LookThroughOverlap) -> String {
        let total = DiversificationCard.shareText(row.totalPct, isWhole: false)
        return row.lowerBound ? "at least \(total) in total" : "\(total) in total"
    }

    /// "20% held directly · 5% through VOO, QQQ".
    static func overlapDetailText(_ row: LookThroughOverlap) -> String {
        let direct = DiversificationCard.shareText(row.directPct, isWhole: false)
        let via = DiversificationCard.shareText(row.viaFundsPct, isWhole: false)
        let names: [String] = row.funds
            .map { $0.name.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        let through = names.isEmpty ? "funds" : names.joined(separator: ", ")
        return "\(direct) held directly · \(via) through \(through)"
    }

    // MARK: - Building blocks

    private func caption(_ text: String) -> some View {
        Text(text)
            .font(AppTypography.caption)
            .foregroundColor(AppColors.textMuted)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

#Preview("Complete") {
    ScrollView {
        if let lookThrough = DiversificationScore.sampleLookThrough.lookThrough {
            LookThroughSummaryView(lookThrough: lookThrough, holdingsCount: 3)
                .padding(AppSpacing.lg)
                .cardSurface()
                .padding()
        }
    }
    .background(AppColors.background)
}

#Preview("Partial") {
    let voo = LookThroughFund(
        symbol: "VOO", weight: 55, sectorsStatus: .split, holdingsStatus: .lookedThrough,
        bucket: nil, reason: nil, sectorCoverage: 99.7, holdingsListed: 20,
        holdingsListedPct: 38.4, asOf: "2026-12-09"
    )
    let schd = LookThroughFund(
        symbol: "SCHD", weight: 5, sectorsStatus: .unavailable, holdingsStatus: .unavailable,
        bucket: "Funds", reason: .unavailable, sectorCoverage: nil, holdingsListed: nil,
        holdingsListedPct: nil, asOf: nil
    )
    let aapl = LookThroughOverlap(
        ticker: "AAPL", directPct: 20, viaFundsPct: 3.3, totalPct: 23.3, lowerBound: true,
        funds: [NamedShare(name: "VOO", percentage: 3.3)]
    )
    let lookThrough = PortfolioLookThrough(
        status: .partial, basis: "top_holdings", sectorsSplit: true, holdingsLookedThrough: true,
        funds: [voo, schd], sectorViaFunds: [NamedShare(name: "Technology", percentage: 17.6)],
        overlap: [aapl], directEffectiveHoldings: 3.8
    )
    return ScrollView {
        LookThroughSummaryView(lookThrough: lookThrough, holdingsCount: 4)
            .padding(AppSpacing.lg)
            .cardSurface()
            .padding()
    }
    .background(AppColors.background)
}
