import CoreGraphics
import Foundation

/// Balanced and fast acts never wait on the overlay. Deliberate still
/// glides, dwells, then presses.
enum ActTiming {
    static func waitsForOverlay(_ speed: ACUSpeedProfile) -> Bool {
        speed == .deliberate
    }

    /// Run the real action. Overlay work is awaited only in deliberate.
    static func perform<T>(
        speed: ACUSpeedProfile,
        overlayEnabled: Bool,
        glide: @escaping () async -> Void,
        act: () async throws -> T
    ) async throws -> T {
        if overlayEnabled && waitsForOverlay(speed) {
            await glide()
            return try await act()
        }
        if overlayEnabled {
            Task { await glide() }
        }
        return try await act()
    }
}

/// Pre-dispatch safety for balanced/fast. The visual may trail; the click
/// point itself must already be the resolved, on-screen target.
enum DispatchGate {
    static func refusal(
        window: CGRect?,
        point: CGPoint,
        element: CGRect?,
        windowOnscreen: Bool,
        hitMatches: Bool
    ) -> String? {
        guard let window, window.width > 0, window.height > 0 else {
            return "target window has no frame"
        }
        guard windowOnscreen else { return "target window is not on screen" }
        guard window.insetBy(dx: -1, dy: -1).contains(point) else {
            return "click point is outside the target window"
        }
        if let element, element.width > 0, element.height > 0,
           !element.insetBy(dx: -2, dy: -2).contains(point) {
            return "click point is outside the target element"
        }
        guard hitMatches else { return "element hit-test does not match the target" }
        return nil
    }

    /// Fail closed. A press is allowed only when the window under the point
    /// is the target window, or the hit element provably belongs to it.
    /// A failed window-ID lookup is not evidence of a match.
    static func hitAllowsPress(
        targetWindowID: CGWindowID,
        resolvedWindowID: CGWindowID?,
        elementBelongsToTarget: Bool?
    ) -> Bool {
        guard targetWindowID != 0 else { return false }
        if let resolvedWindowID, resolvedWindowID != 0 {
            return resolvedWindowID == targetWindowID
        }
        return elementBelongsToTarget == true
    }

    /// Aim at the middle of the part of the element that is inside the window.
    /// A document taller than its window must not aim below the visible page.
    static func visibleAim(window: CGRect, element: CGRect) -> CGPoint {
        let visible = window.intersection(element)
        guard visible.width > 0, visible.height > 0 else {
            return CGPoint(x: window.midX, y: window.midY)
        }
        return CGPoint(x: visible.midX, y: visible.midY)
    }
}

/// Click x/y may arrive window-relative. Convert only after the window frame
/// is known; never glide to the raw pair as if it were a screen point.
enum ClickCoordinates {
    static func screenPoint(x: Double, y: Double, window: CGRect?) -> CGPoint {
        let raw = CGPoint(x: x, y: y)
        guard let window, window.width > 0, window.height > 0 else { return raw }
        if window.insetBy(dx: -1, dy: -1).contains(raw) { return raw }
        let local = CGPoint(x: window.origin.x + x, y: window.origin.y + y)
        if window.insetBy(dx: -1, dy: -1).contains(local) { return local }
        return raw
    }
}
