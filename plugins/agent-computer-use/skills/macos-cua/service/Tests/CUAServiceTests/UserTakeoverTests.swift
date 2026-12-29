import XCTest
@testable import CUAService

/// Scripted input-activity clock: tests move `now` and set event ages.
final class FakeInputActivity: InputActivitySource {
    var clock: TimeInterval = 1000
    /// Age of the newest input event, seconds.
    var age: TimeInterval = 500

    /// A gap event scheduled during a step fires at the next idle-clock read,
    /// which is the next between-step check (noteStepFinished reads only now()).
    var scheduled: ((FakeInputActivity) -> Void)?

    func scheduleGap(_ event: @escaping (FakeInputActivity) -> Void) { scheduled = event }

    func now() -> TimeInterval { clock }

    func secondsSinceLastInput() -> [TimeInterval] {
        if let event = scheduled {
            scheduled = nil
            event(self)
        }
        return [age, 900]
    }

    /// Advance time; the newest event ages with it unless something new happens.
    func advance(_ seconds: TimeInterval) {
        clock += seconds
        age += seconds
    }

    /// An input event happens now.
    func inputNow() { age = 0 }
}

final class UserTakeoverTests: XCTestCase {
    private func run(
        steps: Int, resumeFrom: Int = 0, monitor: UserTakeoverGuard,
        gapBefore: [Int: (FakeInputActivity) -> Void] = [:],
        fake: FakeInputActivity,
        ran: inout [Int]
    ) async -> Int? {
        var log: [Int] = []
        // Gap events happen after the previous step finished (after its baseline).
        let stopped = await PlanTakeover.run(stepCount: steps, resumeFrom: resumeFrom, monitor: monitor) { index in
            if let gap = gapBefore[index + 1] { fake.scheduleGap(gap) }
            log.append(index)
            fake.advance(0.4) // the step itself takes time and posts ACU events
            return true
        }
        ran = log
        return stopped
    }

    func testNoUserInputRunsAllSteps() async {
        let fake = FakeInputActivity()
        let monitor = UserTakeoverGuard(source: fake)
        var ran: [Int] = []
        let stopped = await run(steps: 4, monitor: monitor, fake: fake, ran: &ran)
        XCTAssertNil(stopped)
        XCTAssertEqual(ran, [0, 1, 2, 3])
    }

    func testUserInputBeforeStepKPausesAtK() async {
        let fake = FakeInputActivity()
        let monitor = UserTakeoverGuard(source: fake)
        var ran: [Int] = []
        // User moves the mouse in the gap before step 2.
        let stopped = await run(steps: 5, monitor: monitor,
                                gapBefore: [2: { $0.advance(0.2); $0.advance(0.1); $0.inputNow(); $0.advance(0.1) }],
                                fake: fake, ran: &ran)
        XCTAssertEqual(stopped, 2)
        XCTAssertEqual(ran, [0, 1])
        XCTAssertEqual(stopped, ran.count, "completed_steps = k")
        XCTAssertTrue(PlanTakeover.hint(stoppedStep: 2).contains("resume_from=2"))
    }

    func testUserTypingDuringGapPauses() async {
        let fake = FakeInputActivity()
        let monitor = UserTakeoverGuard(source: fake)
        var ran: [Int] = []
        let stopped = await run(steps: 3, monitor: monitor,
                                gapBefore: [1: { $0.advance(0.1); $0.inputNow(); $0.advance(0.1) }],
                                fake: fake, ran: &ran)
        XCTAssertEqual(stopped, 1)
        XCTAssertEqual(ran, [0])
    }

    func testOwnSyntheticEventsDoNotPause() async {
        let fake = FakeInputActivity()
        let monitor = UserTakeoverGuard(source: fake)
        var ran: [Int] = []
        // Worst case: ACU's pid-posted events refresh the HID idle clock. The
        // newest event is then ACU's last post, just before the step ended.
        let stopped = await run(steps: 4, monitor: monitor, fake: fake, ran: &ran)
        XCTAssertNil(stopped)
        XCTAssertEqual(ran, [0, 1, 2, 3])

        // Direct check: event stamped at the end of the previous step.
        let f2 = FakeInputActivity()
        let m2 = UserTakeoverGuard(source: f2)
        m2.noteStepFinished()
        f2.advance(0.3)
        f2.age = 0.3 // newest event == baseline
        XCTAssertFalse(m2.userInputSincePreviousStep())
        f2.age = 0.32 // newest event slightly before baseline (slack)
        XCTAssertFalse(m2.userInputSincePreviousStep())
    }

    func testOwnEventsDuringStepDoNotPauseWhenIdleClockUnaffected() async {
        // pid-posted events leave the HID clock alone: newest event stays old.
        let fake = FakeInputActivity()
        fake.age = 0 // something happened right before the plan
        let monitor = UserTakeoverGuard(source: fake)
        var ran: [Int] = []
        let stopped = await run(steps: 3, monitor: monitor, fake: fake, ran: &ran)
        XCTAssertNil(stopped)
        XCTAssertEqual(ran, [0, 1, 2])
    }

