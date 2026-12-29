import AppKit
import CoreVideo
import Foundation
import QuartzCore

/// In-process cursor overlay — no IPC, no file polling.
/// Animates on the main thread via Core Animation.
@MainActor
final class CursorOverlay: @unchecked Sendable {
    private var panel: NSPanel!
    private var overlayView: CUACursorView!
    private var animationTimer: Timer?
    private var animStart = NSPoint.zero
    private var animTarget = NSPoint.zero
    private var animStartTime: TimeInterval = 0
    /// Current glide duration: 120 ms nearby, up to 450 ms on long moves; Fitts in recording mode.
    private var animDuration: TimeInterval = CometMotion.visibleMinDuration
    private var animControls = (CGPoint.zero, CGPoint.zero)
    private var animStyle: CursorMotionStyle = .default
    private var trailSecs: TimeInterval = CometMotion.fastTrailSecs
    private var trailView: CometTrailView!
    /// Transparent margin around the cursor art so the trail is not clipped.
    nonisolated static let trailMargin: CGFloat = 160
    /// Arrow tip inside the 210x90 cursor art (unchanged by the 21 pt resize).
    nonisolated static let artHotspot = CGPoint(x: 15, y: 76)
    /// Tip offset from the panel origin.
    nonisolated static var hotspot: CGPoint {
        CGPoint(x: artHotspot.x + trailMargin, y: artHotspot.y + trailMargin)
    }

    // MARK: Motion settings (`cursor configure --motion-style/--recording`)
    static let motionStyleDefaultsKey = "cursorMotionStyle"
    static let motionRecordingDefaultsKey = "cursorMotionRecording"
    nonisolated static let motionStyleEnv = "MACOS_CUA_CURSOR_MOTION"
    nonisolated static let motionRecordingEnv = "MACOS_CUA_CURSOR_RECORDING"
    private(set) var motionStyle: CursorMotionStyle = .default
    private(set) var motionRecording = false
    private(set) var speedProfile: ACUSpeedProfile = .balanced
    /// Max |panel origin - target| (pt) that counts as "tip landed".
    private let landTolerance: CGFloat = 0.5
    /// Extra time past animDuration before an unacknowledged glide is a miss.
    private let landGrace: TimeInterval = 0.25
    /// Bound for the render-server commit ack (CATransaction completion).
    private let commitTimeout: TimeInterval = 0.25
    /// Bound for one display-link frame after the commit (awake display).
    private let frameTimeout: TimeInterval = 0.25
    private var lastWindowID: CGWindowID?
    /// True after the overlay has been placed at least once this process.
    /// Hide keeps this so the next show glides from the last origin.
    private var hasBeenPlaced = false
    /// Method of the most recent glideTo: fade / glide / snap.
    private(set) var lastGlideMethod = "snap"
    /// Test hook: force presentation ack to fail so landing retry stays visible.
    var testForceUnconfirmedPresentation = false
    /// Resumed by tick() when the final frame is set (true) or by timeout /
    /// supersede / hide (false). Keyed so each waiter resolves exactly once.
    private var landWaiters: [UUID: (Bool) -> Void] = [:]
    /// Final frame of the current glide has been set.
    private var landAcked = true

    // MARK: Idle auto-hide state
    /// UserDefaults key persisting `cursor configure --idle-hide-ms`.
    static let idleHideDefaultsKey = "cursorIdleHideMs"
    /// Crash-safety net only: the cursor stays visible for the whole agent
    /// task and is hidden explicitly at session end (`cursor hide`).
    /// Auto-hide after this long with no action (0 = never auto-hide).
    static let defaultIdleHideMs = 120_000
    /// Upper bound accepted by configure (10 min).
    static let maxIdleHideMs = 600_000
    private(set) var idleHideMs: Int
    /// >0 while an RPC action (glide + press) is in flight: never hide then.
    private var activeActions = 0
    /// Bumped by every cancel; a scheduled hide only fires if still current.
    private var hideGeneration = 0
    private var hideDeadline: TimeInterval?
    private var lastActionEnd: TimeInterval?
    private var autoHides = 0
    /// Ring of recent visibility events (uptime ms) for `cursor status`.
    private var events: [[String: Any]] = []

    /// Result of a glide that must land before any press is dispatched.
    struct Landing {
        let point: CGPoint
        let landed: Bool
        let method: String
        let errorPt: Double
        let waitMs: Int
        let presented: Presentation?

        var dict: [String: Any] {
            var d: [String: Any] = [
                "landed": landed,
                "method": method,
                "error_pt": (errorPt * 100).rounded() / 100,
                "wait_ms": waitMs,
            ]
            if let presented { d["render"] = presented.dict }
            d["landing"] = landed ? "landed" : (method == "async" ? "pending" : "unconfirmed")
            return d
        }
    }

    /// Proof that the landed position was actually drawn, not just modeled:
    /// the position commit reached the render server (CATransaction
    /// completion after an explicit flush), a display-link frame fired after
    /// that commit, and WindowServer reports the panel window on screen at the
    /// target. An asleep display presents nothing, so it is a miss (reported
    /// as frame "display_asleep" so the refusal hint can say why).
    struct Presentation {
        let committed: Bool
        /// "frame" (vsync after commit), "display_asleep", or "no_frame".
        let frame: String
        let wsErrorPt: Double?
        let wsOnscreen: Bool

        var ok: Bool {
            committed && frame == "frame" && wsOnscreen
                && (wsErrorPt.map { $0 <= 0.5 } ?? false)
        }

        var dict: [String: Any] {
            [
                "committed": committed,
                "frame": frame,
                "ws_error_pt": wsErrorPt.map { ($0 * 100).rounded() / 100 } as Any,
                "ws_onscreen": wsOnscreen,
            ]
        }
    }

    /// Nil in unit tests that only exercise drawing. The service passes its
    /// socket so this process claims the single overlay lock before drawing.
    private let overlayOwner: OverlayOwner?

