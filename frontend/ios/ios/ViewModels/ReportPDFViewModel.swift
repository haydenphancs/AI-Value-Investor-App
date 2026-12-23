//
//  ReportPDFViewModel.swift
//  ios
//
//  ViewModel for the detailed-analysis PDF viewer. Downloads the server-rendered
//  PDF for a completed research report, writes it to a temp file, and exposes a
//  local URL for PDFKit / the share sheet.
//
//  The file lives at tmp/report-pdfs/<reportId>/Caydex <SYMBOL> <Style> Analysis.pdf
//  (2026-12-21): the share sheet names a Mail / Messages / Files attachment after the
//  URL's last path component, so a recipient used to get "caydex_report_<uuid>.pdf".
//  The per-report folder keeps two reports of the same ticker and style apart. It is
//  removed when the viewer closes (`discardDownloadedPDF`) and the whole folder when a
//  session ends (`removeCachedReportPDFs`, auth.md §7). Never a cache across opens: a
//  kept full PDF would outlive a plan downgrade and its Congress gate.
//

import Foundation
import Combine
import os

@MainActor
final class ReportPDFViewModel: ObservableObject {

    enum State {
        case loading
        case ready(URL)
        /// `canRetry` is false when a second identical request cannot succeed (a deleted
        /// report, a session that ended): the screen then shows the message and its Done only.
        case error(message: String, canRetry: Bool)
    }

    @Published private(set) var state: State = .loading

    private let reportId: String
    private let apiClient: APIClient
    /// The downloaded file's name, e.g. "Caydex TSM GARP Analysis.pdf".
    private let fileName: String
    /// tmp/report-pdfs/<reportId>/ — everything this viewer writes, and all it deletes.
    private let reportDirectory: URL

    /// Bumped by `discardDownloadedPDF()`. A load begun before the bump writes neither a file
    /// nor a state after it, so a download landing after the sheet closed leaves nothing behind.
    private var generation = 0
    private var retryTask: Task<Void, Never>?

    nonisolated private static let log = Logger(subsystem: "com.phan.caydex", category: "report-pdf")

    /// tmp/report-pdfs — the one folder every report PDF is written under.
    nonisolated static let directoryName = "report-pdfs"
    /// The name when the ticker is unknown (an older call site passes none).
    nonisolated static let fallbackFileName = "caydex_report.pdf"
    /// Builds before 2026-12-21 wrote tmp/caydex_report_<reportId>.pdf; swept at session end.
    nonisolated static let legacyFilePrefix = "caydex_report_"

    nonisolated static var rootDirectory: URL {
        FileManager.default.temporaryDirectory.appendingPathComponent(directoryName, isDirectory: true)
    }

    init(reportId: String,
         symbol: String? = nil,
         styleLabel: String? = nil,
         apiClient: APIClient = .shared) {
        self.reportId = reportId
        self.apiClient = apiClient
        self.fileName = Self.pdfFileName(symbol: symbol, styleLabel: styleLabel)
        self.reportDirectory = Self.rootDirectory
            .appendingPathComponent(Self.directoryComponent(forReportId: reportId), isDirectory: true)
    }

    func load() async {
        let gen = generation
        state = .loading
        do {
            let url = try await fetchPDF(generation: gen)
            state = .ready(url)
        } catch {
            guard !isAbandoned(gen) else { return }
            let appError = AppError.from(error)
            guard !appError.isCancellation else { return }
            // PDF not generated yet, or a stale failure: try one inline
            // regeneration, then re-fetch. This backfills reports created
            // before the PDF feature and recovers pdf_status == 'failed'.
            guard isRecoverable(error) else {
                fail(appError, step: "fetch", cause: Self.describe(error))
                return
            }
            let firstFailure = Self.describe(error)
            Self.log.warning("report PDF \(self.reportId, privacy: .public): fetch answered \(firstFailure, privacy: .public); regenerating once")
            do {
                try await apiClient.request(
                    endpoint: .regenerateResearchReportPDF(reportId: reportId)
                )
                let url = try await fetchPDF(generation: gen)
                state = .ready(url)
            } catch {
                guard !isAbandoned(gen) else { return }
                let retryError = AppError.from(error)
                guard !retryError.isCancellation else { return }
                fail(retryError, step: "regenerate", cause: "\(Self.describe(error)) after \(firstFailure)")
            }
        }
    }

    /// The error screen's Retry. Kept so `discardDownloadedPDF()` can cancel it: an unstructured
    /// task outlives the view, and its download would otherwise land after the sheet closed.
    func retry() {
        retryTask?.cancel()
        retryTask = Task { [weak self] in
            await self?.load()
        }
    }

    /// The viewer closed: drop this report's folder. The share sheet is a child sheet of the
    /// viewer, so it has already closed (and handed the file over) by the time this runs.
    func discardDownloadedPDF() {
        generation &+= 1
        retryTask?.cancel()
        retryTask = nil
        Self.removeItem(at: reportDirectory, context: "viewer closed, report \(reportId)")
    }

