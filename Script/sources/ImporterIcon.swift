import AppKit

enum ImporterIcon {
    static func image() -> NSImage {
        NSImage(size: NSSize(width: 128, height: 128), flipped: false) { _ in
            let square = NSRect(x: 8, y: 8, width: 112, height: 112)
            let tile = NSBezierPath(roundedRect: square, xRadius: 28, yRadius: 28)
            NSGraphicsContext.saveGraphicsState()
            let shadow = NSShadow()
            shadow.shadowOffset = NSSize(width: 0, height: -2)
            shadow.shadowBlurRadius = 8
            shadow.shadowColor = NSColor(srgbRed: 0.06, green: 0.08, blue: 0.24, alpha: 0.38)
            shadow.set()
            NSColor(srgbRed: 0.13, green: 0.20, blue: 0.46, alpha: 1).setFill()
            tile.fill()
            NSGraphicsContext.restoreGraphicsState()

            NSGradient(starting: NSColor(srgbRed: 0.22, green: 0.71, blue: 0.91, alpha: 1),
                       ending: NSColor(srgbRed: 0.26, green: 0.16, blue: 0.59, alpha: 1))?
                .draw(in: tile, angle: -55)
            NSColor.white.withAlphaComponent(0.28).setStroke()
            tile.lineWidth = 0.9
            tile.stroke()

            let halo = NSBezierPath(ovalIn: NSRect(x: 25, y: 24, width: 78, height: 78))
            NSColor.white.withAlphaComponent(0.13).setStroke()
            halo.lineWidth = 1.2
            halo.stroke()

            let card = NSBezierPath()
            card.move(to: NSPoint(x: 46, y: 31))
            card.line(to: NSPoint(x: 83, y: 31))
            card.curve(to: NSPoint(x: 89, y: 37), controlPoint1: NSPoint(x: 87, y: 31),
                       controlPoint2: NSPoint(x: 89, y: 33))
            card.line(to: NSPoint(x: 89, y: 74))
            card.line(to: NSPoint(x: 67, y: 96))
            card.line(to: NSPoint(x: 46, y: 96))
            card.curve(to: NSPoint(x: 39, y: 89), controlPoint1: NSPoint(x: 42, y: 96),
                       controlPoint2: NSPoint(x: 39, y: 93))
            card.line(to: NSPoint(x: 39, y: 38))
            card.curve(to: NSPoint(x: 46, y: 31), controlPoint1: NSPoint(x: 39, y: 34),
                       controlPoint2: NSPoint(x: 42, y: 31))
            card.close()
            NSGradient(starting: NSColor(srgbRed: 0.96, green: 0.99, blue: 1, alpha: 1),
                       ending: NSColor(srgbRed: 0.69, green: 0.81, blue: 1, alpha: 1))?
                .draw(in: card, angle: -90)

            NSColor(srgbRed: 0.88, green: 0.55, blue: 0.22, alpha: 1).setFill()
            for x in [47.0, 54.0, 61.0] {
                NSBezierPath(roundedRect: NSRect(x: x, y: 82, width: 4, height: 8),
                             xRadius: 2, yRadius: 2).fill()
            }

            let lens = NSBezierPath(ovalIn: NSRect(x: 50, y: 43, width: 29, height: 29))
            NSColor(srgbRed: 0.17, green: 0.29, blue: 0.62, alpha: 1).setFill()
            lens.fill()
            NSColor(srgbRed: 0.42, green: 0.78, blue: 0.97, alpha: 1).setStroke()
            let arrow = NSBezierPath()
            arrow.lineWidth = 2.8
            arrow.lineCapStyle = .round
            arrow.lineJoinStyle = .round
            arrow.move(to: NSPoint(x: 64.5, y: 65))
            arrow.line(to: NSPoint(x: 64.5, y: 50))
            arrow.move(to: NSPoint(x: 58.5, y: 56))
            arrow.line(to: NSPoint(x: 64.5, y: 50))
            arrow.line(to: NSPoint(x: 70.5, y: 56))
            arrow.stroke()
            return true
        }
    }
}