    init(socketPath: String? = nil, overlayLockPath: String? = nil) {
        let stored = UserDefaults.standard.object(forKey: Self.idleHideDefaultsKey) as? Int
        idleHideMs = min(max(stored ?? Self.defaultIdleHideMs, 0), Self.maxIdleHideMs)
        let motion = Self.resolveMotionSettings(
            env: ProcessInfo.processInfo.environment,
            storedStyle: UserDefaults.standard.string(forKey: Self.motionStyleDefaultsKey),
            storedRecording: UserDefaults.standard.object(forKey: Self.motionRecordingDefaultsKey) as? Bool
        )
        motionStyle = motion.style
        motionRecording = motion.recording
        speedProfile = ACUSpeedProfile.resolve()
        if let socketPath {
            let owner = OverlayOwner(
                socketPath: socketPath,
                lockPath: overlayLockPath ?? OverlayOwner.defaultLockPath()
            )
            overlayOwner = owner
            owner.onLost = { [weak self] in self?.hide(reason: "overlay_owner_lost") }
            _ = owner.refresh()
            owner.startWatching()
        } else {
            overlayOwner = nil
        }
        setupPanel()  // created ordered-out: hidden until the first action glides
    }

    /// False when another live service owns the overlay. Actions still run.
    var mayDrawOverlay: Bool {
        overlayOwner?.refresh() ?? true
    }

    func releaseOverlayOwnership() {
        overlayOwner?.release()
    }

