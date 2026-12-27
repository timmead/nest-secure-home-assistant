import Foundation
import Network
import Synchronization

/// Just enough of Home Assistant to sign in to, over plain HTTP. It has no websocket.
final class FakeHomeAssistant: Sendable {
    private let listener: NWListener
    private let asked = Mutex<[String]>([])
    var requests: [String] { asked.withLock { $0 } }

    init() throws { listener = try NWListener(using: .tcp, on: .any) }

    /// Returns the port.
    func start() async -> UInt16 {
        listener.newConnectionHandler = { [self] connection in
            connection.start(queue: .global())
            read(connection, Data())
        }
        await withCheckedContinuation { (ready: CheckedContinuation<Void, Never>) in
            listener.stateUpdateHandler = { if case .ready = $0 { ready.resume() } }
            listener.start(queue: .global())
        }
        return listener.port!.rawValue
    }

    /// This machine's IPv4 address on the network, not the loopback one.
    static var networkAddress: String? {
        var first: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&first) == 0 else { return nil }
        defer { freeifaddrs(first) }
        var next = first
        while let one = next?.pointee {
            next = one.ifa_next
            guard let address = one.ifa_addr, address.pointee.sa_family == UInt8(AF_INET),
                  one.ifa_flags & UInt32(IFF_LOOPBACK | IFF_POINTOPOINT) == 0, one.ifa_flags & UInt32(IFF_UP) != 0
            else { continue }
            var text = [CChar](repeating: 0, count: Int(NI_MAXHOST))
            guard getnameinfo(address, socklen_t(address.pointee.sa_len), &text, socklen_t(text.count), nil, 0,
                              NI_NUMERICHOST) == 0 else { continue }
            return String(decoding: text.prefix { $0 != 0 }.map(UInt8.init(bitPattern:)), as: UTF8.self)
        }
        return nil
    }

    func stop() { listener.cancel() }

    private func read(_ connection: NWConnection, _ before: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { [self] data, _, isDone, error in
            let all = before + (data ?? Data())
            let text = String(decoding: all, as: UTF8.self)
            guard let end = text.range(of: "\r\n\r\n") else {
                if isDone || error != nil { connection.cancel() } else { read(connection, all) }
                return
            }
            let length = text[..<end.lowerBound].split(separator: "\r\n")
                .first { $0.lowercased().hasPrefix("content-length:") }
                .flatMap { Int($0.dropFirst("content-length:".count).trimmingCharacters(in: .whitespaces)) } ?? 0
            if text[end.upperBound...].utf8.count < length, !isDone, error == nil { return read(connection, all) }
            let answer = answer(String(text.prefix { $0 != "\r\n" }), body: String(text[end.upperBound...]))
            connection.send(content: Data(answer.utf8), completion: .contentProcessed { _ in connection.cancel() })
        }
    }

    private func answer(_ line: String, body: String) -> String {
        let words = line.split(separator: " ")
        guard words.count > 1, let url = URLComponents(string: String(words[1])) else { return reply("400 Bad Request") }
        asked.withLock { $0.append("\(words[0]) \(url.path)") }
        let values = Dictionary((url.queryItems ?? []).map { ($0.name, $0.value ?? "") }, uniquingKeysWith: { a, _ in a })
        switch url.path {
        case "/api/secure_alarm_companion/sign_in":
            guard let code = values["code"], let state = values["state"] else {
                return reply("200 OK", #"{"contract": {"version": 1, "oldest": 1}}"#)
            }
            return reply("302 Found", also: "Location: secure-alarm-companion://sign-in?code=\(code)&state=\(state)\r\n")
        case "/auth/authorize":
            // As Home Assistant's page does, it goes on by script.
            let next = "\(values["redirect_uri"] ?? "")?code=good&state=\(values["state"] ?? "")"
            return reply("200 OK", "<meta name=viewport content='width=device-width'>"
                         + "<button onclick=\"location.href='\(next)'\">Log in</button>", type: "text/html")
        case "/auth/token" where body.contains("code=good"): return reply("200 OK", #"{"refresh_token": "made-up"}"#)
        case "/auth/token": return reply("200 OK", #"{"access_token": "made-up", "expires_in": 1800}"#)
        case "/auth/revoke": return reply("200 OK")
        default: return reply("404 Not Found")
        }
    }

    private func reply(_ status: String, _ body: String = "", type: String = "application/json", also: String = "") -> String {
        "HTTP/1.1 \(status)\r\nContent-Type: \(type)\r\nContent-Length: \(body.utf8.count)\r\nConnection: close\r\n\(also)\r\n\(body)"
    }
}
