import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import Logging

final class MethodRouter: @unchecked Sendable {
    private let runtimeContract: [String: Any] = {
        guard let url = Bundle.main.url(forResource: "runtime-contract", withExtension: "json"),
              let data = try? Data(contentsOf: url),
              let value = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return [:] }
        return value
    }()
    private let appResolver: AppResolver
    private let axTree: AXTreeWalker
    private let screenshotCapture: ScreenshotCapture
    private let settleEngine: SettleEngine
    private let cursorOverlay: CursorOverlay
    private let inputActions: InputActions
    private let logger: Logger
    private var requestRunning = false
    /// Shared across execute_plan and sequential MCP plans (takeover_probe).
    let takeoverGuard = UserTakeoverGuard()
    var voiceControl: (@MainActor (String) async -> [String: Any])?
    /// Last act/plan speed. #210 reads this for glide/dwell; settle uses it here.
    private var currentSpeed = ActionSpeed.balanced

    init(
        appResolver: AppResolver,
        axTree: AXTreeWalker,
        screenshotCapture: ScreenshotCapture,
        settleEngine: SettleEngine,
        cursorOverlay: CursorOverlay,
        inputActions: InputActions,
        logger: Logger
    ) {
        self.appResolver = appResolver
        self.axTree = axTree
        self.screenshotCapture = screenshotCapture
        self.settleEngine = settleEngine
        self.cursorOverlay = cursorOverlay
        self.inputActions = inputActions
        self.logger = logger
    }

    /// Read/config RPCs for the overlay. They bypass the request lock so
    /// `cursor status` can observe visibility while an action is in flight.
    static let cursorControlMethods: Set<String> = ["cursor_status", "configure_cursor"]
    /// Methods that never move the tip: no action bracket, so observers
    /// polling them neither show the tip nor extend its idle countdown.
    static let nonActionMethods: Set<String> = ["runtime_contract", "list_apps", "hide_agent_cursor", "wait", "wait_for_ui_change", "credential_request", "credential_status", "credential_cancel", "system_volume", "local_sessions", "voice_control", "takeover_probe"]
    private static let appWindowMethods: Set<String> = ["get_app_state", "click", "press_key", "hold_key", "type_text", "scroll", "set_value", "select_text", "perform_secondary_action", "drag", "open_item", "execute_plan", "wait_for_ui_change"]

    /// Background delivery: scroll never activates the target app.
    static func raisesTargetApp(for method: String) -> Bool {
        method != "scroll"
    }

    static func movesTip(_ req: JSONRPCRequest) -> Bool {
        if nonActionMethods.contains(req.method) { return false }
        if req.method == "get_app_state" { return (req.param("raiseForInput") as Bool?) == true }
        return true
    }

    static func screenFailure(
        sessionDictionary: () -> [String: Any]?,
        displayIsAsleep: () -> Bool
    ) -> (errorType: String, hint: String)? {
        if sessionDictionary()?["CGSSessionScreenIsLocked"] as? Bool == true {
            return ("screen_locked", "Mac is locked; ask the user to unlock")
        }
        if displayIsAsleep() { return ("display_asleep", "Display is asleep; wake it") }
        return nil
    }

    static func currentScreenFailure() -> (errorType: String, hint: String)? {
        screenFailure(
            sessionDictionary: { CGSessionCopyCurrentDictionary() as? [String: Any] },
            displayIsAsleep: { CGDisplayIsAsleep(CGMainDisplayID()) != 0 }
        )
    }

    static func contractMatches(_ supplied: [String: String]?, expected: [String: Any]) -> Bool {
        guard let fingerprint = expected["sha256"] as? String,
              let version = expected["version"] as? String else { return false }
        return supplied?["sha256"] == fingerprint && supplied?["version"] == version
    }

    @MainActor
    static func handleVoiceControl(_ operation: String?, handler: (@MainActor (String) async -> [String: Any])?) async throws -> [String: Any] {
        guard let operation, ["status", "start", "stop"].contains(operation) else {
            throw RPCMethodError(code: -32602, message: "voice_control operation must be status, start or stop")
        }
        guard let handler else { throw RPCMethodError(code: -32001, message: "Samantha control unavailable") }
        return await handler(operation)
    }

    @MainActor
    func handle(_ request: JSONRPCRequest) async -> JSONRPCResponse {
        if request.method != "runtime_contract" && !testSkipRuntimeContract {
            let supplied: [String: String]? = request.param("runtimeContract")
            guard Self.contractMatches(supplied, expected: runtimeContract) else {
                return .error(id: request.id, code: -32010,
                              message: "RUNTIME_CONTRACT_FAILED: stale client or unverified service; rebuild, sync and reconnect")
            }
        }
        // Validation is pure. Refuse malformed plans before permission refresh,
        // screen checks, or even starting a cursor action.
        if request.method == "execute_plan" {
            let raw = request.rawParams ?? request.params?.mapValues(\.value)
            if let failure = PlanArgumentValidation.validate(raw) {
                return .success(id: request.id, [
                    "ok": false, "dispatched": false, "error_type": "invalid_argument",
                    "error": failure.message, "results": [[String: Any]](),
                ] as [String: Any])
            }
            if (request.param("validate_only") as Bool?) == true {
                return .success(id: request.id, ["ok": true, "validated": true, "dispatched": false])
            }
        }
        if Self.cursorControlMethods.contains(request.method) {
            do {
                return .success(id: request.id, try handleCursorControl(request))
            } catch let e as RPCMethodError {
                return .error(id: request.id, code: e.code, message: e.message, errorType: e.errorType, hint: e.hint)
            } catch {
                return .error(id: request.id, code: -32603, message: error.localizedDescription)
            }
        }
        if request.method != "runtime_contract", let p = missingPermission(request.method) {
            // Revoked/missing consent: fail fast instead of hanging on AX / HID calls.
            await MainActor.run { PermissionCenter.shared.refresh() }
            return .error(id: request.id, code: PermissionGate.errorCode, message: PermissionGate.message(p))
        }
        // ponytail: desktop input is one shared resource; split lanes only if
        // independent displays become a measured concurrent use case.
        while requestRunning {
            try? await Task.sleep(nanoseconds: 20_000_000)
        }
        requestRunning = true
        defer { requestRunning = false }
        // Action bracket: the idle-hide countdown starts only after the whole
        // request (glide, landing gate, press) returned — never mid-press.
        let isAction = Self.movesTip(request)
        cursorOverlay.applySpeed(request.param("speed"))
        if isAction { cursorOverlay.beginAction(request.method) }
        defer { if isAction { cursorOverlay.endAction(request.method) } }
        do {
            if Self.appWindowMethods.contains(request.method), let failure = screenFailureCheck() {
                throw RPCMethodError(code: -32002, message: failure.hint, errorType: failure.errorType, hint: failure.hint)
            }
            let result = try await dispatch(request)
            return .success(id: request.id, result)
        } catch let e as RPCMethodError {
            return .error(id: request.id, code: e.code, message: e.message, errorType: e.errorType, hint: e.hint)
        } catch {
            return .error(id: request.id, code: -32603, message: error.localizedDescription)
        }
    }

    @MainActor
    private func dispatch(_ req: JSONRPCRequest) async throws -> Any {
        // Per-request landing contract (requests are serialized above).
        lastLanding = nil
        allowUnlanded = (req.param("allow_unlanded") as Bool?) == true
        if let raw: String = req.param("speed"),
           let profile = ACUSpeedProfile(rawValue: raw.lowercased()),
           profile != cursorOverlay.speedProfile {
            cursorOverlay.applySpeed(raw)
        }
        currentSpeed = ActionSpeed.parse(cursorOverlay.speedProfile.rawValue)
        // Step methods called directly use the same schema table as plan steps.
        if let failure = PlanArgumentValidation.validateMethod(req.method, req.rawParams ?? req.params?.mapValues(\.value)) {
            return [
                "ok": false, "dispatched": false, "error_type": "invalid_argument",
                "error": failure.message,
            ] as [String: Any]
        }
        let value = try await route(req)
        // Every input result reports how the tip landed before its press.
        if var dict = value as? [String: Any], dict["cursor_landing"] == nil,
           let landing = lastLanding {
            dict["cursor_landing"] = landing.dict
            return dict
        }
        return value
    }

    @MainActor
    private func route(_ req: JSONRPCRequest) async throws -> Any {
        switch req.method {
        case "voice_control":
            return try await Self.handleVoiceControl(req.param("operation"), handler: voiceControl)
        case "local_sessions":
            let includeIdle: Bool = req.param("include_idle") ?? true
            let includeProbes: Bool = req.param("include_probes") ?? true
            let limit = req.paramInt("limit") ?? 50
            return await Task.detached(priority: .utility) {
                IslandLocalHarnessScanner.sessions(includeIdle: includeIdle, includeProbes: includeProbes, limit: limit)
            }.value
        case "runtime_contract":
            return runtimeContract
        case "system_volume":
            return await SystemVolume.adjust(req.param("direction") ?? "read")
        case "credential_request":
            return CredentialEntryController.shared.request(req.params?.filter { $0.key != "runtimeContract" }.mapValues { $0.value } ?? [:])
        case "credential_status":
            return CredentialEntryController.shared.status(req.param("request_id") ?? "")
        case "credential_cancel":
            return CredentialEntryController.shared.cancel(req.param("request_id") ?? "")
        case "list_apps":
            return appResolver.listApps()

        case "get_app_state":
            return try await handleGetAppState(req)

        case "click":
            return try await handleClick(req)

        case "press_key":
            return try await handlePressKey(req)

        case "hold_key":
            return try await handleHoldKey(req)

        case "type_text":
            return try await handleTypeText(req)

        case "scroll":
            return try await handleScroll(req)

        case "set_value":
            return try await handleSetValue(req)

        case "select_text":
            return try await handleSelectText(req)

        case "perform_secondary_action":
            return try await handleSecondaryAction(req)

        case "drag":
            return try await handleDrag(req)

        case "open_item":
            return try await handleOpenItem(req)

        case "execute_plan":
            return try await handleExecutePlan(req)

        case "takeover_probe":
            // Sequential MCP plans: mark after a step, check before the next.
            switch req.param("op") as String? {
            case "mark":
                takeoverGuard.noteStepFinished()
                return ["ok": true] as [String: Any]
            case "check":
                return ["ok": true, "user_takeover": takeoverGuard.userInputSincePreviousStep()] as [String: Any]
            default:
                throw RPCMethodError(code: -32602, message: "takeover_probe op must be mark or check")
            }

        case "wait":
            return try await handleWait(req)

        case "wait_for_ui_change":
            return try await handleWaitForUIChange(req)

        case "hide_agent_cursor":
            cursorOverlay.hide()
            return ["ok": true] as [String: Any]

        case "open_settings":
            // CLI entry (`macos-cua settings [pane]`): the one settings window, at the asked pane.
            let raw: String = req.param("pane") ?? ""
            guard let tab = SettingsTab.forPane(raw) else {
                throw RPCMethodError(code: -32602, message: "unknown pane: \(raw)")
            }
            // Report the pane actually shown (no pane = the window's last pane).
            let shown: String = await MainActor.run {
                if SettingsTab.opensMore(raw) {
                    IslandSettingsStore.shared.set(true, for: IslandSettingsSchema.moreExpanded)
                }
                IslandSettingsWindowController.shared.showSettings(tab: tab)
                return IslandSettingsWindowController.shared.nav.tab.rawValue
            }
            return ["ok": true, "pane": shown] as [String: Any]

        default:
            throw RPCMethodError(
                code: -32601,
                message: "Method not found: \(req.method)"
            )
        }
    }

    @MainActor
    private func handleCursorControl(_ req: JSONRPCRequest) throws -> Any {
        if req.method == "configure_cursor" {
            let ms = req.paramInt("idle_hide_ms")
            let style: String? = req.param("motion_style")
            let recording: Bool? = req.param("recording")
            guard ms != nil || style != nil || recording != nil else {
                throw RPCMethodError(
                    code: -32602,
                    message: "configure_cursor needs idle_hide_ms, motion_style or recording"
                )
            }
            if let ms { try cursorOverlay.configure(idleHideMs: ms) }
            if style != nil || recording != nil {
                try cursorOverlay.configure(motionStyle: style, recording: recording)
            }
        }
        var d = cursorOverlay.status(includeEvents: (req.param("events") as Bool?) == true)
        d["ok"] = true
        return d
    }

    @MainActor
    private func handleExecutePlan(_ req: JSONRPCRequest) async throws -> Any {
        // A plan is one step of a longer agent task: the cursor stays visible
        // across plans until session end, explicit hide, or the idle safety net.
        let app: String = req.param("app")!
        let steps: [Any] = req.param("steps")!
        let pin = try req.paramCGWindowID("windowId", "window_id")
        let before = await planState(app: app, windowID: pin)
        let resumeFrom: Int = req.paramInt("resume_from") ?? 0
        let planSpeed = cursorOverlay.speedProfile.rawValue
        var results: [[String: Any]] = []
        let stoppedStep = try await PlanTakeover.run(
            stepCount: steps.count, resumeFrom: resumeFrom, monitor: takeoverGuard,
            isPassive: { index in (steps[index] as? [String: Any])?["method"] as? String == "wait" }
        ) { index in
            guard let step = steps[index] as? [String: Any],
                  let method = step["method"] as? String,
                  PlanArgumentValidation.methods.contains(method)
            else {
                return false
            }
            var params = step["params"] as? [String: Any] ?? [:]
            params["app"] = params["app"] ?? app
            params = Self.pinPlanParams(params, windowID: pin)
            if (req.param("allow_unlanded") as Bool?) == true {
                params["allow_unlanded"] = params["allow_unlanded"] ?? true
            }
            params["speed"] = params["speed"] ?? planSpeed
            // Plans verify once at the end. Skip per-step click settle so a
            // batched click/type/Enter stays cheaper than three separate acts.
            params["skip_settle"] = true
            // Never skip target/cursor safety, even inside a batch. Balanced
            // and fast animate asynchronously through the same gate.
            let child = JSONRPCRequest(
                jsonrpc: "2.0",
                method: method,
                params: params.mapValues(AnyCodable.init),
                id: nil
            )
            let value: Any
            do {
                value = try await dispatch(child)
            } catch let e as RPCMethodError {
                // Step threw (refused press, unmatched/ambiguous/weak label, ...):
                // stop the plan but return earlier step results so callers see
                // which steps already ran and do not replay them.
                var failure: [String: Any] = [
                    "ok": false, "error": e.message, "method": method,
                    "dispatched": false, "step": index + 1,
                ]
                if e.code == Self.cursorNotLandedCode {
                    failure["error_code"] = "CURSOR_NOT_LANDED"
                }
                if let errorType = e.errorType {
                    failure["error_type"] = errorType
                }
                results.append(failure)
                return false
            }
            var result = value as? [String: Any] ?? ["ok": false, "error": "invalid step result"]
            if result["dispatched"] == nil {
                result["dispatched"] = result["ok"] as? Bool != false && result["error"] == nil
            }
            if method == "get_app_state" && result["error"] == nil {
                result["ok"] = true
                result["method"] = "focus"
            }
            results.append(result)
            return !(result["ok"] as? Bool == false || result["error"] != nil)
        }
        let after = await planState(app: app, windowID: pin)
        var response: [String: Any] = [
            "ok": stoppedStep == nil && resumeFrom + results.count == steps.count
                && results.allSatisfy { $0["ok"] as? Bool == true },
            "before": before,
            "after": after,
            "results": results,
        ]
        if resumeFrom > 0 { response["resumed_from"] = resumeFrom }
        if let stoppedStep {
            response["ok"] = false
            response["error_type"] = PlanTakeover.errorType
            response["error"] = "user_takeover: paused before step \(stoppedStep)"
            response["completed_steps"] = stoppedStep
            response["stopped_step"] = stoppedStep
            response["resume_from"] = stoppedStep
            response["hint"] = PlanTakeover.hint(stoppedStep: stoppedStep)
            response["dispatched"] = stoppedStep > 0
        } else if let failed = results.firstIndex(where: { $0["ok"] as? Bool != true || $0["error"] != nil }) {
            response["failed_step"] = resumeFrom + failed + 1
            response["dispatched"] = results[..<failed].contains { $0["dispatched"] as? Bool == true }
        }
        return response
    }

    @MainActor
    private func planState(app: String, windowID: CGWindowID? = nil) async -> [String: Any] {
        // includeElements so compact expect.value can verify fields after mutations
        // (Codex r8 major 2). Screenshots stay off — planState must skip capture.
        // The enclosing plan windowId is part of the observation, not only the steps.
        var params: [String: AnyCodable] = [
            "app": AnyCodable(app),
            "disableDiff": AnyCodable(true),
            "includeScreenshot": AnyCodable(false),
            "includeElements": AnyCodable(true),
        ]
        if let windowID, windowID != 0 {
            params["windowId"] = AnyCodable(Int(windowID))
        }
        let request = JSONRPCRequest(
            jsonrpc: "2.0",
            method: "get_app_state",
            params: params,
            id: nil
        )
        do {
            return try await handleGetAppState(request) as? [String: Any] ?? [:]
        } catch let error as RPCMethodError where error.code == -32001 {
            return ["text": "", "running": false]
        } catch {
            return ["text": "", "error": error.localizedDescription]
        }
    }

    /// Optional caller-pinned CGWindowID (windowId / window_id). When set,
    /// action RPCs must not re-resolve to a different focused window.
    /// Invalid integers are an RPC error, never a trapping UInt32 conversion.
    private func pinnedWindowID(_ req: JSONRPCRequest) throws -> CGWindowID? {
        try req.paramCGWindowID("windowId", "window_id")
    }

    /// Copy the enclosing plan pin onto a child that did not set its own.
    static func pinPlanParams(_ params: [String: Any], windowID: CGWindowID?) -> [String: Any] {
        var params = params
        guard let windowID, windowID != 0 else { return params }
        if params["windowId"] == nil && params["window_id"] == nil {
            params["windowId"] = Int(windowID)
        }
        return params
    }

    /// Index actions must target the pinned window — never another window's tree.
    private func requirePinnedAXWindow(_ resolved: ResolvedApp) throws {
        guard resolved.windowID != 0 else { return }
        guard axTree.hasPinnedAXWindow(
            axApp: resolved.axApp, windowID: resolved.windowID
        ) else {
            throw RPCMethodError(
                code: -32002,
                message: "Pinned AX window \(resolved.windowID) not found; refusing fallback to focused/first window"
            )
        }
    }


    @MainActor
    private func handleWait(_ req: JSONRPCRequest) async throws -> Any {
        let seconds = min(max(req.paramDouble("seconds") ?? 0, 0), 45)
        try await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
        return ["ok": true, "method": "wait", "wait": seconds] as [String: Any]
    }

    @MainActor
    private func handleWaitForUIChange(_ req: JSONRPCRequest) async throws -> Any {
        guard let app: String = req.param("app") else {
            throw RPCMethodError(code: -32602, message: "Missing 'app' parameter")
        }
        let timeout = min(max(req.paramDouble("timeout") ?? 2.0, 0), 5)
        let pollMs = min(max(req.paramInt("poll_ms") ?? 50, 10), 50)
        let baseline: String? = req.param("baseline")
        let resolved = try appResolver.resolve(
            app, raiseForInput: false, windowID: pinnedWindowID(req), launchIfMissing: false
        )
        try requirePinnedAXWindow(resolved)
        func snapshot() -> AXSnapshot {
            axTree.walk(
                axApp: resolved.axApp,
                windowID: resolved.windowID,
                maxElements: req.paramInt("maxElements") ?? 1000,
                disableDiff: true,
                pid: resolved.pid,
                bundleID: resolved.bundleID
            )
        }
        var current = snapshot()
        let initial = baseline ?? current.markdown
        let start = ProcessInfo.processInfo.systemUptime
        let waited = await settleEngine.waitForChange(
            app: resolved.axApp,
            pid: resolved.pid,
            timeout: timeout,
            pollInterval: Double(pollMs) / 1000.0
        ) {
            current = snapshot()
            return current.markdown != initial
        }
        try requirePinnedAXWindow(resolved)
        var result: [String: Any] = [
            "ok": true,
            "changed": waited.changed,
            "windowId": Int(resolved.windowID),
            "text": current.markdown,
            "elementCount": current.elements.count,
            "elapsed_ms": Int(((ProcessInfo.processInfo.systemUptime - start) * 1000).rounded()),
            "notifications": waited.notifications,
            "elements": current.elements.map(Self.elementDict),
        ]
        if let frame = current.windowFrame {
            result["windowWidth"] = frame.width
            result["windowHeight"] = frame.height
            result["windowFrame"] = Self.frameDict(frame)
        }
        return result
    }

    @MainActor
    private func handleOpenItem(_ req: JSONRPCRequest) async throws -> Any {
        guard let app: String = req.param("app") else {
            throw RPCMethodError(code: -32602, message: "Missing app")
        }
        let path: String? = req.param("path")
        let rawURL: String? = req.param("url")
        guard (path == nil) != (rawURL == nil) else {
            throw RPCMethodError(code: -32602, message: "Pass exactly one of path or url")
        }

        let target: URL
        if let path {
            guard path.hasPrefix("/") else {
                throw RPCMethodError(code: -32602, message: "Path must be absolute")
            }
            let standardized = URL(fileURLWithPath: path).standardizedFileURL
            guard FileManager.default.fileExists(atPath: standardized.path) else {
                throw RPCMethodError(code: -32602, message: "Path does not exist: \(standardized.path)")
            }
            target = standardized
        } else if let rawURL, let parsed = URL(string: rawURL), parsed.scheme != nil {
            target = parsed
        } else {
            throw RPCMethodError(code: -32602, message: "URL must include a scheme")
        }

        if (req.param("reveal") as Bool?) == true, target.isFileURL {
            NSWorkspace.shared.activateFileViewerSelecting([target])
            return ["ok": true, "method": "workspace-reveal", "path": target.path]
        }

        guard let applicationURL = appResolver.applicationURL(named: app)
            ?? NSWorkspace.shared.urlForApplication(withBundleIdentifier: app)
        else {
            throw RPCMethodError(code: -32602, message: "Application not found: \(app)")
        }
        let configuration = NSWorkspace.OpenConfiguration()
        configuration.activates = true
        let running = try await withCheckedThrowingContinuation {
            (continuation: CheckedContinuation<NSRunningApplication?, Error>) in
            NSWorkspace.shared.open(
                [target],
                withApplicationAt: applicationURL,
                configuration: configuration
            ) { applications, error in
                if let error {
                    continuation.resume(throwing: error)
                } else {
                    continuation.resume(returning: applications)
                }
            }
        }
        return [
            "ok": true,
            "method": "workspace-open",
            "app": app,
            "path": target.isFileURL ? target.path : target.absoluteString,
            "pid": running.map { Int($0.processIdentifier) } as Any,
        ] as [String: Any]
    }

    // MARK: - get_app_state

    @MainActor
    private func handleGetAppState(_ req: JSONRPCRequest) async throws -> Any {
        guard let app: String = req.param("app") else {
            throw RPCMethodError(code: -32602, message: "Missing 'app' parameter")
        }
        let disableDiff: Bool = req.param("disableDiff") ?? false
        let raiseForInput: Bool = req.param("raiseForInput") ?? false
        let includeScreenshot: Bool = req.param("includeScreenshot") ?? true
        let t0 = ProcessInfo.processInfo.systemUptime
        // A state read must not resurrect a process that a preceding close action just ended.
        let resolved0 = try appResolver.resolve(
            app, raiseForInput: raiseForInput, windowID: pinnedWindowID(req), launchIfMissing: false
        )
        var resolved = resolved0
        let t1 = ProcessInfo.processInfo.systemUptime
        var snapshot = axTree.walk(
            axApp: resolved.axApp,
            windowID: resolved.windowID,
            maxElements: req.paramInt("maxElements") ?? 80,
            disableDiff: disableDiff,
            pid: resolved.pid,
            bundleID: resolved.bundleID
        )
        let enrich = axTree.lastEnrichMethod
        let t2 = ProcessInfo.processInfo.systemUptime
        var screenshotPath: String?
        var captureCached = false
        var captureRetry = false
        if includeScreenshot {
            var shot = await screenshotCapture.capture(
                windowID: resolved.windowID,
                axBounds: snapshot.windowFrame
            )
            screenshotPath = shot.path
            captureCached = shot.cached
            if screenshotPath == nil {
                captureRetry = true
                try await Task.sleep(nanoseconds: 120_000_000)
                resolved = try appResolver.resolve(
                    app, raiseForInput: raiseForInput, windowID: pinnedWindowID(req), launchIfMissing: false
                )
                snapshot = axTree.walk(
                    axApp: resolved.axApp,
                    windowID: resolved.windowID,
                    maxElements: req.paramInt("maxElements") ?? 80,
                    disableDiff: disableDiff,
                    pid: resolved.pid,
                    bundleID: resolved.bundleID
                )
                shot = await screenshotCapture.capture(
                    windowID: resolved.windowID,
                    axBounds: snapshot.windowFrame
                )
                screenshotPath = shot.path
                captureCached = shot.cached
            }
        }
        let t3 = ProcessInfo.processInfo.systemUptime

        var result: [String: Any] = [
            "app": resolved.name,
            "pid": Int(resolved.pid),
            "windowId": Int(resolved.windowID),
            "windowTitle": resolved.windowTitle as Any,
            "text": snapshot.markdown,
            "elementCount": snapshot.elements.count,
            "axTrusted": AXIsProcessTrusted(),
            "screenCapture": CGPreflightScreenCaptureAccess(),
            "timings_ms": [
                "resolve": Int(((t1 - t0) * 1000).rounded()),
                "walk": Int(((t2 - t1) * 1000).rounded()),
                "capture": Int(((t3 - t2) * 1000).rounded()),
                "capture_retry": captureRetry,
                "capture_cached": captureCached,
            ] as [String: Any],
        ]
        if let frame = snapshot.windowFrame {
            result["windowWidth"] = frame.width
            result["windowHeight"] = frame.height
        }
        if (req.param("includeElements") as Bool?) == true {
            // Structured view of the SAME walk the input methods index into.
            result["elements"] = snapshot.elements.map(Self.elementDict)
            if let frame = snapshot.windowFrame {
                result["windowFrame"] = Self.frameDict(frame)
            }
        }
        if let enrich {
            result["ax_enrich"] = enrich
        }
        if let screenshotPath {
            result["screenshot"] = ["url": "file://\(screenshotPath)"]
        }
        if raiseForInput {
            try await syncCursorToWindow(resolved: resolved, snapshot: snapshot, gate: false)
            result["cursor_landing"] = lastLanding?.dict as Any
        }
        return result
    }

    static func frameDict(_ r: CGRect) -> [String: Any] {
        ["x": Double(r.origin.x), "y": Double(r.origin.y),
         "w": Double(r.width), "h": Double(r.height)]
    }

    static func elementDict(_ e: AXElement) -> [String: Any] {
        [
            "element_index": e.index,
            "role": e.role,
            "label": e.label as Any,
            "value": e.value as Any,
            "frame": frameDict(e.frame),
            "actions": e.actions,
            "parent_index": e.parentIndex as Any,
            "depth": e.depth,
        ]
    }

    /// Walk bound for index-addressed input: always include the index so a
    /// snapshot taken with a larger maxElements stays addressable.
    static func walkBound(for index: Int?) -> Int {
        max(80, (index ?? 0) + 1)
    }

    // MARK: - Cursor sync (agent pointer follows every input surface)

    /// Last tip landing (reported on click results as `cursor_landing`).
    private var lastLanding: CursorOverlay.Landing?
    /// Caller opted in (`allow_unlanded: true`) to press blind when the tip
    /// cannot be confirmed; the result then carries cursor_landing.landed=false.
    private var allowUnlanded = false
    /// Test hook: force the pre-dispatch hit-test to miss.
    var testForceHitTestMiss = false
    var testWindowOnscreen: Bool?
    /// Test hook: window-ID lookup failed. `axBelongs` nil means the AX parent walk is unknown.
    var testHitLookupFailed = false
    var testHitAXBelongs: Bool?
    var testHitPID: pid_t = 0
    var testHitResolvedWindowID: CGWindowID?
    /// Test hook: unit tests have no bundled runtime contract.
    var testSkipRuntimeContract = false
    /// Production permission check. Tests replace this so the hit-test gate
    /// does not depend on the host's Accessibility grant.
    var missingPermission: (String) -> ACUPermission? = { PermissionGate.missing(for: $0) }
    /// Production screen and session check. Tests replace this so a locked
    /// or sleeping host cannot hide the hit-test result.
    var screenFailureCheck: () -> (errorType: String, hint: String)? = { MethodRouter.currentScreenFailure() }

    /// Error code for a press refused because the tip did not land.
    static let cursorNotLandedCode = -32010

    @MainActor
    private func syncCursorToPoint(
        _ point: CGPoint,
        windowID: CGWindowID,
        axBounds: CGRect?,
        targetSize: CGSize? = nil,
        gate: Bool = true
    ) async throws -> CGPoint {
        // Tip lands (confirmed: final frame + measured origin + drawn frame)
        // before any press. Unconfirmed after one in-place retry → the press is
        // REFUSED (fail loud) unless the caller opted in with allow_unlanded.
        if !ActTiming.waitsForOverlay(cursorOverlay.speedProfile) {
            // Balanced/fast: the real action must not wait on the overlay.
            // Safety is the pre-dispatch target check, not a fabricated landing.
            let aimed = cursorOverlay.aimPoint(
                screenPoint: point, windowID: windowID, axBounds: axBounds
            )
            if gate {
                try requireSafeTarget(
                    point: aimed, windowID: windowID, axBounds: axBounds, elementFrame: nil
                )
            }
            lastLanding = CursorOverlay.Landing(
                point: aimed, landed: false, method: "async",
                errorPt: 0, waitMs: 0, presented: nil
            )
            cursorOverlay.glideInBackground(
                screenPoint: point, windowID: windowID,
                axBounds: axBounds, targetSize: targetSize
            )
            return aimed
        }
        let landing = await cursorOverlay.glideAndLand(
            screenPoint: point,
            windowID: windowID,
            axBounds: axBounds,
            targetSize: targetSize
        )
        lastLanding = landing
        if gate { try requireLanded(landing) }
        // Landing proves the overlay drew. It does not prove the window under
        // the point is the target, so the hit gate still runs before the press.
        if gate {
            try requireSafeTarget(
                point: landing.point, windowID: windowID, axBounds: axBounds, elementFrame: nil
            )
        }
        await cursorOverlay.dwellBeforeAct()
        return landing.point
    }

    @MainActor
    func requireSafeTarget(
        point: CGPoint,
        windowID: CGWindowID,
        axBounds: CGRect?,
        elementFrame: CGRect?
    ) throws {
        if allowUnlanded { return }
        let window = axBounds ?? cursorOverlay.windowBounds(windowID)
        let onscreen = testWindowOnscreen ?? cursorOverlay.windowIsOnscreen(windowID)
        let hit = !testForceHitTestMiss && (hitTestMatchesProbe(windowID: windowID) ?? hitTestMatches(point: point, windowID: windowID))
        if let reason = DispatchGate.refusal(
            window: window, point: point, element: elementFrame,
            windowOnscreen: onscreen, hitMatches: hit
        ) {
            throw RPCMethodError(
                code: Self.cursorNotLandedCode,
                message: "CURSOR_NOT_LANDED: \(reason); press NOT sent. "
                    + "Hint: bring the target on screen, or pass allow_unlanded:true for a blind press."
            )
        }
    }

    @MainActor
    private func hitTestMatches(point: CGPoint, windowID: CGWindowID) -> Bool {
        let system = AXUIElementCreateSystemWide()
        var hit: AXUIElement?
        let err = AXUIElementCopyElementAtPosition(system, Float(point.x), Float(point.y), &hit)
        guard err == .success, let hit else { return false }
        var wid: CGWindowID = 0
        let resolved: CGWindowID? = (_CGSGetWindowID(hit, &wid) == .success && wid != 0) ? wid : nil
        let belongs: Bool? = resolved == nil ? inputActions.elementBelongsToWindow(hit, windowID: windowID) : nil
        return DispatchGate.hitAllowsPress(
            targetWindowID: windowID,
            resolvedWindowID: resolved,
            elementBelongsToTarget: belongs
        )
    }

    /// Probe path used by tests. Kept next to the live lookup so the gate
    /// decision stays in one function.
    private func hitTestMatchesProbe(windowID: CGWindowID) -> Bool? {
        guard testHitLookupFailed || testHitResolvedWindowID != nil else { return nil }
        return DispatchGate.hitAllowsPress(
            targetWindowID: windowID,
            resolvedWindowID: testHitLookupFailed ? nil : testHitResolvedWindowID,
            elementBelongsToTarget: testHitAXBelongs
        )
    }

    @MainActor
    private func requireLanded(_ landing: CursorOverlay.Landing) throws {
        if landing.landed || allowUnlanded { return }
        let render = landing.presented.map { "\($0.dict)" } ?? "none"
        throw RPCMethodError(
            code: Self.cursorNotLandedCode,
            message: "CURSOR_NOT_LANDED: agent cursor did not land after one retry "
                + "(method=\(landing.method) error_pt=\(landing.errorPt) wait_ms=\(landing.waitMs) render=\(render)); "
                + "press NOT sent. Hint: wake/unlock the display or check Screen Recording/overlay, then retry; "
                + "only if a blind press is acceptable pass allow_unlanded:true (result reports cursor_landing.landed=false)."
        )
    }

    static func aim(_ element: CGRect, in window: CGRect?) -> CGPoint {
        guard let window, window.width > 0, window.height > 0 else {
            return CGPoint(x: element.midX, y: element.midY)
        }
        return DispatchGate.visibleAim(window: window, element: element)
    }

    /// Input with no window frame cannot show a tip: same contract as a miss.
    @MainActor
    private func requireWindowFrame(_ snapshot: AXSnapshot) throws {
        if let frame = snapshot.windowFrame, frame.width > 0, frame.height > 0 { return }
        if allowUnlanded { return }
        throw RPCMethodError(
            code: Self.cursorNotLandedCode,
            message: "CURSOR_NOT_LANDED: target window has no frame, the agent cursor cannot land; press NOT sent. "
                + "Hint: bring the window on screen, or pass allow_unlanded:true for a blind press."
        )
    }

    @MainActor
    private func syncCursorToElement(
        _ element: AXElement,
        resolved: ResolvedApp,
        snapshot: AXSnapshot
    ) async throws {
        let point = Self.aim(element.frame, in: snapshot.windowFrame)
        if !ActTiming.waitsForOverlay(cursorOverlay.speedProfile) {
            try requireSafeTarget(
                point: point, windowID: resolved.windowID,
                axBounds: snapshot.windowFrame, elementFrame: element.frame
            )
        }
        _ = try await syncCursorToPoint(
            point,
            windowID: resolved.windowID,
            axBounds: snapshot.windowFrame,
            targetSize: element.frame.size
        )
    }

    @MainActor
    private func syncCursorToWindow(
        resolved: ResolvedApp,
        snapshot: AXSnapshot,
        gate: Bool = true
    ) async throws {
        if gate { try requireWindowFrame(snapshot) }
        guard let frame = snapshot.windowFrame,
              frame.width > 0, frame.height > 0 else {
            // Only reachable for a gated press with allow_unlanded:true (or an
            // ungated observe): the press must still report landed:false.
            if gate {
                lastLanding = CursorOverlay.Landing(
                    point: .zero, landed: false, method: "no_window_frame",
                    errorPt: 0, waitMs: 0, presented: nil
                )
            }
            return
        }
        _ = try await syncCursorToPoint(
            CGPoint(x: frame.midX, y: frame.midY),
            windowID: resolved.windowID,
            axBounds: frame,
            targetSize: frame.size,
            gate: gate
        )
    }

    @MainActor
    private func syncCursorToFocusedInput(
        resolved: ResolvedApp,
        snapshot: AXSnapshot
    ) async throws {
        var ref: CFTypeRef?
        AXUIElementCopyAttributeValue(
            resolved.axApp, kAXFocusedUIElementAttribute as CFString, &ref
        )
        if let ref,
           let frame = Self.axQuartzFrame(ref as! AXUIElement),
           frame.width > 0, frame.height > 0 {
            _ = try await syncCursorToPoint(
                CGPoint(x: frame.midX, y: frame.midY),
                windowID: resolved.windowID,
                axBounds: snapshot.windowFrame,
                targetSize: frame.size
            )
            return
        }
        let textRoles: Set<String> = [
            "AXTextField", "AXTextArea", "AXComboBox", "AXSearchField",
        ]
        if let field = snapshot.elements.first(where: { textRoles.contains($0.role) }) {
            try await syncCursorToElement(field, resolved: resolved, snapshot: snapshot)
            return
        }
        try await syncCursorToWindow(resolved: resolved, snapshot: snapshot)
    }

    private static func axQuartzFrame(_ el: AXUIElement) -> CGRect? {
        var posRef: CFTypeRef?
        var sizeRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(
            el, kAXPositionAttribute as CFString, &posRef
        ) == .success,
              AXUIElementCopyAttributeValue(
                  el, kAXSizeAttribute as CFString, &sizeRef
              ) == .success,
              let posVal = posRef,
              let sizeVal = sizeRef
        else { return nil }
        var pos = CGPoint.zero
        var size = CGSize.zero
        AXValueGetValue(posVal as! AXValue, .cgPoint, &pos)
        AXValueGetValue(sizeVal as! AXValue, .cgSize, &size)
        guard size.width > 0, size.height > 0 else { return nil }
        return CGRect(origin: pos, size: size)
    }

    // MARK: - click
    static func describeClickCandidates(_ candidates: [AXElement]) -> String {
        candidates.prefix(5).map { el in
            "[\(el.index)] \(el.role) \"\((el.label ?? el.value ?? "").prefix(40))\""
        }.joined(separator: "; ")
    }

    /// Resolve a click target fail-closed: when a non-empty label is supplied,
    /// it MUST match an element in snapshot — never fall back to a blind x/y
    /// coordinate click (cgevent-click-pid) or an unverified element_index.
    static func resolveClickTarget(
        snapshot: AXSnapshot,
        label: String?,
        elementIndex: Int?,
        x: Double?,
        y: Double?,
        walker: AXTreeWalker,
        axTrusted: Bool = true
    ) throws -> (target: AXElement?, point: CGPoint) {
        if let rawLabel = label,
           !rawLabel.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            if let elementIndex {
                if let matched = walker.findElementByIndex(snapshot, index: elementIndex),
                   walker.elementMatchesLabel(matched, label: rawLabel) {
                    if walker.clickIndexAgrees(snapshot, element: matched, label: rawLabel) {
                        return (matched, Self.aim(matched.frame, in: snapshot.windowFrame))
                    }
                    throw RPCMethodError(
                        code: -32602,
                        message: "weak_match: element_index \(elementIndex) "
                            + Self.describeClickCandidates([matched])
                            + " matches label \(rawLabel) only loosely and is not its unique target."
                            + " Nothing clicked; retry with the exact label or the element_index of the intended control.",
                        errorType: "weak_match",
                        hint: "Retry with the exact label or the element_index of the intended control."
                    )
                }
            } else {
                switch walker.resolveClickLabel(snapshot, label: rawLabel) {
                case .match(let matched):
                    return (matched, Self.aim(matched.frame, in: snapshot.windowFrame))
                case .ambiguous(let candidates):
                    throw RPCMethodError(
                        code: -32602,
                        message: "ambiguous_target: label \(rawLabel) matches \(candidates.count) controls: "
                            + Self.describeClickCandidates(candidates)
                            + ". Nothing clicked; retry with element_index of the intended control.",
                        errorType: "ambiguous_target",
                        hint: "Retry with element_index of the intended control."
                    )
                case .weak(let candidate, let kind):
                    throw RPCMethodError(
                        code: -32602,
                        message: "weak_match: label \(rawLabel) matches only by \(kind): "
                            + Self.describeClickCandidates([candidate])
                            + ". Nothing clicked; retry with that exact label or its element_index.",
                        errorType: "weak_match",
                        hint: "Retry with the candidate's exact label or element_index."
                    )
                case .missing:
                    break
                }
            }
            throw RPCMethodError(
                code: -32602,
                message: "Label not found: \(rawLabel). elementCount=\(snapshot.elements.count) axTrusted=\(axTrusted). If the tree is AXUnknown, re-enable Accessibility for CUAService and relaunch."
            )
        }
        if let x, let y {
            return (nil, CGPoint(x: x, y: y))
        }
        if let elementIndex {
            if let matched = walker.findElementByIndex(snapshot, index: elementIndex) {
                return (matched, Self.aim(matched.frame, in: snapshot.windowFrame))
            }
            throw RPCMethodError(
                code: -32602,
                message: "Element index out of range: \(elementIndex). elementCount=\(snapshot.elements.count)"
            )
        }
        throw RPCMethodError(
            code: -32602,
            message: "No target: provide label, element_index, or x/y"
        )
    }


    @MainActor
    private func handleClick(_ req: JSONRPCRequest) async throws -> Any {
        guard let app: String = req.param("app") else {
            throw RPCMethodError(code: -32602, message: "Missing 'app' parameter")
        }
        let raiseForInput: Bool = req.param("raiseForInput") ?? true
        let resolved = try appResolver.resolve(app, raiseForInput: raiseForInput, windowID: pinnedWindowID(req))
        try requirePinnedAXWindow(resolved)
        screenshotCapture.invalidate()
        let elementIndex: Int? = req.paramInt("element_index")
        let cached = axTree.cachedSnapshot(windowID: resolved.windowID)
            .flatMap { snap in snap.elements.count > (elementIndex ?? -1) ? snap : nil }
        let freshWalk = {
            self.axTree.walk(
                axApp: resolved.axApp,
                windowID: resolved.windowID,
                maxElements: Self.walkBound(for: elementIndex),
                pid: resolved.pid,
                bundleID: resolved.bundleID
            )
        }
        var snapshot = cached ?? freshWalk()

        let label: String? = req.param("label")
        let x: Double? = req.paramDouble("x")
        let y: Double? = req.paramDouble("y")

        if let label, !label.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, elementIndex == nil {
            // A just-launched app may still be filling its AX tree, and the cached
            // snapshot can predate it: re-walk (up to ~1.2 s) before failing closed.
            var attempt = 0
            while axTree.findElementByLabel(snapshot, label: label) == nil, attempt < 4 {
                if attempt > 0 { try await Task.sleep(nanoseconds: 300_000_000) }
                snapshot = freshWalk()
                attempt += 1
            }
        }

        let resolvedTarget = try Self.resolveClickTarget(
            snapshot: snapshot,
            label: label,
            elementIndex: elementIndex,
            x: x,
            y: y,
            walker: axTree,
            axTrusted: AXIsProcessTrusted()
        )
        let target = resolvedTarget.target
        let clickPoint: CGPoint = {
            if target == nil, let x, let y {
                return ClickCoordinates.screenPoint(x: x, y: y, window: snapshot.windowFrame)
            }
            return resolvedTarget.point
        }()

        // Deliberate waits for the tip. Balanced/fast press as soon as the
        // target is resolved; the overlay trails the real event.
        try requireSafeTarget(
            point: clickPoint, windowID: resolved.windowID,
            axBounds: snapshot.windowFrame, elementFrame: target?.frame
        )
        let aimPoint = try await syncCursorToPoint(
            clickPoint,
            windowID: resolved.windowID,
            axBounds: snapshot.windowFrame,
            targetSize: target?.frame.size
        )
        try requireSafeTarget(
            point: aimPoint, windowID: resolved.windowID,
            axBounds: snapshot.windowFrame, elementFrame: target?.frame
        )

        let clickCount = max(1, min(req.paramInt("click_count") ?? 1, 3))
        let pressResult: [String: Any]
        if let target, clickCount == 1 {
            pressResult = inputActions.performPress(
                resolved, element: target, snapshot: snapshot
            )
        } else {
            pressResult = inputActions.coordinateClick(
                resolved: resolved, point: aimPoint, clickCount: clickCount
            )
        }

        let method = pressResult["method"] as? String
        if method == "ax-press" || method == "ax-click"
            || method == "ax-set-value" || method == "cgevent-click"
            || method == "cgevent-click-pid" {
            var result = pressResult
            result["cursor_landing"] = lastLanding?.dict as Any
            result["settled"] = [
                "settled": true,
                "elapsed_ms": 0,
                "notifications": 0,
                "reason": "ax-action",
            ]
            result["label"] = label as Any
            result["element_index"] = (target?.index ?? elementIndex) as Any
            return result
        }

        if (req.param("skip_settle") as Bool?) == true {
            var result = pressResult
            result["cursor_landing"] = lastLanding?.dict as Any
            result["settled"] = [
                "settled": true,
                "elapsed_ms": 0,
                "notifications": 0,
                "reason": "plan-step",
            ]
            result["label"] = label as Any
            result["element_index"] = (target?.index ?? elementIndex) as Any
            return result
        }

        // Settle. Balanced keeps timeout: 0.6 and minQuiet: 0.08.
        let settled = await settleEngine.waitForQuiescence(
            app: resolved.axApp,
            pid: resolved.pid,
            timeout: currentSpeed == .balanced ? 0.6 : currentSpeed.settleTimeout,
            minQuiet: currentSpeed == .balanced ? 0.08 : currentSpeed.settleMinQuiet
        )
        if settled.notifications > 0 {
            axTree.invalidateCaches()
        }

        var result = pressResult
        result["cursor_landing"] = lastLanding?.dict as Any
        result["settled"] = settled.dict
        result["label"] = label as Any
        result["element_index"] = (target?.index ?? elementIndex) as Any
        return result
    }

    // MARK: - Input methods

    @MainActor
    private func handlePressKey(_ req: JSONRPCRequest) async throws -> Any {
        guard let app: String = req.param("app"),
              let key: String = req.param("key")
        else {
            throw RPCMethodError(code: -32602, message: "Missing app or key")
        }
        let raiseForInput: Bool = req.param("raiseForInput") ?? true
        let resolved = try appResolver.resolve(app, raiseForInput: raiseForInput, windowID: pinnedWindowID(req))
        screenshotCapture.invalidate()
        let snapshot = axTree.walk(
            axApp: resolved.axApp,
            windowID: resolved.windowID,
            pid: resolved.pid,
            bundleID: resolved.bundleID
        )
        try await syncCursorToWindow(resolved: resolved, snapshot: snapshot)
        try recheckPinnedFocus(resolved)
        let pressed = inputActions.pressKey(resolved: resolved, key: key)
        let keyNorm = key.lowercased().replacingOccurrences(of: " ", with: "")
        if ["cmd+n", "command+n", "cmd+t", "command+t"].contains(keyNorm) {
            appResolver.invalidateWindowCache()
        }
        return pressed
    }

    /// After the cursor glide, the key must still be aimed at the pinned window.
    /// Focus can move to another window while the tip is in flight.
    @MainActor
    private func recheckPinnedFocus(_ resolved: ResolvedApp) throws {
        guard resolved.windowID != 0 else { return }
        let focused = appResolver.focusedCGWindowID(axApp: resolved.axApp)
        guard focused == resolved.windowID else {
            throw RPCMethodError(
                code: -32002,
                message: "pinned window \(resolved.windowID) is not focused after cursor landing"
                    + " (focused \(focused.map { String($0) } ?? "none")); key NOT sent"
            )
        }
    }

    @MainActor
    private func handleHoldKey(_ req: JSONRPCRequest) async throws -> Any {
        guard let app: String = req.param("app"),
              let key: String = req.param("key")
        else {
            throw RPCMethodError(code: -32602, message: "Missing app or key")
        }
        let seconds = min(max(req.paramDouble("seconds") ?? 0, 0.05), 10)
        let raiseForInput: Bool = req.param("raiseForInput") ?? true
        let resolved = try appResolver.resolve(app, raiseForInput: raiseForInput, windowID: pinnedWindowID(req))
        try requirePinnedAXWindow(resolved)
        screenshotCapture.invalidate()
        let snapshot = axTree.walk(
            axApp: resolved.axApp,
            windowID: resolved.windowID,
            pid: resolved.pid,
            bundleID: resolved.bundleID
        )
        try await syncCursorToWindow(resolved: resolved, snapshot: snapshot)
        try recheckPinnedFocus(resolved)
        return inputActions.holdKey(resolved: resolved, key: key, seconds: seconds)
    }

    @MainActor
    private func handleTypeText(_ req: JSONRPCRequest) async throws -> Any {
        guard let app: String = req.param("app"),
              let text: String = req.param("text")
        else {
            throw RPCMethodError(code: -32602, message: "Missing app or text")
        }
        let afterNew: Bool = req.param("after_new_document") ?? false
        let raiseForInput: Bool = req.param("raiseForInput") ?? true
        let resolved = try appResolver.resolve(
            app, raiseForInput: raiseForInput, preferFocusedWindow: afterNew,
            windowID: pinnedWindowID(req)
        )
        try requirePinnedAXWindow(resolved)
        screenshotCapture.invalidate()
        let snapshot = axTree.walk(
            axApp: resolved.axApp,
            windowID: resolved.windowID,
            pid: resolved.pid,
            bundleID: resolved.bundleID
        )
        let elementIndex: Int? = req.paramInt("element_index")
        let target = elementIndex.flatMap { axTree.findElementByIndex(snapshot, index: $0) }
        if elementIndex != nil && target == nil {
            throw RPCMethodError(
                code: -32602,
                message: "Element not found at index \(elementIndex ?? -1)"
            )
        }
        try await syncCursorToFocusedInput(resolved: resolved, snapshot: snapshot)
        return inputActions.typeText(
            resolved: resolved, text: text, afterNewDocument: afterNew, target: target
        )
    }

    @MainActor
    private func handleScroll(_ req: JSONRPCRequest) async throws -> Any {
        guard let app: String = req.param("app"),
              let direction: String = req.param("direction")
        else {
            throw RPCMethodError(code: -32602, message: "Missing app or direction")
        }
        // Background scroll must not activate or raise the target app.
        let resolved = try appResolver.resolve(
            app, raiseForInput: Self.raisesTargetApp(for: "scroll"), windowID: pinnedWindowID(req)
        )
        screenshotCapture.invalidate()
        let snapshot = axTree.walk(
            axApp: resolved.axApp,
            windowID: resolved.windowID,
            maxElements: Self.walkBound(for: req.paramInt("element_index")),
            pid: resolved.pid,
            bundleID: resolved.bundleID
        )
        let element: AXElement?
        if let idx: Int = req.paramInt("element_index") {
            element = axTree.findElementByIndex(snapshot, index: idx)
        } else {
            element = nil
        }
        if (req.param("feedback_only") as Bool?) == true {
            // Native AX scrolling can move the document without posting a wheel
            // event. Show feedback for the already verified move; never scroll
            // a second time, activate an app, or pretend an offscreen tip landed.
            try requirePinnedAXWindow(resolved)
            guard let frame = snapshot.windowFrame, frame.width > 0, frame.height > 0,
                  cursorOverlay.windowIsOnscreen(resolved.windowID) else {
                return ["ok": false, "feedback_only": true, "dispatched": false,
                        "error": "scroll target is not on screen"]
            }
            let point = Self.aim(element?.frame ?? frame, in: frame)
            _ = try await syncCursorToPoint(
                point, windowID: resolved.windowID, axBounds: frame,
                targetSize: element?.frame.size ?? frame.size, gate: false
            )
            cursorOverlay.scrollNudge(direction: direction)
            return ["ok": true, "feedback_only": true, "dispatched": false]
        }
        if let element {
            try await syncCursorToElement(element, resolved: resolved, snapshot: snapshot)
        } else {
            try await syncCursorToWindow(resolved: resolved, snapshot: snapshot)
        }
        let pages: Int = req.paramInt("pages") ?? 1
        return inputActions.scroll(
            resolved: resolved,
            element: element,
            direction: direction,
            pages: pages,
            windowFrame: snapshot.windowFrame
        )
    }

    @MainActor
    private func handleSetValue(_ req: JSONRPCRequest) async throws -> Any {
        guard let app: String = req.param("app"),
              let idx = req.paramInt("element_index"),
              let value: String = req.param("value")
        else {
            throw RPCMethodError(code: -32602, message: "Missing app, element_index, or value")
        }
        let resolved = try appResolver.resolve(app, raiseForInput: true, windowID: pinnedWindowID(req))
        try requirePinnedAXWindow(resolved)
        screenshotCapture.invalidate()
        let snapshot = axTree.walk(
            axApp: resolved.axApp,
            windowID: resolved.windowID,
            maxElements: Self.walkBound(for: idx),
            pid: resolved.pid,
            bundleID: resolved.bundleID
        )
        guard let element = axTree.findElementByIndex(snapshot, index: idx) else {
            throw RPCMethodError(code: -32602, message: "Element not found at index \(idx)")
        }
        try await syncCursorToElement(element, resolved: resolved, snapshot: snapshot)
        return inputActions.setValue(
            resolved: resolved, element: element, value: value
        )
    }

    @MainActor
    private func handleSelectText(_ req: JSONRPCRequest) async throws -> Any {
        guard let app: String = req.param("app"),
              let idx = req.paramInt("element_index"),
              let text: String = req.param("text")
        else {
            throw RPCMethodError(code: -32602, message: "Missing required params")
        }
        let resolved = try appResolver.resolve(app, raiseForInput: true, windowID: pinnedWindowID(req))
        try requirePinnedAXWindow(resolved)
        let snapshot = axTree.walk(
            axApp: resolved.axApp,
            windowID: resolved.windowID,
            maxElements: Self.walkBound(for: idx),
            pid: resolved.pid,
            bundleID: resolved.bundleID
        )
        guard let element = axTree.findElementByIndex(snapshot, index: idx) else {
            throw RPCMethodError(code: -32602, message: "Element not found at index \(idx)")
        }
        try await syncCursorToElement(element, resolved: resolved, snapshot: snapshot)
        return inputActions.selectText(
            resolved: resolved,
            element: element,
            text: text,
            prefix: req.param("prefix"),
            suffix: req.param("suffix"),
            selectionType: req.param("selection_type")
        )
    }

    @MainActor
    private func handleSecondaryAction(_ req: JSONRPCRequest) async throws -> Any {
        guard let app: String = req.param("app"),
              let idx = req.paramInt("element_index"),
              let action: String = req.param("action")
        else {
            throw RPCMethodError(code: -32602, message: "Missing required params")
        }
        let resolved = try appResolver.resolve(app, raiseForInput: true, windowID: pinnedWindowID(req))
        try requirePinnedAXWindow(resolved)
        let snapshot = axTree.walk(
            axApp: resolved.axApp,
            windowID: resolved.windowID,
            maxElements: Self.walkBound(for: idx),
            pid: resolved.pid,
            bundleID: resolved.bundleID
        )
        guard let element = axTree.findElementByIndex(snapshot, index: idx) else {
            throw RPCMethodError(code: -32602, message: "Element not found at index \(idx)")
        }
        try await syncCursorToElement(element, resolved: resolved, snapshot: snapshot)
        // Same landing proof clicks carry: without it a caller cannot tell
        // that the tip was drawn for this press.
        var result = inputActions.performSecondaryAction(
            resolved: resolved, element: element, action: action
        )
        result["cursor_landing"] = lastLanding?.dict as Any
        return result
    }

    @MainActor
    private func handleDrag(_ req: JSONRPCRequest) async throws -> Any {
        guard let app: String = req.param("app"),
              let fromX: Double = req.paramDouble("from_x"),
              let fromY: Double = req.paramDouble("from_y"),
              let toX: Double = req.paramDouble("to_x"),
              let toY: Double = req.paramDouble("to_y")
        else {
            throw RPCMethodError(code: -32602, message: "Missing required drag params")
        }
        let resolved = try appResolver.resolve(app, raiseForInput: true, windowID: pinnedWindowID(req))
        let snapshot = axTree.cachedSnapshot(windowID: resolved.windowID)
            ?? axTree.walk(
                axApp: resolved.axApp,
                windowID: resolved.windowID,
                pid: resolved.pid,
                bundleID: resolved.bundleID
            )
        let bounds = snapshot.windowFrame
        _ = try await syncCursorToPoint(
            CGPoint(x: fromX, y: fromY),
            windowID: resolved.windowID,
            axBounds: bounds
        )
        let result = inputActions.drag(
            resolved: resolved,
            fromX: fromX, fromY: fromY,
            toX: toX, toY: toY
        )
        let pressLanding = lastLanding
        _ = try await syncCursorToPoint(
            CGPoint(x: toX, y: toY),
            windowID: resolved.windowID,
            axBounds: bounds,
            gate: false
        )
        var out = result
        out["cursor_landing"] = pressLanding?.dict as Any
        return out
    }
}
