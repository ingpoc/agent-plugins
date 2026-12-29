import AppKit
import Foundation
import Logging

/// Notification-driven UI settle engine.
/// Watches AXValueChanged / AXLayoutChanged / AXUIElementDestroyed
/// and returns once the UI is quiescent (no notification for `minQuiet`)
/// or `timeout` is reached.
final class SettleEngine: @unchecked Sendable {
    private let logger: Logger

    init(logger: Logger) { self.logger = logger }

    func waitForQuiescence(
        app: AXUIElement,
        pid: pid_t,
        timeout: TimeInterval = 5.0,
        minQuiet: TimeInterval = 0.3
    ) async -> SettleResult {
        let startTime = ProcessInfo.processInfo.systemUptime
        let notifications: [String] = [
            kAXValueChangedNotification,
            kAXLayoutChangedNotification,
            kAXUIElementDestroyedNotification,
            kAXFocusedUIElementChangedNotification,
            kAXWindowCreatedNotification,
        ]

        let stream = AXNotificationStream(
            element: app,
            pid: pid,
            notifications: notifications
        )

        var lastActivity = ProcessInfo.processInfo.systemUptime
        var notificationCount = 0

        // Poll loop with short intervals — AXObserver notifications
        // drive activity tracking through the stream
        while true {
            let now = ProcessInfo.processInfo.systemUptime
            if now - startTime >= timeout {
                return SettleResult(
                    settled: false,
                    reason: "timeout",
                    elapsed: now - startTime,
                    notifications: notificationCount
                )
            }

            // Drain any pending notifications
            while let _ = stream.poll() {
                lastActivity = ProcessInfo.processInfo.systemUptime
                notificationCount += 1
            }

            if now - lastActivity >= minQuiet {
                return SettleResult(
                    settled: true,
                    reason: "quiescent",
                    elapsed: now - startTime,
                    notifications: notificationCount
                )
            }

            try? await Task.sleep(nanoseconds: 50_000_000) // 50ms
        }
    }

    /// Wait until `isChanged` is true, an AX notification arrives, or timeout.
    /// Fallback poll interval is capped at 50 ms. Returns as soon as the
    /// expected change is observed.
    func waitForChange(
        app: AXUIElement,
        pid: pid_t,
        timeout: TimeInterval,
        pollInterval: TimeInterval = 0.05,
        isChanged: () -> Bool
    ) async -> (changed: Bool, notifications: Int, elapsed: TimeInterval) {
        let startTime = ProcessInfo.processInfo.systemUptime
        let interval = min(max(pollInterval, 0.01), 0.05)
        let notifications: [String] = [
            kAXValueChangedNotification,
            kAXLayoutChangedNotification,
            kAXUIElementDestroyedNotification,
            kAXFocusedUIElementChangedNotification,
            kAXWindowCreatedNotification,
        ]
        let stream = AXNotificationStream(
            element: app,
            pid: pid,
            notifications: notifications
        )
        var notificationCount = 0
        while true {
            let now = ProcessInfo.processInfo.systemUptime
            while stream.poll() != nil {
                notificationCount += 1
            }
            if isChanged() {
                return (true, notificationCount, now - startTime)
            }
            if now - startTime >= timeout {
                return (false, notificationCount, now - startTime)
            }
            try? await Task.sleep(nanoseconds: UInt64(interval * 1_000_000_000))
        }
    }
}

enum ActionSpeed: String {
    case deliberate, balanced, fast

    static func parse(_ raw: String?) -> ActionSpeed {
        ActionSpeed(rawValue: (raw ?? "balanced").lowercased()) ?? .balanced
    }

    /// Balanced keeps the previous 0.6 s / 0.08 s click settle.
    var settleTimeout: TimeInterval {
        switch self {
        case .deliberate: return 0.8
        case .balanced: return 0.6
        case .fast: return 0.25
        }
    }

    var settleMinQuiet: TimeInterval {
        switch self {
        case .deliberate: return 0.12
        case .balanced: return 0.08
        case .fast: return 0.04
        }
    }
}

struct SettleResult: Sendable {
    let settled: Bool
    let reason: String
    let elapsed: TimeInterval
    let notifications: Int

    var dict: [String: Any] {
        [
            "settled": settled,
            "reason": reason,
            "elapsed_ms": Int(elapsed * 1000),
            "notifications": notifications,
        ]
    }
}

/// Wraps AXObserver to deliver notifications as a pollable stream.
private final class AXNotificationStream: @unchecked Sendable {
    private var observer: AXObserver?
    private var pending: [String] = []
    private let lock = NSLock()

    init(element: AXUIElement, pid: pid_t, notifications: [String]) {
        var obs: AXObserver?
        let selfPtr = Unmanaged.passUnretained(self).toOpaque()
        let callback: AXObserverCallback = { _, _, notification, refcon in
            guard let refcon else { return }
            let stream = Unmanaged<AXNotificationStream>.fromOpaque(refcon)
                .takeUnretainedValue()
            let name = notification as String
            stream.lock.lock()
            stream.pending.append(name)
            stream.lock.unlock()
        }

        AXObserverCreate(pid, callback, &obs)
        if let obs {
            for name in notifications {
                AXObserverAddNotification(obs, element, name as CFString, selfPtr)
            }
            CFRunLoopAddSource(
                CFRunLoopGetMain(),
                AXObserverGetRunLoopSource(obs),
                .defaultMode
            )
            self.observer = obs
        }
    }

    deinit {
        if let observer {
            CFRunLoopRemoveSource(
                CFRunLoopGetMain(),
                AXObserverGetRunLoopSource(observer),
                .defaultMode
            )
        }
    }

    func poll() -> String? {
        lock.lock()
        defer { lock.unlock() }
        return pending.isEmpty ? nil : pending.removeFirst()
    }
}
