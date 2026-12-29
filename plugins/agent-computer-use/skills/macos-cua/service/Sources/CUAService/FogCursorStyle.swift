import Foundation

/// Overlay speed profile (`ACU_SPEED` / request `speed`).
enum ACUSpeedProfile: String, CaseIterable {
    case deliberate
    case balanced
    case fast

    static let envKey = "ACU_SPEED"
    static let defaultsKey = "acuSpeed"

    static func resolve(env: [String: String] = ProcessInfo.processInfo.environment,
                        stored: String? = UserDefaults.standard.string(forKey: defaultsKey),
                        request: String? = nil) -> ACUSpeedProfile {
        if let request, let parsed = ACUSpeedProfile(rawValue: request.lowercased()) {
            return parsed
        }
        if let raw = env[envKey], let parsed = ACUSpeedProfile(rawValue: raw.lowercased()) {
            return parsed
        }
        if let stored, let parsed = ACUSpeedProfile(rawValue: stored.lowercased()) {
            return parsed
        }
        return .balanced
    }

    var glideScale: TimeInterval {
        switch self {
        case .deliberate: return 1.5
        case .balanced: return 1
        case .fast: return 1
        }
    }

    var dwellSeconds: TimeInterval {
        switch self {
        case .deliberate: return 0.15
        case .balanced: return 0.05
        case .fast: return 0
        }
    }

    var fastGlideCap: TimeInterval { 0.06 }
    var fastSnapDistance: CGFloat { 40 }
}
