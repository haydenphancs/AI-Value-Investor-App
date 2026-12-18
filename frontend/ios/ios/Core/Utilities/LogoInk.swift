//
//  LogoInk.swift
//  ios
//
//  Some logos on the CDN are the WHITE version of a brand's mark on a transparent background
//  (Nokia, Marvell, Nike, Visa, Disney, IBM, Uber, Amazon's lettering). Every logo tile in the
//  app is white in both appearances, so those drew as an empty square. This finds them when
//  the logo is decoded and turns only their white ink near-black; any colour in the mark
//  (Amazon's orange arrow) stays as it is.
//
//  A logo is changed ONLY when it has a transparent background AND most of what it draws is
//  white. A white mark inside a coloured badge (SpaceX, Broadcom, Salesforce) is left alone:
//  its badge is what makes it readable.
//

import CoreGraphics

nonisolated enum LogoInk {
    /// A bitmap at least this covered has its own background, so white ink already shows on it.
    static let opaqueCoverage = 0.97
    /// Share of the drawn pixels that must be white before the mark counts as a white logo.
    static let whiteShare = 0.6
    /// 0–255. The ink white pixels become.
    static let darkInk = 0x1A

    /// `image` itself, or a copy whose white ink is dark when it would vanish on a white tile.
    /// Never fails: a bitmap that cannot be read is returned untouched.
    static func readableOnWhite(_ image: CGImage) -> CGImage {
        let width = image.width, height = image.height
        guard width > 0, height > 0, width <= 1024, height <= 1024,
              let space = CGColorSpace(name: CGColorSpace.sRGB),
              let context = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                      bytesPerRow: width * 4, space: space,
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        else { return image }
        context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        guard let raw = context.data else { return image }
        let total = width * height
        let pixels = raw.bindMemory(to: UInt8.self, capacity: total * 4)

        var drawn = 0
        var white = 0
        for i in 0..<total {
            let p = i * 4
            let alpha = Int(pixels[p + 3])
            guard alpha > 127 else { continue }
            drawn += 1
            if isWhite(pixels, p, alpha) { white += 1 }
        }
        guard drawn > 0,
              Double(drawn) < Double(total) * opaqueCoverage,
              Double(white) >= Double(drawn) * whiteShare else { return image }

        for i in 0..<total {
            let p = i * 4
            let alpha = Int(pixels[p + 3])
            // Faint edge pixels too, or the dark mark keeps a pale halo.
            guard alpha > 0, isWhite(pixels, p, alpha) else { continue }
            let ink = UInt8(darkInk * alpha / 255)
            pixels[p] = ink
            pixels[p + 1] = ink
            pixels[p + 2] = ink
        }
        return context.makeImage() ?? image
    }

    /// Near-white once the alpha is divided out (the buffer is premultiplied).
    private static func isWhite(_ pixels: UnsafeMutablePointer<UInt8>, _ p: Int, _ alpha: Int) -> Bool {
        let floor = alpha * 220 / 255
        return Int(pixels[p]) >= floor && Int(pixels[p + 1]) >= floor && Int(pixels[p + 2]) >= floor
    }
}
