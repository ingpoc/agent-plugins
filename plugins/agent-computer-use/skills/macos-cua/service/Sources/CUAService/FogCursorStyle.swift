import AppKit
import Foundation
import QuartzCore

/// Overlay speed profile (`ACU_SPEED` / request `speed`).
enum ACUSpeedProfile: String, CaseIterable {
    case deliberate
    case balanced
    case fast

    static let envKey = "ACU_SPEED"
    static let defaultsKey = "acuSpeed"

    static func resolve(env: [String: String] = ProcessInfo.processInfo.environment,
                        stored: String? = UserDefaults.standard.string(forKey: defaultsKey),
                        request: String? = nil) -> ACUSpeedProfile {
        if let request, let parsed = ACUSpeedProfile(rawValue: request.lowercased()) {
            return parsed
        }
        if let raw = env[envKey], let parsed = ACUSpeedProfile(rawValue: raw.lowercased()) {
            return parsed
        }
        if let stored, let parsed = ACUSpeedProfile(rawValue: stored.lowercased()) {
            return parsed
        }
        return .balanced
    }

    var glideScale: TimeInterval {
        switch self {
        case .deliberate: return 1.5
        case .balanced: return 1
        case .fast: return 1
        }
    }

    var dwellSeconds: TimeInterval {
        switch self {
        case .deliberate: return 0.15
        case .balanced: return 0.05
        case .fast: return 0
        }
    }

    var fastGlideCap: TimeInterval { 0.06 }
    var fastSnapDistance: CGFloat { 40 }
}

/// Crisp black arrow matching the macOS system pointer. White outline is a
/// solid stroke. Pressed state keeps the compact arrowhead.
final class FogCursorView: NSView {
    static let outlineWidth: CGFloat = 1.5
    static let outlineBlurRadius: CGFloat = 0
    static let shadowBlurRadius: CGFloat = 1
    static let badgeSize: CGFloat = 14
    static let badgeGap: CGFloat = 4
    private(set) var pressed = false

    /// Opaque size of `NSCursor.arrow` on this display, in points.
    static func systemArrowSize() -> CGSize {
        let image = NSCursor.arrow.image
        let width = max(Int(image.size.width.rounded()), 1)
        let height = max(Int(image.size.height.rounded()), 1)
        guard let rep = NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height,
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0
        ) else { return CGSize(width: 11, height: 18) }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        image.draw(in: NSRect(x: 0, y: 0, width: CGFloat(width), height: CGFloat(height)),
                   from: .zero, operation: .copy, fraction: 1)
        NSGraphicsContext.restoreGraphicsState()
        var minX = width, minY = height, maxX = 0, maxY = 0
        for y in 0..<height {
            for x in 0..<width where (rep.colorAt(x: x, y: y)?.alphaComponent ?? 0) > 0.2 {
                minX = min(minX, x); maxX = max(maxX, x)
                minY = min(minY, y); maxY = max(maxY, y)
            }
        }
        guard maxX >= minX, maxY >= minY else { return CGSize(width: 11, height: 18) }
        return CGSize(width: maxX - minX + 1, height: maxY - minY + 1)
    }

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.backgroundColor = NSColor.clear.cgColor
    }

    required init?(coder: NSCoder) { fatalError() }

    func setPressed(_ pressed: Bool) {
        guard self.pressed != pressed else { return }
        self.pressed = pressed
        needsDisplay = true
    }

    var showsHalo: Bool { !pressed }

    /// System-arrow silhouette. Tip sits at the top-left of `rect`.
    /// Compact keeps the same tip and shrinks the body for the press state.
    static func arrowPath(in rect: NSRect, compact: Bool) -> CGPath {
        let scale = compact ? 0.72 : 1
        let w = rect.width * scale
        let h = rect.height * scale
        let tip = CGPoint(x: rect.minX, y: rect.maxY)
        // Traced from the opaque pixels of NSCursor.arrow (11 x 18 pt).
        // Tip, left spine, notch, tail, then the right wing.
        let unit: [(CGFloat, CGFloat)] = [
            (0.10, 0.00),
            (0.00, 0.82),
            (0.40, 0.82),
            (0.50, 1.00),
            (0.80, 1.00),
            (0.80, 0.76),
            (1.00, 0.59),
        ]
        let path = CGMutablePath()
        for (index, point) in unit.enumerated() {
            let mapped = CGPoint(x: tip.x + point.0 * w, y: tip.y - point.1 * h)
            if index == 0 { path.move(to: mapped) } else { path.addLine(to: mapped) }
        }
        path.closeSubpath()
        return path
    }

    /// Arrow bounds in this view, used by geometry tests.
    func arrowBounds() -> CGRect {
        let path = Self.arrowPath(in: drawRect(), compact: pressed)
        return path.boundingBoxOfPath
    }

    func drawRect() -> NSRect {
        let pad = Self.outlineWidth + Self.shadowBlurRadius + 1
        return bounds.insetBy(dx: pad, dy: pad)
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        let scale = window?.backingScaleFactor ?? NSScreen.main?.backingScaleFactor ?? 2
        ctx.setShouldAntialias(true)
        ctx.interpolationQuality = .none
        layer?.contentsScale = scale
        let path = Self.arrowPath(in: drawRect(), compact: pressed)

        if showsHalo {
            ctx.saveGState()
            ctx.setShadow(offset: .zero, blur: Self.outlineBlurRadius, color: nil)
            ctx.addPath(path)
            ctx.setStrokeColor(NSColor.white.cgColor)
            ctx.setLineWidth(Self.outlineWidth)
            ctx.setLineJoin(.miter)
            ctx.setLineCap(.butt)
            ctx.strokePath()
            ctx.restoreGState()
        }

        ctx.saveGState()
        ctx.setShadow(
            offset: CGSize(width: 0, height: -0.5),
            blur: Self.shadowBlurRadius,
            color: NSColor.black.withAlphaComponent(0.28).cgColor
        )
        ctx.addPath(path)
        ctx.setFillColor(NSColor.black.cgColor)
        ctx.fillPath()
        ctx.restoreGState()
    }

    func haloPixelCount() -> Int {
        let image = NSImage(size: bounds.size)
        image.lockFocus()
        draw(bounds)
        image.unlockFocus()
        guard let tiff = image.tiffRepresentation,
              let rep = NSBitmapImageRep(data: tiff) else { return 0 }
        var count = 0
        for y in 0..<rep.pixelsHigh {
            for x in 0..<rep.pixelsWide {
                guard let color = rep.colorAt(x: x, y: y) else { continue }
                let r = color.redComponent, g = color.greenComponent, b = color.blueComponent
                let a = color.alphaComponent
                if a > 0.15 && r > 0.75 && g > 0.75 && b > 0.75 {
                    count += 1
                }
            }
        }
        return count
    }
}

