import AppKit
import ApplicationServices
import Foundation

/// OpenAI Dot runs inside ChatGPT.app (`com.openai.codex`). Dot does not write Codex
/// threads, so the island reads working/thinking/responding labels from the visible
/// window and also accepts `island-post --source dot`. Event-driven AX only: no timer.
enum IslandDotActivity {
    static let bundleID = "com.openai.codex"
    static let axRowID = "local:dot:working"

    struct WindowSample: Equatable {
        var minimized: Bool
        var labels: [String]
        var title: String = ""
    }

    /// True when a label is a run-status word, not a control like "Stop Speaking".
    static func isWorkingLabel(_ raw: String) -> Bool {
        let l = raw.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
        guard !l.isEmpty else { return false }
        if l.contains("stop speaking") { return false }
        let tokens = ["working", "thinking", "responding"]
        return tokens.contains { token in
            l == token || l.hasPrefix(token + " ") || l.hasSuffix(" " + token)
                || l.contains(" " + token + " ") || l.contains(token + "…") || l.contains(token + "...")
                || l.contains("is " + token)
        }
    }

    /// Visible (not minimized) windows only. Nil means idle / no-op.
    static func workingTitle(windows: [WindowSample]) -> String? {
        let visible = windows.filter { !$0.minimized }
        guard !visible.isEmpty else { return nil }
        for window in visible {
            if window.labels.contains(where: isWorkingLabel) {
                let title = window.title.trimmingCharacters(in: .whitespacesAndNewlines)
                return title.isEmpty ? "Dot" : title
            }
        }
        return nil
    }

    static func rows(workingTitle: String?, since: Date?, now: Date,
                     heartbeats: [IslandHub.Entry] = []) -> [IslandAgent] {
        let jobs = heartbeats.compactMap { entry -> IslandAgent? in
            guard entry.source == .dot, entry.agent.plugin == nil, entry.agent.status == "running",
                  !entry.stale, now.timeIntervalSince(entry.updated) < entry.ttl else { return nil }
            var row = entry.agent
            row.elapsed_s = max(0, now.timeIntervalSince(entry.started))
            row.last_seen_at = entry.updated.timeIntervalSince1970
            if let meta = row.local_detail, !meta.isEmpty {
                row.local_detail = meta + " · " + IslandCodexThreads.duration(Int(row.elapsed_s))
            }
            return row
        }
        // A live pushed running row is the same run the AX tree is showing.
        if !jobs.isEmpty { return jobs }
        guard let workingTitle, let since else { return [] }
        let age = max(0, Int(now.timeIntervalSince(since)))
        var row = IslandAgent(id: axRowID, name: "Dot", app: "Dot", title: workingTitle,
                              status: "running", elapsed_s: Double(age),
                              last_seen_at: since.timeIntervalSince1970)
        row.local_detail = "Dot · \(IslandCodexThreads.duration(age))"
        return [row]
    }
}

/// Watches ChatGPT.app with NSWorkspace launch/quit and one AXObserver. Idle cost is
/// zero: no timers. Minimized or missing windows publish idle. Never activates the app.
@MainActor
final class IslandDotWatcher {
    var onChange: (String?) -> Void
    private var observer: AXObserver?
    private var appElement: AXUIElement?
    private var pid: pid_t = 0
    private var readScheduled = false
    private var last: String??
    private var tokens: [NSObjectProtocol] = []

    static let notifications = [kAXTitleChangedNotification, kAXCreatedNotification,
                                kAXUIElementDestroyedNotification, "AXLiveRegionChanged",
                                "AXLiveRegionCreated", kAXWindowCreatedNotification,
                                kAXWindowMiniaturizedNotification, kAXWindowDeminiaturizedNotification]

    init(onChange: @escaping (String?) -> Void) { self.onChange = onChange }

    func start() {
        let center = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.didLaunchApplicationNotification, NSWorkspace.didTerminateApplicationNotification] {
            tokens.append(center.addObserver(forName: name, object: nil, queue: .main) { [weak self] note in
                let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
                guard app?.bundleIdentifier == IslandDotActivity.bundleID else { return }
                MainActor.assumeIsolated { self?.attachRunning() }
            })
        }
        attachRunning()
    }

    private func attachRunning() {
        let app = NSRunningApplication.runningApplications(withBundleIdentifier: IslandDotActivity.bundleID)
            .first { !$0.isTerminated }
        guard let app else { detach(); return }
        guard app.processIdentifier != pid else { return }
        detach()
        pid = app.processIdentifier
        let element = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(element, 0.5)
        AXUIElementSetAttributeValue(element, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        appElement = element
        var created: AXObserver?
        let callback: AXObserverCallback = { _, _, _, refcon in
            guard let refcon else { return }
            let watcher = Unmanaged<IslandDotWatcher>.fromOpaque(refcon).takeUnretainedValue()
            MainActor.assumeIsolated { watcher.scheduleRead() }
        }
        guard AXObserverCreate(pid, callback, &created) == .success, let created else { return }
        let refcon = Unmanaged.passUnretained(self).toOpaque()
        for n in Self.notifications { AXObserverAddNotification(created, element, n as CFString, refcon) }
        CFRunLoopAddSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(created), .defaultMode)
        observer = created
        scheduleRead()
    }

    private func detach() {
        if let observer { CFRunLoopRemoveSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), .defaultMode) }
        observer = nil; appElement = nil; pid = 0
        publish(nil)
    }

    func scheduleRead() {
        guard !readScheduled else { return }
        readScheduled = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.readScheduled = false
                self.read()
            }
        }
    }

    private func read() {
        guard let appElement else { publish(nil); return }
        var windowsRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(appElement, kAXWindowsAttribute as CFString, &windowsRef) == .success,
              let axWindows = windowsRef as? [AXUIElement], !axWindows.isEmpty else {
            publish(nil)
            return
        }
        var samples: [IslandDotActivity.WindowSample] = []
        for window in axWindows {
            var minimizedRef: CFTypeRef?
            let minimized = AXUIElementCopyAttributeValue(window, kAXMinimizedAttribute as CFString, &minimizedRef) == .success
                && (minimizedRef as? Bool) == true
            var labels: [String] = []
            IslandGrokBotWatcher.walk(window, limit: 800) { e in
                let role = IslandGrokBotWatcher.string(e, kAXRoleAttribute) ?? ""
                if ["AXTextArea", "AXTextField"].contains(role) { return }
                if let l = IslandGrokBotWatcher.label(e) { labels.append(l) }
                if role == (kAXStaticTextRole as String),
                   let v = IslandGrokBotWatcher.string(e, kAXValueAttribute), !v.isEmpty {
                    labels.append(v)
                }
            }
            let title = IslandGrokBotWatcher.string(window, kAXTitleAttribute) ?? ""
            samples.append(.init(minimized: minimized, labels: labels, title: title))
        }
        publish(IslandDotActivity.workingTitle(windows: samples))
    }

    private func publish(_ title: String?) {
        if let last, last == title { return }
        last = .some(title)
        onChange(title)
    }
}
