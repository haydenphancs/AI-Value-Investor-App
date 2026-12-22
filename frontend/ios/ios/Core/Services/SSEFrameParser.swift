//
//  SSEFrameParser.swift
//  ios
//
//  The Server-Sent Events framing for `APIClient.stream`, over RAW BYTES.
//
//  Why not `URLSession.AsyncBytes.lines`: it never yields an EMPTY line, and the blank line is
//  the only thing that ends an SSE frame. Read through `.lines`, the chat stream's frames were
//  never dispatched while the turn ran: every `data:` line piled into one "frame" that went out
//  when the connection closed, named after the LAST `event:` line ("done") and holding ~20 JSON
//  objects back to back. So Cay AI showed nothing (no thinking card, no "Searching the web…",
//  no streamed text) until the turn was over, and that glued `done` failed to decode
//  (`malformedDone`) on every turn, so the app re-read the answer from history. Measured on
//  2026-12-10 against production: one event at +6802 ms, 10,101 bytes, 20 data lines.
//  `.lines` also splits on U+0085 / U+2028 / U+2029, which SSE does not: only CR, LF and CRLF
//  end a line here.
//
//  Foundation-only on purpose: `backend/tests/test_ios_sse_frame_parser.py` pipes this file into
//  `xcrun swift -` and runs it.
//

import Foundation

/// The parser refused a line or a frame past its cap (`SSEFrameParser.init`'s limits).
///
/// The chat door's largest frame is `done` carrying a deep-dive answer, well under 100 KB, so an
/// overflow is a misbehaving server or something between it and the app, never a real frame.
/// THROWN, never dispatched as a synthetic `error` frame: the server's own `error` frame is its
/// verdict on the turn and lets the app re-send it, while a transport failure only reconciles
/// from history (security audit IOS-SEC-5, 2026-12-21).
nonisolated enum SSEParserError: Error, Equatable {
    case lineTooLong
    case frameTooLarge
}

/// One SSE frame: its `event:` name ("message" when it had none) and its `data:` lines joined
/// with "\n".
nonisolated struct SSEEvent: Sendable, Equatable {
    let event: String
    let data: String
}

/// Incremental SSE frame parser. Feed it the stream's bytes in order; it hands back each frame
/// the moment the blank line that ends it arrives.
///
/// Fields: `event:` sets the frame's name (trimmed), `data:` appends a line (one leading space
/// dropped), a line starting with ":" is a comment (the server's `: keepalive`), and any other
/// line is ignored. A frame is dispatched on a blank line when it holds data or a name, so the
/// blank lines between frames never produce an empty event.
///
/// Bounded: one line may hold at most `maxLineBytes` bytes and one frame's `data:` lines at most
/// `maxFrameBytes` together. Past either, `feed` / `finish` throw `SSEParserError` and the parser
/// stays failed (every later call throws the same error), so a body with no line break, or data
/// lines with no blank line, can never grow the app's memory without bound.
nonisolated struct SSEFrameParser {
    /// 1 MiB: ten times the largest frame the chat door sends.
    static let defaultMaxLineBytes = 1 << 20
    /// 2 MiB of `data:` lines in one frame.
    static let defaultMaxFrameBytes = 2 << 20

    private let maxLineBytes: Int
    private let maxFrameBytes: Int
    private var line: [UInt8] = []
    /// The previous byte was a CR: a LF right after it belongs to the same line ending (CRLF).
    private var afterCR = false
    private var eventName = ""
    private var dataLines: [String] = []
    /// The bytes of this frame's `data:` lines as received.
    private var frameBytes = 0
    /// Set on an overflow; every later call throws it.
    private var failure: SSEParserError?

    private static let lf = UInt8(ascii: "\n")
    private static let cr = UInt8(ascii: "\r")

    init(maxLineBytes: Int = SSEFrameParser.defaultMaxLineBytes,
         maxFrameBytes: Int = SSEFrameParser.defaultMaxFrameBytes) {
        self.maxLineBytes = maxLineBytes
        self.maxFrameBytes = maxFrameBytes
    }

    /// Feed the next byte. Returns the frame this byte completed, if any.
    mutating func feed(_ byte: UInt8) throws -> SSEEvent? {
        if let failure { throw failure }
        if afterCR {
            afterCR = false
            if byte == Self.lf { return nil }   // the LF of a CRLF: the line already ended
        }
        if byte == Self.lf || byte == Self.cr {
            afterCR = byte == Self.cr
            return try endLine()
        }
        line.append(byte)
        if line.count > maxLineBytes { throw fail(.lineTooLong) }
        return nil
    }

    /// The stream ended: an unterminated last line still counts, and a frame the server never
    /// closed with a blank line is still dispatched.
    mutating func finish() throws -> SSEEvent? {
        if let failure { throw failure }
        afterCR = false
        if !line.isEmpty, let frame = try endLine() { return frame }
        return dispatch()
    }

    /// Drop everything held and stay failed.
    private mutating func fail(_ error: SSEParserError) -> SSEParserError {
        failure = error
        line = []
        dataLines = []
        eventName = ""
        frameBytes = 0
        return error
    }

    private mutating func endLine() throws -> SSEEvent? {
        // Splitting only on CR / LF (ASCII) can never cut a multi-byte UTF-8 character: its
        // bytes are all >= 0x80.
        let lineBytes = line.count
        let text = String(decoding: line, as: UTF8.self)
        line.removeAll(keepingCapacity: true)
        if text.isEmpty {
            return dispatch()
        } else if text.hasPrefix(":") {
            // comment / keepalive
        } else if text.hasPrefix("event:") {
            eventName = String(text.dropFirst(6)).trimmingCharacters(in: .whitespaces)
        } else if text.hasPrefix("data:") {
            frameBytes += lineBytes
            if frameBytes > maxFrameBytes { throw fail(.frameTooLarge) }
            let raw = text.dropFirst(5)
            dataLines.append(raw.hasPrefix(" ") ? String(raw.dropFirst()) : String(raw))
        }
        return nil
    }

    private mutating func dispatch() -> SSEEvent? {
        guard !dataLines.isEmpty || !eventName.isEmpty else { return nil }
        let frame = SSEEvent(
            event: eventName.isEmpty ? "message" : eventName,
            data: dataLines.joined(separator: "\n")
        )
        eventName = ""
        dataLines = []
        frameBytes = 0
        return frame
    }
}
