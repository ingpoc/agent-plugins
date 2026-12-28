import AppKit
import SwiftUI
import XCTest
@testable import CUAService

final class IslandDotActivityTests: XCTestCase {
    func testWorkingThinkingRespondingLabelsCount() {
        XCTAssertTrue(IslandDotActivity.isWorkingLabel("Working"))
        XCTAssertTrue(IslandDotActivity.isWorkingLabel("Thinking…"))
        XCTAssertTrue(IslandDotActivity.isWorkingLabel("Dot is responding"))
        XCTAssertTrue(IslandDotActivity.isWorkingLabel("Header working"))
        XCTAssertFalse(IslandDotActivity.isWorkingLabel("Stop Speaking"))
        XCTAssertFalse(IslandDotActivity.isWorkingLabel("Dot"))
        XCTAssertFalse(IslandDotActivity.isWorkingLabel("New Chat"))
    }

    func testVisibleWorkingWindowYieldsTitleAndIdleOtherwise() {
        XCTAssertEqual(
            IslandDotActivity.workingTitle(windows: [
                .init(minimized: false, labels: ["Dot", "Thinking"], title: "Dot")
            ]),
            "Dot")
        XCTAssertNil(IslandDotActivity.workingTitle(windows: [
            .init(minimized: true, labels: ["Working"], title: "Dot")
        ]), "minimized window is a no-op")
        XCTAssertNil(IslandDotActivity.workingTitle(windows: []), "no window is a no-op")
        XCTAssertNil(IslandDotActivity.workingTitle(windows: [
            .init(minimized: false, labels: ["Dot", "New Chat"], title: "Dot")
        ]), "working gone clears")
    }

    func testAXRowShowsDotMetaAndClears() {
        let now = Date()
        let rows = IslandDotActivity.rows(workingTitle: "Dot", since: now.addingTimeInterval(-125), now: now)
        XCTAssertEqual(rows.count, 1)
        XCTAssertEqual(rows[0].id, IslandDotActivity.axRowID)
        XCTAssertEqual(rows[0].name, "Dot")
        XCTAssertEqual(rows[0].app, "Dot")
        XCTAssertEqual(rows[0].status, "running")
        XCTAssertEqual(rows[0].local_detail, "Dot · 2m")
        XCTAssertTrue(IslandDotActivity.rows(workingTitle: nil, since: nil, now: now).isEmpty)
    }

    func testParseAndMatchStayOffCodex() {
        XCTAssertEqual(AgentSource.parse("dot"), .dot)
        XCTAssertEqual(AgentSource.parse("openai-dot"), .dot)
        XCTAssertEqual(AgentSource.match("Dot"), .dot)
        XCTAssertEqual(AgentSource.match("Codex"), .codex)
        XCTAssertNil(AgentSource.match("ChatGPT"))
        XCTAssertFalse(AgentSource.dot.canDecide)
        XCTAssertEqual(AgentSource.dot.defaultApp, "Dot")
        XCTAssertTrue(IslandSettingsSchema.tableSources.contains(.dot))
    }

