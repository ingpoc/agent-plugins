import AppKit
import XCTest
@testable import CUAService

@MainActor
final class PointerGeometryTests: XCTestCase {
    func testArrowBoundsMatchTheSystemCursorSize() {
        let system = FogCursorView.systemArrowSize()
        let view = FogCursorView(frame: NSRect(
            x: 0, y: 0,
            width: system.width + 8,
            height: system.height + 8
        ))
        let drawn = view.arrowBounds()
        XCTAssertEqual(drawn.width, system.width, accuracy: system.width * 0.10)
        XCTAssertEqual(drawn.height, system.height, accuracy: system.height * 0.10)
    }

    func testOutlineHasNoBlurRadius() {
        XCTAssertEqual(FogCursorView.outlineBlurRadius, 0)
        XCTAssertEqual(FogCursorView.outlineWidth, 1.5)
        XCTAssertLessThanOrEqual(FogCursorView.shadowBlurRadius, 1)
    }

    func testBadgeDoesNotIntersectTheArrowPath() {
        let arrow = CursorOverlay.arrowPathInPanel()
        let badge = CursorOverlay.badgeFrame(arrow: FogCursorView.systemArrowSize())
        XCTAssertGreaterThanOrEqual(FogCursorView.badgeGap, 4)
        XCTAssertEqual(badge.width, 14, accuracy: 0.1)
        XCTAssertFalse(arrow.boundingBoxOfPath.intersects(badge), "badge must sit clear of the arrow")
        let corners = [
            CGPoint(x: badge.minX, y: badge.minY),
            CGPoint(x: badge.maxX, y: badge.minY),
            CGPoint(x: badge.minX, y: badge.maxY),
            CGPoint(x: badge.maxX, y: badge.maxY),
            CGPoint(x: badge.midX, y: badge.midY),
        ]
        for point in corners {
            XCTAssertFalse(arrow.contains(point), "badge point \(point) is inside the arrow")
        }
    }
}
