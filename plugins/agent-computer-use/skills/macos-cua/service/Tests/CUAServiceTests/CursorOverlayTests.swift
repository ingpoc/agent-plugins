import AppKit
import Logging
import XCTest
@testable import CUAService

@MainActor
final class CursorOverlayVisibilityTests: XCTestCase {
    private func makeOverlay() throws -> CursorOverlay {
        let overlay = CursorOverlay()
        try overlay.configure(idleHideMs: 0)
        return overlay
    }

    private func origin(of overlay: CursorOverlay) -> NSPoint {
        let status = overlay.status(includeEvents: false)
        let x = (status["origin_x"] as? NSNumber)?.doubleValue ?? Double.nan
        let y = (status["origin_y"] as? NSNumber)?.doubleValue ?? Double.nan
        return NSPoint(x: x, y: y)
    }

    func testHiddenPanelAfterPlacementGlidesFromLastOrigin() throws {
        let overlay = try makeOverlay()
        _ = overlay.glideTo(screenPoint: CGPoint(x: 180, y: 180), windowID: nil)
        let placed = origin(of: overlay)
        overlay.hide(reason: "explicit")
        XCTAssertEqual(overlay.status(includeEvents: false)["visible"] as? Bool, false)

        let next = overlay.glideTo(screenPoint: CGPoint(x: 560, y: 420), windowID: nil)
        XCTAssertGreaterThan(next.wait, 0, "reappearance after a previous placement must glide")
        let started = origin(of: overlay)
        XCTAssertEqual(started.x, placed.x, accuracy: 1.0)
        XCTAssertEqual(started.y, placed.y, accuracy: 1.0)
        XCTAssertEqual(overlay.status(includeEvents: false)["visible"] as? Bool, true)
        overlay.hide(reason: "explicit")
    }

    func testUnconfirmedLandingKeepsCursorVisibleAndRecordsNoHide() async throws {
        let overlay = try makeOverlay()
        overlay.testForceUnconfirmedPresentation = true
        let landing = await overlay.glideAndLand(
            screenPoint: CGPoint(x: 220, y: 220), windowID: nil
        )
        XCTAssertFalse(landing.landed)
        XCTAssertEqual(landing.method, "unconfirmed")
        let status = overlay.status(includeEvents: true)
        XCTAssertEqual(status["visible"] as? Bool, true)
        let events = status["events"] as? [[String: Any]] ?? []
        let hides = events.filter { ($0["event"] as? String) == "hide" }
        XCTAssertTrue(hides.isEmpty, "landing retry must not hide the overlay: \(hides)")
        overlay.hide(reason: "explicit")
    }

    func testHandleExecutePlanBodyContainsNoCursorHide() throws {
        let router = try String(contentsOf: Self.methodRouterURL(), encoding: .utf8)
        guard let start = router.range(of: "func handleExecutePlan(") else {
            XCTFail("handleExecutePlan missing")
            return
        }
        let rest = router[start.lowerBound...]
        guard let end = rest.range(of: "private func planState(") else {
            XCTFail("planState missing after handleExecutePlan")
            return
        }
        let body = String(rest[..<end.lowerBound])
        XCTAssertFalse(
            body.contains("cursorOverlay.hide"),
            "handleExecutePlan must leave the agent cursor visible"
        )
    }

    func testClickPressAndTypingRecordOverlayFeedback() throws {
        let overlay = try makeOverlay()
        overlay.pressPulse(count: 1)
        overlay.typingIndicator(active: true)
        let events = overlay.status(includeEvents: true)["events"] as? [[String: Any]] ?? []
        XCTAssertTrue(
            events.contains { ($0["event"] as? String) == "press_pulse" },
            "click press must record a press pulse"
        )
        XCTAssertTrue(
            events.contains {
                ($0["event"] as? String) == "typing_indicator"
                    && ($0["active"] as? Bool) == true
            },
            "typing must record the typing indicator"
        )
        overlay.typingIndicator(active: false)
        overlay.hide(reason: "explicit")
    }

