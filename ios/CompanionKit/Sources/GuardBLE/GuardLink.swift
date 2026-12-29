import Foundation

/// The Bluetooth connection to one Guard. The app has the real one.
public protocol GuardRadio: Sendable {
    /// Connects and finds the Guard's two characteristics. Can be called again after `close`.
    func open() async throws -> GuardConnection
    /// To the characteristic the Guard reads. Returns once the Guard has confirmed it.
    func write(_ packet: Data) async throws
    /// To the characteristic the Guard writes.
    func subscribe() async throws
    func close() async
}

public struct GuardConnection: Sendable {
    /// In one packet.
    public var largestWrite: Int
    /// Ends when the connection does.
    public var packets: AsyncThrowingStream<Data, any Error>

    public init(largestWrite: Int, packets: AsyncThrowingStream<Data, any Error>) {
        (self.largestWrite, self.packets) = (largestWrite, packets)
    }
}

/// How long to wait. Only tests change these.
public struct GuardTiming: Sendable {
    public var connections = 3
    public var betweenConnections = Duration.seconds(3)
    /// Long enough for the next request to carry the acknowledgement, and far less than the Guard allows.
    public var acknowledgement = Duration.milliseconds(150)
    public var answer = Duration.seconds(15)
    public var joining = Duration.seconds(45)
    public var removing = Duration.seconds(6)
    public var registering = Duration.seconds(60)

    public init() {}
}

/// Gets a line for each packet and each answer. The lines hold no contents, names, keys or IDs.
public typealias GuardLog = @Sendable (String) -> Void

/// Whole messages to and from the Guard, on top of a `GuardRadio`.
actor GuardLink {
    private let radio: any GuardRadio
    private let timing: GuardTiming
    private let log: GuardLog
    private var framer = PacketFramer(largestWrite: 20)
    private var outgoing: [(message: Data, offset: Int)] = []
    private var incoming: [Data] = []
    private var failure: (any Error)?
    private var waiting: (id: Int, continuation: CheckedContinuation<Data, any Error>)?
    private var waits = 0
    private var isSending = false
    private var mustAcknowledge = false
    private var acknowledging: Task<Void, Never>?

    private init(radio: any GuardRadio, timing: GuardTiming, log: @escaping GuardLog) {
        (self.radio, self.timing, self.log) = (radio, timing, log)
    }

    /// Connects, in a few attempts: a Guard that has just been plugged in drops the first ones.
    static func open(_ radio: any GuardRadio, timing: GuardTiming, log: @escaping GuardLog) async throws -> GuardLink {
        for attempt in 1... {
            let link = GuardLink(radio: radio, timing: timing, log: log)
            do {
                try await link.connect()
                return link
            } catch {
                log("connection \(attempt) failed: \(error)")
                await link.close()
                if attempt >= timing.connections || error is CancellationError { throw error }
                if case .bluetooth = error as? GuardSetupError { throw error }
                try await Task.sleep(for: timing.betweenConnections)
            }
        }
        throw GuardSetupError.disconnected
    }

    private func connect() async throws {
        let connection = try await radio.open()
        framer = PacketFramer(largestWrite: connection.largestWrite)
        Task {
            do {
                for try await packet in connection.packets { received(packet) }
                fail(GuardSetupError.disconnected)
            } catch { fail(error) }
        }
        // In this order. The Guard drops a phone that subscribes first.
        log("tx \(PacketFramer.describe(PacketFramer.handshake))")
        try await radio.write(PacketFramer.handshake)
        try await radio.subscribe()
        // Its answer comes as an empty message.
        _ = try await receive(within: timing.answer, step: "handshake")
        log("packets of up to \(framer.packetSize) bytes")
    }

    func close() async {
        fail(GuardSetupError.disconnected)
        await radio.close()
    }

    /// Returns at once. If it cannot be sent, `receive` says so.
    func send(_ message: Data) {
        var data = Data()
        data.append(littleEndian: UInt16(message.count))
        outgoing.append((data + message, 0))
        sendPackets()
    }

    func receive(within limit: Duration, step: String) async throws -> Data {
        if !incoming.isEmpty { return incoming.removeFirst() }
        if let failure { throw failure }
        waits += 1
        let id = waits
        let timer = Task {
            try await Task.sleep(for: limit)
            give(.failure(GuardSetupError.timedOut(step: step)), to: id)
        }
        defer { timer.cancel() }
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { waiting = (id, $0) }
        } onCancel: {
            Task { await give(.failure(CancellationError()), to: id) }
        }
    }

    private func give(_ result: Result<Data, any Error>, to id: Int) {
        guard let waiting, waiting.id == id else { return }
        self.waiting = nil
        waiting.continuation.resume(with: result)
    }

    private func arrived(_ message: Data) {
        if let waiting { give(.success(message), to: waiting.id) } else { incoming.append(message) }
    }

    private func fail(_ error: any Error) {
        guard failure == nil else { return }
        failure = error
        acknowledging?.cancel()
        if let waiting { give(.failure(error), to: waiting.id) }
    }

    private func received(_ packet: Data) {
        guard failure == nil else { return }
        log("rx \(PacketFramer.describe(packet))")
        do throws(GuardSetupError) {
            let event = try framer.receive(packet)
            // Every packet, also one that only acknowledges. While the Guard works on its answer, nothing
            // else would, and it ends the connection. Within a message it waits, so it is told at once.
            if event == .fragment {
                mustAcknowledge = true
            } else if acknowledging == nil {
                acknowledging = Task {
                    try? await Task.sleep(for: timing.acknowledgement)
                    acknowledging = nil
                    mustAcknowledge = framer.owesAcknowledgement
                    sendPackets()
                }
            }
            switch event {
            case .ready: arrived(Data())
            case .message(let message):
                var reader = ByteReader(message)
                guard let count = try? reader.uint16(), let body = try? reader.bytes(Int(count)) else { throw .unexpected("message") }
                arrived(body)
            case .acknowledgement, .fragment: break
            }
        } catch { return fail(error) }
        sendPackets()
    }

    /// One packet at a time: the Guard confirms each write.
    private func sendPackets() {
        guard !isSending, framer.isReady else { return }
        isSending = true
        Task {
            // Nothing waits between the last look and the end, so no packet is left behind.
            while failure == nil, let packet = nextPacket() {
                log("tx \(PacketFramer.describe(packet))")
                do { try await radio.write(packet) } catch { fail(error) }
            }
            isSending = false
        }
    }

    private func nextPacket() -> Data? {
        if let (message, offset) = outgoing.first, framer.maySendData {
            mustAcknowledge = false
            let (packet, next) = framer.packet(of: message, from: offset)
            if next == message.count { outgoing.removeFirst() } else { outgoing[0].offset = next }
            return packet
        }
        if mustAcknowledge, framer.owesAcknowledgement, framer.maySendAcknowledgement {
            mustAcknowledge = false
            return framer.acknowledgement()
        }
        return nil
    }
}
