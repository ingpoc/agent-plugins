import AppKit
import Darwin
import XCTest
@testable import CUAService

/// Two CUAService processes used to draw two agent pointers. Only the overlay
/// owner may show a panel; the default service outranks a staged socket.
@MainActor
final class OverlayOwnershipTests: XCTestCase {
    private var lockDir: URL!

    override func setUp() {
        super.setUp()
        lockDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("acu-overlay-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: lockDir, withIntermediateDirectories: true)
    }

    override func tearDown() {
        try? FileManager.default.removeItem(at: lockDir)
        super.tearDown()
    }

    private var lockPath: String { lockDir.appendingPathComponent("overlay.lock").path }

    func testTwoServicesShowOnlyOneOverlay() throws {
        let first = CursorOverlay(socketPath: OverlayOwner.defaultSocket, overlayLockPath: lockPath)
        let secondLock = lockPath
        // A second process cannot share this address space's flock, so the
        // second owner is a separate OverlayOwner that opens the same file
        // after the first overlay holds it. flock is per open file description
        // only across processes; within one process a second fd can lock.
        // Drive the observable rule through two owners in child processes.
        first.releaseOverlayOwnership()

        let holder = try holdLock(pidFile: lockDir.appendingPathComponent("holder.pid"))
        defer { kill(holder, SIGTERM) }
        var held = false
        for _ in 0..<50 {
            if let text = try? String(contentsOfFile: lockPath, encoding: .utf8), text.contains("holder.sock") {
                held = true
                break
            }
            Thread.sleep(forTimeInterval: 0.05)
        }
        XCTAssertTrue(held, "holder process must own the overlay lock")

        // Default socket: a staged socket is suppressed whenever the installed
        // service runs, which would hide whether the lock itself decides.
        let overlay = CursorOverlay(socketPath: OverlayOwner.defaultSocket, overlayLockPath: secondLock)
        overlay.glideTo(screenPoint: CGPoint(x: 40, y: 40), windowID: nil)
        XCTAssertFalse(overlay.status(includeEvents: false)["visible"] as? Bool ?? true,
                       "a second live owner must not draw an overlay")
        overlay.releaseOverlayOwnership()
        kill(holder, SIGTERM)
        Thread.sleep(forTimeInterval: 0.2)
        let owner = CursorOverlay(socketPath: OverlayOwner.defaultSocket, overlayLockPath: lockPath)
        owner.glideTo(screenPoint: CGPoint(x: 40, y: 40), windowID: nil)
        XCTAssertTrue(owner.status(includeEvents: false)["visible"] as? Bool ?? false,
                      "the overlay owner must still be able to draw")
        owner.releaseOverlayOwnership()
    }

    func testStagedServiceYieldsToTheDefaultService() {
        var defaultRunning = false
        let staged = OverlayOwner(
            socketPath: "/tmp/staged-cua.sock",
            lockPath: lockPath,
            defaultIsRunning: { defaultRunning }
        )
        XCTAssertTrue(staged.refresh(), "staged may own the overlay while the default service is down")
        var losses = 0
        staged.onLost = { losses += 1 }
        defaultRunning = true
        XCTAssertFalse(staged.refresh(), "staged must drop ownership once the default service is running")
        XCTAssertFalse(staged.owns)
        XCTAssertEqual(losses, 1, "direct refresh hides the previous overlay")

        let installed = OverlayOwner(
            socketPath: OverlayOwner.defaultSocket,
            lockPath: lockPath,
            defaultIsRunning: { true }
        )
        XCTAssertTrue(installed.refresh(), "the default service takes the overlay lock")
        XCTAssertFalse(staged.refresh(), "staged never takes ownership while the default service runs")
        XCTAssertEqual(losses, 1, "no duplicate ownership-loss callbacks")
        installed.release()
        staged.release()
    }

    func testStaleLockIsRecoveredWhenTheOwnerPidIsDead() throws {
        let dead: pid_t = 999_999
        XCTAssertFalse(OverlayOwner.pidIsAlive(dead))
        try "\(dead)\n/tmp/dead.sock\n".write(toFile: lockPath, atomically: true, encoding: .utf8)
        let owner = OverlayOwner(socketPath: OverlayOwner.defaultSocket, lockPath: lockPath)
        XCTAssertTrue(owner.refresh(), "a lock whose pid is dead must be recoverable")
        let text = try String(contentsOfFile: lockPath, encoding: .utf8)
        XCTAssertTrue(text.hasPrefix("\(owner.pid)\n"), text)
        owner.release()
    }

    private func holdLock(pidFile: URL) throws -> pid_t {
        let script = lockDir.appendingPathComponent("hold.py")
        try """
        import fcntl, os, sys, time
        path = sys.argv[1]
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\\n/tmp/holder.sock\\n".encode())
        open(sys.argv[2], "w").write(str(os.getpid()))
        time.sleep(30)
        """.write(to: script, atomically: true, encoding: .utf8)
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = [script.path, lockPath, pidFile.path]
        try proc.run()
        return proc.processIdentifier
    }
}
