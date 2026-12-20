//
//  TrendingThemeTile.swift
//  ios
//
//  Molecule: one tile in the "Emerging Frontiers" grid — the theme's remote hero
//  image as a full-bleed background across the top ~2/3 of the card (with an
//  accent-gradient fallback), the sign-coloured change chip overlaid on the image,
//  and the theme title + stock count on the card surface below.
//

import SwiftUI

/// Where a tile's hero bitmap comes from.
enum ThemeHeroSource {
    /// The tile loads its own image (`AsyncImage`). Fine for a single tile — previews,
    /// one-off uses.
    case remote
    /// The caller already loaded the image — nil while loading or after a failure — and
    /// shares the display-sized bitmap: an `AsyncImage` per tile would decode every photo at
    /// full size.
    case shared(UIImage?)
}

struct TrendingThemeTile: View {
    let theme: TrendingTheme
    var hero: ThemeHeroSource = .remote
    var onTap: (() -> Void)? = nil

    /// Height of the full-bleed image band. With the ~46pt text band below, the
    /// image occupies roughly two-thirds of the card, sitting above the title.
    private let imageHeight: CGFloat = 116

    var body: some View {
        Button { onTap?() } label: {
            VStack(spacing: 0) {
                imageBand
                textBand
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(AppColors.cardBackground)
            .clipShape(RoundedRectangle(cornerRadius: 15, style: .continuous))
            // Was a hand-rolled `textPrimary.opacity(0.05)` hairline — a third of the
            // app's edge in light, and the only Home card that had one at all. Now the
            // shared token, so the whole screen agrees: 14% ink in light, nothing in
            // dark (it previously kept a white 5% line there).
            .cardBorder(cornerRadius: 15)
        }
        .buttonStyle(.plain)
    }

    // MARK: - Image band (full-bleed hero across the top of the card)

    private var imageBand: some View {
        // The hero is a `.background` and the chip an `.overlay` — deliberately NOT two
        // children of a ZStack.
        //
        // `themeImage` is `contentMode: .fill`, so it reports an OVERSIZED intrinsic size
        // (a 5:4 hero in a ~192pt-wide tile wants ~152pt of height for a 116pt band), and a
        // ZStack sizes itself to its largest child. The stack therefore took the PHOTO's
        // height, `.topTrailing` anchored the chip to the photo's top rather than the band's,
        // and `.frame(height:)` then centre-cropped the stack — shearing the top off the
        // percentage capsule. How much was lost was half the overflow, so it varied per tile
        // with each photo's aspect ratio, which is what made it look like a text-clipping bug.
        //
        // A background and an overlay are both sized by their host and never drive layout, so
        // the photo still cover-crops while the chip anchors to the 116pt band.
        Color.clear
            .frame(maxWidth: .infinity)
            .frame(height: imageHeight)
            .background(themeImage)
            // Crops the fill overflow. Before the chip is added, so its drop shadow is not
            // shaved off against the band edge.
            .clipped()
            .overlay(alignment: .topTrailing) { changeChip }
    }

    /// The theme's day change. No day is named here: every card is about the same one, and the
    /// theme's page says which. Hidden when the backend had no resolvable quotes (empty text).
    @ViewBuilder private var changeChip: some View {
        if !theme.changeText.isEmpty {
            DayChangeBadge(text: theme.changeText, isPositive: theme.isPositive)
                .shadow(color: AppColors.shadowKey, radius: 3, y: 1)
                .padding(10)
        }
    }

    // MARK: - Text band (title + stock count on the card surface, below the image)

    private var textBand: some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(theme.title)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textPrimary)
                // One line, shrunk a little when long: "Hack Human Health" wrapped and pushed
                // its whole column out of line with the next one.
                .lineLimit(1)
                .minimumScaleFactor(0.7)

            Text(theme.count)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textSecondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 12)
        .padding(.top, 10)
        .padding(.bottom, 12)
    }

    // MARK: - Card image (remote, with an accent-gradient fallback)

    /// The theme's remote Supabase hero when `imageUrl` is a valid http(s) URL;
    /// otherwise — nil/empty/loading/error — an accent gradient so the tile never
    /// shows an empty hole. Fills the image band, cover-cropped.
    @ViewBuilder private var themeImage: some View {
        if case .shared(let image) = hero {
            if let image {
                Image(uiImage: image).resizable().aspectRatio(contentMode: .fill)
            } else {
                accentFallback   // still loading, failed, or no valid URL
            }
        } else if let s = theme.imageUrl, s.hasPrefix("http"), let url = URL(string: s) {
            AsyncImage(url: url) { phase in
                if let image = phase.image {
                    image.resizable().aspectRatio(contentMode: .fill)
                } else {
                    accentFallback   // loading + error both fall back
                }
            }
        } else {
            accentFallback
        }
    }

    private var accentFallback: some View {
        LinearGradient(
            colors: [theme.accent.opacity(0.9), theme.accent.opacity(0.32)],
            startPoint: .topLeading, endPoint: .bottomTrailing
        )
    }
}

#Preview {
    LazyVGrid(columns: [GridItem(.flexible(), spacing: 12), GridItem(.flexible(), spacing: 12)], spacing: 12) {
        ForEach(MockHomeRepository.themes) { TrendingThemeTile(theme: $0) }
    }
    .padding()
    .background(AppColors.background)
}
