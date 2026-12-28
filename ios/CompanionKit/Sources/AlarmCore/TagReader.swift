#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif
import CompanionAPI
import Foundation

/// A command to a chip card, and its answer.
public struct CardCommand: Equatable, Sendable {
    public var cla, ins, p1, p2: UInt8
    public var data: Data
    /// Nil: the command says that no answer is expected.
    public var expected: Int?

    public init(_ cla: UInt8, _ ins: UInt8, _ p1: UInt8, _ p2: UInt8, data: Data = Data(), expected: Int? = 256) {
        (self.cla, self.ins, self.p1, self.p2, self.data, self.expected) = (cla, ins, p1, p2, data, expected)
    }
}

public struct CardAnswer: Equatable, Sendable {
    public static let ok: UInt16 = 0x9000
    public var data: Data
    public var status: UInt16

    public init(data: Data, status: UInt16 = ok) {
        // Slices keep the indices of what they were cut from.
        (self.data, self.status) = (Data(data), status)
    }
}

/// What a Tag says about itself. None of it is secret: any reader gets it.
public struct TagIdentity: Equatable, Sendable {
    /// 16 hexadecimal digits.
    public var id: String
    public var serial: String
    /// Its P-256 key, uncompressed.
    public var publicKey: Data
    public var challenge: Data
    /// Over the challenge and the ID, in DER.
    public var signature: Data

    public init(id: String, serial: String, publicKey: Data, challenge: Data, signature: Data) {
        (self.id, self.serial, self.publicKey, self.challenge, self.signature) = (id, serial, publicKey, challenge, signature)
    }
}

public enum TagReadError: Error, Equatable, Sendable {
    /// Some other card.
    case notATag(status: UInt16)
    /// It is a Tag, and answers in a way that is not known.
    case unexpected(step: String, status: UInt16)
    /// It does not have the key that it names.
    case notGenuine
}

/// Reads a Tag. Nothing is written to it.
public enum TagReader {
    /// 0xFF, "NestAuth", 0x00, 0x02. Info.plist names it too: iOS only shows cards that have an application listed there.
    public static let application = Data([0xFF, 0x4E, 0x65, 0x73, 0x74, 0x41, 0x75, 0x74, 0x68, 0x00, 0x02])

    public static func read(challenge: Data = randomChallenge(),
                            send: @Sendable (CardCommand) async throws -> CardAnswer) async throws -> TagIdentity {
        // Upstream's readers met both kinds of Tag, or of reader: with and without an expected length.
        var selected = try await send(CardCommand(0x00, 0xA4, 0x04, 0x00, data: application, expected: nil))
        if selected.status != CardAnswer.ok {
            selected = try await send(CardCommand(0x00, 0xA4, 0x04, 0x00, data: application))
        }
        guard selected.status == CardAnswer.ok else { throw TagReadError.notATag(status: selected.status) }
        // Vendor, product, revision, 4 unknown bytes, the ID, then the serial number after its length.
        let about = [UInt8](selected.data)
        guard about.count >= 19 else { throw TagReadError.unexpected(step: "select", status: selected.status) }
        let id = about[10..<18]
        let serial = String(decoding: about.dropFirst(19).prefix(Int(about[18])), as: UTF8.self)

        let key = try await send(CardCommand(0x80, 0x02, 0x00, 0x00))
        guard key.status == CardAnswer.ok, let publicKey = try? P256.Signing.PublicKey(x963Representation: key.data) else {
            throw TagReadError.unexpected(step: "key", status: key.status)
        }
        let signed = try await send(CardCommand(0x80, 0x03, 0x00, 0x00, data: challenge))
        guard signed.status == CardAnswer.ok, let signature = try? P256.Signing.ECDSASignature(derRepresentation: signed.data) else {
            throw TagReadError.unexpected(step: "sign", status: signed.status)
        }
        guard publicKey.isValidSignature(signature, for: challenge + Data(id)) else { throw TagReadError.notGenuine }
        return TagIdentity(id: id.map { ($0 < 16 ? "0" : "") + String($0, radix: 16) }.joined(),
                           serial: serial.trimmingCharacters(in: .whitespacesAndNewlines),
                           publicKey: key.data, challenge: challenge, signature: signed.data)
    }

    public static func randomChallenge() -> Data { Data((0..<16).map { _ in UInt8.random(in: .min ... .max) }) }
}
