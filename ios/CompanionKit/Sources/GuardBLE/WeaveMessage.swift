// Derived from Nest Secure Resurrection (ios/Packages/NestGuardCore), Apache License 2.0. See NOTICE.
// Changed for this app.
import Foundation

enum Profile {
    static let common: UInt32 = 0, echo: UInt32 = 1, network: UInt32 = 3, security: UInt32 = 4, fabric: UInt32 = 5,
               device: UInt32 = 0x0E, service: UInt32 = 0x0F
}

struct WeaveMessage: Equatable {
    var isEncrypted: Bool
    var profile: UInt32
    var type: UInt8
    var exchange: UInt16
    var body: Data

    /// A StatusReport's list and code; 0 and 0 mean success.
    var status: (profile: UInt32, code: UInt16)? {
        var reader = ByteReader(body)
        guard profile == Profile.common, type == 1, let list = try? reader.uint32(), let code = try? reader.uint16() else { return nil }
        return (list, code)
    }
}

/// Packs and unpacks Weave's messages between this phone and one Guard.
struct WeaveCodec: Sendable {
    struct Keys: Sendable {
        var encryption: AES128
        var integrity: Data
    }

    static let phone: UInt64 = 0x99
    static let keyID: UInt16 = 0x2001

    let node: UInt64
    var keys: Keys?
    private var lastMessage: UInt32 = 100
    private var lastExchange: UInt16 = 0x1000

    init(node: UInt64) { self.node = node }

    mutating func newExchange() -> UInt16 {
        lastExchange &+= 1
        return lastExchange
    }

    /// Encrypted as soon as there are keys.
    mutating func encode(profile: UInt32, type: UInt8, exchange: UInt16, body: Data) -> Data {
        lastMessage &+= 1
        var ends = Data(), header = Data(), inner = Data([0x11, type])
        ends.append(littleEndian: Self.phone)
        ends.append(littleEndian: node)
        header.append(littleEndian: UInt16(keys == nil ? 0x1300 : 0x1310))
        header.append(littleEndian: lastMessage)
        header += ends
        inner.append(littleEndian: exchange)
        inner.append(littleEndian: profile)
        inner += body
        guard let keys else { return header + inner }
        header.append(littleEndian: Self.keyID)
        return header + keys.encryption.counterMode(inner + hmacSHA1(ends + inner, key: keys.integrity), sender: Self.phone, message: lastMessage)
    }

    /// Nil: not a message from this Guard to this phone, or one that was changed on its way.
    func decode(_ data: Data) -> WeaveMessage? {
        var reader = ByteReader(data)
        guard let flags = try? reader.uint16(), let number = try? reader.uint32() else { return nil }
        guard flags & 0x0200 == 0 || (try? reader.number(8)) == node, flags & 0x0100 == 0 || (try? reader.number(8)) == Self.phone else { return nil }
        let encryption = flags >> 4 & 0xF
        var inner = Data()
        switch encryption {
        case 0: inner = Data(reader.rest)
        case 1:
            guard let keys, (try? reader.uint16()) == Self.keyID, reader.rest.count >= 28 else { return nil }
            let plain = keys.encryption.counterMode(Data(reader.rest), sender: node, message: number)
            inner = Data(plain.dropLast(20))
            var signed = Data()
            signed.append(littleEndian: node)
            signed.append(littleEndian: Self.phone)
            guard isSame(hmacSHA1(signed + inner, key: keys.integrity), Data(plain.suffix(20))) else { return nil }
        default: return nil
        }
        var fields = ByteReader(inner)
        guard (try? fields.byte()) != nil, let type = try? fields.byte(), let exchange = try? fields.uint16(),
              let profile = try? fields.uint32() else { return nil }
        return WeaveMessage(isEncrypted: encryption == 1, profile: profile, type: type, exchange: exchange, body: Data(fields.rest))
    }
}
