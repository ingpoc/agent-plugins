import Foundation
import CoreGraphics

struct JSONRPCRequest: Codable {
    let jsonrpc: String
    let method: String
    let params: [String: AnyCodable]?
    let id: AnyCodable?
    /// Params as JSONSerialization parsed them: keeps 1.0 (float) distinct from 1,
    /// which JSONDecoder turns into Int. Not part of Codable.
    var rawParams: [String: Any]? = nil

    enum CodingKeys: String, CodingKey { case jsonrpc, method, params, id }

    /// Decoder reads go through the method's schema table: a key the table
    /// does not declare is never returned, so it cannot be consumed unvalidated.
    func param<T>(_ key: String) -> T? {
        guard PlanArgumentValidation.declares(method, key) else {
            return nil
        }
        return params?[key]?.value as? T
    }

    func paramInt(_ key: String) -> Int? {
        if let v: Int = param(key) { return v }
        if let v: Double = param(key) { return Int(exactly: v) }
        return nil
    }

    /// JSON whole numbers decode as Int first; `param("x") as Double` then misses.
    func paramDouble(_ key: String) -> Double? {
        if let v: Double = param(key) { return v }
        if let v: Int = param(key) { return Double(v) }
        return nil
    }

    /// CGWindowID is UInt32. A trapping `CGWindowID(Int)` on a negative or
    /// overflowing JSON number would kill the sole backend; return an RPC error.
    func paramCGWindowID(_ keys: String...) throws -> CGWindowID? {
        for key in keys {
            guard PlanArgumentValidation.declares(method, key) else {
                continue
            }
            guard let raw = params?[key]?.value else { continue }
            if raw is NSNull { continue }
            if let value = raw as? Int {
                if value == 0 { continue }
                guard let id = UInt32(exactly: value) else {
                    throw RPCMethodError(
                        code: -32602,
                        message: "windowId \(value) is not a valid CGWindowID"
                    )
                }
                return CGWindowID(id)
            }
            if let value = raw as? Double {
                guard value.isFinite, value >= 1, value <= Double(UInt32.max),
                      value == value.rounded(), let id = UInt32(exactly: Int(value))
                else {
                    throw RPCMethodError(
                        code: -32602,
                        message: "windowId \(value) is not a valid CGWindowID"
                    )
                }
                return CGWindowID(id)
            }
            throw RPCMethodError(
                code: -32602,
                message: "windowId must be an integer CGWindowID"
            )
        }
        return nil
    }
}

struct JSONRPCResponse: Codable {
    let jsonrpc: String
    let id: AnyCodable?
    let result: AnyCodable?
    let error: RPCError?

    init(id: AnyCodable?, result: Any? = nil, error: RPCError? = nil) {
        self.jsonrpc = "2.0"
        self.id = id
        self.result = result.map { AnyCodable($0) }
        self.error = error
    }

    static func success(id: AnyCodable?, _ value: Any) -> JSONRPCResponse {
        JSONRPCResponse(id: id, result: value)
    }

    static func error(id: AnyCodable?, code: Int, message: String, errorType: String? = nil, hint: String? = nil) -> JSONRPCResponse {
        JSONRPCResponse(id: id, error: RPCError(code: code, message: message, data: errorType.map { ["error_type": $0, "hint": hint ?? ""] }))
    }
}

struct RPCError: Codable {
    let code: Int
    let message: String
    let data: [String: String]?

    init(code: Int, message: String, data: [String: String]? = nil) {
        self.code = code
        self.message = message
        self.data = data
    }
}

/// Length-prefixed frame codec: 4-byte LE length + UTF-8 JSON body.
enum FrameCodec {
    static let maximumRequestBytes = 8 * 1024 * 1024

    enum FrameError: Error { case invalidLength }
    static func encode(_ response: JSONRPCResponse) throws -> Data {
        let body = try JSONEncoder().encode(response)
        var length = UInt32(body.count).littleEndian
        var frame = Data(bytes: &length, count: 4)
        frame.append(body)
        return frame
    }

    static func decode(from buffer: inout Data) throws -> JSONRPCRequest? {
        guard buffer.count >= 4 else { return nil }
        let length = buffer.withUnsafeBytes {
            $0.loadUnaligned(as: UInt32.self)
        }
        let frameLen = Int(UInt32(littleEndian: length))
        guard frameLen > 0, frameLen <= maximumRequestBytes else { throw FrameError.invalidLength }
        guard buffer.count >= 4 + frameLen else { return nil }
        let body = buffer.subdata(in: 4..<(4 + frameLen))
        buffer.removeSubrange(0..<(4 + frameLen))
        var request = try JSONDecoder().decode(JSONRPCRequest.self, from: body)
        if let object = try? JSONSerialization.jsonObject(with: body) as? [String: Any] {
            request.rawParams = object["params"] as? [String: Any]
        }
        return request
    }
}

/// Type-erased Codable wrapper for JSON-RPC params/results.
struct AnyCodable: Codable {
    let value: Any

    init(_ value: Any) { self.value = value }

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            value = NSNull()
        } else if let b = try? container.decode(Bool.self) {
            value = b
        } else if let i = try? container.decode(Int.self) {
            value = i
        } else if let d = try? container.decode(Double.self) {
            value = d
        } else if let s = try? container.decode(String.self) {
            value = s
        } else if let a = try? container.decode([AnyCodable].self) {
            value = a.map(\.value)
        } else if let d = try? container.decode([String: AnyCodable].self) {
            value = d.mapValues(\.value)
        } else {
            throw DecodingError.dataCorruptedError(
                in: container,
                debugDescription: "Unsupported JSON type"
            )
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch value {
        case is NSNull:
            try container.encodeNil()
        case let b as Bool:
            try container.encode(b)
        case let i as Int:
            try container.encode(i)
        // AXError.rawValue, CGWindowID and friends are fixed-width integers.
        // Without these cases the default below turned them into null, so a
        // failed AX call reached clients as {"ok": false, "error_code": null}.
        case let i as Int8:
            try container.encode(Int(i))
        case let i as Int16:
            try container.encode(Int(i))
        case let i as Int32:
            try container.encode(Int(i))
        case let i as Int64:
            try container.encode(i)
        case let u as UInt8:
            try container.encode(UInt(u))
        case let u as UInt16:
            try container.encode(UInt(u))
        case let u as UInt32:
            try container.encode(UInt(u))
        case let u as UInt64:
            try container.encode(u)
        case let f as Float:
            try container.encode(Double(f))
        case let d as Double:
            try container.encode(d)
        case let f as CGFloat:
            try container.encode(Double(f))
        case let s as String:
            try container.encode(s)
        case let a as [Any]:
            try container.encode(a.map { AnyCodable($0) })
        case let d as [String: Any]:
            try container.encode(d.mapValues { AnyCodable($0) })
        default:
            try container.encodeNil()
        }
    }
}
