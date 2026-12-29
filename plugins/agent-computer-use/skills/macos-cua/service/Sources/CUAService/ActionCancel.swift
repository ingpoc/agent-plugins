import Foundation

/// Out-of-band cancel for an in-flight act or plan.
///
/// `beginTask` starts a new epoch so a later request is not blocked by an
/// earlier cancel. `cancel` marks the current epoch. Checks at step
/// boundaries, before a press, during a glide wait, between typing chunks
/// and during waits read `isCancelled`.
final class ActionCancel: @unchecked Sendable {
    static let shared = ActionCancel()
    static let errorType = "cancelled"

    private let lock = NSLock()
    private var epoch = 0
    private var cancelledEpoch: Int?

    func beginTask() {
        lock.lock()
        epoch += 1
        lock.unlock()
    }

    func cancel() {
        lock.lock()
        cancelledEpoch = epoch
        lock.unlock()
    }

    var isCancelled: Bool {
        lock.lock()
        defer { lock.unlock() }
        return cancelledEpoch == epoch
    }

    func snapshot() -> [String: Any] {
        lock.lock()
        defer { lock.unlock() }
        return [
            "ok": true,
            "cancelled": cancelledEpoch == epoch,
            "epoch": epoch,
        ]
    }

    static func payload(completedSteps: Int, results: [[String: Any]]) -> [String: Any] {
        [
            "ok": false,
            "cancelled": true,
            "error_type": errorType,
            "error": "cancelled: stopped at a safe boundary",
            "completed_steps": completedSteps,
            "stopped_step": completedSteps,
            "results": results,
            "dispatched": completedSteps > 0 || results.contains { $0["dispatched"] as? Bool == true },
            "hint": "The current act or plan was cancelled. Do not continue automatically. Report what already ran.",
        ]
    }
}
