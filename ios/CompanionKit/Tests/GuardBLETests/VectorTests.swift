import Foundation
@testable import GuardBLE
import Testing

/// What the Python tool that has set up a real Guard sent and received, with fixed "random" numbers.
/// tests/hw/record_vector.py writes it.
private struct Vector: Decodable {
    struct Said: Decodable { var from, message: String }
    var node, entry_key, fabric: String
    var random: [String]
    var exchange: [Said]

    static func read() throws -> Vector {
        try JSONDecoder().decode(Vector.self, from: Data(contentsOf: URL(filePath: #filePath).deletingLastPathComponent()
            .appending(path: "../../../../contract/ble/vector.json").standardizedFileURL))
    }
}

func hex(_ text: String) -> Data {
    let digits = text.compactMap(\.hexDigitValue)
    return Data(stride(from: 0, to: digits.count, by: 2).map { UInt8(digits[$0] * 16 + digits[$0 + 1]) })
}

/// Hands out prepared numbers. Used by one test at a time.
private final class Numbers: @unchecked Sendable {
    var left: [BigNumber]
    init(_ left: [BigNumber]) { self.left = left }
}

@Suite struct VectorTests {
    @Test func theWholeExchangeIsTheSameByteForByte() throws {
        let vector = try Vector.read(), node = UInt64(vector.node, radix: 16)!
        var exchange = vector.exchange[...]
        func next(from who: String) throws -> Data {
            let first = exchange.popFirst(), said = try #require(first)
            #expect(said.from == who)
            return hex(said.message)
        }
        let numbers = Numbers(vector.random.map { BigNumber(hex: $0) })
        var agreement = try KeyAgreement(node: node, entryKey: vector.entry_key) { _ in numbers.left.removeFirst() }
        var codec = WeaveCodec(node: node), id = codec.newExchange()

        #expect(codec.encode(profile: 4, type: 1, exchange: id, body: agreement.opening) == (try next(from: "phone")))
        let opening = try #require(codec.decode(try next(from: "guard"))), proof = try #require(codec.decode(try next(from: "guard")))
        #expect(opening.type == 2 && proof.type == 3 && opening.exchange == id)
        let (answer, keys) = try agreement.answer(opening.body, proof.body)
        #expect(codec.encode(profile: 4, type: 4, exchange: id, body: answer) == (try next(from: "phone")))
        let last = try #require(codec.decode(try next(from: "guard")))
        #expect(agreement.isConfirmed(by: last.body) && !agreement.isConfirmed(by: Data(count: 20)))
        codec.keys = keys

        let network = try WiFiNetwork(name: "Home", password: "right password").encoded
        let anyone = hex("ffffffffffffffff00000000ffffffff"), one = Data([1, 0, 0, 0])
        let registration = try ServiceRegistration(account: Data("home".utf8), configuration: [0xD5] + Data("configuration".utf8),
                                                   pairingToken: Data("token".utf8))
        let requests: [(UInt32, UInt8, Data)] = [
            (1, 1, Data("hello".utf8)), (0x0E, 1, anyone), (5, 1, Data()), (0x0E, 1, anyone), (3, 14, network), (3, 3, network),
            (3, 7, one), (3, 9, one), (0x0F, 1, registration.encoded),
        ]
        var answers: [WeaveMessage] = []
        for (profile, type, body) in requests {
            id = codec.newExchange()
            #expect(codec.encode(profile: profile, type: type, exchange: id, body: body) == (try next(from: "phone")))
            let sent = try next(from: "guard"), answer = try #require(codec.decode(sent))
            #expect(sent.indices.dropFirst(2).allSatisfy { at in
                var changed = sent
                changed[at] ^= 1
                return codec.decode(changed) == nil
            })
            #expect(answer.isEncrypted && answer.exchange == id)
            answers.append(answer)
        }
        #expect(exchange.isEmpty)
        #expect(try TLVReader.fabric(inIdentity: answers[1].body) == 0)
        #expect(try TLVReader.fabric(inIdentity: answers[3].body) == UInt64(vector.fabric, radix: 16))
        #expect(try #require(answers[4].status) == (0, 0x11) && answers[5].body == one)
        #expect(try #require(answers[8].status) == (0, 0))
    }

    // The first below is from upstream's own tests (Apache License 2.0, see NOTICE).
    @Test func theCiphersAreRight() {
        let aes = AES128(key: hex("000102030405060708090a0b0c0d0e0f"))
        #expect(Data(aes.encrypt([UInt8](hex("00112233445566778899aabbccddeeff")))) == hex("69c4e0d86a7b0430d8cdb78070b4c55a"))
        #expect(aes.counterMode(Data("hello nest guard!".utf8), sender: 0x99, message: 101) == hex("b6c2ec24303521cb3fe2c17e94f20c8ba4"))
        #expect(hkdfSHA1(Data("ikm-secret".utf8), salt: Data("salt1234".utf8), count: 56) == hex(
            "00f5c3558236de5c355305eb41828c79263f084559eb30a26bead5e076ef01f757a9e13c17c6276038ee0ab0ddde81e0ff1845d11c32a2e0"))
    }

    @Test func anyDifferenceIsNoticed() {
        let data = Data((0..<20).map { $0 * 13 })
        #expect(isSame(data, data) && !isSame(data, data.dropLast()))
        for at in data.indices {
            for bit in 0..<8 {
                var other = data
                other[at] ^= 1 << bit
                #expect(!isSame(data, other) && !isSame(other, data))
            }
        }
    }

    @Test func numbersAreRight() {
        let p = KeyAgreement.group.modulus, q = KeyAgreement.order, g = KeyAgreement.generator
        #expect(KeyAgreement.group.power(g, q) == .one)
        for _ in 0..<20 {
            let a = BigNumber.random(below: p), b = BigNumber.random(below: p)
            #expect(KeyAgreement.group.product(a, b) == (a * b) % p)
            #expect((a + b) - b == a && a < p)
            #expect(BigNumber(littleEndian: a.littleEndian(count: 128)) == a && BigNumber(bigEndian: a.bigEndian) == a)
        }
        #expect(KeyAgreement.group.power(p - .one, BigNumber(limbs: [2])) == .one)
        #expect(BigNumber.zero.bigEndian.isEmpty && KeyAgreement.group.power(g, .zero) == .one)
    }

    @Test func aProofIsForOneNameOnly() {
        let g = KeyAgreement.generator, x = BigNumber.random(below: KeyAgreement.order)
        var proof = KeyAgreement.prove(x, base: g, name: "I") { .random(below: $0) }
        #expect(KeyAgreement.isRight(proof, base: g, name: "I") && !KeyAgreement.isRight(proof, base: g, name: "R"))
        proof.power = .one
        #expect(!KeyAgreement.isRight(proof, base: g, name: "I"))
    }
}