    func testSetValueAndTypeTextRecordTypingOnSharedInputPath() throws {
        let overlay = try makeOverlay()
        let actions = InputActions(logger: Logger(label: "InputActionsFeedbackTests"))
        actions.cursorOverlay = overlay
        let resolved = Self.fixtureApp()
        let element = Self.fixtureElement()

        _ = actions.setValue(resolved: resolved, element: element, value: "hello")
        var events = overlay.status(includeEvents: true)["events"] as? [[String: Any]] ?? []
        XCTAssertTrue(
            events.contains {
                ($0["event"] as? String) == "typing_indicator"
                    && ($0["active"] as? Bool) == true
            },
            "AX set-value must show typing feedback: \(events)"
        )

        overlay.hide(reason: "explicit")
        let overlay2 = try makeOverlay()
        actions.cursorOverlay = overlay2
        _ = actions.typeText(resolved: resolved, text: "hello")
        events = overlay2.status(includeEvents: true)["events"] as? [[String: Any]] ?? []
        XCTAssertTrue(
            events.contains {
                ($0["event"] as? String) == "typing_indicator"
                    && ($0["active"] as? Bool) == true
            },
            "type_text keystrokes and AX insert must show typing feedback: \(events)"
        )
        overlay2.hide(reason: "explicit")
    }

    func testClickScrollAndDragRecordFeedbackOnSharedInputPath() throws {
        let overlay = try makeOverlay()
        let actions = InputActions(logger: Logger(label: "InputActionsFeedbackTests"))
        actions.cursorOverlay = overlay
        let resolved = Self.fixtureApp()
        let element = Self.fixtureElement()
        let snapshot = AXSnapshot(
            elements: [element], markdown: "", windowFrame: CGRect(x: 0, y: 0, width: 100, height: 100),
            timestamp: 0
        )

        _ = actions.performPress(resolved, element: element, snapshot: snapshot)
        _ = actions.coordinateClick(resolved: resolved, point: CGPoint(x: 10, y: 10), clickCount: 1)
        _ = actions.scroll(
            resolved: resolved, element: element, direction: "down", pages: 1,
            windowFrame: snapshot.windowFrame
        )
        _ = actions.drag(resolved: resolved, fromX: 10, fromY: 10, toX: 40, toY: 40)

        let events = overlay.status(includeEvents: true)["events"] as? [[String: Any]] ?? []
        XCTAssertTrue(
            events.contains { ($0["event"] as? String) == "press_pulse" },
            "AX press and HID click must pulse: \(events)"
        )
        XCTAssertGreaterThanOrEqual(
            events.filter { ($0["event"] as? String) == "press_pulse" }.count, 2,
            "both AX press and HID click paths must pulse: \(events)"
        )
        XCTAssertTrue(
            events.contains { ($0["event"] as? String) == "scroll_nudge" },
            "scroll must nudge the cursor: \(events)"
        )
        XCTAssertTrue(
            events.contains {
                ($0["event"] as? String) == "dragging" && ($0["active"] as? Bool) == true
            },
            "drag must hold the pressed state: \(events)"
        )
        overlay.hide(reason: "explicit")
    }

    private static func fixtureApp() -> ResolvedApp {
        ResolvedApp(
            pid: 0, bundleID: nil, name: "Fixture", windowID: 0, windowTitle: nil,
            axApp: AXUIElementCreateSystemWide()
        )
    }

    private static func fixtureElement() -> AXElement {
        AXElement(
            index: 0, role: "AXTextField", label: "Field", value: nil,
            frame: CGRect(x: 10, y: 10, width: 80, height: 20),
            actions: [], children: [], parentIndex: nil, depth: 1
        )
    }

    private static func methodRouterURL() -> URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .appendingPathComponent("Sources/CUAService/MethodRouter.swift")
    }
}
