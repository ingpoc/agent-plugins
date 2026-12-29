import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import Logging

@MainActor
final class ServiceDelegate: NSObject, NSApplicationDelegate {
    let socketPath: String
    let logger: Logger
    private var server: SocketServer?
    private var router: MethodRouter?
    private var cursorOverlay: CursorOverlay?
    private var statusBar: StatusBarController?
    private var voiceSupervisor: VoiceSupervisor?
    private var islandController: IslandController?
    private let islandGate = IslandGate.shared
    private var islandGateURLHandler: IslandGateURLHandler?
    private var signalSources: [DispatchSourceSignal] = []

    init(socketPath: String, logger: Logger) {
        self.socketPath = socketPath
        self.logger = logger
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        cursorOverlay = CursorOverlay(socketPath: socketPath)
        #if DEBUG
        // A staged RPC test must never take over the installed island socket,
        // consume voice resume markers, or open onboarding.
        if ProcessInfo.processInfo.environment["MACOS_CUA_TEST_SOCKET"] == socketPath {
            startRPC()
            return
        }
        #endif
        islandGate.start()
        islandGateURLHandler = IslandGateURLHandler(gate: islandGate)
        islandController = IslandController(socketPath: IslandHubSocketServer.defaultPath(), startsNowPlaying: true, gate: islandGate)
        islandController?.start()  // island + hub live from launch, Samantha or not
        voiceSupervisor = VoiceSupervisor()
        statusBar = StatusBarController()
        if let voiceSupervisor, let islandController {
            islandController.controlToken = { [weak voiceSupervisor] in voiceSupervisor?.currentControlToken ?? "" }
            islandController.onStopListening = { [weak voiceSupervisor] in voiceSupervisor?.stop() }
            statusBar?.wire(voice: voiceSupervisor, island: islandController)
        }
        statusBar?.install()
        // Consents: no launch-time system prompts. Onboarding lists what is missing (first launch or a
        // revoked grant); the island warns; the agent API fails fast with PERMISSION_MISSING:<name>.
        var lastMissing: Set<ACUPermission>?   // nil until the launch check (showIfNeeded owns that one)
        PermissionCenter.shared.onChange.append { [weak self] _ in
            let missing = PermissionCenter.missingRequired()
            self?.islandController?.setPermissionWarning(missing.first)
            GrantResume.shared.update(PermissionCenter.shared.states)
            // A required consent newly went missing (revoked / signature change): re-present onboarding once.
            if let prev = lastMissing, OnboardingModel.shouldReopen(previous: prev, now: Set(missing)) {
                OnboardingWindowController.shared.model.step = .permissions
                OnboardingWindowController.shared.show()
            }
            lastMissing = Set(missing)
        }
        OnboardingWindowController.showIfNeeded()
        GrantResume.shared.restoreAtLaunch()   // relaunched mid-grant → same pane / onboarding rows
        PermissionCenter.shared.startPolling()
        installTerminationSignals()
        if SamanthaResume.consume(), let voice = voiceSupervisor {
            // Samantha was on when the previous service instance was stopped.
            SamanthaActivityLog.startup(phase: "samantha_resume", status: "ok", detail: "after service restart")
            Task { @MainActor in _ = await voice.start() }
        }

        startRPC()
    }

