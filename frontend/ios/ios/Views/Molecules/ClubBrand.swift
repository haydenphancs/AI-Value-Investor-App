//
//  ClubBrand.swift
//  ios
//
//  The brand colours behind the Trillion-Dollar Club logos. In a file of their own so the
//  section's views keep inking with neutral tokens only: these are artwork, never ink.
//

import SwiftUI

/// The brand colour behind a member's logo, matched to the logo the app draws (AMD's is its
/// green mark). Decoration only: no text sits on it, so it carries no contrast duty. A new
/// member without an entry gets the neutral slate until one is added.
enum ClubBrand {
    /// Toned down toward the slate, so a row of them stays calm (owner, 2026-12-18: "back to the
    /// original color, but less vivid").
    static func color(for slug: String) -> Color {
        (colors[slug] ?? neutral).mix(with: neutral, by: softening)
    }

    private static let softening: Double = 0.4

    static let neutral = Color(lightHex: "7C879C", darkHex: "7C879C")

    private static let colors: [String: Color] = [
        "nvidia": Color(lightHex: "76B900", darkHex: "76B900"),
        "apple": Color(lightHex: "8E939C", darkHex: "8E939C"),
        "alphabet": Color(lightHex: "4285F4", darkHex: "4285F4"),
        "microsoft": Color(lightHex: "0078D4", darkHex: "0078D4"),
        "amazon": Color(lightHex: "FF9900", darkHex: "FF9900"),
        "tsmc": Color(lightHex: "E60012", darkHex: "E60012"),
        "spacex": Color(lightHex: "5B6B8C", darkHex: "5B6B8C"),
        "meta": Color(lightHex: "0866FF", darkHex: "0866FF"),
        "broadcom": Color(lightHex: "CC092F", darkHex: "CC092F"),
        "saudi-aramco": Color(lightHex: "00A3E0", darkHex: "00A3E0"),
        "tesla": Color(lightHex: "E31937", darkHex: "E31937"),
        "samsung": Color(lightHex: "1428A0", darkHex: "2F48D6"),
        "micron": Color(lightHex: "0071C5", darkHex: "0071C5"),
        "berkshire": Color(lightHex: "3B3F9E", darkHex: "5A5FD0"),
        "eli-lilly": Color(lightHex: "D52B1E", darkHex: "D52B1E"),
        "amd": Color(lightHex: "00A878", darkHex: "00A878"),
        "ant": Color(lightHex: "D97757", darkHex: "D97757"),
    ]
}

#Preview {
    HStack {
        ForEach(["nvidia", "amazon", "samsung", "unknown"], id: \.self) { slug in
            ClubBrand.color(for: slug).frame(width: 60, height: 60)
        }
    }
    .padding()
    .background(AppColors.background)
}
