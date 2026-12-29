import Foundation

/// How far this phone got with a Guard. Kept on the phone, because a Guard that has a fabric is refused
/// unless this phone gave it that. None of it is secret.
public struct GuardProgress: Codable, Equatable, Sendable {
    public var node: UInt64
    /// Nil: it was asked to make one, and the answer has not arrived.
    public var fabric: UInt64?

    public init(node: UInt64, fabric: UInt64? = nil) { (self.node, self.fabric) = (node, fabric) }
}

/// A connection to a Guard that has accepted its Entry Key.
///
/// Ask people for everything first. The Guard ends a connection on which nothing happens.
public actor GuardSession {
    public let node: UInt64
    private let link: GuardLink
    private let timing: GuardTiming
    private let log: GuardLog
    private var codec: WeaveCodec
    /// Set once it is certain that this Guard may be changed.
    private var fabric: UInt64?
    private var mayHaveNetworks = false

    private init(link: GuardLink, codec: WeaveCodec, timing: GuardTiming, log: @escaping GuardLog) {
        (self.link, self.codec, self.timing, self.log, node) = (link, codec, timing, log, codec.node)
    }

    /// Connects and proves the Entry Key. Changes nothing on the Guard.
    public static func open(_ radio: any GuardRadio, node: UInt64, entryKey: String, timing: GuardTiming = GuardTiming(),
                            log: @escaping GuardLog = { _ in }) async throws -> GuardSession {
        // Before connecting, because it takes a moment.
        let agreement = try KeyAgreement(node: node, entryKey: entryKey)
        let link = try await GuardLink.open(radio, timing: timing, log: log)
        do {
            let session = GuardSession(link: link, codec: WeaveCodec(node: node), timing: timing, log: log)
            try await session.authenticate(agreement)
            return session
        } catch {
            await link.close()
            throw error
        }
    }

    public func close() async { await link.close() }

    // MARK: Steps

    /// Only reads. Whether it has been set up, and how many Wi-Fi networks it has saved.
    public func look() async throws -> (isSetUp: Bool, wifiNetworks: Int) {
        (try await identify() != 0, try await wifiNetworks().count)
    }

    /// Makes sure that the Guard is new, or that `earlier` shows that this phone began to set it up, and gives it
    /// a fabric. Every other step needs this one. `save` must have stored what it gets before it returns.
    public func prepare(earlier: GuardProgress?, save: @Sendable (GuardProgress) async throws -> Void) async throws -> GuardProgress {
        var found = try await identify()
        if found == 0 {
            // Before the Guard is asked: if its answer is lost, its fabric would otherwise look like somebody else's.
            try await save(GuardProgress(node: node))
            _ = try await request("CreateFabric", Profile.fabric, 1)
            found = try await identify()
            guard found != 0 else { throw GuardSetupError.unexpected("no fabric") }
        } else {
            guard let earlier, earlier.node == node, earlier.fabric == nil || earlier.fabric == found else { throw GuardSetupError.alreadySetUp }
            mayHaveNetworks = true
        }
        let progress = GuardProgress(node: node, fabric: found)
        if progress != earlier { try await save(progress) }
        fabric = found
        return progress
    }

    /// Returns once the Guard is on the network. If it does not get there, it forgets the network again.
    public func join(_ network: WiFiNetwork) async throws {
        try mayChange()
        if mayHaveNetworks {
            for id in try await wifiNetworks() { try await remove(id) }
        }
        // Until it is known to have joined.
        mayHaveNetworks = true
        let id = try await add(network)
        do {
            _ = try await request("EnableNetwork", Profile.network, 7, id)
            _ = try await request("TestConnectivity", Profile.network, 9, id, within: timing.joining)
        } catch let error as GuardSetupError {
            if error != .disconnected, (try? await remove(id)) != nil { mayHaveNetworks = false }
            if case .refused(_, Profile.network, let code) = error {
                if [9, 10].contains(code) { throw GuardSetupError.wifi(.notJoined) }
                if code == 11 { throw GuardSetupError.wifi(.noRouter) }
            }
            throw error
        }
    }

    /// Returns once the Guard has reached the Home Assistant app and been accepted there.
    public func register(_ registration: ServiceRegistration) async throws {
        try mayChange()
        _ = try await request("RegisterServicePairAccount", Profile.service, 1, registration.encoded, within: timing.registering)
    }

    // MARK: Requests

    private func mayChange() throws { guard fabric != nil else { throw GuardSetupError.unexpected("not prepared") } }

    private func identify() async throws -> UInt64 {
        // Any fabric, any mode, any vendor, any product.
        let anyone = Data(repeating: 0xFF, count: 8) + Data(count: 4) + Data(repeating: 0xFF, count: 4)
        return try TLVReader.fabric(inIdentity: try await request("Identify", Profile.device, 1, anyone, answer: 2))
    }

    private func wifiNetworks() async throws -> [UInt32] {
        // 0: without the passwords.
        try TLVReader.wifiNetworks(in: try await request("GetNetworks", Profile.network, 11, Data([0]), answer: 12))
    }

    private func remove(_ id: UInt32) async throws {
        var data = Data()
        data.append(littleEndian: id)
        try await remove(data)
    }

    private func remove(_ id: Data) async throws { _ = try await request("RemoveNetwork", Profile.network, 6, id, within: timing.removing) }

    private func add(_ network: WiFiNetwork) async throws -> Data {
        var id: Data
        do {
            id = try await request("AddNetworkV2", Profile.network, 14, network.encoded, answer: 4)
        } catch GuardSetupError.refused(_, Profile.common, 0x0011) {
            // Older firmware does not know it. The older message has the same contents.
            id = try await request("AddNetwork", Profile.network, 3, network.encoded, answer: 4)
        }
        guard id.count == 4 else { throw GuardSetupError.unexpected("AddNetwork") }
        return id
    }

    /// The body of the answer. Without `answer`, the Guard answers with a status only.
    private func request(_ step: String, _ profile: UInt32, _ type: UInt8, _ body: Data = Data(), answer: UInt8? = nil,
                         within limit: Duration? = nil) async throws -> Data {
        let exchange = codec.newExchange()
        await link.send(codec.encode(profile: profile, type: type, exchange: exchange, body: body))
        let message = try await receive(exchange, within: limit ?? timing.answer, step: step)
        guard message.isEncrypted else { throw GuardSetupError.unexpected(step) }
        if let status = message.status {
            log("\(step): status \(status.profile) \(status.code)")
            guard status == (0, 0) else { throw GuardSetupError.refused(step: step, profile: status.profile, code: status.code) }
            guard answer == nil else { throw GuardSetupError.unexpected(step) }
        } else {
            log("\(step): answered")
            guard let answer, (message.profile, message.type) == (profile, answer) else { throw GuardSetupError.unexpected(step) }
        }
        return message.body
    }

    /// Skips what belongs to another exchange, such as a late answer to a request that was given up.
    private func receive(_ exchange: UInt16, within limit: Duration, step: String) async throws -> WeaveMessage {
        let end = ContinuousClock.now + limit
        while true {
            let data = try await link.receive(within: end - .now, step: step)
            guard let message = codec.decode(data) else { throw GuardSetupError.unexpected(step) }
            if message.exchange == exchange { return message }
            log("\(step): skipped a message")
        }
    }

    private func authenticate(_ start: KeyAgreement) async throws {
        var agreement = start
        let step = "Entry Key", exchange = codec.newExchange()
        func receive(_ type: UInt8) async throws -> Data {
            let message = try await self.receive(exchange, within: timing.answer, step: step)
            if let status = message.status {
                log("\(step): status \(status.profile) \(status.code)")
                // It can tell only from message 4, so before that something else is wrong.
                if type == 5, status.profile == Profile.security { throw GuardSetupError.wrongKey }
                throw GuardSetupError.refused(step: step, profile: status.profile, code: status.code)
            }
            guard !message.isEncrypted, (message.profile, message.type) == (Profile.security, type) else { throw GuardSetupError.unexpected(step) }
            return message.body
        }
        await link.send(codec.encode(profile: Profile.security, type: 1, exchange: exchange, body: agreement.opening))
        let opening = try await receive(2), proof = try await receive(3)
        guard let (answer, keys) = try? agreement.answer(opening, proof) else { throw GuardSetupError.unexpected(step) }
        await link.send(codec.encode(profile: Profile.security, type: 4, exchange: exchange, body: answer))
        guard agreement.isConfirmed(by: try await receive(5)) else { throw GuardSetupError.wrongKey }
        codec.keys = keys
        log("\(step): accepted")
        // As the tool that has set up a real Guard does.
        _ = try await request("Echo", Profile.echo, 1, Data("hello".utf8), answer: 2)
    }
}