    @MainActor
    func testHubAXWorkingThenClearAndDedupeWithPushedRow() throws {
        let suite = "cua.island.dot.test.\(UUID().uuidString)"
        let defaults: UserDefaults = TestDefaults.make(suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = IslandSettingsStore(defaults: defaults, tokens: MemoryTokenStore())
        try store.rotateToken(.dot)
        store.set(true, for: AgentSource.dot.keyPrefix + "enabled")
        let hub = IslandHub(store: store)
        let start = Date()

        hub.updateDotWorking("Dot", now: start)
        var rows = hub.compose(now: start.addingTimeInterval(60)).agents.filter { $0.app == "Dot" }
        XCTAssertEqual(rows.map(\.id), [IslandDotActivity.axRowID])
        XCTAssertEqual(rows.first?.local_detail, "Dot · 1m")

        let body: [String: Any] = ["source": "dot", "id": "run-1", "kind": "working", "title": "Ship notes"]
        var request = IslandHub.Request(method: "POST", path: "/api/island/publish",
                                        body: try JSONSerialization.data(withJSONObject: body))
        request.peerVerified = true
        XCTAssertEqual(hub.handle(request, port: 0, now: start.addingTimeInterval(70)).status, 200)
        rows = hub.compose(now: start.addingTimeInterval(70)).agents.filter { $0.app == "Dot" }
        XCTAssertEqual(rows.map(\.id), ["dot:run-1"], "pushed running row replaces the AX row")
        XCTAssertEqual(rows.first?.title, "Ship notes")

        hub.updateDotWorking(nil, now: start.addingTimeInterval(80))
        rows = hub.compose(now: start.addingTimeInterval(80)).agents.filter { $0.app == "Dot" }
        XCTAssertEqual(rows.map(\.id), ["dot:run-1"], "push path still shows when AX is idle")

        var clear = IslandHub.Request(method: "POST", path: "/api/island/publish",
                                      body: try JSONSerialization.data(withJSONObject: ["source": "dot", "id": "run-1", "kind": "clear"]))
        clear.peerVerified = true
        XCTAssertEqual(hub.handle(clear, port: 0, now: start.addingTimeInterval(90)).status, 200)
        XCTAssertTrue(hub.compose(now: start.addingTimeInterval(90)).agents.filter { $0.app == "Dot" }.isEmpty)
    }

    @MainActor
    func testHubStartAndDoneKinds() throws {
        let suite = "cua.island.dot.kinds.\(UUID().uuidString)"
        let defaults: UserDefaults = TestDefaults.make(suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = IslandSettingsStore(defaults: defaults, tokens: MemoryTokenStore())
        try store.rotateToken(.dot)
        let hub = IslandHub(store: store)
        let now = Date()
        func post(_ kind: String) {
            var request = IslandHub.Request(method: "POST", path: "/api/island/publish",
                                            body: try! JSONSerialization.data(withJSONObject: [
                                                "source": "dot", "id": "k1", "kind": kind, "title": "Dot run"
                                            ]))
            request.peerVerified = true
            XCTAssertEqual(hub.handle(request, port: 0, now: now).status, 200)
        }
        post("start")
        XCTAssertEqual(hub.compose(now: now).agents.first { $0.id == "dot:k1" }?.status, "running")
        post("done")
        XCTAssertEqual(hub.compose(now: now).agents.first { $0.id == "dot:k1" }?.status, "done")
        post("error")
        XCTAssertEqual(hub.compose(now: now).agents.first { $0.id == "dot:k1" }?.status, "error")
    }

    /// Offscreen island card with a Dot row, light and dark. Skipped unless CUA_ISLAND_RENDER_DIR is set.
    @MainActor
    func testRenderDotIslandLightAndDark() async throws {
        guard let dir = ProcessInfo.processInfo.environment["CUA_ISLAND_RENDER_DIR"] else {
            throw XCTSkip("set CUA_ISLAND_RENDER_DIR to render")
        }
        try FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
        let model = IslandModel()
        model.idleActivity = "agents"
        model.apply(IslandSnapshot(kind: "idle", agents: [
            IslandAgent(id: "local:dot:working", name: "Dot", app: "Dot", title: "Dot", status: "running", elapsed_s: 42)
        ]))
        model.toggleCard()
        try await Task.sleep(nanoseconds: 800_000_000)
        for (tag, bg, scheme) in [("light", Color(red: 0.86, green: 0.89, blue: 0.94), ColorScheme.light),
                                  ("dark", Color(white: 0.12), ColorScheme.dark)] {
            let view = SamanthaIslandBar(model: model).environment(\.colorScheme, scheme).background(bg)
            guard let image = IslandP7RenderTests.hostedImage(view) else { return XCTFail("render \(tag)") }
            try NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:])?
                .write(to: URL(fileURLWithPath: dir).appendingPathComponent("agents-dot-\(tag).png"))
        }
        let mark = DotMark(size: 36)
        for (tag, scheme) in [("light", ColorScheme.light), ("dark", ColorScheme.dark)] {
            let r = ImageRenderer(content: mark.environment(\.colorScheme, scheme).padding(8)
                .background(scheme == .dark ? Color.black : Color.white))
            r.scale = 2
            guard let image = r.cgImage else { return XCTFail("mark \(tag)") }
            try NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:])?
                .write(to: URL(fileURLWithPath: dir).appendingPathComponent("dot-mark-\(tag).png"))
        }
    }
}
