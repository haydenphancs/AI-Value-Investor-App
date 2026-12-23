//
//  ReportPDFView.swift
//  ios
//
//  Screen: in-app viewer for the detailed-analysis PDF. Downloads the
//  server-rendered report, shows it in PDFKit, and offers the iOS share sheet.
//  Presented from the TickerReport overflow menu (View Detailed Analysis / Share).
//

import SwiftUI

struct ReportPDFView: View {
    let reportId: String
    /// When true (the "Share" action), the share sheet is offered automatically
    /// once the PDF is ready, on top of the in-app viewer.
    let autoShare: Bool
    /// The report's ticker, company and style word ("GARP"). All optional: they name the
    /// shared file and caption, and without them both fall back to today's generic ones.
    let symbol: String?
    let companyName: String?
    let styleLabel: String?

    @StateObject private var viewModel: ReportPDFViewModel
    @Environment(\.dismiss) private var dismiss
    @State private var sharePayload: SharePayload?

    init(reportId: String,
         autoShare: Bool = false,
         symbol: String? = nil,
         companyName: String? = nil,
         styleLabel: String? = nil) {
        self.reportId = reportId
        self.autoShare = autoShare
        self.symbol = symbol
        self.companyName = companyName
        self.styleLabel = styleLabel
        _viewModel = StateObject(wrappedValue: ReportPDFViewModel(reportId: reportId,
                                                                  symbol: symbol,
                                                                  styleLabel: styleLabel))
    }

    var body: some View {
        NavigationStack {
            content
                .navigationTitle("Detailed Analysis")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Done") { dismiss() }
                    }
                    ToolbarItem(placement: .primaryAction) {
                        if case .ready(let url) = viewModel.state {
                            Button {
                                sharePayload = SharePayload(url: url)
                            } label: {
                                Image(systemName: "square.and.arrow.up")
                            }
                        }
                    }
                }
                .sheet(item: $sharePayload) { payload in
                    // The PDF leads. UIActivityViewController picks the activity from the
                    // first item's type, so "Save to Files" and AirDrop still see a file
                    // rather than a text share.
                    ShareSheet(items: ShareContent.items(shareBody, attaching: [payload.url]))
                }
        }
        .task { await viewModel.load() }
        // The share sheet is a child of this sheet, so it has closed (and handed the file
        // over) by now: the downloaded PDF goes with the viewer.
        .onDisappear { viewModel.discardDownloadedPDF() }
    }

    /// "Taiwan Semiconductor (TSM) · Detailed Analysis". Names the company only, never a
    /// price, change or percent (ShareContent's licence rule); the generic caption when the
    /// caller passed neither.
    private var shareBody: String {
        let ticker = (symbol ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let company = (companyName ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let title = "Detailed Analysis"
        if ticker.isEmpty {
            return company.isEmpty ? title : "\(company) · \(title)"
        }
        if company.isEmpty || company.caseInsensitiveCompare(ticker) == .orderedSame {
            return "\(ticker) · \(title)"
        }
        return "\(company) (\(ticker)) · \(title)"
    }

    @ViewBuilder
    private var content: some View {
        switch viewModel.state {
        case .loading:
            VStack(spacing: 14) {
                ProgressView()
                Text("Preparing your report…")
                    .font(.subheadline)
                    .foregroundStyle(AppColors.textSecondary)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)

        case .ready(let url):
            PDFKitView(url: url)
                .ignoresSafeArea(edges: .bottom)
                .onAppear {
                    if autoShare && sharePayload == nil {
                        sharePayload = SharePayload(url: url)
                    }
                }

        case .error(let message, let canRetry):
            VStack(spacing: 14) {
                Image(systemName: "doc.questionmark")
                    .font(.largeTitle)
                    .foregroundStyle(AppColors.textSecondary)
                Text(message)
                    .font(.subheadline)
                    .multilineTextAlignment(.center)
                    .foregroundStyle(AppColors.textSecondary)
                // Only when a second request can succeed. A deleted report or an ended
                // session answers the same every time; Done in the toolbar is the way out.
                if canRetry {
                    Button("Retry") {
                        viewModel.retry()
                    }
                    .buttonStyle(.borderedProminent)
                }
            }
            .padding(32)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

/// Identifiable wrapper so the share sheet can be driven by `.sheet(item:)`
/// without making `URL` itself Identifiable app-wide.
private struct SharePayload: Identifiable {
    let id = UUID()
    let url: URL
}
