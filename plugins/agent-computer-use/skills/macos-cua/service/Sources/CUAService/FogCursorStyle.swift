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
        case .balanced: return 0.12
        case .fast: return 0
        }
    }

    var fastGlideCap: TimeInterval { 0.08 }
    var fastSnapDistance: CGFloat { 40 }
}

/// Solid black fog pointer: white halo at rest, compact arrowhead when pressed.
final class FogCursorView: NSView {
    static let haloWidth: CGFloat = 3.5
    private(set) var pressed = false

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

    /// Procedural rounded pointer, tip at the top-left of the draw rect.
    static func arrowPath(in rect: NSRect, compact: Bool) -> CGPath {
        let w = compact ? rect.width * 0.62 : rect.width
        let h = compact ? rect.height * 0.62 : rect.height
        let origin = CGPoint(x: rect.minX, y: rect.maxY)
        let p = CGMutablePath()
        p.move(to: origin)
        p.addLine(to: CGPoint(x: origin.x + w * 0.18, y: origin.y - h * 0.72))
        p.addQuadCurve(
            to: CGPoint(x: origin.x + w * 0.38, y: origin.y - h * 0.58),
            control: CGPoint(x: origin.x + w * 0.22, y: origin.y - h * 0.78)
        )
        p.addLine(to: CGPoint(x: origin.x + w * 0.52, y: origin.y - h * 0.92))
        p.addQuadCurve(
            to: CGPoint(x: origin.x + w * 0.70, y: origin.y - h * 0.78),
            control: CGPoint(x: origin.x + w * 0.68, y: origin.y - h * 0.96)
        )
        p.addLine(to: CGPoint(x: origin.x + w * 0.42, y: origin.y - h * 0.46))
        p.addLine(to: CGPoint(x: origin.x + w * 0.78, y: origin.y - h * 0.46))
        p.addQuadCurve(
            to: CGPoint(x: origin.x + w * 0.78, y: origin.y - h * 0.28),
            control: CGPoint(x: origin.x + w * 0.92, y: origin.y - h * 0.37)
        )
        p.addLine(to: CGPoint(x: origin.x + w * 0.34, y: origin.y - h * 0.28))
        p.closeSubpath()
        return p
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        let inset: CGFloat = pressed ? 10 : 6
        let drawRect = bounds.insetBy(dx: inset, dy: inset)
        let path = Self.arrowPath(in: drawRect, compact: pressed)

        if showsHalo {
            ctx.saveGState()
            ctx.setShadow(offset: .zero, blur: Self.haloWidth + 1.5,
                          color: NSColor.white.withAlphaComponent(0.95).cgColor)
            ctx.addPath(path)
            ctx.setStrokeColor(NSColor.white.withAlphaComponent(0.92).cgColor)
            ctx.setLineWidth(Self.haloWidth)
            ctx.setLineJoin(.round)
            ctx.strokePath()
            ctx.restoreGState()
        }

        ctx.saveGState()
        ctx.setShadow(offset: CGSize(width: 0, height: -1.5), blur: pressed ? 1.5 : 3.5,
                      color: NSColor.black.withAlphaComponent(0.45).cgColor)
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
