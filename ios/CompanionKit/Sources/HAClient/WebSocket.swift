import CompanionAPI
import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// A websocket, so that tests need no network.
public protocol WebSocketChannel: Sendable {
    func send(_ text: String) async throws
    func receive() async throws -> Data
    func close()
}

public protocol WebSocketConnector: Sendable {
    func open(_ url: URL) -> any WebSocketChannel
}

public struct URLSessionConnector: WebSocketConnector {
    private let session: URLSession

    public init() {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 15
        session = URLSession(configuration: configuration)
    }

    public func open(_ url: URL) -> any WebSocketChannel {
        let task = session.webSocketTask(with: url)
        task.maximumMessageSize = 4 << 20
        task.resume()
        return Channel(task: task)
    }

    private struct Channel: WebSocketChannel {
        let task: URLSessionWebSocketTask

        func send(_ text: String) async throws { try await task.send(.string(text)) }

        func receive() async throws -> Data {
            switch try await task.receive() {
            case .string(let text): Data(text.utf8)
            case .data(let data): data
            @unknown default: Data()
            }
        }

        func close() { task.cancel(with: .goingAway, reason: nil) }
    }
}

/// Home Assistant's websocket protocol: sign in, commands, one subscription's events, and a ping
/// that notices a dead connection. An open socket alone does not prove that anything answers.
actor HASocket {
    private let channel: any WebSocketChannel
    private let patience: Duration
    private var nextID = 1
    private var waiting: [Int: CheckedContinuation<Data, any Error>] = [:]
    private var sent: Set<Int> = []
    private var listeners: [Int: @Sendable (Data) -> Void] = [:]
    private var closed = false

    /// - Parameter patience: how long to wait for an answer. Longer than the integration itself
    ///   waits for the Guard, or its "not confirmed" would never arrive.
    init(_ channel: any WebSocketChannel, patience: Duration = .seconds(60)) {
        self.channel = channel
        self.patience = patience
    }

    private struct Head: Decodable {
        var id: Int?
        var type: String
        var success: Bool?
        var error: CommandError?
    }

    /// Throws `signedOut` only if Home Assistant itself refuses the token.
    func authenticate(token: String) async throws {
        struct Auth: Encodable { var type = "auth"; var access_token: String }
        do {
            while true {
                switch try Self.head(await channel.receive()).type {
                case "auth_required": try await channel.send(Self.text(Auth(access_token: token)))
                case "auth_ok": return
                case "auth_invalid": throw Interruption.signedOut
                default: throw Interruption.unreachable
                }
            }
        } catch let error as Interruption {
            close()
            throw error
        } catch {
            close()
            throw Interruption.unreachable
        }
    }

    /// Reads until the connection ends, and then ends every command that still waits.
    func read() async {
        while !closed {
            guard let message = try? await channel.receive() else { break }
            guard let head = try? Self.head(message), let id = head.id else { continue }
            switch head.type {
            case "result", "pong":
                let continuation = waiting.removeValue(forKey: id)
                if head.type == "result", head.success != true {
                    listeners[id] = nil
                    continuation?.resume(throwing: head.error ?? CommandError(code: .init(rawValue: "failed")))
                } else {
                    continuation?.resume(returning: message)
                }
            case "event": listeners[id]?(message)
            default: break
            }
        }
        close()
    }

    /// Ends the connection when Home Assistant stops answering.
    func keepAlive(every interval: Duration = .seconds(20), patience: Duration = .seconds(10)) async {
        while !closed {
            guard (try? await Task.sleep(for: interval)) != nil else { return }
            guard (try? await exchange("ping", params: nil as Never?, patience: patience)) != nil else {
                close()
                return
            }
        }
    }

    func close() {
        guard !closed else { return }
        closed = true
        channel.close()
        let left = waiting
        waiting = [:]
        listeners = [:]
        for (id, continuation) in left {
            continuation.resume(throwing: sent.contains(id) ? Undelivered.noAnswer : Undelivered.notSent)
        }
    }

    func call<Answer: Decodable & Sendable>(_ type: String, params: (some Encodable & Sendable)?,
                                            as: Answer.Type) async throws -> Answer {
        try Self.result(await exchange(type, params: params, patience: patience))
    }

    /// Events of a type this app cannot read are left out: a later app may understand them.
    func subscribe<Item: Decodable & Sendable>(_ type: String, as: Item.Type,
                                               to handler: @escaping @Sendable (Item) -> Void) async throws {
        _ = try await exchange(type, params: nil as Never?, patience: patience) { data in
            if let message = try? JSONDecoder().decode(EventMessage<Item>.self, from: data) { handler(message.event) }
        }
    }

    private func exchange(_ type: String, params: (some Encodable & Sendable)?, patience: Duration,
                          listener: (@Sendable (Data) -> Void)? = nil) async throws -> Data {
        guard !closed else { throw Undelivered.notSent }
        let id = nextID
        nextID += 1
        listeners[id] = listener
        let text = try Self.text(Outgoing(id: id, type: type, params: params))
        defer { sent.remove(id) }
        let timeout = Task {
            try await Task.sleep(for: patience)
            giveUp(id)
        }
        defer { timeout.cancel() }
        return try await withCheckedThrowingContinuation { continuation in
            waiting[id] = continuation
            // Before the send returns: from then on, the command may have arrived.
            sent.insert(id)
            Task {
                do { try await channel.send(text) } catch { close() }
            }
        }
    }

    private func giveUp(_ id: Int) {
        waiting.removeValue(forKey: id)?.resume(throwing: Undelivered.noAnswer)
    }

    private struct Outgoing<Params: Encodable>: Encodable {
        var id: Int
        var type: String
        var params: Params?
    }

    private static func head(_ data: Data) throws -> Head { try JSONDecoder().decode(Head.self, from: data) }

    private static func text(_ value: some Encodable) throws -> String {
        String(decoding: try JSONEncoder().encode(value), as: UTF8.self)
    }

    private static func result<Answer: Decodable>(_ data: Data) throws -> Answer {
        try JSONDecoder().decode(ResultMessage<Answer>.self, from: data).result
    }
}

private struct EventMessage<Item: Decodable>: Decodable { var event: Item }
private struct ResultMessage<Answer: Decodable>: Decodable { var result: Answer }
