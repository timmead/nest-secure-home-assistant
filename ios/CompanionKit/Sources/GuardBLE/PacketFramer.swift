// Derived from Nest Secure Resurrection (ios/Packages/NestGuardCore), Apache License 2.0. See NOTICE.
// Changed for this app.
import Foundation

/// Cuts messages into Bluetooth packets and puts them together again. Weave calls this BTP.
///
/// Each packet has a number, also one that only acknowledges, and the other side must acknowledge it.
/// The Guard ends the connection if that takes too long, or if a number is acknowledged twice.
struct PacketFramer {
    enum Event: Equatable { case ready, acknowledgement, fragment, message(Data) }

    /// Versions 2 and 3, packets of up to 247 bytes, a window of 6.
    static let handshake = Data([0x6E, 0x6C, 0x23, 0, 0, 0, 0xF7, 0, 6])
    /// The Guard offers 128. 120 is what is known to work with a real one.
    static let largestPacket = 120

    private(set) var isReady = false
    private(set) var packetSize: Int
    /// How many packets may be on their way without being acknowledged.
    private var window = 3
    private var next: UInt8 = 0
    /// Sent, but not acknowledged.
    private var waiting = 0
    private var received: UInt8?
    private var incoming: Data?
    private var expected = 0

    init(largestWrite: Int) { packetSize = min(largestWrite, Self.largestPacket) }

    /// Whether the Guard still has to be told what has arrived.
    var owesAcknowledgement: Bool { received != nil }
    var maySendAcknowledgement: Bool { waiting < window }
    /// Data leaves the last place to an acknowledgement. Otherwise both sides could wait for each other.
    var maySendData: Bool { waiting < window - 1 }

    /// The part of `message` that starts at `offset`, and where the next one starts.
    mutating func packet(of message: Data, from offset: Int) -> (Data, next: Int) {
        var flags: UInt8 = offset == 0 ? 0x01 : 0x02
        var head = Data()
        if let received {
            flags |= 0x08
            head.append(received)
        }
        head.append(next)
        if offset == 0 { head.append(littleEndian: UInt16(message.count)) }
        let end = min(message.count, offset + packetSize - 1 - head.count)
        if end == message.count { flags |= 0x04 }
        sent()
        return ([flags] + head + message[(message.startIndex + offset)..<(message.startIndex + end)], end)
    }

    /// Only when one is owed.
    mutating func acknowledgement() -> Data {
        defer { sent() }
        return Data([0x08, received!, next])
    }

    private mutating func sent() {
        received = nil
        next &+= 1
        waiting += 1
    }

    mutating func receive(_ packet: Data) throws(GuardSetupError) -> Event {
        do {
            var reader = ByteReader(packet)
            guard isReady else {
                guard try reader.uint16() == 0x6C6E, try reader.byte() & 0x0F != 0 else { throw GuardSetupError.unexpected("handshake") }
                packetSize = min(packetSize, max(20, Int(try reader.uint16())))
                window = max(2, Int(try reader.byte()))
                // It counts as the Guard's packet 0.
                received = 0
                isReady = true
                return .ready
            }
            let flags = try reader.byte()
            if flags & 0x08 != 0 {
                // From the number acknowledged to the next one to send.
                let open = Int(next &- 1 &- (try reader.byte()))
                if open < waiting { waiting = open }
            }
            received = try reader.byte()
            guard flags & 0x07 != 0 else { return .acknowledgement }
            if flags & 0x01 != 0 {
                expected = Int(try reader.uint16())
                incoming = Data()
            }
            guard incoming != nil else { throw GuardSetupError.unexpected("packet") }
            incoming! += reader.rest
            guard flags & 0x04 != 0 else { return .fragment }
            defer { incoming = nil }
            guard incoming!.count >= expected else { throw GuardSetupError.unexpected("packet") }
            return .message(Data(incoming!.prefix(expected)))
        } catch let error as GuardSetupError { throw error } catch { throw .unexpected("packet") }
    }

    /// For the log: what kind of packet it is, and nothing of what is in it.
    static func describe(_ packet: Data) -> String {
        let bytes = Array(packet)
        if bytes.starts(with: [0x6E, 0x6C]) { return "handshake \(bytes.map { String(format: "%02x", $0) }.joined())" }
        var reader = ByteReader(packet)
        guard let flags = try? reader.byte() else { return "empty" }
        let acknowledged = flags & 0x08 != 0 ? (try? reader.byte()).map { " ack=\($0)" } ?? "" : ""
        let number = (try? reader.byte()).map { " seq=\($0)" } ?? ""
        return String(format: "flags=0x%02x", flags) + acknowledged + number + " len=\(bytes.count)"
    }
}
