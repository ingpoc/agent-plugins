import CoreGraphics
import Foundation

/// Seconds-since-last-input probe. Injectable so plan tests need no live UI.
protocol InputActivitySource: AnyObject {
    /// Monotonic seconds (system uptime).
    func now() -> TimeInterval
    /// Age in seconds of the most recent event of each watched input type.
    func secondsSinceLastInput() -> [TimeInterval]
}

/// Reads `CGEventSourceSecondsSinceLastEventType(.hidSystemState, …)`.
/// No event tap, so no Input Monitoring or Accessibility prompt.
final class HIDInputActivitySource: InputActivitySource {
    static let watched: [CGEventType] = [
        .keyDown, .flagsChanged,
        .leftMouseDown, .rightMouseDown, .otherMouseDown,
        .mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged,
        .scrollWheel,
    ]

    func now() -> TimeInterval { ProcessInfo.processInfo.systemUptime }

    func secondsSinceLastInput() -> [TimeInterval] {
        Self.watched.map { CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: $0) }
    }
}

/// Detects real user input between steps of a multi-step plan.
///
/// Baseline = end of the previous step. Input is "new since the previous step"
/// when its age is younger than the time elapsed since that baseline. ACU's own
/// events are posted during a step, before the baseline, so they are older than
/// the elapsed gap and never count — whether or not pid-posted events refresh
/// the HID idle clock.
final class UserTakeoverGuard: @unchecked Sendable {
    /// Timing slack between the uptime clock and the idle clock.
    static let slack: TimeInterval = 0.05

    let source: InputActivitySource
    private(set) var baseline: TimeInterval?

    init(source: InputActivitySource = HIDInputActivitySource()) {
        self.source = source
    }

    func noteStepFinished() { baseline = source.now() }

    func userInputSincePreviousStep() -> Bool {
        guard let baseline else { return false }
        // Read the event ages first, then the clock: an event landing between
        // the two reads then looks older, never newer (no false pause).
        let ages = source.secondsSinceLastInput()
        let elapsed = source.now() - baseline
        guard elapsed > Self.slack else { return false }
        return ages.contains { age in
            age.isFinite && age >= 0 && age + Self.slack < elapsed
        }
    }
}

enum PlanTakeover {
    static let errorType = "user_takeover"

    static func hint(stoppedStep: Int) -> String {
        "User mouse or keyboard input since the previous step; paused before step \(stoppedStep) (0-based). "
            + "Do not continue automatically. When the user is done, re-send the same steps with resume_from=\(stoppedStep)."
    }

    /// Runs step indexes in order. Checks for user input before every step
    /// after the first executed one (`resumeFrom`), never before it.
    /// A passive step (`isPassive`, e.g. `wait`) posts no input of its own, so it
    /// does not move the baseline: input during a wait is still "since the
    /// previous step" at the next check. A passive first executed step sets the
    /// baseline at its start, so input from before this run never counts.
    /// Returns the index of the step that did not run because of a takeover, or nil.
    static func run(
        stepCount: Int,
        resumeFrom: Int,
        monitor: UserTakeoverGuard,
        isPassive: (Int) -> Bool = { _ in false },
        isCancelled: () -> Bool = { false },
        execute: (Int) async throws -> Bool
    ) async rethrows -> Int? {
        for index in 0..<stepCount {
            if index < resumeFrom { continue }
            if isCancelled() {
                return index
            }
            if index > resumeFrom && monitor.userInputSincePreviousStep() {
                return index
            }
            let passive = isPassive(index)
            if passive && index == resumeFrom {
                monitor.noteStepFinished()
            }
            let keepGoing = try await execute(index)
            if !passive {
                monitor.noteStepFinished()
            }
            if !keepGoing { return nil }
        }
        return nil
    }
}
