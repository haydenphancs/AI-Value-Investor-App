//
//  ChartRangeMoveLine.swift
//  ios
//
//  Molecule: the chosen range's own change, in the strip between the price header and the
//  chart: "Jun 26 – Dec 24  -26.34%". It is what the line's colour shows.
//
//  It names the DATES, not the pill ("6M"). The first bar can be later than the pill says (a
//  company listed two months ago, under 1Y), and the Performance card's "1 Year" counts 252
//  sessions back, a day or so away from the chart's own first bar: two bare "1Y" figures on
//  one page would disagree, each being right.
//
//  And BOTH dates: while a market trades, the daily chart of a fund, an index or a commodity
//  (and a stock's 5Y and ALL) still ends at the last settled close. "Since Jun 26 +1.47%"
//  under a live price that is already below Jun 26 would be false.
//

import SwiftUI

struct ChartRangeMoveLine: View {
    let move: ChartRangeMove

    /// The strip `TickerChartView` keeps free above the canvas: 16 pt, the gap that was always
    /// there, more only at larger text sizes. Kept on every range (1D prints nothing in it), so
    /// changing the range never moves the chart.
    static var rowHeight: CGFloat {
        max(AppSpacing.lg,
            AppTypography.scaledSize(AppSpacing.lg, .caption1, maxScale: AppTypography.readingCap))
    }

    var body: some View {
        if let percent = move.percent,
           let period = Self.period(from: move.startDate, to: move.endDate) {
            HStack(spacing: AppSpacing.xs) {
                Text(period.text)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)

                Text(Self.percentText(percent))
                    .font(AppTypography.labelSmall)
                    .fontWeight(.semibold)
                    .foregroundColor(tone(percent))
            }
            .lineLimit(1)
            .fixedSize()
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(Self.spoken(percent, over: period.spoken))
        }
    }

    /// The header's own day-change colours; a move that reads "0.00%" asserts no direction.
    private func tone(_ percent: Double) -> Color {
        guard !Self.readsFlat(percent) else { return AppColors.textSecondary }
        return percent > 0 ? AppColors.bullish : AppColors.bearish
    }

    // MARK: Text

    /// From 1,000% up no decimals, as the Performance tiles print it ("+262,512%").
    private static func places(_ percent: Double) -> Int { abs(percent) >= 1_000 ? 0 : 2 }

    static func readsFlat(_ percent: Double) -> Bool {
        HeaderMoney.rounded(percent, places: places(percent)) == 0
    }

    /// "-26.34%", "+262,512%"; "0.00%" with no sign when it reads flat.
    static func percentText(_ percent: Double) -> String {
        guard !readsFlat(percent) else { return "0.00%" }
        return HeaderMoney.signed(percent, places: places(percent)) + "%"
    }

    /// "Jun 26 – Dec 24". Both years when they differ ("Dec 24, 2025 – Dec 24, 2026"), one when
    /// it is not this year ("Jun 26 – Dec 24, 2019": a delisted company's last six months), one
    /// date when all the bars are of one day. Nil for a date that cannot be read.
    static func period(from first: String, to last: String,
                       now: Date = Date()) -> (text: String, spoken: String)? {
        guard let start = ChartDateFormatters.parseDate(first),
              let end = ChartDateFormatters.parseDate(last) else { return nil }
        let calendar = ChartDateFormatters.marketCalendar
        let short = ChartDateFormatters.dayMonth
        let full = ChartDateFormatters.fullDate
        let oneYear = calendar.isDate(start, equalTo: end, toGranularity: .year)
        let thisYear = oneYear && calendar.isDate(end, equalTo: now, toGranularity: .year)

        let to = (thisYear ? short : full).string(from: end)
        if calendar.isDate(start, inSameDayAs: end) { return (to, "on \(to)") }
        let from = (oneYear ? short : full).string(from: start)
        return ("\(from) – \(to)", "from \(from) to \(to)")
    }

    static func spoken(_ percent: Double, over period: String) -> String {
        guard !readsFlat(percent) else { return "Unchanged \(period)" }
        let amount = String(format: "%.\(places(percent))f", abs(percent))
        return "\(percent > 0 ? "Up" : "Down") \(amount) percent \(period)"
    }
}

#Preview {
    VStack(alignment: .trailing, spacing: AppSpacing.lg) {
        ChartRangeMoveLine(move: ChartRangeMove(startDate: "2026-06-26", endDate: "2026-12-24",
                                                first: 192.53, last: 141.83))
        ChartRangeMoveLine(move: ChartRangeMove(startDate: "2025-12-24", endDate: "2026-12-24",
                                                first: 87_867, last: 49_516))
        ChartRangeMoveLine(move: ChartRangeMove(startDate: "1980-12-31", endDate: "2026-12-24",
                                                first: 0.152, last: 271.4))
        ChartRangeMoveLine(move: ChartRangeMove(startDate: "2026-12-17 13:00:00", endDate: "2026-12-24 12:30:00",
                                                first: 100, last: 100))
    }
    .padding()
    .background(AppColors.background)
}
