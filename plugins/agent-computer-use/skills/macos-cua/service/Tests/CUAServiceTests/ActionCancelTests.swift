import XCTest
@testable import CUAService

final class ActionCancelTests: XCTestCase {
    func testCancelStopsLaterPlanSteps() async {
        let token = ActionCancel()
        token.beginTask()
        var ran: [Int] = []
        var cancelledAt: Int?
        for index in 0..<4 {
            if token.isCancelled {
                cancelledAt = index
                break
            }
            ran.append(index)
            if index == 0 { token.cancel() }
        }
        XCTAssertEqual(ran, [0], "no further steps dispatched after cancel")
        XCTAssertEqual(cancelledAt, 1)
        let payload = ActionCancel.payload(completedSteps: ran.count, results: [["ok": true]])
        XCTAssertEqual(payload["error_type"] as? String, "cancelled")
        XCTAssertEqual(payload["completed_steps"] as? Int, 1)
        XCTAssertEqual(payload["cancelled"] as? Bool, true)
    }

    func testBeginTaskClearsAPreviousCancel() {
        let token = ActionCancel()
        token.beginTask()
        token.cancel()
        XCTAssertTrue(token.isCancelled)
        token.beginTask()
        XCTAssertFalse(token.isCancelled, "a new task must run after the previous cancel")
    }

    func testCancelDuringGlideWindowSkipsPress() {
        let token = ActionCancel()
        token.beginTask()
        var pressed = false
        // Glide in flight: cancel arrives before the press boundary.
        token.cancel()
        if !token.isCancelled {
            pressed = true
        }
        XCTAssertFalse(pressed)
        XCTAssertTrue(token.isCancelled)
    }
}