    /// Snapshot of the restored pointer on a square canvas.
    func renderPointer(scale: CGFloat, canvasPoints: CGFloat = 120) -> NSBitmapImageRep {
        overlayView.layoutSubtreeIfNeeded()
        let pixels = Int((canvasPoints * scale).rounded())
        let rep = NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels,
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0
        )!
        rep.size = NSSize(width: canvasPoints, height: canvasPoints)
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        NSColor(calibratedWhite: 0.93, alpha: 1).setFill()
        NSRect(x: 0, y: 0, width: canvasPoints, height: canvasPoints).fill()
        // Panel hotspot is the tip. Shift so the tip lands at (28, 92) on the canvas.
        let tip = Self.hotspot
        let shift = NSPoint(x: 28 - tip.x, y: 92 - tip.y)
        if let root = panel.contentView {
            let ctx = NSGraphicsContext.current!.cgContext
            ctx.saveGState()
            ctx.translateBy(x: shift.x, y: shift.y)
            root.displayIgnoringOpacity(root.bounds, in: NSGraphicsContext.current!)
            ctx.restoreGState()
        }
        NSGraphicsContext.restoreGraphicsState()
        return rep
    }

    private func setupPanel() {
        panel = NSPanel(
            contentRect: NSRect(
                x: 0, y: 0,
                width: 210 + 2 * Self.trailMargin, height: 90 + 2 * Self.trailMargin
            ),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.level = .popUpMenu
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = false
        panel.ignoresMouseEvents = true
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.collectionBehavior = [
            .canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle
        ]

        let root = NSView(frame: panel.contentView?.bounds ?? .zero)
        root.wantsLayer = true
        trailView = CometTrailView(frame: root.bounds)
        trailView.autoresizingMask = [.width, .height]
        root.addSubview(trailView)
        overlayView = CUACursorView(
            frame: NSRect(x: Self.trailMargin, y: Self.trailMargin, width: 210, height: 90)
        )
        root.addSubview(overlayView)
        panel.contentView = root
    }

    /// Glide the agent tip to the click point. Returns the Quartz point the
    /// tip aims at (may be window-clamped) and how long to wait before press
    /// so tip and action stay in sync.
    @discardableResult
    func glideTo(
        screenPoint: CGPoint,
        windowID: CGWindowID?,
        axBounds: CGRect? = nil,
        targetSize: CGSize? = nil
    ) -> (point: CGPoint, wait: TimeInterval) {
        let cgBounds = windowID.flatMap { Self.quartzBounds(of: $0) }
        // AX window frame is the live app surface. CGWindowList is often a
        // Stage Manager / window-server proxy (tiny bounds, wrong display).
        let windowBounds = Self.preferredWindowBounds(ax: axBounds, cg: cgBounds)
        var quartz = screenPoint
        if let windowBounds {
            quartz = Self.clamp(quartz, to: windowBounds.insetBy(dx: 8, dy: 8))
        }
        let appKitPt = appKitPoint(fromQuartz: quartz, windowBounds: windowBounds)
        // Integral points: WindowServer bounds are compared exactly below.
        let hs = Self.hotspot
        let origin = NSPoint(x: (appKitPt.x - hs.x).rounded(), y: (appKitPt.y - hs.y).rounded())

        cancelPendingHide()  // any new move cancels a pending idle hide
        setLensVisible(false)
        animationTimer?.invalidate()
        animationTimer = nil
        resolveLandWaiters(false)  // a new glide supersedes any pending landing
        trailView.segments = []
        animTarget = origin
        lastWindowID = windowID
        if !panel.isVisible {
            if !hasBeenPlaced {
                // Very first appearance of a session: fade in at the target.
                panel.alphaValue = 0
                panel.setFrameOrigin(origin)
                orderPanel(above: windowID)
                hasBeenPlaced = true
                lastGlideMethod = "fade"
                fadeInFirstAppearance()
                logLayout(trigger: "overlay_show")
                return (quartz, CometMotion.firstAppearanceFade)
            }
            // Hidden after a previous placement: reappear at the last origin
            // and glide. Never snap the tip onto the new target.
            panel.alphaValue = 1
            orderPanel(above: windowID)
            logLayout(trigger: "overlay_show")
        }

        let current = panel.frame.origin
        if abs(current.x - origin.x) < 0.5 && abs(current.y - origin.y) < 0.5 {
            panel.setFrameOrigin(origin)
            orderPanel(above: windowID)
            hasBeenPlaced = true
            lastGlideMethod = "snap"
            logLayout(trigger: "overlay_move")
            return (quartz, 0)
        }

        animStart = current
        animTarget = origin
        animStyle = motionStyle
        let distance = hypot(origin.x - current.x, origin.y - current.y)
        if speedProfile == .fast && distance <= speedProfile.fastSnapDistance {
            panel.setFrameOrigin(origin)
            orderPanel(above: windowID)
            lastGlideMethod = "snap"
            logLayout(trigger: "overlay_move")
            return (quartz, 0)
        }
        let width = targetSize.map { min($0.width, $0.height) }.flatMap { $0 > 0 ? $0 : nil }
        animDuration = CometMotion.duration(
            style: animStyle, recording: motionRecording,
            distance: distance, targetWidth: width, speed: speedProfile
        )
        trailSecs = CometMotion.trailSeconds(recording: motionRecording)
        // Control points in panel-origin space; screen clamp shifted likewise.
        let screenRect = (NSScreen.screens.first { $0.frame.contains(appKitPt) } ?? panel.screen)
            .map { $0.frame.offsetBy(dx: -hs.x, dy: -hs.y) }
        animControls = CometMotion.controlPoints(from: current, to: origin, screen: screenRect)
        animStartTime = ProcessInfo.processInfo.systemUptime
        landAcked = false
        hasBeenPlaced = true
        lastGlideMethod = "glide"
        orderPanel(above: windowID)

        // Block timer on main runloop: no Timer(target:self) retain pair.
        let timer = Timer(timeInterval: 1.0 / 60.0, repeats: true) { [weak self] t in
            guard let self else {
                t.invalidate()
                return
            }
            MainActor.assumeIsolated {
                self.tick()
            }
        }
        animationTimer = timer
        RunLoop.main.add(timer, forMode: .common)
        return (quartz, animDuration)
    }

    func hide(reason: String = "explicit") {
        cancelPendingHide()
        animationTimer?.invalidate()
        animationTimer = nil
        resolveLandWaiters(false)
        trailView.segments = []
        overlayView.typingIndicator(active: false)
        overlayView.setDragging(false)
        setLensVisible(false)
        let wasVisible = panel.isVisible
        panel.orderOut(nil)
        panel.alphaValue = 1
        if wasVisible { record("hide", ["reason": reason]); logLayout(trigger: "overlay_hide") }
    }

    private func fadeInFirstAppearance() {
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = CometMotion.firstAppearanceFade
            panel.animator().alphaValue = 1
        }
    }

    /// Click press dip + expanding ring. Double-click uses count 2.
    func pressPulse(count: Int) {
        overlayView.pressPulse(count: max(1, count))
        record("press_pulse", ["count": max(1, count)])
    }

    func typingIndicator(active: Bool) {
        overlayView.typingIndicator(active: active)
        record("typing_indicator", ["active": active])
    }

    func scrollNudge(direction: String) {
        overlayView.scrollNudge(direction: direction)
        record("scroll_nudge", ["direction": direction])
    }

    func setDragging(_ dragging: Bool) {
        overlayView.setDragging(dragging)
        record("dragging", ["active": dragging])
    }

    func applySpeed(_ raw: String?) {
        speedProfile = ACUSpeedProfile.resolve(request: raw)
        record("speed", ["profile": speedProfile.rawValue])
    }

    /// Pause at the target so a person can see where the next press will land.
    func dwellBeforeAct() async {
        let dwell = speedProfile.dwellSeconds
        record("dwell", ["ms": Int((dwell * 1000).rounded()), "speed": speedProfile.rawValue])
        guard dwell > 0 else { return }
        try? await Task.sleep(nanoseconds: UInt64((dwell * 1_000_000_000).rounded()))
    }

    func setLensVisible(_ visible: Bool) {
        _ = visible
    }

    var lensVisible: Bool { false }

    /// The cursor art around its tip, as an `island_layout` overlay (global top-left points).
    private func logLayout(trigger: String) {
        guard let panel else { return }
        let primaryHeight = NSScreen.screens.first?.frame.height ?? 0
        let tip = CGPoint(x: panel.frame.minX + Self.hotspot.x, y: panel.frame.minY + Self.hotspot.y)
        let art = CGRect(x: tip.x - Self.artHotspot.x, y: tip.y - (90 - Self.artHotspot.y), width: 210, height: 90)
        IslandLayoutLogger.shared.cursorOverlay(trigger: trigger,
                                                rect: IslandLayoutEvent.topLeft(art, primaryHeight: primaryHeight),
                                                visible: panel.isVisible)
    }

    // MARK: - Idle auto-hide

    /// An RPC action (glide + press) starts: cancel any pending hide. Calls
    /// nest; the hide is only scheduled when the outermost action ends, so
    /// hiding can never race a press in flight.
    func beginAction(_ method: String) {
        activeActions += 1
        cancelPendingHide()
        setLensVisible(false)
        record("action_begin", ["method": method, "visible": panel.isVisible])
    }

    /// The action (including its press) returned: start the idle countdown.
    func endAction(_ method: String) {
        activeActions = max(0, activeActions - 1)
        lastActionEnd = ProcessInfo.processInfo.systemUptime
        record("action_end", ["method": method, "visible": panel.isVisible])
        if activeActions == 0 {
            setLensVisible(panel.isVisible)
            scheduleIdleHide()
        }
    }

    /// Effective safety-net delay. nil = auto-hide off.
    var effectiveHideMs: Int? {
        idleHideMs > 0 ? idleHideMs : nil
    }

    private func scheduleIdleHide() {
        cancelPendingHide()
        guard let delayMs = effectiveHideMs, panel.isVisible, activeActions == 0 else { return }
        let gen = hideGeneration
        let delay = TimeInterval(delayMs) / 1000
        hideDeadline = ProcessInfo.processInfo.systemUptime + delay
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            MainActor.assumeIsolated {
                guard let self, gen == self.hideGeneration, self.activeActions == 0 else { return }
                self.hideDeadline = nil
                if self.panel.isVisible { self.autoHides += 1 }
                self.hide(reason: "idle")
            }
        }
    }

    private func cancelPendingHide() {
        hideGeneration += 1
        hideDeadline = nil
    }

    /// `cursor configure --idle-hide-ms N` (0 = never auto-hide). Persisted.
    func configure(idleHideMs ms: Int) throws {
        guard (0...Self.maxIdleHideMs).contains(ms) else {
            throw RPCMethodError(
                code: -32602,
                message: "idle_hide_ms must be 0...\(Self.maxIdleHideMs) (0 = never auto-hide), got \(ms)"
            )
        }
        idleHideMs = ms
        UserDefaults.standard.set(ms, forKey: Self.idleHideDefaultsKey)
        record("configure", ["idle_hide_ms": ms])
        if activeActions == 0 { scheduleIdleHide() }
    }

    /// Env (`MACOS_CUA_CURSOR_MOTION`, `MACOS_CUA_CURSOR_RECORDING`) wins
    /// over the persisted setting; unknown values fall back to the default.
    nonisolated static func resolveMotionSettings(
        env: [String: String], storedStyle: String?, storedRecording: Bool?
    ) -> (style: CursorMotionStyle, recording: Bool) {
        let style = env[motionStyleEnv].flatMap(CursorMotionStyle.init(rawValue:))
            ?? storedStyle.flatMap(CursorMotionStyle.init(rawValue:))
            ?? .default
        let recording = env[motionRecordingEnv].flatMap(parseBool) ?? storedRecording ?? false
        return (style, recording)
    }

    nonisolated static func parseBool(_ v: String) -> Bool? {
        switch v.lowercased() {
        case "1", "true", "yes", "on": return true
        case "0", "false", "no", "off": return false
        default: return nil
        }
    }

    /// `cursor configure --motion-style S --recording B`. Persisted.
    func configure(motionStyle style: String?, recording: Bool?) throws {
        if let style {
            guard let parsed = CursorMotionStyle(rawValue: style) else {
                let names = CursorMotionStyle.allCases.map(\.rawValue).joined(separator: ", ")
                throw RPCMethodError(
                    code: -32602, message: "motion_style must be one of \(names), got \(style)"
                )
            }
            motionStyle = parsed
            UserDefaults.standard.set(parsed.rawValue, forKey: Self.motionStyleDefaultsKey)
        }
        if let recording {
            motionRecording = recording
            UserDefaults.standard.set(recording, forKey: Self.motionRecordingDefaultsKey)
        }
        record("configure", ["motion_style": motionStyle.rawValue, "recording": motionRecording])
    }

    /// Visibility + idle-hide settings for `cursor status`.
    func status(includeEvents: Bool) -> [String: Any] {
        let now = ProcessInfo.processInfo.systemUptime
        let ws = panel.isVisible ? windowServerPlacement() : (errorPt: nil, onscreen: false)
        var d: [String: Any] = [
            "visible": panel.isVisible,
            "origin_x": panel.frame.origin.x,
            "origin_y": panel.frame.origin.y,
            "placed": hasBeenPlaced,
            "ws_onscreen": ws.onscreen,
            "idle_hide_ms": idleHideMs,
            "motion_style": motionStyle.rawValue,
            "motion_recording": motionRecording,
            "speed": speedProfile.rawValue,
            "lens_visible": lensVisible,
            "auto_hide": idleHideMs > 0,
            "effective_hide_ms": effectiveHideMs as Any,
            "active_actions": activeActions,
            "hide_pending": hideDeadline != nil,
            "hide_in_ms": hideDeadline.map { max(0, Int((($0 - now) * 1000).rounded())) } as Any,
            "last_action_end_ms_ago": lastActionEnd.map { Int(((now - $0) * 1000).rounded()) } as Any,
            "auto_hides": autoHides,
            "now_uptime_ms": Self.ms(now),
        ]
        if includeEvents { d["events"] = events }
        return d
    }

    private func record(_ event: String, _ extra: [String: Any] = [:]) {
        var e = extra
        e["event"] = event
        e["t_ms"] = Self.ms(ProcessInfo.processInfo.systemUptime)
        events.append(e)
        if events.count > 128 { events.removeFirst(events.count - 128) }
    }

    private static func ms(_ t: TimeInterval) -> Double {
        (t * 10_000).rounded() / 10
    }

    /// Clamp a Quartz point to the live window without starting a glide.
    func aimPoint(
        screenPoint: CGPoint,
        windowID: CGWindowID?,
        axBounds: CGRect? = nil
    ) -> CGPoint {
        let cgBounds = windowID.flatMap { Self.quartzBounds(of: $0) }
        let windowBounds = Self.preferredWindowBounds(ax: axBounds, cg: cgBounds)
        var quartz = screenPoint
        if let windowBounds {
            quartz = Self.clamp(quartz, to: windowBounds.insetBy(dx: 8, dy: 8))
        }
        return quartz
    }

    func windowBounds(_ windowID: CGWindowID) -> CGRect? {
        Self.quartzBounds(of: windowID)
    }

    func windowIsOnscreen(_ windowID: CGWindowID) -> Bool {
        guard windowID != 0,
              let info = CGWindowListCopyWindowInfo([.optionIncludingWindow], windowID) as? [[String: Any]],
              let win = info.first
        else { return false }
        return (win[kCGWindowIsOnscreen as String] as? NSNumber)?.boolValue ?? false
    }

    /// Start a glide and return immediately. Used when the act must not wait.
    /// A later confirmed landing is recorded as its own event.
    func glideInBackground(
        screenPoint: CGPoint,
        windowID: CGWindowID?,
        axBounds: CGRect? = nil,
        targetSize: CGSize? = nil
    ) {
        Task { @MainActor in
            let landing = await self.glideAndLand(
                screenPoint: screenPoint, windowID: windowID,
                axBounds: axBounds, targetSize: targetSize
            )
            self.record("async_landing", [
                "landed": landing.landed,
                "method": landing.method,
                "error_pt": landing.errorPt,
                "wait_ms": landing.waitMs,
            ])
        }
    }

    /// Glide, then wait for CONFIRMED landing: the animation's final frame was
    /// set (tick acknowledgement) AND the panel origin is measured within
    /// landTolerance of the target. Never a bare timer. A timeout is not a hit:
    /// re-order in place, re-measure; still off → keep the cursor visible at
    /// its last position and report landed=false so the caller never presses
    /// at the same moment as an unconfirmed landing.
    func glideAndLand(
        screenPoint: CGPoint,
        windowID: CGWindowID?,
        axBounds: CGRect? = nil,
        targetSize: CGSize? = nil
    ) async -> Landing {
        let started = ProcessInfo.processInfo.systemUptime
        let tip = glideTo(
            screenPoint: screenPoint, windowID: windowID,
            axBounds: axBounds, targetSize: targetSize
        )
        var method = lastGlideMethod
        var finished = true
        // glideTo cancels a pending hide, so a later hideGeneration change means
        // an explicit hide (MCP exit, session end) landed while this glide ran.
        let hideGen = hideGeneration
        if lastGlideMethod == "fade", tip.wait > 0 {
            try? await Task.sleep(nanoseconds: UInt64((tip.wait * 1_000_000_000).rounded()))
        } else if tip.wait > 0 {
            finished = await waitForLanding(timeout: tip.wait + landGrace)
        }
        var error = landingError()
        var presented: Presentation?
        if finished && error <= landTolerance && panel.isVisible {
            // The model says landed; the ack is the drawn frame, not the model.
            presented = await confirmPresented()
        }
        if hideGen != hideGeneration && !panel.isVisible {
            // Hidden on purpose after this glide began: never re-show it.
            return Landing(
                point: tip.point, landed: false, method: "unconfirmed",
                errorPt: Double(error), waitMs: elapsedMs(since: started),
                presented: presented
            )
        }
        if !(presented?.ok ?? false) {
            // Never orderOut on retry: re-present in place and keep visible.
            panel.setFrameOrigin(animTarget)
            orderPanel(above: lastWindowID)
            error = landingError()
            presented = error <= landTolerance && panel.isVisible
                ? await confirmPresented() : nil
            if presented?.ok ?? false {
                method = "snap_retry"
            } else {
                if !panel.isVisible { orderPanel(above: lastWindowID) }
                return Landing(
                    point: tip.point, landed: false, method: "unconfirmed",
                    errorPt: Double(error), waitMs: elapsedMs(since: started),
                    presented: presented
                )
            }
        }
        record("landed", ["method": method, "visible": panel.isVisible])
        if activeActions == 0 { scheduleIdleHide() }  // glide outside an RPC action
        return Landing(
            point: tip.point, landed: true, method: method,
            errorPt: Double(error), waitMs: elapsedMs(since: started),
            presented: presented
        )
    }

    /// Render/display-cycle ack for the CURRENT panel position (see
    /// Presentation). Every wait is bounded; a bound expiring is a miss.
    private func confirmPresented() async -> Presentation {
        if testForceUnconfirmedPresentation {
            return Presentation(
                committed: false, frame: "no_frame",
                wsErrorPt: nil, wsOnscreen: false
            )
        }
        let committed = await commitToRenderServer()
        var frame = "no_frame"
        if committed {
            let display = panelDisplayID()
            if let display, CGDisplayIsAsleep(display) != 0 {
                frame = "display_asleep"
            } else if await waitForDisplayFrame(display: display ?? CGMainDisplayID()) {
                frame = "frame"
            }
        }
        let ws = windowServerPlacement()
        return Presentation(
            committed: committed, frame: frame,
            wsErrorPt: ws.errorPt, wsOnscreen: ws.onscreen
        )
    }

    /// Flush the position commit to the render server and wait for its
    /// CATransaction completion (fires once that transaction is committed).
    private func commitToRenderServer() async -> Bool {
        await boundedWait(timeout: commitTimeout) { done in
            CATransaction.begin()
            CATransaction.setCompletionBlock { done(true) }
            self.panel.contentView?.needsDisplay = true
            self.panel.displayIfNeeded()
            CATransaction.commit()
            CATransaction.flush()
        }
    }

    /// One display-link (vsync) callback on the panel's display AFTER the
    /// commit: the compositor has had a frame to present the new position.
    private func waitForDisplayFrame(display: CGDirectDisplayID) async -> Bool {
        var link: CVDisplayLink?
        guard CVDisplayLinkCreateWithCGDisplay(display, &link) == kCVReturnSuccess,
              let link else { return false }
        let ok = await boundedWait(timeout: frameTimeout) { done in
            CVDisplayLinkSetOutputHandler(link) { _, _, _, _, _ in
                DispatchQueue.main.async { done(true) }
                return kCVReturnSuccess
            }
            if CVDisplayLinkStart(link) != kCVReturnSuccess { done(false) }
        }
        CVDisplayLinkStop(link)
        return ok
    }

    /// Resume exactly once: by `body` calling done(ok) or by the timeout (false).
    private func boundedWait(
        timeout: TimeInterval,
        _ body: @escaping (@escaping (Bool) -> Void) -> Void
    ) async -> Bool {
        await withCheckedContinuation { (cont: CheckedContinuation<Bool, Never>) in
            var resumed = false
            let finish: (Bool) -> Void = { ok in
                MainActor.assumeIsolated {
                    if resumed { return }
                    resumed = true
                    cont.resume(returning: ok)
                }
            }
            body(finish)
            DispatchQueue.main.asyncAfter(deadline: .now() + timeout) { finish(false) }
        }
    }

    private func panelDisplayID() -> CGDirectDisplayID? {
        let key = NSDeviceDescriptionKey("NSScreenNumber")
        return (panel.screen?.deviceDescription[key] as? NSNumber).map {
            CGDirectDisplayID($0.uint32Value)
        }
    }

    /// WindowServer's view of the panel: on screen, and |origin - target|
    /// in Quartz points (the bounds WindowServer composites, not panel.frame).
    private func windowServerPlacement() -> (errorPt: Double?, onscreen: Bool) {
        let wid = CGWindowID(panel.windowNumber)
        guard wid > 0,
              let info = CGWindowListCopyWindowInfo([.optionIncludingWindow], wid)
                as? [[String: Any]],
              let win = info.first,
              let b = win[kCGWindowBounds as String] as? [String: Any],
              let x = (b["X"] as? NSNumber)?.doubleValue,
              let y = (b["Y"] as? NSNumber)?.doubleValue,
              let primary = NSScreen.screens.first
        else { return (nil, false) }
        let onscreen = (win[kCGWindowIsOnscreen as String] as? NSNumber)?.boolValue ?? false
        let height = Double(panel.frame.height)
        let wantX = Double(animTarget.x)
        let wantY = Double(primary.frame.maxY) - Double(animTarget.y) - height
        return (hypot(x - wantX, y - wantY), onscreen)
    }

    private func landingError() -> CGFloat {
        let o = panel.frame.origin
        return hypot(o.x - animTarget.x, o.y - animTarget.y)
    }

    private func elapsedMs(since start: TimeInterval) -> Int {
        Int(((ProcessInfo.processInfo.systemUptime - start) * 1000).rounded())
    }

    private func waitForLanding(timeout: TimeInterval) async -> Bool {
        if animationTimer == nil || landAcked { return true }
        let id = UUID()
        return await withCheckedContinuation { (cont: CheckedContinuation<Bool, Never>) in
            landWaiters[id] = { ok in cont.resume(returning: ok) }
            Task { @MainActor [weak self] in
                try? await Task.sleep(nanoseconds: UInt64((timeout * 1_000_000_000).rounded()))
                self?.landWaiters.removeValue(forKey: id)?(false)
            }
        }
    }

    private func resolveLandWaiters(_ ok: Bool) {
        let waiters = landWaiters
        landWaiters.removeAll()
        for waiter in waiters.values { waiter(ok) }
    }

    private func orderPanel(above windowID: CGWindowID?) {
        guard mayDrawOverlay else { return }
        if let windowID {
            panel.order(.above, relativeTo: Int(windowID))
        } else {
            panel.orderFrontRegardless()
        }
    }

    private func tick() {
        let elapsed = ProcessInfo.processInfo.systemUptime - animStartTime
        let (a, b, c, d, style) = (animStart, animTarget, animControls, animDuration, animStyle)
        let sample: (TimeInterval) -> CGPoint = {
            CometMotion.position(style: style, from: a, to: b, controls: c, elapsed: $0, duration: d)
        }
        let landed = elapsed >= animDuration
        // Last frame snaps exactly onto the target.
        let origin = landed ? animTarget : sample(elapsed)
        panel.setFrameOrigin(origin)
        logLayout(trigger: "overlay_move")
        if style == .cometSwoop {
            // Trail in panel-local space: screen origin -> local tip.
            let hs = Self.hotspot
            trailView.segments = CometMotion.trail(at: elapsed, secs: trailSecs, sample: sample).map {
                TrailSegment(
                    a: CGPoint(x: $0.a.x - origin.x + hs.x, y: $0.a.y - origin.y + hs.y),
                    b: CGPoint(x: $0.b.x - origin.x + hs.x, y: $0.b.y - origin.y + hs.y),
                    width: $0.width, alpha: $0.alpha
                )
            }
        }
        if landed && !landAcked {
            landAcked = true
            resolveLandWaiters(true)  // final frame set: landing acknowledged
        }
        // Drop the trail as soon as the tip lands so no faded streak stays
        // beside the pointer. Recording mode keeps the short drain.
        if landed && (!motionRecording || style != .cometSwoop || elapsed >= animDuration + trailSecs) {
            animationTimer?.invalidate()
            animationTimer = nil
            trailView.segments = []
        }
    }

    private func appKitPoint(fromQuartz point: CGPoint, windowBounds: CGRect?) -> NSPoint {
        let probe = windowBounds.map { CGPoint(x: $0.midX, y: $0.midY) } ?? point
        let screen = Self.screen(forQuartz: probe)
            ?? Self.screen(forQuartz: point)
            ?? Self.closestScreen(toQuartz: probe)
            ?? NSScreen.main
            ?? NSScreen.screens.first
        guard let screen else {
            return NSPoint(x: point.x, y: point.y)
        }
        let qFrame = Self.quartzFrame(for: screen)
        return NSPoint(
            x: screen.frame.minX + point.x - qFrame.minX,
            y: screen.frame.maxY - (point.y - qFrame.minY)
        )
    }

    private static func screen(forQuartz point: CGPoint) -> NSScreen? {
        for screen in NSScreen.screens {
            if quartzFrame(for: screen).insetBy(dx: -2, dy: -2).contains(point) {
                return screen
            }
        }
        return nil
    }

    private static func closestScreen(toQuartz point: CGPoint) -> NSScreen? {
        NSScreen.screens.min { a, b in
            quartzFrame(for: a).distanceSquared(to: point)
                < quartzFrame(for: b).distanceSquared(to: point)
        }
    }

    private static func quartzFrame(for screen: NSScreen) -> CGRect {
        let key = NSDeviceDescriptionKey("NSScreenNumber")
        if let num = screen.deviceDescription[key] as? NSNumber {
            return CGDisplayBounds(CGDirectDisplayID(num.uint32Value))
        }
        return screen.frame
    }

    private static func preferredWindowBounds(ax: CGRect?, cg: CGRect?) -> CGRect? {
        if let ax, ax.width >= 80, ax.height >= 80 {
            return ax
        }
        return cg
    }

    private static func clamp(_ point: CGPoint, to rect: CGRect) -> CGPoint {
        guard rect.width > 0, rect.height > 0 else { return point }
        return CGPoint(
            x: min(max(point.x, rect.minX), rect.maxX),
            y: min(max(point.y, rect.minY), rect.maxY)
        )
    }

    private static func quartzBounds(of windowID: CGWindowID) -> CGRect? {
        guard let info = CGWindowListCopyWindowInfo(
            [.optionIncludingWindow], windowID
        ) as? [[String: Any]],
              let win = info.first,
              let bounds = win[kCGWindowBounds as String] as? [String: Any],
              let x = (bounds["X"] as? NSNumber)?.doubleValue,
              let y = (bounds["Y"] as? NSNumber)?.doubleValue,
              let w = (bounds["Width"] as? NSNumber)?.doubleValue,
              let h = (bounds["Height"] as? NSNumber)?.doubleValue
        else { return nil }
        return CGRect(x: x, y: y, width: w, height: h)
    }
}

