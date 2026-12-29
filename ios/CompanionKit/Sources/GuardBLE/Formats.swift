// Derived from Nest Secure Resurrection (ios/Packages/NestGuardCore), Apache License 2.0. See NOTICE.
// Changed for this app.
import Foundation

/// What a Guard says about itself to anyone nearby.
public struct FoundGuard: Hashable, Sendable {
    public static let service = "FEAF"

    public let node: UInt64
    /// Nil: it does not say. A hint only; the Guard itself is asked before anything is changed.
    public let isSetUp: Bool?

    /// Nil: some other device.
    public init?(serviceData: Data) {
        var reader = ByteReader(serviceData)
        guard (try? reader.byte()) == 0x10, (try? reader.bytes(3)) != nil,
              (try? reader.uint16()) == 0x235A, (try? reader.uint16()) == 0x000C,
              let node = try? reader.number(8), node != 0 else { return nil }
        self.node = node
        isSetUp = (try? reader.byte()).map { $0 != 0 }
    }
}

/// The network the Guard is to join. Only WPA2-Personal.
public struct WiFiNetwork: Sendable {
    let name, password: Data

    public init(name: String, password: String) throws(GuardSetupError) {
        (self.name, self.password) = (Data(name.utf8), Data(password.utf8))
        guard (1...32).contains(self.name.count) else { throw .wifi(.name) }
        guard (8...63).contains(self.password.count) else { throw .wifi(.password) }
    }

    /// OpenWeave's NetworkInfo.
    var encoded: Data {
        var data = Data()
        func add(_ control: UInt8, _ tag: UInt16, _ value: Data) {
            data.append(control)
            data.append(littleEndian: UInt32(0x0003_0000))
            data.append(littleEndian: tag)
            data += value
        }
        add(0xD5, 32, Data())
        add(0xC4, 34, Data([1]))  // Wi-Fi
        add(0xCC, 64, [UInt8(name.count)] + name)
        add(0xC4, 65, Data([2]))  // managed
        add(0xC4, 66, Data([1]))  // a station
        add(0xC4, 67, Data([4]))  // WPA2-Personal
        add(0xD0, 68, [UInt8(password.count)] + password)
        data.append(0x18)
        return data
    }
}

/// What the Home Assistant app makes for the Guard, once it knows the Guard's fabric.
public struct ServiceRegistration: Sendable {
    let encoded: Data

    public init(service: UInt64 = 0x18B4_3001_0000_0001, account: Data, configuration: Data, pairingToken: Data) throws(GuardSetupError) {
        let fields = [account, configuration, pairingToken, Data()]
        guard service != 0, fields.dropLast().allSatisfy({ !$0.isEmpty && $0.count <= UInt16.max }), configuration.first == 0xD5 else {
            throw .unexpected("service registration")
        }
        var data = Data()
        for field in fields { data.append(littleEndian: UInt16(field.count)) }
        data.append(littleEndian: service)
        encoded = fields.reduce(data, +)
    }
}

/// Weave's tag-length-value format, as far as the Guard's answers need it.
struct TLVReader {
    enum Tag: Equatable { case none, context(UInt8), profile(UInt32, UInt32) }
    enum Kind: Equatable { case number(UInt64), start, end, other }
    struct Element: Equatable {
        var tag: Tag
        var kind: Kind
        /// Of the element itself: 0 for the outermost.
        var depth: Int
    }

    private var reader: ByteReader
    private var depth = 0

    init(_ data: Data) { reader = ByteReader(data) }

    /// Nil: the end.
    mutating func next() throws(ByteReader.Truncated) -> Element? {
        guard !reader.rest.isEmpty else {
            guard depth == 0 else { throw ByteReader.Truncated() }
            return nil
        }
        let control = try reader.byte(), type = control & 0x1F
        let tag: Tag = switch control >> 5 {
        case 0: .none
        case 1: .context(try reader.byte())
        case 2, 4: .profile(0, UInt32(try reader.uint16()))
        case 3, 5: .profile(0, try reader.uint32())
        // Vendor and profile, 2 bytes each.
        case 6: .profile(UInt32(try reader.uint16()) << 16 | UInt32(try reader.uint16()), UInt32(try reader.uint16()))
        default: .profile(UInt32(try reader.uint16()) << 16 | UInt32(try reader.uint16()), try reader.uint32())
        }
        var element = Element(tag: tag, kind: .other, depth: depth)
        switch type {
        case 0x00...0x07: element.kind = .number(try reader.number(1 << Int(type & 3)))
        case 0x0A, 0x0B: _ = try reader.number(type == 0x0A ? 4 : 8)
        case 0x0C...0x13: _ = try reader.bytes(Int(clamping: try reader.number(1 << Int(type & 3))))
        case 0x15...0x17:
            element.kind = .start
            depth += 1
        case 0x18:
            guard depth > 0 else { throw ByteReader.Truncated() }
            depth -= 1
            element.kind = .end
            element.depth = depth
        case 0x08, 0x09, 0x14: break
        default: throw ByteReader.Truncated()
        }
        return element
    }

    /// The Guard's fabric, from its answer to Identify. 0: it has none.
    static func fabric(inIdentity data: Data) throws(GuardSetupError) -> UInt64 {
        do {
            var reader = TLVReader(data), fabric: UInt64 = 0
            guard try reader.next() == Element(tag: .profile(0x0E, 1), kind: .start, depth: 0) else { throw GuardSetupError.unexpected("identity") }
            while let element = try reader.next() {
                if element.depth == 1, element.tag == .context(11), case .number(let value) = element.kind { fabric = value }
            }
            return fabric
        } catch { throw .unexpected("identity") }
    }

    /// The numbers of the Wi-Fi networks the Guard has saved.
    static func wifiNetworks(in data: Data) throws(GuardSetupError) -> [UInt32] {
        do {
            var reader = TLVReader(Data(data.dropFirst())), found: [UInt32] = [], count = 0
            var id: UInt64?, type: UInt64?
            while let element = try reader.next() {
                switch (element.depth, element.tag, element.kind) {
                case (1, _, .start): (id, type) = (nil, nil)
                case (1, _, .end):
                    count += 1
                    guard let id, let type else { throw GuardSetupError.unexpected("networks") }
                    if type == 1 { found.append(UInt32(truncatingIfNeeded: id)) }
                case (2, .profile(3, 33), .number(let value)): id = value
                case (2, .profile(3, 34), .number(let value)): type = value
                default: break
                }
            }
            guard let said = data.first, count == Int(said) else { throw GuardSetupError.unexpected("networks") }
            return found
        } catch { throw .unexpected("networks") }
    }
}
