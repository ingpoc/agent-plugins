import Foundation

/// The single validation boundary for execute_plan arguments. Callers (MCP act,
/// cua_client, CLI) pass values through unchanged; every type and range rule is
/// checked here on the raw JSON, before any step is dispatched.
enum PlanArgumentValidation {
    static let methods: Set<String> = [
        "click", "press_key", "type_text", "scroll", "set_value",
        "select_text", "perform_secondary_action", "drag", "open_item",
        "get_app_state", "wait",
    ]
    static let directions: Set<String> = ["up", "down", "left", "right", "u", "d", "l", "r"]

    struct Failure {
        let message: String
    }

    static func isBool(_ v: Any) -> Bool {
        CFGetTypeID(v as AnyObject) == CFBooleanGetTypeID()
    }

    static func isNumber(_ v: Any) -> Bool { v is NSNumber && !isBool(v) }

    /// JSON integer literal (not Bool, not written as a float such as 1.0 or 1e0).
    static func integer(_ v: Any) -> Int? {
        guard isNumber(v), let n = v as? NSNumber, !CFNumberIsFloatType(n) else { return nil }
        return n.intValue
    }

    static func number(_ v: Any) -> Double? {
        guard isNumber(v), let n = v as? NSNumber else { return nil }
        let d = n.doubleValue
        return d.isFinite ? d : nil
    }

    static func describe(_ v: Any?) -> String {
        guard let v else { return "missing" }
        if v is NSNull { return "null" }
        if isBool(v) { return (v as? Bool) == true ? "true" : "false" }
        if let s = v as? String { return "\"\(s)\"" }
        if let n = v as? NSNumber { return n.stringValue }
        if v is [Any] { return "array" }
        if v is [String: Any] { return "object" }
        return String(describing: v)
    }

    static func present(_ d: [String: Any], _ key: String) -> Any? {
        guard let v = d[key], !(v is NSNull) else { return nil }
        return v
    }

    static func fail(_ message: String) -> Failure { Failure(message: message) }

    /// Returns nil when the plan arguments are valid.
    static func validate(_ raw: [String: Any]?) -> Failure? {
        let params = raw ?? [:]
        guard let app = present(params, "app") else { return fail("invalid app: missing; must be a non-empty string") }
        guard let appName = app as? String, !appName.isEmpty else {
            return fail("invalid app \(describe(app)): must be a non-empty string")
        }
        guard let rawSteps = present(params, "steps") else {
            return fail("invalid steps: missing; must be an array of 1...50 steps")
        }
        guard let steps = rawSteps as? [Any] else {
            return fail("invalid steps \(describe(rawSteps)): must be an array of 1...50 steps")
        }
        guard !steps.isEmpty, steps.count <= 50 else {
            return fail("invalid steps: \(steps.count) steps; must be an array of 1...50 steps")
        }
        for key in ["windowId", "window_id"] {
            if let v = present(params, key) {
                guard let id = integer(v), id >= 0, id <= Int(UInt32.max) else {
                    return fail("invalid \(key) \(describe(v)): must be an integer CGWindowID in 0...\(UInt32.max)")
                }
            }
        }
        if let v = present(params, "resume_from") {
            let range = "0..\(steps.count - 1)"
            guard let value = integer(v) else {
                return fail("invalid resume_from \(describe(v)): must be an integer step index in \(range)")
            }
            guard value >= 0, value < steps.count else {
                return fail("invalid resume_from \(value): must be an integer step index in \(range)")
            }
        }
        if let v = present(params, "validate_only"), !isBool(v) {
            return fail("invalid validate_only \(describe(v)): must be a boolean")
        }
        if let v = present(params, "allow_unlanded"), !isBool(v) {
            return fail("invalid allow_unlanded \(describe(v)): must be a boolean")
        }
        for (index, rawStep) in steps.enumerated() {
            if let f = validateStep(rawStep, index: index) { return f }
        }
        return nil
    }

