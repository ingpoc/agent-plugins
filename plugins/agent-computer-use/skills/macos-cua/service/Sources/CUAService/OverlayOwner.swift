import Darwin
import Foundation

/// One agent pointer per user session. A staged CUAService (`--socket-path`
/// other than the default) and the installed service used to draw separate
/// overlays. Drawing now requires this exclusive flock. The default service
/// wins: a staged owner drops the lock once the default socket lock is held.
final class OverlayOwner {
    static let defaultSocket = NSString(string: "~/.cache/macos-cua/cua-service.sock").expandingTildeInPath

    let lockPath: String
    let socketPath: String
    let pid: pid_t
    private(set) var owns = false
    private(set) var suppressedOwnerPID: pid_t?
    private var fd: Int32 = -1
    private var timer: Timer?
    var onLost: (() -> Void)?
    private let log: (String) -> Void
    private let defaultIsRunning: () -> Bool

    var isDefault: Bool { socketPath == Self.defaultSocket }

    init(
        socketPath: String,
        lockPath: String = OverlayOwner.defaultLockPath(),
        pid: pid_t = ProcessInfo.processInfo.processIdentifier,
        log: @escaping (String) -> Void = { message in
            FileHandle.standardError.write(Data((message + "\n").utf8))
        },
        defaultIsRunning: @escaping () -> Bool = { CUAServiceStatus.serviceIsRunning() }
    ) {
        self.socketPath = socketPath
        self.lockPath = lockPath
        self.pid = pid
        self.log = log
        self.defaultIsRunning = defaultIsRunning
    }

    static func defaultLockPath(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> String {
        home.appendingPathComponent("Library/Caches/macos-cua/overlay.lock").path
    }

    /// True when this process may draw. Re-checks on every call so a staged
    /// owner hides after the default service starts.
    @discardableResult
    func refresh() -> Bool {
        if !isDefault && defaultIsRunning() {
            if owns { release() }
            noteSuppressed(ownerPID: readOwner()?.pid)
            return false
        }
        if owns {
            if !isDefault && defaultIsRunning() {
                release()
                noteSuppressed(ownerPID: readOwner()?.pid)
                return false
            }
            return true
        }
        return acquire()
    }

    func startWatching() {
        guard timer == nil else { return }
        let timer = Timer(timeInterval: 0.5, repeats: true) { [weak self] _ in
            guard let self else { return }
            let held = self.owns
            if !self.refresh(), held { self.onLost?() }
        }
        RunLoop.main.add(timer, forMode: .common)
        self.timer = timer
    }

    func release() {
        timer?.invalidate()
        timer = nil
        guard fd >= 0 else {
            owns = false
            return
        }
        _ = flock(fd, LOCK_UN)
        Darwin.close(fd)
        fd = -1
        owns = false
    }

    deinit { release() }

    private func acquire() -> Bool {
        try? FileManager.default.createDirectory(
            at: URL(fileURLWithPath: lockPath).deletingLastPathComponent(),
            withIntermediateDirectories: true
        )
        let opened = Darwin.open(lockPath, O_CREAT | O_RDWR, S_IRUSR | S_IWUSR)
        guard opened >= 0 else { return false }
        if flock(opened, LOCK_EX | LOCK_NB) != 0 {
            Darwin.close(opened)
            let owner = readOwner()
            if let owner, !Self.pidIsAlive(owner.pid) {
                // Holder died without unlocking. The kernel drops flock with
                // the process; one retry claims the stale file.
                return acquireAfterStale()
            }
            noteSuppressed(ownerPID: owner?.pid)
            return false
        }
        fd = opened
        owns = true
        suppressedOwnerPID = nil
        writeOwner()
        return true
    }

    private func acquireAfterStale() -> Bool {
        let opened = Darwin.open(lockPath, O_CREAT | O_RDWR, S_IRUSR | S_IWUSR)
        guard opened >= 0 else { return false }
        if flock(opened, LOCK_EX | LOCK_NB) != 0 {
            Darwin.close(opened)
            noteSuppressed(ownerPID: readOwner()?.pid)
            return false
        }
        fd = opened
        owns = true
        suppressedOwnerPID = nil
        writeOwner()
        return true
    }

    private func writeOwner() {
        let body = "\(pid)\n\(socketPath)\n"
        _ = ftruncate(fd, 0)
        _ = lseek(fd, 0, SEEK_SET)
        body.withCString { ptr in
            _ = Darwin.write(fd, ptr, strlen(ptr))
        }
    }

    private func readOwner() -> (pid: pid_t, socket: String)? {
        guard let text = try? String(contentsOfFile: lockPath, encoding: .utf8) else { return nil }
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false)
        guard let first = lines.first, let pid = pid_t(first) else { return nil }
        let socket = lines.count > 1 ? String(lines[1]) : ""
        return (pid, socket)
    }

    private func noteSuppressed(ownerPID: pid_t?) {
        let pidText = ownerPID.map(String.init) ?? "unknown"
        if suppressedOwnerPID != ownerPID {
            log("overlay_suppressed owner_pid=\(pidText)")
        }
        suppressedOwnerPID = ownerPID
    }

    static func pidIsAlive(_ pid: pid_t) -> Bool {
        if pid <= 0 { return false }
        return kill(pid, 0) == 0 || errno == EPERM
    }
}