private extension CGRect {
    func distanceSquared(to point: CGPoint) -> CGFloat {
        if contains(point) { return 0 }
        let dx = point.x < minX ? minX - point.x : (point.x > maxX ? point.x - maxX : 0)
        let dy = point.y < minY ? minY - point.y : (point.y > maxY ? point.y - maxY : 0)
        return dx * dx + dy * dy
    }
}

/// Pointer view style:
/// Dark angular pointer shape with cyan glow + depth shadow + floating label.
final class CUACursorView: NSView {
    private let cursorContainer = NSView()
    private let pointerView = HermesPointerView()
    private let label = NSTextField(labelWithString: "macos-cua · Agent")
    private let typingDots = NSTextField(labelWithString: "···")
    private let ringLayer = CAShapeLayer()
    private var dragging = false
    private var nudgeOrigin = NSPoint.zero

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        layer?.backgroundColor = NSColor.clear.cgColor

        cursorContainer.wantsLayer = true
        cursorContainer.layer?.masksToBounds = false
        addSubview(cursorContainer)

        pointerView.wantsLayer = true
        pointerView.layer?.masksToBounds = false
        cursorContainer.addSubview(pointerView)

        ringLayer.fillColor = NSColor.clear.cgColor
        ringLayer.strokeColor = NSColor.systemCyan.withAlphaComponent(0.9).cgColor
        ringLayer.lineWidth = 2
        ringLayer.opacity = 0
        cursorContainer.layer?.addSublayer(ringLayer)

