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
    nonisolated static let libraryRevision = 3

    /// Keyed by LibraryBook.curriculumOrder. Only books with generated narration appear here;
    /// a missing order means "no narration yet" (the app shows no Listen audio for that book).
    static let byOrder: [Int: BookAudioInfo] = [
        1: BookAudioInfo(
            audioFile: "1_rich-dad-poor-dad-r3.m4a",
            totalSeconds: 1408,
            coreStartSeconds: [1: 0, 2: 192, 3: 394, 4: 574, 5: 784, 6: 994, 7: 1194]
        ),
        2: BookAudioInfo(
            audioFile: "2_the-intelligent-investor-r3.m4a",
            totalSeconds: 2279,
            coreStartSeconds: [1: 0, 2: 177, 3: 346, 4: 549, 5: 742, 6: 938, 7: 1109, 8: 1298, 9: 1493, 10: 1675, 11: 1870, 12: 2051]
        ),
        3: BookAudioInfo(
            audioFile: "3_the-psychology-of-money-r3.m4a",
            totalSeconds: 3030,
            coreStartSeconds: [1: 0, 2: 254, 3: 475, 4: 701, 5: 905, 6: 1246, 7: 1491, 8: 1723, 9: 2021, 10: 2227, 11: 2469, 12: 2738]
        ),
        4: BookAudioInfo(
            audioFile: "4_one-up-on-wall-street-r3.m4a",
            totalSeconds: 2401,
            coreStartSeconds: [1: 0, 2: 187, 3: 375, 4: 560, 5: 762, 6: 941, 7: 1127, 8: 1303, 9: 1562, 10: 1744, 11: 1929, 12: 2128]
        ),
        5: BookAudioInfo(
            audioFile: "5_common-stocks-and-uncommon-profits-r3.m4a",
            totalSeconds: 1148,
            coreStartSeconds: [1: 0, 2: 183, 3: 383, 4: 573, 5: 779, 6: 960]
        ),
        6: BookAudioInfo(
            audioFile: "6_the-little-book-of-common-sense-investing-r3.m4a",
            totalSeconds: 2925,
            coreStartSeconds: [1: 0, 2: 226, 3: 433, 4: 671, 5: 887, 6: 1072, 7: 1253, 8: 1516, 9: 1711, 10: 1934, 11: 2190, 12: 2391, 13: 2636]
        ),
        7: BookAudioInfo(
            audioFile: "7_a-random-walk-down-wall-street-r3.m4a",
            totalSeconds: 2097,
            coreStartSeconds: [1: 0, 2: 224, 3: 423, 4: 624, 5: 831, 6: 1024, 7: 1218, 8: 1430, 9: 1638, 10: 1862]
        ),
        8: BookAudioInfo(
            audioFile: "8_the-essays-of-warren-buffett-r3.m4a",
            totalSeconds: 1286,
            coreStartSeconds: [1: 0, 2: 178, 3: 430, 4: 677, 5: 861, 6: 1098]
        ),
        9: BookAudioInfo(
            audioFile: "9_the-little-book-that-still-beats-the-market-r3.m4a",
            totalSeconds: 1601,
            coreStartSeconds: [1: 0, 2: 236, 3: 485, 4: 863, 5: 1224]
        ),
        10: BookAudioInfo(
            audioFile: "10_the-most-important-thing-r3.m4a",
            totalSeconds: 3730,
            coreStartSeconds: [1: 0, 2: 231, 3: 481, 4: 696, 5: 910, 6: 1154, 7: 1399, 8: 1685, 9: 1974, 10: 2241, 11: 2562, 12: 2836, 13: 3133, 14: 3426]
        ),
    ]
}
