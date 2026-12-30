import Foundation

/// One declared schema table per method. The decoder (JSONRPCRequest.param and
/// friends) reads a field only if the method's table declares it, and every
/// execute_plan argument, every step included, is validated against these
/// tables on the raw JSON before step 0 is dispatched.
enum PlanArgumentValidation {
    enum Kind {
        case string(nonEmpty: Bool)
        case integer(min: Int, max: Int)
        case number(min: Double?, max: Double?)
        case boolean
        case windowID
        case direction
        case steps
        case any
    }

    struct Field {
        let name: String
        let kind: Kind
        let required: Bool
        init(_ name: String, _ kind: Kind, required: Bool = false) {
            self.name = name
            self.kind = kind
            self.required = required
        }
    }

    static let methods: Set<String> = [
        "click", "press_key", "type_text", "scroll", "set_value",
        "select_text", "perform_secondary_action", "drag", "open_item",
        "get_app_state", "wait",
    ]
    static let directions: Set<String> = ["up", "down", "left", "right", "u", "d", "l", "r"]

    /// Keys every request may carry: the runtime contract and the landing flag
    /// read by dispatch for every method.
    static let common: [Field] = [
        Field("runtimeContract", .any),
        Field("allow_unlanded", .boolean),
        Field("speed", .string(nonEmpty: true)),
        Field("skip_settle", .boolean),
    ]

    static let speeds: Set<String> = ["deliberate", "balanced", "fast"]

    static let stepCommon: [Field] = [
        Field("app", .string(nonEmpty: true)),
        Field("windowId", .windowID),
        Field("window_id", .windowID),
    ]

    static let tables: [String: [Field]] = {
        var t: [String: [Field]] = [
            "execute_plan": [
                Field("app", .string(nonEmpty: true), required: true),
                Field("steps", .steps, required: true),
                Field("windowId", .windowID),
                Field("window_id", .windowID),
                Field("resume_from", .integer(min: 0, max: Int.max)),
                Field("validate_only", .boolean),
                Field("speed", .string(nonEmpty: true)),
            ],
            "click": [
                Field("label", .string(nonEmpty: false)),
                Field("element_index", .integer(min: 0, max: Int.max - 1)),
                Field("x", .number(min: nil, max: nil)),
                Field("y", .number(min: nil, max: nil)),
                Field("click_count", .integer(min: 1, max: 3)),
                Field("raiseForInput", .boolean),
            ],
            "press_key": [
                Field("key", .string(nonEmpty: true), required: true),
                Field("raiseForInput", .boolean),
            ],
            "type_text": [
                Field("text", .string(nonEmpty: false), required: true),
                Field("element_index", .integer(min: 0, max: Int.max - 1)),
                Field("after_new_document", .boolean),
                Field("allow_newline", .boolean),
                Field("raiseForInput", .boolean),
            ],
            "scroll": [
                Field("direction", .direction, required: true),
                Field("feedback_only", .boolean),
                Field("pages", .integer(min: 1, max: 20)),
                Field("element_index", .integer(min: 0, max: Int.max - 1)),
                Field("raiseForInput", .boolean),
            ],
            "set_value": [
                Field("element_index", .integer(min: 0, max: Int.max - 1), required: true),
                Field("value", .string(nonEmpty: false), required: true),
            ],
            "select_text": [
                Field("element_index", .integer(min: 0, max: Int.max - 1), required: true),
                Field("text", .string(nonEmpty: false)),
                Field("prefix", .string(nonEmpty: false)),
                Field("suffix", .string(nonEmpty: false)),
                Field("selection_type", .string(nonEmpty: false)),
            ],
            "perform_secondary_action": [
                Field("element_index", .integer(min: 0, max: Int.max - 1), required: true),
                Field("action", .string(nonEmpty: true)),
            ],
            "drag": [
                Field("from_x", .number(min: nil, max: nil), required: true),
                Field("from_y", .number(min: nil, max: nil), required: true),
                Field("to_x", .number(min: nil, max: nil), required: true),
                Field("to_y", .number(min: nil, max: nil), required: true),
            ],
            "open_item": [
                Field("path", .string(nonEmpty: false)),
                Field("url", .string(nonEmpty: false)),
                Field("reveal", .boolean),
            ],
            "get_app_state": [
                Field("app", .string(nonEmpty: true)),
                Field("disableDiff", .boolean),
                Field("raiseForInput", .boolean),
                Field("includeScreenshot", .boolean),
                Field("includeElements", .boolean),
                Field("maxElements", .integer(min: 1, max: Int.max)),
                Field("windowId", .windowID),
                Field("window_id", .windowID),
            ],
            "wait": [Field("seconds", .number(min: 0, max: 45))],
        ]
        for m in methods where m != "get_app_state" {
            t[m]! += stepCommon
        }
        for m in Array(t.keys) {
            t[m]! += common
        }
        return t
    }()

    /// Step envelope keys.
    static let stepEnvelope: Set<String> = ["method", "params"]

    static func declares(_ method: String, _ key: String) -> Bool {
        guard let table = tables[method] else { return true }
        return table.contains { $0.name == key }
    }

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
        return Int(exactly: n)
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

    static func fail(_ message: String) -> Failure { Failure(message: message) }

