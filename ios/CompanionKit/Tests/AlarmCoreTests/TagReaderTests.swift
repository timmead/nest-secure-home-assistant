import AlarmCore
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif
import Foundation
import Testing

/// A Tag as upstream's readers describe it, with a made-up ID.
private struct FakeTag: @unchecked Sendable {  // never changed once it is in use
    var key = P256.Signing.PrivateKey()
    var signsWith: P256.Signing.PrivateKey?
    var selectsOnlyWithLength = false
    var broken: UInt8?
    static let id = Data([0x18, 0xB4, 0x30, 0, 0, 0, 0, 0x0A])

    func answer(_ command: CardCommand) throws -> CardAnswer {
        if command.ins == broken { return CardAnswer(data: Data(), status: 0x6F00) }
        switch (command.cla, command.ins) {
        case (0x00, 0xA4):
            guard command.data == TagReader.application else { return CardAnswer(data: Data(), status: 0x6A82) }
            if selectsOnlyWithLength, command.expected == nil { return CardAnswer(data: Data(), status: 0x6700) }
            return CardAnswer(data: Data([0x23, 0x5A, 0, 13, 0, 4, 0, 0, 0, 0]) + Self.id + Data([16]) + Data("00AA00AA0000000A".utf8))
        case (0x80, 0x02):
            return CardAnswer(data: key.publicKey.x963Representation)
        case (0x80, 0x03):
            return CardAnswer(data: try (signsWith ?? key).signature(for: command.data + Self.id).derRepresentation)
        default:
            return CardAnswer(data: Data(), status: 0x6D00)
        }
    }
}

@Suite struct TagReaderTests {
    @Test(arguments: [false, true]) func aTagIsReadAndChecked(needsLength: Bool) async throws {
        let tag = FakeTag(selectsOnlyWithLength: needsLength)
        let read = try await TagReader.read { try tag.answer($0) }
        #expect(read.id == "18b430000000000a" && read.serial == "00AA00AA0000000A")
        #expect(read.publicKey == tag.key.publicKey.x963Representation)
        #expect(read.challenge.count == 16)
    }

    @Test func aCopyWithoutTheKeyIsNoticed() async {
        let tag = FakeTag(signsWith: P256.Signing.PrivateKey())
        await #expect(throws: TagReadError.notGenuine) { try await TagReader.read { try tag.answer($0) } }
    }

    @Test func itSaysWhichStepFailed() async {
        for (ins, error) in [(0xA4, TagReadError.notATag(status: 0x6F00)), (0x02, .unexpected(step: "key", status: 0x6F00)),
                             (0x03, .unexpected(step: "sign", status: 0x6F00))] as [(UInt8, TagReadError)] {
            let tag = FakeTag(broken: ins)
            await #expect(throws: error) { try await TagReader.read { try tag.answer($0) } }
        }
    }
}