    func testSingleStepNeverPauses() async {
        let fake = FakeInputActivity()
        let monitor = UserTakeoverGuard(source: fake)
        monitor.noteStepFinished()
        fake.inputNow()
        var ran: [Int] = []
        let stopped = await run(steps: 1, monitor: monitor, fake: fake, ran: &ran)
        XCTAssertNil(stopped)
        XCTAssertEqual(ran, [0])
    }

    func testResumeContinuesFromStepK() async {
        let fake = FakeInputActivity()
        let monitor = UserTakeoverGuard(source: fake)
        var ran: [Int] = []
        let stopped = await run(steps: 5, monitor: monitor,
                                gapBefore: [2: { $0.advance(0.1); $0.inputNow(); $0.advance(0.1) }],
                                fake: fake, ran: &ran)
        XCTAssertEqual(stopped, 2)
        XCTAssertEqual(ran, [0, 1])
        // The user's input is still the newest event; resume must not re-pause
        // before its first step, but must still guard later steps.
        fake.advance(5)
        var resumed: [Int] = []
        let again = await run(steps: 5, resumeFrom: 2, monitor: monitor, fake: fake, ran: &resumed)
        XCTAssertNil(again)
        XCTAssertEqual(resumed, [2, 3, 4])

        // Resume, then the user takes over again before step 4.
        var resumed2: [Int] = []
        let third = await run(steps: 5, resumeFrom: 2, monitor: monitor,
                              gapBefore: [4: { $0.advance(0.1); $0.inputNow(); $0.advance(0.1) }], fake: fake, ran: &resumed2)
        XCTAssertEqual(third, 4)
        XCTAssertEqual(resumed2, [2, 3])
    }

    /// steps: 0 action, 1 wait (passive), 2 action. Input lands mid-wait.
    private func runWithWait(
        monitor: UserTakeoverGuard, fake: FakeInputActivity,
        inputDuringWait: Bool, ran: inout [Int]
    ) async -> Int? {
        var log: [Int] = []
        let stopped = await PlanTakeover.run(
            stepCount: 3, resumeFrom: 0, monitor: monitor, isPassive: { $0 == 1 }
        ) { index in
            log.append(index)
            if index == 1 {
                fake.advance(0.7)
                if inputDuringWait { fake.inputNow() }
                fake.advance(0.8)
            } else {
                fake.advance(0.4)
            }
            return true
        }
        ran = log
        return stopped
    }

    func testUserInputDuringWaitPausesBeforeNextStep() async {
        let fake = FakeInputActivity()
        let monitor = UserTakeoverGuard(source: fake)
        var ran: [Int] = []
        let stopped = await runWithWait(monitor: monitor, fake: fake, inputDuringWait: true, ran: &ran)
        XCTAssertEqual(stopped, 2, "input during the wait must pause before step 2")
        XCTAssertEqual(ran, [0, 1])
    }

    func testQuietWaitDoesNotPause() async {
        let fake = FakeInputActivity()
        let monitor = UserTakeoverGuard(source: fake)
        var ran: [Int] = []
        let stopped = await runWithWait(monitor: monitor, fake: fake, inputDuringWait: false, ran: &ran)
        XCTAssertNil(stopped)
        XCTAssertEqual(ran, [0, 1, 2])
    }

    /// steps: 0 wait (passive, first), 1 action. Input before the run must not
    /// count; input during the leading wait must pause before step 1.
    private func runLeadingWait(
        monitor: UserTakeoverGuard, fake: FakeInputActivity,
        inputDuringWait: Bool, ran: inout [Int]
    ) async -> Int? {
        var log: [Int] = []
        let stopped = await PlanTakeover.run(
            stepCount: 2, resumeFrom: 0, monitor: monitor, isPassive: { $0 == 0 }
        ) { index in
            log.append(index)
            if index == 0 {
                fake.advance(0.6)
                if inputDuringWait { fake.inputNow() }
                fake.advance(0.6)
            } else {
                fake.advance(0.4)
            }
            return true
        }
        ran = log
        return stopped
    }

    func testLeadingWaitIgnoresInputFromBeforeTheRun() async {
        let fake = FakeInputActivity()
        let monitor = UserTakeoverGuard(source: fake)
        monitor.noteStepFinished() // earlier plan
        fake.advance(1.0)
        fake.inputNow() // user typed between plans
        fake.advance(1.0)
        var ran: [Int] = []
        let stopped = await runLeadingWait(monitor: monitor, fake: fake, inputDuringWait: false, ran: &ran)
        XCTAssertNil(stopped)
        XCTAssertEqual(ran, [0, 1])
    }

    func testInputDuringLeadingWaitPauses() async {
        let fake = FakeInputActivity()
        let monitor = UserTakeoverGuard(source: fake)
        var ran: [Int] = []
        let stopped = await runLeadingWait(monitor: monitor, fake: fake, inputDuringWait: true, ran: &ran)
        XCTAssertEqual(stopped, 1)
        XCTAssertEqual(ran, [0])
    }

    func testHIDSourceReadsWithoutThrowing() {
        let source = HIDInputActivitySource()
        XCTAssertEqual(source.secondsSinceLastInput().count, HIDInputActivitySource.watched.count)
        XCTAssertGreaterThan(source.now(), 0)
    }
}