    private func startRPC() {
        let appResolver = AppResolver(logger: logger)
        let axTree = AXTreeWalker(logger: logger)
        let screenshotCapture = ScreenshotCapture(logger: logger)
        let settleEngine = SettleEngine(logger: logger)
        let inputActions = InputActions(logger: logger)
        inputActions.axTree = axTree
        inputActions.cursorOverlay = cursorOverlay

        router = MethodRouter(
            appResolver: appResolver,
            axTree: axTree,
            screenshotCapture: screenshotCapture,
            settleEngine: settleEngine,
            cursorOverlay: cursorOverlay!,
            inputActions: inputActions,
            logger: logger
        )
        if let voiceSupervisor, let islandController {
            router?.voiceControl = Self.voiceControlHandler(
                voice: voiceSupervisor,
                island: islandController,
                ensureSamanthaToken: { IslandSettingsStore.shared.ensureToken(.samantha) }
            )
        }
        islandController?.setCursorOverlay(cursorOverlay!)

        server = SocketServer(socketPath: socketPath, logger: logger, onIdle: { [weak self] in
            DispatchQueue.main.async {
                self?.cursorOverlay?.hide(reason: "session_end")
            }
        }) { [router] request in
            guard let router else {
                return JSONRPCResponse(
                    id: request.id,
                    error: .init(code: -32603, message: "Service not ready")
                )
            }
            return await router.handle(request)
        }
        do {
            try server?.start()
        } catch {
            logger.critical("RPC listener failed to start: \(error)")
            NSApplication.shared.terminate(nil)
            return
        }
        logger.info("CUAService ready", metadata: ["socket": "\(socketPath)"])
    }

    static func voiceControlHandler(
        voice: VoiceSupervisor,
        island: IslandController,
        ensureSamanthaToken: @escaping () -> Void,
        startVoice: @escaping @MainActor (VoiceSupervisor) async -> Bool = { await $0.start() }
    ) -> @MainActor (String) async -> [String: Any] {
        { [weak voice, weak island] operation in
            guard let voice, let island else { return ["ok": false, "error": "Samantha control unavailable"] }
            if operation == "start" {
                if !voice.running {
                    ensureSamanthaToken()
                    let started = await startVoice(voice)
                    if !started || island.failureReason != nil || voice.startFailure != nil {
                        let reason = island.failureReason ?? voice.startFailure?.reason ?? "Samantha failed to start"
                        return ["ok": false, "running": voice.running, "error": "Samantha failed to start", "failure_reason": reason]
                    }
                } else if island.failureReason != nil || voice.startFailure != nil {
                    let reason = island.failureReason ?? voice.startFailure?.reason ?? "Samantha failed to start"
                    return ["ok": false, "running": voice.running, "error": "Samantha failed to start", "failure_reason": reason]
                }
            } else if operation == "stop" {
                if voice.running { voice.stop() }
                // Turning Samantha off ends a failed start too; its card must not linger.
                voice.clearStartFailure()
                island.clearVoiceStartFailure(reason: "stopped")
            }
            let failureReason: Any
            if let reason = island.failureReason ?? voice.startFailure?.reason {
                failureReason = reason
            } else {
                failureReason = NSNull()
            }
            return ["ok": true, "running": voice.running, "healthy": voice.running && voice.isHealthy(),
                    "gateway_port": voice.gatewayPort, "failure_reason": failureReason]
        }
    }

    /// AppKit exits on SIGTERM without `applicationWillTerminate`, which used to
    /// orphan the voice helper (old code, mic open, no island). Route SIGTERM /
    /// SIGINT / SIGHUP through a normal terminate so the helper is stopped, and
    /// leave a resume marker when Samantha was on.
    private func installTerminationSignals() {
        for sig in [SIGTERM, SIGINT, SIGHUP] {
            signal(sig, SIG_IGN)
            let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
            src.setEventHandler { [weak self] in
                MainActor.assumeIsolated { self?.terminateFromSignal(sig) }
            }
            src.resume()
            signalSources.append(src)
        }
    }

    private func terminateFromSignal(_ sig: Int32) {
        if voiceSupervisor?.running == true {
            SamanthaResume.write()
        }
        logger.info("CUAService signal \(sig) → terminate")
        NSApp.terminate(nil)
    }

    func applicationWillTerminate(_ notification: Notification) {
        GrantResume.shared.terminating = true
        voiceSupervisor?.stop()
        islandController?.stopStreaming()
        islandController?.shutdown()
        cursorOverlay?.hide()
        cursorOverlay?.releaseOverlayOwnership()
        statusBar?.uninstall()   // no ghost ACU icon left behind by a SIGTERM'd instance
        server?.stop()
        try? FileManager.default.removeItem(atPath: socketPath)
        logger.info("CUAService stopped")
    }
}
