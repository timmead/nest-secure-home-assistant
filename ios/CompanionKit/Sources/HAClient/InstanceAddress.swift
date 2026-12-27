import Foundation

/// Where a Home Assistant is: scheme, host and port, without a path.
public struct InstanceAddress: Codable, Hashable, Sendable {
    public let origin: String

    /// Takes what people type, such as `homeassistant.local` or `https://example.com/lovelace`.
    public init?(_ typed: String) {
        var text = typed.trimmingCharacters(in: .whitespacesAndNewlines)
        let hasScheme = text.contains("://")
        if !hasScheme { text = "http://" + text }
        guard let parts = URLComponents(string: text), let scheme = parts.scheme?.lowercased(),
              scheme == "http" || scheme == "https", let host = parts.host?.lowercased(), !host.isEmpty,
              parts.user == nil, parts.password == nil else { return nil }
        // Without a scheme, it is the address of the Home Assistant computer itself.
        let port = parts.port ?? (hasScheme ? nil : 8123)
        var clean = URLComponents()
        clean.scheme = scheme
        clean.host = host
        clean.port = port
        guard let origin = clean.string, URL(string: origin) != nil else { return nil }
        self.origin = origin
    }

    public init(from decoder: any Decoder) throws {
        let container = try decoder.singleValueContainer()
        guard let value = Self(try container.decode(String.self)) else {
            throw DecodingError.dataCorruptedError(in: container, debugDescription: "Not an address")
        }
        self = value
    }

    public func encode(to encoder: any Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(origin)
    }

    public var isSecure: Bool { origin.hasPrefix("https:") }

    public func url(_ path: String) -> URL { URL(string: origin + path)! }

    /// Home Assistant's websocket.
    public var websocket: URL { URL(string: "ws" + origin.dropFirst("http".count) + "/api/websocket")! }
}
