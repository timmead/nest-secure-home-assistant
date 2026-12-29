// Derived from Nest Secure Resurrection (ios/Packages/NestGuardCore), Apache License 2.0. See NOTICE.
// Changed for this app.
import Foundation

/// Proves to the Guard that this phone knows its Entry Key, and agrees on keys, without sending it.
/// OpenWeave calls this PASE, configuration 1: J-PAKE in a 1024-bit group.
struct KeyAgreement: Sendable {
    /// Why it stopped. None of them says that the Entry Key is wrong: only the last step shows that.
    struct Malformed: Error {}

    static let group = Field(BigNumber(hex: """
        E0A67598CD1B763BC98C8ABB333E5DDA0CD3AA0E5E1FB5BA8A7B4EABC10BA338\
        FAE06DD4B90FDA70D7CF0CB0C638BE3341BEC0AF8A7330A3307DED2299A0EE60\
        6DF035177A239C34A912C202AA5F83B9C4A7CF0235B5316BFC6EFB9A24841125\
        8B30B839AF172440F32563056CB67A861158DDD90E6A894C72A5BBEF9E286C6B
        """))
    static let order = BigNumber(hex: "E950511EAB424B9A19A2AEB4E159B7844C589C4F")
    static let generator = BigNumber(hex: """
        D29D5121B0423C2769AB21843E5A3240FF19CACC792264E3BB6BE4F78EDD1B15\
        C4DFF7F1D905431F0AB16790E1F773B5CE01C804E509066A9919F5195F4ABC58\
        189FD9FF987389CB5BEDF21B4DAB4F8B76A055FFE2770988FE2EC2DE11AD9221\
        9F0B351869AC24DA3D7BA87011A701CE8EE7BFE49486ED4527B7186CA4610A75
        """)
    private static let configuration: UInt32 = 0x235A_0001

    /// Shows that the sender knows x for g^x.
    struct Proof: Equatable {
        var power, commitment, answer: BigNumber
    }

    private let secret: BigNumber
    private let us, them: String
    private let x2: BigNumber
    private let random: @Sendable (BigNumber) -> BigNumber
    private let first, second: Proof
    private var expected = Data()

