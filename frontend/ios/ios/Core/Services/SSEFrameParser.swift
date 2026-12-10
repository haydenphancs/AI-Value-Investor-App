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
nonisolated struct SSEFrameParser {
    private var line: [UInt8] = []
    /// The previous byte was a CR: a LF right after it belongs to the same line ending (CRLF).
    private var afterCR = false
    private var eventName = ""
    private var dataLines: [String] = []

    private static let lf = UInt8(ascii: "\n")
    private static let cr = UInt8(ascii: "\r")

    init() {}

    /// Feed the next byte. Returns the frame this byte completed, if any.
    mutating func feed(_ byte: UInt8) -> SSEEvent? {
        if afterCR {
            afterCR = false
            if byte == Self.lf { return nil }   // the LF of a CRLF: the line already ended
        }
        if byte == Self.lf || byte == Self.cr {
            afterCR = byte == Self.cr
            return endLine()
        }
        line.append(byte)
        return nil
    }

    /// The stream ended: an unterminated last line still counts, and a frame the server never
    /// closed with a blank line is still dispatched.
    mutating func finish() -> SSEEvent? {
        afterCR = false
        if !line.isEmpty, let frame = endLine() { return frame }
        return dispatch()
    }

    private mutating func endLine() -> SSEEvent? {
        // Splitting only on CR / LF (ASCII) can never cut a multi-byte UTF-8 character: its
        // bytes are all >= 0x80.
        let text = String(decoding: line, as: UTF8.self)
        line.removeAll(keepingCapacity: true)
        if text.isEmpty {
            return dispatch()
        } else if text.hasPrefix(":") {
            // comment / keepalive
        } else if text.hasPrefix("event:") {
            eventName = String(text.dropFirst(6)).trimmingCharacters(in: .whitespaces)
        } else if text.hasPrefix("data:") {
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
        return frame
    }
}