    static func rule(_ kind: Kind) -> String {
        switch kind {
        case .string(let ne): return ne ? "must be a non-empty string" : "must be a string"
        case .integer(let lo, let hi):
            if lo == Int.min && hi == Int.max { return "must be an integer" }
            if hi == Int.max { return "must be an integer >= \(lo)" }
            return "must be an integer in \(lo)...\(hi)"
        case .number(let lo, let hi):
            if let lo, let hi { return "must be a number in \(Int(lo))...\(Int(hi))" }
            return "must be a finite number"
        case .boolean: return "must be a boolean"
        case .windowID: return "must be an integer CGWindowID in 0...\(UInt32.max)"
        case .direction: return "must be one of up, down, left, right"
        case .steps: return "must be an array of 1...50 steps"
        case .any: return "any"
        }
    }

    static func check(_ v: Any, _ kind: Kind) -> Bool {
        switch kind {
        case .string(let ne):
            guard let s = v as? String else { return false }
            return !ne || !s.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        case .integer(let lo, let hi):
            guard let i = integer(v) else { return false }
            return i >= lo && i <= hi
        case .number(let lo, let hi):
            guard let d = number(v) else { return false }
            if let lo, d < lo { return false }
            if let hi, d > hi { return false }
            return true
        case .boolean: return isBool(v)
        case .windowID:
            guard let i = integer(v) else { return false }
            return i >= 0 && i <= Int(UInt32.max)
        case .direction:
            guard let s = v as? String else { return false }
            return directions.contains(s.lowercased())
        case .steps, .any: return true
        }
    }

    /// Validate one params object against the method's table. A field that is
    /// absent is omitted and takes its default; an explicit null is refused.
    static func validateFields(method: String, params: [String: Any], at: String) -> Failure? {
        guard let table = tables[method] else { return nil }
        for key in params.keys.sorted() where !table.contains(where: { $0.name == key }) {
            return fail("invalid \(at).\(key): unknown field; \(method) accepts \(table.map(\.name).sorted().joined(separator: ", "))")
        }
        if method == "click", (params["x"] == nil) != (params["y"] == nil) {
            return fail("invalid \(at): click x and y must be given together")
        }
        for f in table {
            guard let v = params[f.name] else {
                if f.required { return fail("invalid \(at).\(f.name): missing; \(rule(f.kind))") }
                continue
            }
            if v is NSNull {
                return fail("invalid \(at).\(f.name) null: \(rule(f.kind)) (omit the field for its default)")
            }
            if case .steps = f.kind { continue }
            if !check(v, f.kind) {
                return fail("invalid \(at).\(f.name) \(describe(v)): \(rule(f.kind))")
            }
        }
        if let speed = params["speed"] as? String, !speeds.contains(speed) {
            return fail("invalid \(at).speed \"\(speed)\": must be deliberate, balanced, or fast")
        }
        // Check target shape here too, before an earlier step can activate
        // anything. Target availability still depends on the live window.
        if method == "click", params["element_index"] == nil, params["x"] == nil,
           (params["label"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return fail("invalid \(at): click requires a label, element_index, or x/y")
        }
        if method == "open_item" {
            let path = params["path"] as? String
            let url = params["url"] as? String
            guard (path == nil) != (url == nil) else { return fail("invalid \(at): give exactly one of path or url") }
            if let path, !path.hasPrefix("/") { return fail("invalid \(at).path: must be absolute") }
            if let url, URL(string: url)?.scheme == nil { return fail("invalid \(at).url: missing scheme") }
        }
        return nil
    }

    /// Direct call of a step method: same table as when it runs inside a plan.
    static func validateMethod(_ method: String, _ raw: [String: Any]?) -> Failure? {
        guard methods.contains(method) else { return nil }
        let params = raw ?? [:]
        if let f = validateFields(method: method, params: params, at: method) { return f }
        // A step may inherit the plan's app; a direct call must name it.
        if method == "get_app_state", params["app"] == nil {
            return fail("invalid get_app_state.app: missing; must be a non-empty string")
        }
        return nil
    }

    /// Returns nil when the whole plan, every step included, is valid.
    static func validate(_ raw: [String: Any]?) -> Failure? {
        let params = raw ?? [:]
        if let f = validateFields(method: "execute_plan", params: params, at: "execute_plan") { return f }
        guard let steps = params["steps"] as? [Any] else {
            return fail("invalid execute_plan.steps \(describe(params["steps"])): must be an array of 1...50 steps")
        }
        guard !steps.isEmpty, steps.count <= 50 else {
            return fail("invalid execute_plan.steps: \(steps.count) steps; must be an array of 1...50 steps")
        }
        if let v = params["resume_from"], let r = integer(v), r >= steps.count {
            return fail("invalid resume_from \(r): must be an integer step index in 0..\(steps.count - 1)")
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
        for key in step.keys.sorted() where !stepEnvelope.contains(key) {
            return fail("invalid \(at).\(key): unknown field; a step accepts method, params")
        }
        guard let rawMethod = step["method"], let method = rawMethod as? String, methods.contains(method) else {
            return fail("invalid \(at).method \(describe(step["method"])): must be one of \(methods.sorted().joined(separator: ", "))")
        }
        var p: [String: Any] = [:]
        if let rawParams = step["params"] {
            guard let dict = rawParams as? [String: Any] else {
                return fail("invalid \(at).params \(describe(rawParams)): must be an object")
            }
            p = dict
        }
        let pat = "\(at).params"
        if let f = validateFields(method: method, params: p, at: pat) { return f }
        return nil
    }
}
