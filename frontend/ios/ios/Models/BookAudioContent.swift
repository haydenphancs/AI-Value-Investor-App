//
//  BookAudioContent.swift
//  ios
//
//  Per-book narration audio for the Book Library: ONE streamed .m4a per book (Supabase
//  'book-media' bucket) plus the start offset (seconds) of each core within that single file,
//  so the player can show a per-core timestamp and seek(to:) a core's start.
//
//  Generated from backend/data/book_audio/*.manifest.json by
//  backend/scripts/gen_book_audio_swift.py. Do not hand-edit — regenerate from the manifests.
//
//  ⚠️ NO AUDIO URL HERE. It used to carry the PUBLIC Storage URL of every book, so one
//  network request handed anyone all 276 MB of narration on any plan. Narration is Pro/Max:
//  the URL is now a short-lived SIGNED url fetched at play time by `BookAudioURLStore`
//  from GET /api/v1/learn/books/audio.
//
//  Durations and offsets stay here on purpose — they drive FREE UI that advertises the
//  narration (per-core timestamps, the player's current-core readout, auto-advance), and a
//  locked user must still see all of it.
//

import Foundation

struct BookAudioInfo {
    /// The recording the numbers below describe. `BookAudioURLStore` drops a URL of any other file:
    /// no narration is better than the wrong core under the right title.
    let audioFile: String
    /// Real measured length of the whole book narration, in seconds.
    let totalSeconds: Int
    /// Core number -> start offset (seconds) within the single book audio file.
    let coreStartSeconds: [Int: Int]
}

extension BookAudioInfo {
    /// Which recordings the offsets below describe. Sent with GET /learn/books/audio so the server
    /// hands this build the files it was generated from, and older builds keep the older ones.
    nonisolated static let libraryRevision = 2

    /// Keyed by LibraryBook.curriculumOrder. Only books with generated narration appear here;
    /// a missing order means "no narration yet" (the app shows no Listen audio for that book).
    static let byOrder: [Int: BookAudioInfo] = [
        1: BookAudioInfo(
            audioFile: "1_rich-dad-poor-dad.m4a",
            totalSeconds: 1386,
            coreStartSeconds: [1: 0, 2: 192, 3: 394, 4: 574, 5: 775, 6: 984, 7: 1180]
        ),
        2: BookAudioInfo(
            audioFile: "2_the-intelligent-investor.m4a",
            totalSeconds: 2246,
            coreStartSeconds: [1: 0, 2: 178, 3: 349, 4: 557, 5: 748, 6: 943, 7: 1114, 8: 1290, 9: 1486, 10: 1662, 11: 1857, 12: 2034]
        ),
        3: BookAudioInfo(
            audioFile: "3_the-psychology-of-money.m4a",
            totalSeconds: 3040,
            coreStartSeconds: [1: 0, 2: 255, 3: 476, 4: 704, 5: 908, 6: 1252, 7: 1498, 8: 1730, 9: 2028, 10: 2234, 11: 2476, 12: 2748]
        ),
        4: BookAudioInfo(
            audioFile: "4_one-up-on-wall-street.m4a",
            totalSeconds: 2361,
            coreStartSeconds: [1: 0, 2: 184, 3: 368, 4: 549, 5: 750, 6: 927, 7: 1107, 8: 1281, 9: 1535, 10: 1712, 11: 1895, 12: 2092]
        ),
        5: BookAudioInfo(
            audioFile: "5_common-stocks-and-uncommon-profits.m4a",
            totalSeconds: 1141,
            coreStartSeconds: [1: 0, 2: 189, 3: 395, 4: 582, 5: 779, 6: 956]
        ),
        6: BookAudioInfo(
            audioFile: "6_the-little-book-of-common-sense-investing.m4a",
            totalSeconds: 2867,
            coreStartSeconds: [1: 0, 2: 222, 3: 422, 4: 647, 5: 861, 6: 1046, 7: 1225, 8: 1479, 9: 1668, 10: 1892, 11: 2135, 12: 2336, 13: 2578]
        ),
        7: BookAudioInfo(
            audioFile: "7_a-random-walk-down-wall-street.m4a",
            totalSeconds: 2081,
            coreStartSeconds: [1: 0, 2: 224, 3: 425, 4: 626, 5: 830, 6: 1020, 7: 1213, 8: 1423, 9: 1625, 10: 1846]
        ),
        8: BookAudioInfo(
            audioFile: "8_the-essays-of-warren-buffett.m4a",
            totalSeconds: 1286,
            coreStartSeconds: [1: 0, 2: 179, 3: 422, 4: 669, 5: 859, 6: 1096]
        ),
        9: BookAudioInfo(
            audioFile: "9_the-little-book-that-still-beats-the-market-r2.m4a",
            totalSeconds: 1587,
            coreStartSeconds: [1: 0, 2: 236, 3: 495, 4: 875, 5: 1180]
        ),
        10: BookAudioInfo(
            audioFile: "10_the-most-important-thing-r2.m4a",
            totalSeconds: 3712,
            coreStartSeconds: [1: 0, 2: 231, 3: 473, 4: 690, 5: 903, 6: 1142, 7: 1385, 8: 1670, 9: 1960, 10: 2226, 11: 2546, 12: 2818, 13: 3114, 14: 3407]
        ),
    ]
}