        label.isHidden = true
        label.font = .systemFont(ofSize: 12, weight: .semibold)
        label.textColor = .white
        label.alignment = .center
        label.lineBreakMode = .byTruncatingTail
        label.wantsLayer = true
        label.layer?.backgroundColor = NSColor.black.withAlphaComponent(0.78).cgColor
        label.layer?.borderColor = NSColor.systemCyan.withAlphaComponent(0.9).cgColor
        label.layer?.borderWidth = 1
        label.layer?.cornerRadius = 8
        addSubview(label)

        typingDots.font = .systemFont(ofSize: 14, weight: .bold)
        typingDots.textColor = .systemCyan
        typingDots.alignment = .center
        typingDots.isHidden = true
        typingDots.wantsLayer = true
        addSubview(typingDots)

        let floatAnimation = CABasicAnimation(keyPath: "transform.translation.y")
        floatAnimation.fromValue = 0
        floatAnimation.toValue = 1
        floatAnimation.duration = 0.85
        floatAnimation.autoreverses = true
        floatAnimation.repeatCount = .infinity
        floatAnimation.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
        cursorContainer.layer?.add(floatAnimation, forKey: "hermes-pointer-idle")
    }

    required init?(coder: NSCoder) { fatalError() }

    override func layout() {
        super.layout()
        cursorContainer.frame = NSRect(x: -4, y: 30, width: 64, height: 64)
        pointerView.frame = cursorContainer.bounds
        label.frame = NSRect(x: 37, y: 20, width: 160, height: 26)
        typingDots.frame = NSRect(x: 28, y: 52, width: 36, height: 16)
        let ring = CGRect(x: 8, y: 28, width: 22, height: 22)
        ringLayer.path = CGPath(ellipseIn: ring, transform: nil)
        ringLayer.frame = cursorContainer.bounds
    }

    func pressPulse(count: Int) {
        let pulses = max(1, count)
        Task { @MainActor in
            for i in 0..<pulses {
                self.dipAndRing()
                if i + 1 < pulses {
                    try? await Task.sleep(nanoseconds: 120_000_000)
                }
            }
        }
    }

    func typingIndicator(active: Bool) {
        typingDots.isHidden = !active
        typingDots.layer?.removeAnimation(forKey: "typing-bob")
        guard active else { return }
        let bob = CABasicAnimation(keyPath: "transform.translation.y")
        bob.fromValue = 0
        bob.toValue = 3
        bob.duration = 0.18
        bob.autoreverses = true
        bob.repeatCount = .infinity
        typingDots.layer?.add(bob, forKey: "typing-bob")
    }

    func scrollNudge(direction: String) {
        let delta: NSPoint
        switch direction.lowercased() {
        case "up": delta = NSPoint(x: 0, y: 6)
        case "down": delta = NSPoint(x: 0, y: -6)
        case "left": delta = NSPoint(x: -6, y: 0)
        case "right": delta = NSPoint(x: 6, y: 0)
        default: delta = NSPoint(x: 0, y: -6)
        }
        nudgeOrigin = cursorContainer.frame.origin
        NSAnimationContext.runAnimationGroup({ ctx in
            ctx.duration = 0.08
            cursorContainer.animator().setFrameOrigin(
                NSPoint(x: nudgeOrigin.x + delta.x, y: nudgeOrigin.y + delta.y)
            )
        }, completionHandler: { [weak self] in
            guard let self else { return }
            NSAnimationContext.runAnimationGroup { ctx in
                ctx.duration = 0.10
                self.cursorContainer.animator().setFrameOrigin(self.nudgeOrigin)
            }
        })
    }

    func setDragging(_ dragging: Bool) {
        self.dragging = dragging
        applyPressScale(dragging ? 0.85 : 1)
    }

    private func dipAndRing() {
        applyPressScale(0.85)
        ringLayer.removeAllAnimations()
        ringLayer.opacity = 1
        let scale = CABasicAnimation(keyPath: "transform.scale")
        scale.fromValue = 0.4
        scale.toValue = 2.2
        scale.duration = 0.25
        let fade = CABasicAnimation(keyPath: "opacity")
        fade.fromValue = 0.9
        fade.toValue = 0
        fade.duration = 0.25
        ringLayer.add(scale, forKey: "ring-scale")
        ringLayer.add(fade, forKey: "ring-fade")
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.08) { [weak self] in
            guard let self, !self.dragging else { return }
            self.applyPressScale(1)
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
            self?.ringLayer.opacity = 0
        }
    }

    private func applyPressScale(_ scale: CGFloat) {
        cursorContainer.layer?.transform = CATransform3DMakeScale(scale, scale, 1)
    }
}

