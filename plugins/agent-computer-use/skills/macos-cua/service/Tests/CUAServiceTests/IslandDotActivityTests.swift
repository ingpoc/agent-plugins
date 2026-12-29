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

    /// Rendered Dot badge is an 8-lobe cloud with two eyes, not a ring around a disc.
    @MainActor
    func testDotMarkIsEightLobeCloudWithTwoEyes() throws {
        for (scheme, ink, bg) in [
            (ColorScheme.dark, Color.white, Color.black),
            (ColorScheme.light, Color.black, Color.white),
        ] {
            let size: CGFloat = 72
            let pad: CGFloat = 8
            let view = DotMark(size: size, ink: ink)
                .environment(\.colorScheme, scheme)
                .padding(pad)
                .background(bg)
            let renderer = ImageRenderer(content: view)
            renderer.scale = 2
            let image = try XCTUnwrap(renderer.cgImage, "DotMark render \(scheme)")
            let stats = try Self.dotMarkStats(image)
            XCTAssertEqual(stats.lobes, 8, "\(scheme): expected 8 cloud lobes, got \(stats.lobes)")
            XCTAssertEqual(stats.eyes, 2, "\(scheme): expected two eyes, got \(stats.eyes)")
            XCTAssertGreaterThan(stats.fillRatio, 0.55, "\(scheme): cloud body should fill the badge, not a thin ring")
            XCTAssertLessThan(stats.radiusCV, 0.12, "\(scheme): outline should stay almost round")
            XCTAssertGreaterThanOrEqual(stats.minRadius / max(stats.maxRadius, 0.001), 0.85,
                                        "\(scheme): notches must stay shallow, min/max radius \(stats.minRadius)/\(stats.maxRadius)")
            XCTAssertGreaterThan(stats.minEyePixels, 12, "\(scheme): eyes must read as ovals, not specks (\(stats.minEyePixels) px)")
        }
        // Island badge size: two eyes must still be distinct holes, not specks.
        let badge = ImageRenderer(content: DotMark(size: 16, ink: .white).padding(4).background(Color.black))
        badge.scale = 2
        let badgeImage = try XCTUnwrap(badge.cgImage, "badge DotMark")
        let badgeStats = try Self.dotMarkStats(badgeImage)
        XCTAssertEqual(badgeStats.eyes, 2, "badge: expected two distinct eyes, got \(badgeStats.eyes)")
        XCTAssertGreaterThanOrEqual(badgeStats.minEyePixels, 4, "badge: eyes collapsed to specks (\(badgeStats.minEyePixels) px)")
        XCTAssertGreaterThanOrEqual(badgeStats.minRadius / max(badgeStats.maxRadius, 0.001), 0.85,
                                    "badge: notches must stay shallow")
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

    private struct DotMarkStats {
        var lobes: Int
        var eyes: Int
        var fillRatio: Double
        var radiusCV: Double
        var minRadius: Double
        var maxRadius: Double
        var minEyePixels: Int
    }

    /// Pixel stats from a rendered DotMark: lobe peaks on the outer ink edge, enclosed eye holes, fill.
    private static func dotMarkStats(_ image: CGImage) throws -> DotMarkStats {
        let w = image.width, h = image.height
        let rep = NSBitmapImageRep(cgImage: image)
        func ink(_ x: Int, _ y: Int) -> Bool {
            guard x >= 0, y >= 0, x < w, y < h, let c = rep.colorAt(x: x, y: y) else { return false }
            let lum = 0.2126 * c.redComponent + 0.7152 * c.greenComponent + 0.0722 * c.blueComponent
            // Ink is the high-contrast glyph; background is the padded field around it.
            let corner = rep.colorAt(x: 1, y: 1)
            let bg = corner.map { 0.2126 * $0.redComponent + 0.7152 * $0.greenComponent + 0.0722 * $0.blueComponent } ?? 0
            return abs(lum - bg) > 0.35 && c.alphaComponent > 0.5
        }

        var minX = w, minY = h, maxX = 0, maxY = 0, inkCount = 0
        for y in 0..<h {
            for x in 0..<w where ink(x, y) {
                inkCount += 1
                minX = min(minX, x); minY = min(minY, y)
                maxX = max(maxX, x); maxY = max(maxY, y)
            }
        }
        guard inkCount > 20, maxX > minX, maxY > minY else {
            XCTFail("DotMark render had no ink")
            return DotMarkStats(lobes: 0, eyes: 0, fillRatio: 0, radiusCV: 1, minRadius: 0, maxRadius: 1, minEyePixels: 0)
        }
        let cx = Double(minX + maxX) / 2
        let cy = Double(minY + maxY) / 2
        let box = Double((maxX - minX + 1) * (maxY - minY + 1))
        let fillRatio = Double(inkCount) / box

        let angles = 360
        var radii = [Double](repeating: 0, count: angles)
        let maxProbe = hypot(Double(w), Double(h))
        for i in 0..<angles {
            let t = Double(i) / Double(angles) * 2 * Double.pi
            var last = 0.0
            var r = 0.0
            while r < maxProbe {
                let x = Int((cx + r * cos(t)).rounded())
                let y = Int((cy + r * sin(t)).rounded())
                if ink(x, y) { last = r }
                r += 0.5
            }
            radii[i] = last
        }
        let mean = radii.reduce(0, +) / Double(angles)
        let variance = radii.reduce(0) { $0 + ($1 - mean) * ($1 - mean) } / Double(angles)
        let radiusCV = mean > 0 ? sqrt(variance) / mean : 1

        var smooth = radii
        for i in 0..<angles {
            var s = 0.0
            for k in -4...4 { s += radii[(i + k + angles) % angles] }
            smooth[i] = s / 9
        }
        let minRadius = radii.min() ?? 0
        let maxRadius = radii.max() ?? 1
        var lobes = 0
        for i in 0..<angles {
            let prev = smooth[(i - 1 + angles) % angles]
            let next = smooth[(i + 1) % angles]
            if smooth[i] > prev && smooth[i] >= next && smooth[i] > mean {
                lobes += 1
            }
        }

        // Eyes: background-coloured holes fully enclosed by ink, above the vertical midpoint.
        var seen = [Bool](repeating: false, count: w * h)
        var eyes = 0
        var minEyePixels = Int.max
        let midY = Int(cy.rounded())
        for y in minY...maxY {
            for x in minX...maxX {
                let idx = y * w + x
                if seen[idx] || ink(x, y) { continue }
                var stack = [(x, y)]
                seen[idx] = true
                var count = 0
                var touchesBorder = false
                var sumY = 0
                while let (sx, sy) = stack.popLast() {
                    count += 1
                    sumY += sy
                    if sx <= minX || sy <= minY || sx >= maxX || sy >= maxY { touchesBorder = true }
                    for (nx, ny) in [(sx + 1, sy), (sx - 1, sy), (sx, sy + 1), (sx, sy - 1)] {
                        guard nx >= minX, ny >= minY, nx <= maxX, ny <= maxY else { continue }
                        let nidx = ny * w + nx
                        if seen[nidx] || ink(nx, ny) { continue }
                        seen[nidx] = true
                        stack.append((nx, ny))
                    }
                }
                let holeCY = Double(sumY) / Double(max(count, 1))
                if !touchesBorder && count >= 4 && count < inkCount / 8 && holeCY < Double(midY) + 4 {
                    eyes += 1
                    minEyePixels = min(minEyePixels, count)
                }
            }
        }

        return DotMarkStats(lobes: lobes, eyes: eyes, fillRatio: fillRatio, radiusCV: radiusCV,
                            minRadius: minRadius, maxRadius: maxRadius,
                            minEyePixels: eyes == 0 ? 0 : minEyePixels)
    }
}
