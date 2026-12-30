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
        RunLoop.main.run(until: Date().addingTimeInterval(0.05))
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
        RunLoop.main.run(until: Date().addingTimeInterval(0.05))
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

    func testSpeedProfilesScaleGlideAndDwell() {
        XCTAssertEqual(ACUSpeedProfile.resolve(env: [:], stored: nil, request: nil), .balanced)
        XCTAssertEqual(ACUSpeedProfile.resolve(env: ["ACU_SPEED": "fast"], stored: nil, request: nil), .fast)
        XCTAssertEqual(ACUSpeedProfile.resolve(env: ["ACU_SPEED": "fast"], stored: nil, request: "deliberate"), .deliberate)
        let base = CometMotion.duration(style: .cometSwoop, recording: false, distance: 400, targetWidth: 32)
        let slow = CometMotion.duration(style: .cometSwoop, recording: false, distance: 400, targetWidth: 32, speed: .deliberate)
        let fast = CometMotion.duration(style: .cometSwoop, recording: false, distance: 400, targetWidth: 32, speed: .fast)
        XCTAssertEqual(slow, base * 1.5, accuracy: 1e-9)
        XCTAssertLessThanOrEqual(fast, 0.06)
        XCTAssertEqual(ACUSpeedProfile.deliberate.dwellSeconds, 0.15, accuracy: 1e-9)
        XCTAssertLessThanOrEqual(ACUSpeedProfile.balanced.dwellSeconds, 0.06)
        XCTAssertEqual(ACUSpeedProfile.fast.dwellSeconds, 0)
    }

    func testDwellRecordsProfileTiming() async throws {
        let overlay = try makeOverlay()
        overlay.applySpeed("fast")
        await overlay.dwellBeforeAct()
        var events = overlay.status(includeEvents: true)["events"] as? [[String: Any]] ?? []
        XCTAssertTrue(events.contains {
            ($0["event"] as? String) == "dwell" && ($0["ms"] as? Int) == 0
        })
        overlay.applySpeed("deliberate")
        await overlay.dwellBeforeAct()
        events = overlay.status(includeEvents: true)["events"] as? [[String: Any]] ?? []
        XCTAssertTrue(events.contains {
            ($0["event"] as? String) == "dwell" && ($0["ms"] as? Int) == 150
        })
        overlay.hide(reason: "explicit")
    }

    func testBalancedAndFastActLatencyIgnoresMockGlide() async throws {
        func measure(speed: ACUSpeedProfile, overlay: Bool) async throws -> TimeInterval {
            let started = ProcessInfo.processInfo.systemUptime
            _ = try await ActTiming.perform(
                speed: speed,
                overlayEnabled: overlay,
                glide: { try? await Task.sleep(nanoseconds: 150_000_000) },
                act: { 1 }
            )
            return ProcessInfo.processInfo.systemUptime - started
        }
        for speed in [ACUSpeedProfile.balanced, .fast] {
            let disabled = try await measure(speed: speed, overlay: false)
            let enabled = try await measure(speed: speed, overlay: true)
            XCTAssertLessThanOrEqual(
                abs(enabled - disabled), 0.015,
                "\(speed.rawValue) act latency must not include the overlay glide"
            )
            XCTAssertLessThan(enabled, 0.05, "\(speed.rawValue) must return before a 150 ms glide finishes")
        }
    }

    func testHitIdentityRequiresProofOfExactWindow() {
        let target: CGWindowID = 7
        // Known ID wins over fallback metadata, including a foreign window.
        XCTAssertTrue(DispatchGate.hitAllowsPress(targetWindowID: target,
            resolvedWindowID: target, elementBelongsToTarget: nil))
        XCTAssertFalse(DispatchGate.hitAllowsPress(targetWindowID: target,
            resolvedWindowID: 8, elementBelongsToTarget: true))
        // Unknown/zero IDs need a positive, bounded AX-parent match.
        for unresolved: CGWindowID? in [nil, 0] {
            XCTAssertFalse(DispatchGate.hitAllowsPress(targetWindowID: target,
                resolvedWindowID: unresolved, elementBelongsToTarget: nil))
            XCTAssertFalse(DispatchGate.hitAllowsPress(targetWindowID: target,
                resolvedWindowID: unresolved, elementBelongsToTarget: false))
            XCTAssertTrue(DispatchGate.hitAllowsPress(targetWindowID: target,
                resolvedWindowID: unresolved, elementBelongsToTarget: true))
        }
        XCTAssertFalse(DispatchGate.hitAllowsPress(targetWindowID: 0,
            resolvedWindowID: 0, elementBelongsToTarget: true))
    }

    func testDispatchGateRefusesUnsafeTargets() {
        let window = CGRect(x: 100, y: 100, width: 200, height: 120)
        XCTAssertNil(DispatchGate.refusal(
            window: window, point: CGPoint(x: 140, y: 140),
            element: CGRect(x: 120, y: 120, width: 40, height: 30),
            windowOnscreen: true, hitMatches: true
        ))
        XCTAssertNotNil(DispatchGate.refusal(
            window: window, point: CGPoint(x: 140, y: 140),
            element: nil, windowOnscreen: true, hitMatches: false
        ))
        XCTAssertNotNil(DispatchGate.refusal(
            window: nil, point: CGPoint(x: 140, y: 140),
            element: nil, windowOnscreen: true, hitMatches: true
        ))
    }

    func testMethodRouterRefusesForcedHitTestMiss() throws {
        let (router, _) = try clickRouter(probeLookupFailed: false, axBelongs: nil, pid: 1)
        defer { PermissionCenter.override = nil }
        router.testForceHitTestMiss = true
        router.testWindowOnscreen = true
        // Exercise the exact production pre-dispatch gate before any input
        // resolution/dispatch. No host Finder window or AX grant is needed.
        XCTAssertThrowsError(try router.requireSafeTarget(
            point: CGPoint(x: 140, y: 140), windowID: 99,
            axBounds: CGRect(x: 100, y: 100, width: 200, height: 120), elementFrame: nil
        )) { error in
            XCTAssertEqual((error as? RPCMethodError)?.code, MethodRouter.cursorNotLandedCode)
            XCTAssertTrue((error as? RPCMethodError)?.message.contains("CURSOR_NOT_LANDED") == true)
        }
    }

    private func clickRouter(probeLookupFailed: Bool, axBelongs: Bool?, pid: pid_t) throws -> (MethodRouter, CursorOverlay) {
        let logger = Logger(label: "MethodRouterHitTests")
        let overlay = try makeOverlay()
        overlay.applySpeed("balanced")
        let router = MethodRouter(
            appResolver: AppResolver(logger: logger),
            axTree: AXTreeWalker(logger: logger),
            screenshotCapture: ScreenshotCapture(logger: logger),
            settleEngine: SettleEngine(logger: logger),
            cursorOverlay: overlay,
            inputActions: InputActions(logger: logger),
            logger: logger
        )
        router.testSkipRuntimeContract = true
        PermissionCenter.override = [.accessibility: .missing]
        router.missingPermission = { _ in nil }
        router.screenFailureCheck = { nil }
        router.testHitLookupFailed = probeLookupFailed
        router.testHitAXBelongs = axBelongs
        router.testHitPID = pid
        router.testWindowOnscreen = true
        return (router, overlay)
    }

    private func clickFinder(_ router: MethodRouter) async -> JSONRPCResponse {
        let request = JSONRPCRequest(
            jsonrpc: "2.0", method: "click",
            params: [
                "app": AnyCodable("Finder"),
                "x": AnyCodable(240.0),
                "y": AnyCodable(240.0),
                "speed": AnyCodable("balanced"),
            ],
            id: AnyCodable(1)
        )
        return await router.handle(request)
    }

    private func gate(_ router: MethodRouter, point: CGPoint = CGPoint(x: 140, y: 140)) throws {
        try router.requireSafeTarget(
            point: point, windowID: 99,
            axBounds: CGRect(x: 100, y: 100, width: 200, height: 120), elementFrame: nil
        )
    }

    func testLookupFailureOverForeignWindowRefusesPress() throws {
        let (router, _) = try clickRouter(probeLookupFailed: true, axBelongs: false, pid: 4242)
        defer { PermissionCenter.override = nil }
        XCTAssertThrowsError(try gate(router)) { error in
            XCTAssertEqual((error as? RPCMethodError)?.code, MethodRouter.cursorNotLandedCode)
        }
    }

    func testLookupFailureWithTargetAXParentAllowsGate() throws {
        let (router, _) = try clickRouter(probeLookupFailed: true, axBelongs: true, pid: 4242)
        defer { PermissionCenter.override = nil }
        XCTAssertNoThrow(try gate(router))
    }

    func testLookupFailureWithUnknownAXParentRefusesPress() throws {
        let (router, _) = try clickRouter(probeLookupFailed: true, axBelongs: nil, pid: 4242)
        defer { PermissionCenter.override = nil }
        XCTAssertThrowsError(try gate(router)) { error in
            XCTAssertEqual((error as? RPCMethodError)?.code, MethodRouter.cursorNotLandedCode)
        }
    }

    func testDeliberateCannotClampAnOutsidePointIntoWindow() throws {
        let (router, overlay) = try clickRouter(probeLookupFailed: true, axBelongs: true, pid: 4242)
        defer { PermissionCenter.override = nil }
        overlay.applySpeed("deliberate")
        XCTAssertThrowsError(try gate(router, point: CGPoint(x: 999999, y: 999999)))
    }

    func testMissingAccessibilityStillReturnsPermissionMissing() async throws {
        let (router, overlay) = try clickRouter(probeLookupFailed: true, axBelongs: false, pid: 1)
        router.missingPermission = { _ in .accessibility }
        let response = await clickFinder(router)
        XCTAssertEqual(response.error?.message, "PERMISSION_MISSING:accessibility", "\(response)")
        overlay.hide(reason: "explicit")
        PermissionCenter.override = nil
    }

    func testLockedScreenStillReturnsScreenLocked() async throws {
        let (router, overlay) = try clickRouter(probeLookupFailed: true, axBelongs: false, pid: 1)
        router.screenFailureCheck = { ("screen_locked", "Mac is locked; ask the user to unlock") }
        let response = await clickFinder(router)
        XCTAssertEqual(response.error?.code, -32002, "\(response)")
        XCTAssertTrue((response.error?.message ?? "").contains("Mac is locked"), response.error?.message ?? "")
        overlay.hide(reason: "explicit")
        PermissionCenter.override = nil
    }

    func testCoordinateClickConvertsWindowRelativeToScreen() {
        let window = CGRect(x: 400, y: 300, width: 200, height: 160)
        let screen = ClickCoordinates.screenPoint(x: 40, y: 50, window: window)
        XCTAssertEqual(screen.x, 440, accuracy: 0.01)
        XCTAssertEqual(screen.y, 350, accuracy: 0.01)
        let alreadyScreen = ClickCoordinates.screenPoint(x: 440, y: 350, window: window)
        XCTAssertEqual(alreadyScreen.x, 440, accuracy: 0.01)
        XCTAssertEqual(alreadyScreen.y, 350, accuracy: 0.01)
    }

    func testIslandIdleRenderKeepsOverlayVisibleUntilSamanthaStops() throws {
        let overlay = try makeOverlay()
        _ = overlay.glideTo(screenPoint: CGPoint(x: 210, y: 210), windowID: nil)
        overlay.beginAction("click")
        XCTAssertEqual(overlay.status(includeEvents: false)["visible"] as? Bool, true)
        let island = IslandController(gatewayPort: 1, hubPort: nil, startsSystem: false)
        island.setCursorOverlay(overlay)
        island.ingest(IslandSnapshot(kind: "working", title: "Click"))
        island.ingest(IslandSnapshot(kind: "idle"))
        XCTAssertEqual(
            overlay.status(includeEvents: false)["visible"] as? Bool, true,
            "island idle redraw must not hide the overlay during an agent task"
        )
        island.stopStreaming()
        XCTAssertEqual(overlay.status(includeEvents: false)["visible"] as? Bool, false)
    }

    func testBackgroundScrollDoesNotRaiseTheTargetApp() {
        XCTAssertFalse(
            MethodRouter.raisesTargetApp(for: "scroll"),
            "background scroll must not activate or raise the target"
        )
        XCTAssertTrue(MethodRouter.raisesTargetApp(for: "click"))
    }

    func testFastSpeedSnapsNearbyMoves() throws {
        let overlay = try makeOverlay()
        overlay.applySpeed("fast")
        _ = overlay.glideTo(screenPoint: CGPoint(x: 180, y: 180), windowID: nil)
        let next = overlay.glideTo(screenPoint: CGPoint(x: 190, y: 186), windowID: nil)
        XCTAssertEqual(next.wait, 0, accuracy: 0.001)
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