/// Draws the pointer shape from SVG path data — no file I/O, no third-party SVG libs.
/// Dark angular pointer with cyan glow and depth shadow.
final class HermesPointerView: NSView {
    /// Pointer shape from pointer-shape-animated.svg, viewBox 0 0 512 512.
    /// Scaled to fit the draw rect at render time.
    private static let pointerPath: CGPath = {
        let p = CGMutablePath()
        p.move(to: CGPoint(x: 27.4, y: 4.8))
        p.addCurve(to: CGPoint(x: 2.7, y: 20.0),
                    control1: CGPoint(x: 15.9, y: 1.2),
                    control2: CGPoint(x: 5.1, y: 8.1))
        p.addCurve(to: CGPoint(x: 4.0, y: 36.7),
                    control1: CGPoint(x: 1.5, y: 25.5),
                    control2: CGPoint(x: 2.1, y: 31.4))
        p.addLine(to: CGPoint(x: 164.9, y: 486.1))
        p.addCurve(to: CGPoint(x: 188.1, y: 507.2),
                    control1: CGPoint(x: 169.0, y: 497.7),
                    control2: CGPoint(x: 177.2, y: 507.2))
        p.addCurve(to: CGPoint(x: 207.5, y: 488.8),
                    control1: CGPoint(x: 198.5, y: 507.2),
                    control2: CGPoint(x: 204.0, y: 499.0))
        p.addLine(to: CGPoint(x: 275.9, y: 277.9))
        p.addLine(to: CGPoint(x: 493.6, y: 201.8))
        p.addCurve(to: CGPoint(x: 510.6, y: 183.6),
                    control1: CGPoint(x: 504.2, y: 198.1),
                    control2: CGPoint(x: 511.1, y: 191.4))
        p.addCurve(to: CGPoint(x: 493.1, y: 167.2),
                    control1: CGPoint(x: 510.1, y: 176.2),
                    control2: CGPoint(x: 503.4, y: 170.6))
        p.addLine(to: CGPoint(x: 38.5, y: 8.1))
        p.addCurve(to: CGPoint(x: 27.4, y: 4.8),
                    control1: CGPoint(x: 34.9, y: 6.8),
                    control2: CGPoint(x: 31.1, y: 5.9))
        p.closeSubpath()
        return p
    }()