/// Procedural thinking lens: blue orb, swirling streaks, thin light rim.
final class SkyLensView: NSView {
    static let loopSeconds: TimeInterval = 1.5
    static let frameCount = 45
    private var phase: CGFloat = 0
    private var timer: Timer?

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.backgroundColor = NSColor.clear.cgColor
    }

    required init?(coder: NSCoder) { fatalError() }

    func start() {
        isHidden = false
        guard timer == nil else { return }
        let interval = Self.loopSeconds / Double(Self.frameCount)
        let timer = Timer(timeInterval: interval, repeats: true) { [weak self] _ in
            guard let self else { return }
            self.phase = (self.phase + 1 / CGFloat(Self.frameCount))
                .truncatingRemainder(dividingBy: 1)
            self.needsDisplay = true
        }
        self.timer = timer
        RunLoop.main.add(timer, forMode: .common)
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        isHidden = true
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        let rect = bounds.insetBy(dx: 1, dy: 1)
        ctx.saveGState()
        ctx.addEllipse(in: rect)
        ctx.clip()

        let colors = [
            NSColor(calibratedRed: 10 / 255, green: 132 / 255, blue: 1, alpha: 1).cgColor,
            NSColor(calibratedRed: 63 / 255, green: 169 / 255, blue: 1, alpha: 1).cgColor,
        ] as CFArray
        if let gradient = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(),
                                     colors: colors, locations: [0, 1]) {
            ctx.drawLinearGradient(
                gradient,
                start: CGPoint(x: rect.minX, y: rect.maxY),
                end: CGPoint(x: rect.maxX, y: rect.minY),
                options: []
            )
        }

        ctx.setStrokeColor(NSColor.white.withAlphaComponent(0.55).cgColor)
        ctx.setLineWidth(1.4)
        ctx.setLineCap(.round)
        let spin = phase * .pi * 2
        for i in 0..<5 {
            let offset = CGFloat(i) * 0.22 + spin
            ctx.move(to: CGPoint(
                x: rect.midX + cos(offset) * rect.width * 0.42,
                y: rect.midY + sin(offset) * rect.height * 0.18
            ))
            ctx.addQuadCurve(
                to: CGPoint(
                    x: rect.midX - cos(offset + 0.8) * rect.width * 0.38,
                    y: rect.midY - sin(offset + 0.8) * rect.height * 0.22
                ),
                control: CGPoint(
                    x: rect.midX + sin(offset) * rect.width * 0.2,
                    y: rect.midY + cos(offset) * rect.height * 0.28
                )
            )
            ctx.strokePath()
        }
        ctx.restoreGState()

        ctx.setStrokeColor(NSColor.white.withAlphaComponent(0.85).cgColor)
        ctx.setLineWidth(1)
        ctx.strokeEllipse(in: rect)
    }
}
