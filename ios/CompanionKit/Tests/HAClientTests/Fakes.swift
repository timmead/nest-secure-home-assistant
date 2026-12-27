import CompanionAPI
import Foundation
import Synchronization
@testable import HAClient

final class FakeHTTP: HTTP {
    struct Request: Sendable { var url: URL; var form: [String: String] }
    let answer: @Sendable (Request, Int) throws -> HTTPAnswer
    private let made = Mutex<[Request]>([])
    var requests: [Request] { made.withLock { $0 } }

    /// The answer is chosen by the request and how many came before it.
    init(_ answer: @escaping @Sendable (Request, Int) throws -> HTTPAnswer) { self.answer = answer }

    private func answer(_ request: Request) throws -> HTTPAnswer {
        try answer(request, made.withLock { $0.append(request); return $0.count - 1 })
    }

    func get(_ url: URL) async throws -> HTTPAnswer { try answer(Request(url: url, form: [:])) }
    func post(_ url: URL, form: [(String, String)]) async throws -> HTTPAnswer {
        try answer(Request(url: url, form: Dictionary(uniqueKeysWithValues: form)))
    }
}

struct Broken: Error {}

func json(_ status: Int, _ text: String) -> HTTPAnswer { HTTPAnswer(status: status, body: Data(text.utf8)) }

/// Home Assistant's end of one websocket.
final class FakeChannel: WebSocketChannel {
    private let incoming: AsyncThrowingStream<Data, any Error>
    private let push: AsyncThrowingStream<Data, any Error>.Continuation
    private let reply: @Sendable (FakeChannel, [String: Any]) -> Void
    private let log = Mutex<[String]>([])

    var types: [String] { log.withLock { $0 } }

    init(_ reply: @escaping @Sendable (FakeChannel, [String: Any]) -> Void) {
        (incoming, push) = AsyncThrowingStream.makeStream()
        self.reply = reply
        say(#"{"type": "auth_required", "ha_version": "2026.10.0"}"#)
    }

    func say(_ text: String) { push.yield(Data(text.utf8)) }

    func send(_ text: String) async throws {
        let message = try JSONSerialization.jsonObject(with: Data(text.utf8)) as! [String: Any]
        log.withLock { $0.append(message["type"] as! String) }
        reply(self, message)
    }

    func receive() async throws -> Data {
        for try await message in incoming { return message }
        throw Broken()
    }

    func close() { push.finish() }
}

final class FakeConnector: WebSocketConnector {
    private let make: @Sendable (Int) -> FakeChannel
    private let made = Mutex<[FakeChannel]>([])
    var channels: [FakeChannel] { made.withLock { $0 } }
    init(_ make: @escaping @Sendable (Int) -> FakeChannel) { self.make = make }

    func open(_ url: URL) -> any WebSocketChannel {
        made.withLock { made in
            made.append(make(made.count))
            return made.last!
        }
    }
}

let infoAnswer = #"{"contract": {"version": 1, "oldest": 1}, "capabilities": ["alarm"], "versions": {"integration": "1", "app": "1"}, "app": {"reachable": true, "too_old": false, "state": "enrolled", "setup_step": "done"}, "may": {"view": true, "control": true, "manage": false}, "disarm": "pin"}"#
let emptyEvent = #"{"server_time": 1000, "sections": {"guard": null, "app": {"reachable": true, "too_old": false, "state": null, "setup_step": null}}}"#

/// Answers as a working Home Assistant does. `other` may answer instead by returning true.
func working(_ other: @escaping @Sendable (FakeChannel, String, Int) -> Bool = { _, _, _ in false })
    -> @Sendable (FakeChannel, [String: Any]) -> Void {
    { channel, message in
        let type = message["type"] as! String, id = message["id"] as? Int ?? 0
        if other(channel, type, id) { return }
        switch type {
        case "auth": channel.say(#"{"type": "auth_ok"}"#)
        case "ping": channel.say(#"{"id": \#(id), "type": "pong"}"#)
        case "secure_alarm_companion/info":
            channel.say(#"{"id": \#(id), "type": "result", "success": true, "result": \#(infoAnswer)}"#)
        case "secure_alarm_companion/subscribe":
            channel.say(#"{"id": \#(id), "type": "result", "success": true, "result": null}"#)
            channel.say(#"{"id": \#(id), "type": "event", "event": \#(emptyEvent)}"#)
        case "get_config":
            channel.say(#"{"id": \#(id), "type": "result", "success": true, "result": {"external_url": "https://ha.example.com"}}"#)
        default: channel.say(#"{"id": \#(id), "type": "result", "success": true, "result": {"result": "confirmed"}}"#)
        }
    }
}

func refuse(_ channel: FakeChannel, _ id: Int, _ code: String) {
    channel.say(#"{"id": \#(id), "type": "result", "success": false, "error": {"code": "\#(code)", "message": ""}}"#)
}

let address = InstanceAddress("http://ha.local:8123")!
let signedIn = Session(address: address, clientID: "http://ha.local:8123/", refreshToken: "refresh")
let goodTokens = FakeHTTP { _, count in json(200, #"{"access_token": "access\#(count)", "expires_in": 1800}"#) }
