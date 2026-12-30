// Sets up a simulated Guard with the app's own code. tests/ios/test_guard_setup.py is the Bluetooth.
import Foundation
import GuardBLE

/// What to do, as one line of JSON.
private struct Plan: Decodable {
    var node: String
    var key: String
    /// What this phone knows from an earlier attempt. An empty fabric: it had asked for one.
    var earlier: String?
    /// look, prepare, "join <password>" or register. A step that fails does not stop the next one.
    var steps: [String]
}

/// Says each call, and waits for "ok" or "failed" on standard input. "packet <hex>" and "closed" come at any time.
private actor PipeRadio: GuardRadio {
    private var waiting: CheckedContinuation<Void, any Error>?
    private var packets: AsyncThrowingStream<Data, any Error>.Continuation?

    func read(_ line: String) {
        let words = line.split(separator: " ")
        switch words.first {
        case "ok": end(.success(()))
        case "failed": end(.failure(GuardSetupError.disconnected))
        case "packet": packets?.yield(bytes(String(words[1])))
        case "closed":
            packets?.finish()
            end(.failure(GuardSetupError.disconnected))
        default: break
        }
    }

    private func end(_ result: Result<Void, any Error>) {
        waiting?.resume(with: result)
        waiting = nil
    }

    private func call(_ name: String, _ packet: Data = Data()) async throws {
        try await withCheckedThrowingContinuation {
            precondition(waiting == nil, "two calls at once")
            waiting = $0
            say("radio", ["call": name, "packet": packet.map { String(format: "%02x", $0) }.joined()])
        }
    }

    func open() async throws -> GuardConnection {
        let (stream, continuation) = AsyncThrowingStream<Data, any Error>.makeStream()
        packets = continuation
        try await call("open")
        return GuardConnection(largestWrite: 182, packets: stream)
    }

    func write(_ packet: Data) async throws { try await call("write", packet) }
    func subscribe() async throws { try await call("subscribe") }

    func close() async {
        packets?.finish()
        say("radio", ["call": "close"])
    }
}

func setUpGuard() async {
    guard let plan = readLine().flatMap({ try? JSONDecoder().decode(Plan.self, from: Data($0.utf8)) }),
          let node = UInt64(plan.node, radix: 16) else { return say("no plan") }
    let radio = PipeRadio()
    let lines = AsyncStream<String> { stream in
        Thread.detachNewThread { while let line = readLine() { stream.yield(line) } }
    }
    Task { for await line in lines { await radio.read(line) } }

    var timing = GuardTiming()
    timing.betweenConnections = .milliseconds(100)
    timing.answer = .seconds(5)
    func report(_ step: String, _ work: () async throws -> String) async {
        do { say("step", ["step": step, "result": try await work()]) } catch { say("step", ["step": step, "error": "\(error)"]) }
    }
    var opened: GuardSession?
    await report("open") {
        opened = try await GuardSession.open(radio, node: node, entryKey: plan.key, timing: timing) { say("log", ["line": $0]) }
        return "ok"
    }
    if let session = opened {
        for step in plan.steps {
            let words = step.split(separator: " ", maxSplits: 1).map(String.init)
            await report(words[0]) {
                switch words[0] {
                case "look": return "\(try await session.look())"
                case "prepare":
                    let earlier = plan.earlier.map { GuardProgress(node: node, fabric: UInt64($0, radix: 16)) }
                    let progress = try await session.prepare(earlier: earlier) {
                        say("saved", ["fabric": $0.fabric.map { String(format: "%016llx", $0) } ?? ""])
                    }
                    return String(format: "%016llx", progress.fabric ?? 0)
                case "join": try await session.join(WiFiNetwork(name: "Home", password: words[1]))
                default:
                    try await session.register(ServiceRegistration(
                        account: Data("home".utf8), configuration: [0xD5] + Data(count: 900), pairingToken: Data("token".utf8)))
                }
                return "ok"
            }
        }
        await session.close()
    }
    say("end")
}
