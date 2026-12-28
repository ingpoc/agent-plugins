import AppKit
import XCTest
@testable import CUAService

@MainActor
final class IslandPanelStartupTests: XCTestCase {
    private func withPanel(order: @escaping (IslandPanel) -> Void,
                           body: (SamanthaMenuBarIslandPanel) -> Void) throws {
        let suite = "island.startup.\(UUID())"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = IslandSettingsStore(defaults: defaults)
        store.set(false, for: IslandSettingsSchema.hideInFullscreen)
        let pointer = SamanthaMenuBarIslandPanel.pointerLocation
        SamanthaMenuBarIslandPanel.pointerLocation = { NSPoint(x: -100_000, y: -100_000) }
        defer { SamanthaMenuBarIslandPanel.pointerLocation = pointer }
        let model = IslandModel()
        let panel = SamanthaMenuBarIslandPanel(orderFront: order)
        panel.attach(model: model)
        panel.applySettings(store)
        defer { panel.hide() }
        body(panel)
    }

    func testRefusedFirstWindowIsRecreatedOnceAndVerified() throws {
        var first: IslandPanel?
        var attempts = 0
        try withPanel(order: { window in
            attempts += 1
            if first == nil { first = window }
            if window !== first { window.orderFrontRegardless() }
        }) { panel in
            panel.show()
            let initial = panel.panelID
            XCTAssertFalse(panel.actualVisible)
            XCTAssertEqual(attempts, 1, "Do not order twice on the same startup turn")
            panel.debugEvaluateEnvironment()
            XCTAssertTrue(panel.actualVisible, "Fresh window must actually order front")
            XCTAssertNotEqual(panel.panelID, initial, "A persistently unorderable first window is retired")
            XCTAssertEqual(attempts, 3)
            let recovered = panel.panelID
            panel.debugEvaluateEnvironment()
            XCTAssertEqual(panel.panelID, recovered)
            XCTAssertEqual(attempts, 3, "Do not reorder a healthy panel")
        }
    }

    func testPersistentRefusalDoesNotRebuildOnEveryTimerTick() throws {
        var windows: [IslandPanel] = []
        try withPanel(order: { window in
            if !windows.contains(where: { $0 === window }) { windows.append(window) }
        }) { panel in
            panel.show()
            for _ in 0..<4 { panel.debugEvaluateEnvironment() }
            XCTAssertFalse(panel.actualVisible, "A denial must never be reported as visible")
            XCTAssertEqual(windows.count, 2, "Only one replacement per failed startup, not a window leak")
        }
    }

    func testRepeatedShowCallbacksDoNotPreemptTimerReadback() throws {
        var windows: [IslandPanel] = []
        try withPanel(order: { window in
            if !windows.contains(where: { $0 === window }) { windows.append(window) }
        }) { panel in
            panel.show()
            panel.show()
            panel.show()
            XCTAssertEqual(windows.count, 1, "Callbacks on the same turn are not proof of persistence")
            panel.debugEvaluateEnvironment()
            XCTAssertEqual(windows.count, 2)
        }
    }

    func testHealthyWindowRetainsIdentityAcrossHideAndShow() throws {
        try withPanel(order: { $0.orderFrontRegardless() }) { panel in
            panel.show()
            let initial = panel.panelID
            XCTAssertTrue(panel.actualVisible)
            panel.hide()
            XCTAssertFalse(panel.actualVisible)
            panel.show()
            XCTAssertTrue(panel.actualVisible)
            XCTAssertEqual(panel.panelID, initial)
        }
    }
}