    /// `random` gives a number below the one it gets. Only tests set it.
    init(node: UInt64, entryKey: String, random: @escaping @Sendable (BigNumber) -> BigNumber = { .random(below: $0) }) throws(GuardSetupError) {
        let key = entryKey.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard key.count == 6, key.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber) }) else { throw .invalidKey }
        secret = BigNumber(bigEndian: Array(key.utf8))
        let ends = [WeaveCodec.phone, node].map { String(format: "%016llX", $0) }
        let rest = String(format: "%04X,1,1,T,%08X,00", Int(WeaveCodec.keyID), Self.configuration)
        us = "I,\(ends[0]),\(ends[1]),\(rest)"
        them = "R,\(ends[1]),\(ends[0]),\(rest)"
        self.random = random
        let x1 = random(Self.order)
        x2 = random(Self.order - .one) + .one
        first = Self.prove(x1, base: Self.generator, name: us, random: random)
        second = Self.prove(x2, base: Self.generator, name: us, random: random)
    }

    /// The first message, type 1.
    var opening: Data {
        var data = Data()
        data.append(littleEndian: UInt32(WeaveCodec.keyID) | 1 << 16 | 1 << 20 | 1 << 31)
        data.append(littleEndian: UInt32(32 | 32 << 8 | 5 << 16))
        data.append(littleEndian: Self.configuration)
        for number in [first.power, second.power, first.commitment] { data += number.littleEndian(count: 128) }
        data += first.answer.littleEndian(count: 20)
        data += second.commitment.littleEndian(count: 128)
        data += second.answer.littleEndian(count: 20)
        return data
    }

    /// From the Guard's messages 2 and 3: message 4, and the keys if the Entry Key was right.
    mutating func answer(_ opening: Data, _ proof: Data) throws(Malformed) -> (Data, WeaveCodec.Keys) {
        let group = Self.group
        let theirs: (Proof, Proof, Proof)
        do {
            var reader = ByteReader(opening)
            let (power, commitment, answer) = try Self.sizes(&reader)
            let gx3 = BigNumber(littleEndian: try reader.bytes(power)), gx4 = BigNumber(littleEndian: try reader.bytes(power))
            var next = ByteReader(proof)
            let sizes = try Self.sizes(&next)
            theirs = (
                Proof(power: gx3, commitment: BigNumber(littleEndian: try reader.bytes(commitment)), answer: BigNumber(littleEndian: try reader.bytes(answer))),
                Proof(power: gx4, commitment: BigNumber(littleEndian: try reader.bytes(commitment)), answer: BigNumber(littleEndian: try reader.bytes(answer))),
                Proof(power: BigNumber(littleEndian: try next.bytes(sizes.0)), commitment: BigNumber(littleEndian: try next.bytes(sizes.1)),
                      answer: BigNumber(littleEndian: try next.bytes(sizes.2))))
        } catch { throw Malformed() }
        guard Self.isRight(theirs.0, base: Self.generator, name: them), Self.isRight(theirs.1, base: Self.generator, name: them),
              Self.isRight(theirs.2, base: group.product(theirs.0.power, first.power, second.power), name: them) else { throw Malformed() }

        let mask = group.power(group.power(theirs.1.power, x2), Self.order - secret)
        let shared = group.power(group.product(theirs.2.power, mask), x2)
        let ours = Self.prove((x2 * secret) % Self.order, base: group.product(first.power, theirs.0.power, theirs.1.power), name: us, random: random)
        let material = hkdfSHA1(Self.hashed(shared), salt: sha1(Self.hashed(ours.commitment)) + sha1(Self.hashed(theirs.2.commitment)), count: 56)
        expected = sha1(Data(material[36..<56]))

        var data = Data()
        data.append(littleEndian: UInt32(32 | 32 << 8 | 5 << 16 | 5 << 24))
        for number in [ours.power, ours.commitment] { data += number.littleEndian(count: 128) }
        data += ours.answer.littleEndian(count: 20)
        data += sha1(expected)
        return (data, WeaveCodec.Keys(encryption: AES128(key: Data(material[0..<16])), integrity: Data(material[16..<36])))
    }

    /// Whether the Guard's message 5 shows that it has the same keys.
    func isConfirmed(by confirmation: Data) -> Bool { !expected.isEmpty && isSame(confirmation, expected) }

    /// In bytes: of a power, a commitment and an answer.
    private static func sizes(_ reader: inout ByteReader) throws(ByteReader.Truncated) -> (Int, Int, Int) {
        let words = [UInt8](try reader.bytes(4))
        return (Int(words[0]) * 4, Int(words[1]) * 4, Int(words[2]) * 4)
    }

    /// As OpenSSL's J-PAKE hashes a number.
    private static func hashed(_ number: BigNumber) -> Data { number == .zero ? Data([0, 0]) : [0] + number.bigEndian }

    private static func challenge(base: BigNumber, _ proof: (power: BigNumber, commitment: BigNumber), name: String) -> BigNumber {
        BigNumber(bigEndian: Array(sha1([base.bigEndian, proof.commitment.bigEndian, proof.power.bigEndian, Data(name.utf8)]
            .reduce(Data()) { $0 + Data(bigEndianOf: UInt16($1.count)) + $1 })))
    }

    static func prove(_ x: BigNumber, base: BigNumber, name: String, random: (BigNumber) -> BigNumber) -> Proof {
        let r = random(order)
        let power = group.power(base, x), commitment = group.power(base, r)
        let subtracted = (x * challenge(base: base, (power, commitment), name: name)) % order
        return Proof(power: power, commitment: commitment, answer: (r + order - subtracted) % order)
    }

    static func isRight(_ proof: Proof, base: BigNumber, name: String) -> Bool {
        guard (.one ..< group.modulus).contains(proof.power), proof.power != .one,
              (.one ..< group.modulus).contains(proof.commitment), proof.answer < order,
              group.power(proof.power, order) == .one, group.power(proof.commitment, order) == .one else { return false }
        let challenge = challenge(base: base, (proof.power, proof.commitment), name: name) % order
        return group.product(group.power(base, proof.answer), group.power(proof.power, challenge)) == proof.commitment
    }
}