    static func validateStep(_ rawStep: Any, index: Int) -> Failure? {
        let at = "steps[\(index)]"
        guard let step = rawStep as? [String: Any] else {
            return fail("invalid \(at) \(describe(rawStep)): must be an object with a method")
        }
        guard let rawMethod = present(step, "method"), let method = rawMethod as? String, methods.contains(method) else {
            return fail("invalid \(at).method \(describe(step["method"])): must be one of \(methods.sorted().joined(separator: ", "))")
        }
        var p: [String: Any] = [:]
        if let rawParams = present(step, "params") {
            guard let dict = rawParams as? [String: Any] else {
                return fail("invalid \(at).params \(describe(rawParams)): must be an object")
            }
            p = dict
        }
        let pat = "\(at).params"
        func bad(_ key: String, _ rule: String) -> Failure {
            fail("invalid \(pat).\(key) \(describe(p[key])): \(rule)")
        }
        func string(_ key: String, nonEmpty: Bool = false) -> Failure? {
            guard let v = present(p, key) else { return nil }
            guard let s = v as? String, !(nonEmpty && s.isEmpty) else {
                return bad(key, nonEmpty ? "must be a non-empty string" : "must be a string")
            }
            return nil
        }
        func elementIndex(_ key: String) -> Failure? {
            guard let v = present(p, key) else { return nil }
            guard let i = integer(v), i >= 0 else { return bad(key, "must be an integer >= 0") }
            return nil
        }
        func coordinate(_ key: String) -> Failure? {
            guard let v = present(p, key) else { return nil }
            guard number(v) != nil else { return bad(key, "must be a finite number") }
            return nil
        }
        func boolean(_ key: String) -> Failure? {
            guard let v = present(p, key) else { return nil }
            guard isBool(v) else { return bad(key, "must be a boolean") }
            return nil
        }
        for key in ["windowId", "window_id"] {
            if let v = present(p, key) {
                guard let id = integer(v), id >= 0, id <= Int(UInt32.max) else {
                    return bad(key, "must be an integer CGWindowID in 0...\(UInt32.max)")
                }
            }
        }
        if let f = boolean("allow_unlanded") { return f }
        switch method {
        case "click":
            if let f = string("label") ?? elementIndex("element_index") ?? coordinate("x") ?? coordinate("y") { return f }
            if (present(p, "x") == nil) != (present(p, "y") == nil) {
                return fail("invalid \(pat): click x and y must be given together")
            }
        case "press_key":
            guard present(p, "key") != nil else { return bad("key", "missing; must be a non-empty string") }
            if let f = string("key", nonEmpty: true) { return f }
        case "type_text":
            guard present(p, "text") != nil else { return bad("text", "missing; must be a string") }
            if let f = string("text") ?? elementIndex("element_index") ?? boolean("after_new_document") ?? boolean("allow_newline") { return f }
        case "scroll":
            guard let d = present(p, "direction") else { return bad("direction", "missing; must be one of up, down, left, right") }
            guard let ds = d as? String, directions.contains(ds.lowercased()) else {
                return bad("direction", "must be one of up, down, left, right")
            }
            if let v = present(p, "pages") {
                guard let n = integer(v), n >= 1, n <= 20 else { return bad("pages", "must be an integer in 1...20") }
            }
            if let f = elementIndex("element_index") { return f }
        case "set_value":
            guard present(p, "element_index") != nil else { return bad("element_index", "missing; must be an integer >= 0") }
            guard present(p, "value") != nil else { return bad("value", "missing; must be a string") }
            if let f = elementIndex("element_index") ?? string("value") { return f }
        case "select_text":
            guard present(p, "element_index") != nil else { return bad("element_index", "missing; must be an integer >= 0") }
            if let f = elementIndex("element_index") ?? string("text") ?? string("prefix") ?? string("suffix") ?? string("selection_type") { return f }
        case "perform_secondary_action":
            guard present(p, "element_index") != nil else { return bad("element_index", "missing; must be an integer >= 0") }
            if let f = elementIndex("element_index") ?? string("action", nonEmpty: true) { return f }
        case "drag":
            for key in ["from_x", "from_y", "to_x", "to_y"] {
                guard present(p, key) != nil else { return bad(key, "missing; must be a finite number") }
                if let f = coordinate(key) { return f }
            }
        case "open_item":
            if let f = string("path") ?? string("url") ?? boolean("reveal") { return f }
        case "wait":
            if let v = present(p, "seconds") {
                guard let s = number(v), s >= 0, s <= 45 else { return bad("seconds", "must be a number in 0...45") }
            }
        default:
            break
        }
        return nil
    }
}
