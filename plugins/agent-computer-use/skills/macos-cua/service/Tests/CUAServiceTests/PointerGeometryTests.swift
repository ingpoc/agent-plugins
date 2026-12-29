import AppKit
import XCTest
@testable import CUAService

@MainActor
final class PointerGeometryTests: XCTestCase {
    func testPointerDrawingMatchesMain() throws {
        let source = try String(contentsOf: Self.overlaySource(), encoding: .utf8)
        XCTAssertTrue(source.contains("private let pointerView = HermesPointerView()"))
        XCTAssertTrue(source.contains("static let pointerSize: CGFloat = 21"))
        XCTAssertTrue(source.contains("ctx.setShadow(\n            offset: .zero, blur: 9,"))
        XCTAssertTrue(source.contains("NSColor(calibratedRed: 73/255, green: 182/255, blue: 1, alpha: 0.9)"))
        XCTAssertTrue(source.contains("cursorContainer.frame = NSRect(x: -4, y: 30, width: 64, height: 64)"))
        XCTAssertTrue(source.contains("hermes-pointer-idle"))
        XCTAssertFalse(source.contains("FogCursorView"))
        XCTAssertFalse(source.contains("SkyLensView"))

        let view = HermesPointerView(frame: NSRect(x: 0, y: 0, width: 64, height: 64))
        let image = NSImage(size: view.bounds.size)
        image.lockFocus()
        view.draw(view.bounds)
        image.unlockFocus()
        guard let tiff = image.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff) else {
            return XCTFail("pointer render failed")
        }
        var cyan = 0
        var dark = 0
        for y in 0..<rep.pixelsHigh {
            for x in 0..<rep.pixelsWide {
                guard let color = rep.colorAt(x: x, y: y), color.alphaComponent > 0.2 else { continue }
                if color.blueComponent > 0.55 && color.blueComponent > color.redComponent + 0.15 { cyan += 1 }
                if color.redComponent < 0.25 && color.greenComponent < 0.25 && color.blueComponent < 0.3 { dark += 1 }
            }
        }
        XCTAssertGreaterThan(cyan, 10, "main pointer draws the cyan glow")
        XCTAssertGreaterThan(dark, 10, "main pointer draws the dark arrow")
        XCTAssertEqual(HermesPointerView.pointerSize, 21)

        let artifactDir = "/opt/cursor/artifacts/pointer"
        if FileManager.default.fileExists(atPath: artifactDir) {
            let overlay = CursorOverlay()
            let rep = overlay.renderPointer(scale: 2)
            if let png = rep.representation(using: .png, properties: [:]) {
                try png.write(to: URL(fileURLWithPath: "\(artifactDir)/restored-2x.png"))
            }
            overlay.releaseOverlayOwnership()
        }
    }

    func testVisibleAimUsesElementPartInsideWindow() {
        let window = CGRect(x: 2773, y: 364, width: 656, height: 422)
        let document = CGRect(x: 2773, y: 396, width: 656, height: 3770)
        let aim = DispatchGate.visibleAim(window: window, element: document)
        XCTAssertEqual(aim.y, (396 + 786) / 2, accuracy: 0.01)
        XCTAssertTrue(window.contains(aim), "aim must stay inside the window")
    }

    private static func overlaySource() -> URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appendingPathComponent("Sources/CUAService/CursorOverlay.swift")
    }
}