    /// Deletes every downloaded report PDF: tmp/report-pdfs, plus the tmp/caydex_report_*.pdf
    /// files older builds left. Called when a session ends (paid AI analysis and, on Pro/Max,
    /// Congress names). Synchronous and best-effort: a failure is logged, never thrown.
    nonisolated static func removeCachedReportPDFs() {
        removeItem(at: rootDirectory, context: "session ended")
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory
        let names: [String]
        do {
            names = try fm.contentsOfDirectory(atPath: tmp.path)
        } catch {
            log.warning("report PDF cleanup (session ended): could not list tmp: \(String(describing: type(of: error)), privacy: .public) code \((error as NSError).code, privacy: .public)")
            return
        }
        for name in names where name.hasPrefix(legacyFilePrefix) && name.hasSuffix(".pdf") {
            removeItem(at: tmp.appendingPathComponent(name, isDirectory: false), context: "session ended, legacy file")
        }
    }

    // MARK: - Naming

    /// "Caydex <SYMBOL> <Style> Analysis.pdf"; "Caydex <SYMBOL> Analysis.pdf" without a style;
    /// `fallbackFileName` when the ticker is unknown or sanitises to nothing.
    nonisolated static func pdfFileName(symbol: String?, styleLabel: String?) -> String {
        let ticker = sanitizedFileNameComponent(symbol).uppercased()
        guard !ticker.isEmpty else { return fallbackFileName }
        let style = sanitizedFileNameComponent(styleLabel)
        return style.isEmpty
            ? "Caydex \(ticker) Analysis.pdf"
            : "Caydex \(ticker) \(style) Analysis.pdf"
    }

    /// One file-name word group: '/', ':' and '\' become '-' (a path separator, the Finder's
    /// separator, a Windows one on a shared file); control and format characters (newlines,
    /// a right-to-left override that would spoof the extension) become a space; runs of
    /// whitespace collapse; at most 40 characters.
    nonisolated static func sanitizedFileNameComponent(_ raw: String?) -> String {
        guard let raw else { return "" }
        var cleaned = String.UnicodeScalarView()
        for scalar in raw.unicodeScalars {
            if scalar == "/" || scalar == ":" || scalar == "\\" {
                cleaned.append("-")
            } else if CharacterSet.controlCharacters.contains(scalar)
                        || CharacterSet.newlines.contains(scalar) {
                cleaned.append(" ")
            } else {
                cleaned.append(scalar)
            }
        }
        let words = String(cleaned).split(whereSeparator: { $0.isWhitespace })
        return String(words.joined(separator: " ").prefix(40))
    }

    /// The report id as a folder name: ASCII letters, digits, '-' and '_' only, so an id can
    /// never climb out of tmp/report-pdfs ("../"). Empty → "unknown-report".
    nonisolated static func directoryComponent(forReportId reportId: String) -> String {
        var kept = String.UnicodeScalarView()
        for scalar in reportId.unicodeScalars where kept.count < 64 {
            if scalar.isASCII && (CharacterSet.alphanumerics.contains(scalar) || scalar == "-" || scalar == "_") {
                kept.append(scalar)
            }
        }
        let safe = String(kept)
        return safe.isEmpty ? "unknown-report" : safe
    }

    /// Whether the error screen offers Retry. Only for a failure a second identical request
    /// can clear; exhaustive on purpose, so a new `ErrorAction` must decide.
    static func offersRetry(_ action: ErrorAction) -> Bool {
        switch action {
        case .retry, .waitAndRetry, .waitForConnection:
            return true
        case .signIn, .goBack, .fixInput, .upgrade, .contactSupport:
            return false
        }
    }

    // MARK: - Private

    private func fetchPDF(generation gen: Int) async throws -> URL {
        let data = try await apiClient.downloadData(
            endpoint: .getResearchReportPDF(reportId: reportId)
        )
        // Closed while downloading: write nothing. No `await` from here to the write, so the
        // dismissal's sweep cannot run in between.
        if isAbandoned(gen) { throw CancellationError() }
        try FileManager.default.createDirectory(at: reportDirectory, withIntermediateDirectories: true)
        let url = reportDirectory.appendingPathComponent(fileName, isDirectory: false)
        try data.write(to: url, options: .atomic)
        return url
    }

    private func isAbandoned(_ gen: Int) -> Bool {
        Task.isCancelled || gen != generation
    }

    /// Logs with the report id and the error's type (never the URL or a body), then shows the
    /// user-facing message.
    private func fail(_ appError: AppError, step: String, cause: String) {
        Self.log.error("report PDF \(self.reportId, privacy: .public) \(step, privacy: .public) failed: \(cause, privacy: .public): \(appError.message, privacy: .public)")
        state = .error(message: appError.message, canRetry: Self.offersRetry(appError.suggestedAction))
    }

    /// The error's type, plus the backend code for a business error. Never the error's own
    /// description: a URLError's carries the request URL.
    private static func describe(_ error: Error) -> String {
        if let api = error as? APIError, case .businessError(let code, _) = api {
            return "APIError.businessError(\(code))"
        }
        return String(describing: type(of: error))
    }

    nonisolated private static func removeItem(at url: URL, context: String) {
        let fm = FileManager.default
        guard fm.fileExists(atPath: url.path) else { return }
        do {
            try fm.removeItem(at: url)
        } catch {
            log.warning("report PDF cleanup (\(context, privacy: .public)) failed: \(String(describing: type(of: error)), privacy: .public) code \((error as NSError).code, privacy: .public)")
        }
    }

    /// Whether the failure means "PDF not built yet" — worth a one-shot
    /// regenerate. A missing report (REPORT_NOT_FOUND) is not recoverable here.
    private func isRecoverable(_ error: Error) -> Bool {
        guard let api = error as? APIError,
              case .businessError(let code, _) = api else { return false }
        return code == "REPORT_NOT_READY" || code == "DATA_INCOMPLETE"
    }
}
