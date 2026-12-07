import AppKit

@main
struct IconBuild {
    static func main() throws {
        let path = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
        let base = ImporterIcon.image()
        for size in [16, 32, 128, 256, 512] {
            for factor in [1, 2] {
                let pixels = size * factor
                let rect = NSRect(x: 0, y: 0, width: pixels, height: pixels)
                guard let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels,
                                                     pixelsHigh: pixels, bitsPerSample: 8, samplesPerPixel: 4,
                                                     hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                                                     bytesPerRow: 0, bitsPerPixel: 0),
                      let graphics = NSGraphicsContext(bitmapImageRep: bitmap) else { exit(1) }
                NSGraphicsContext.saveGraphicsState()
                NSGraphicsContext.current = graphics
                base.draw(in: rect, from: .zero, operation: .sourceOver, fraction: 1)
                NSGraphicsContext.restoreGraphicsState()
                guard let png = bitmap.representation(using: .png, properties: [:]) else { exit(1) }
                let suffix = factor == 1 ? "" : "@2x"
                try png.write(to: path.appendingPathComponent("icon_\(size)x\(size)\(suffix).png"))
            }
        }
    }
}