    static let pointerSize: CGFloat = 21
    static let drawRect = NSRect(x: 18, y: 46 - pointerSize, width: pointerSize, height: pointerSize)

    override init(frame: NSRect) {
        super.init(frame: frame)
    }

    required init?(coder: NSCoder) { fatalError() }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        // 21 pt (was 28): minX and maxY fixed so the tip/hotspot is unchanged.
        let drawRect = Self.drawRect

        // Scale 512x512 viewBox to drawRect, flip Y for AppKit
        ctx.saveGState()
        ctx.translateBy(x: drawRect.minX, y: drawRect.maxY)
        ctx.scaleBy(x: drawRect.width / 512, y: -drawRect.height / 512)

        // Cyan glow pass
        ctx.setShadow(
            offset: .zero, blur: 9,
            color: NSColor(calibratedRed: 73/255, green: 182/255, blue: 1, alpha: 0.9).cgColor
        )
        ctx.addPath(Self.pointerPath)
        ctx.setFillColor(NSColor(calibratedRed: 0x11/255, green: 0x16/255, blue: 0x1b/255, alpha: 1).cgColor)
        ctx.fillPath()

        // Depth shadow pass
        ctx.setShadow(
            offset: CGSize(width: 0, height: 6), blur: 3,
            color: NSColor.black.withAlphaComponent(0.45).cgColor
        )
        ctx.addPath(Self.pointerPath)
        ctx.fillPath()

        // Clean final pass — no shadow
        ctx.setShadow(offset: .zero, blur: 0, color: nil)
        ctx.addPath(Self.pointerPath)
        ctx.fillPath()

        ctx.restoreGState()
    }
}


/// Comet trail (round-capped cyan segments) under the pointer.
final class CometTrailView: NSView {
    var segments: [TrailSegment] = [] {
        didSet { if segments != oldValue { needsDisplay = true } }
    }

    override func draw(_ dirtyRect: NSRect) {
        guard !segments.isEmpty, let ctx = NSGraphicsContext.current?.cgContext else { return }
        ctx.setLineCap(.round)
        for seg in segments {
            ctx.setStrokeColor(NSColor(calibratedRed: 73/255, green: 182/255, blue: 1, alpha: seg.alpha).cgColor)
            ctx.setLineWidth(seg.width)
            ctx.move(to: seg.a)
            ctx.addLine(to: seg.b)
            ctx.strokePath()
        }
    }
}
