import Foundation
@testable import GuardBLE
import Testing

@Suite struct FormatTests {
    @Test func aGuardIsRecognised() throws {
        let new = try #require(FoundGuard(serviceData: hex("100100025a230c00010000000030b41800")))
        #expect(new.node == 0x18B4_3000_0000_0001 && new.isSetUp == false)
        #expect(FoundGuard(serviceData: hex("100100025a230c00010000000030b41801"))?.isSetUp == true)
        #expect(FoundGuard(serviceData: hex("100100025a230c00010000000030b418")).map { $0.isSetUp == nil } == true)
        // Another make, another product, no ID, too short, some other device.
        for other in ["100100025b230c00010000000030b41800", "100100025a230d00010000000030b41800", "100100025a230c00000000000000000000",
                      "100100025a230c0001000000", "", "1303c36369f920265ed7e97378cc3590cba50189"] {
            #expect(FoundGuard(serviceData: hex(other)) == nil)
        }
    }

    @Test func networksOutsideTheLimitsAreRefused() throws {
        #expect(throws: GuardSetupError.wifi(.name)) { try WiFiNetwork(name: "", password: "12345678") }
        #expect(throws: GuardSetupError.wifi(.name)) { try WiFiNetwork(name: String(repeating: "é", count: 17), password: "12345678") }
        #expect(throws: GuardSetupError.wifi(.password)) { try WiFiNetwork(name: "Home", password: "1234567") }
        #expect(throws: GuardSetupError.wifi(.password)) { try WiFiNetwork(name: "Home", password: String(repeating: "x", count: 64)) }
        _ = try WiFiNetwork(name: String(repeating: "é", count: 16), password: String(repeating: "x", count: 63))
    }

    @Test func onlyWiFiNetworksAreListed() throws {
        func network(_ id: String, _ type: String) -> String { "15c6000003002100\(id)c4000003002200\(type)18" }
        let two = hex("0216" + network("07000000", "01") + network("08000000", "02") + "18")
        #expect(try TLVReader.wifiNetworks(in: two) == [7])
        #expect(try TLVReader.wifiNetworks(in: hex("001618")) == [])
        // A wrong count, no list, a network without a type, cut off.
        for bad in [hex("0116") + two.dropFirst(2), Data(), hex("011615c60000030021000700000018" + "18"), two.dropLast(3)] {
            #expect(throws: GuardSetupError.unexpected("networks")) { try TLVReader.wifiNetworks(in: bad) }
        }
    }

    @Test func anIdentityIsReadWhateverElseIsInIt() throws {
        // A structure within it has a field 11 of its own.
        #expect(try TLVReader.fabric(inIdentity: hex("d500000e000100" + "240105" + "3509240b0718" + "270b4200000000000d00" + "18")) == 0x000D_0000_0000_0042)
        for bad in ["", "d500000e000200" + "18", "d500000e000100" + "240b", "d500000e000100" + "2c0bff", "d500000e000100" + "1f18"] {
            #expect(throws: GuardSetupError.unexpected("identity")) { try TLVReader.fabric(inIdentity: hex(bad)) }
        }
    }

    @Test func anIncompleteRegistrationIsRefused() {
        #expect(throws: GuardSetupError.self) { try ServiceRegistration(account: Data(), configuration: hex("D5"), pairingToken: hex("01")) }
        #expect(throws: GuardSetupError.self) { try ServiceRegistration(account: hex("01"), configuration: hex("D4"), pairingToken: hex("01")) }
    }
}

@Suite struct PacketTests {
    /// What the real Guard answered: version 3, 128 bytes, a window of 3.
    private static let answer = hex("6e6c03800003")

    private func ready(largestWrite: Int = 500) throws -> PacketFramer {
        var framer = PacketFramer(largestWrite: largestWrite)
        #expect(try framer.receive(Self.answer) == .ready)
        return framer
    }

    @Test func packetsAreNeverLargerThanAllSidesAllow() throws {
        #expect(try ready().packetSize == 120 && ready(largestWrite: 60).packetSize == 60)
        var framer = PacketFramer(largestWrite: 500)
        _ = try framer.receive(hex("6e6c03640003"))
        #expect(framer.packetSize == 100)
        let (first, next) = framer.packet(of: Data(count: 250), from: 0)
        #expect(first.count == 100 && first.prefix(5) == hex("090000fa00") && next == 95)
    }

    @Test func theHandshakeIsAcknowledged() throws {
        var framer = try ready()
        #expect(framer.owesAcknowledgement && framer.acknowledgement() == hex("080000") && !framer.owesAcknowledgement)
    }

    @Test func aMessageIsCutAndPutTogether() throws {
        var sender = try ready(largestWrite: 24), receiver = try ready()
        let message = Data((0..<200).map { UInt8($0) })
        var offset = 0, events: [PacketFramer.Event] = []
        while offset < message.count {
            let (packet, next) = sender.packet(of: message, from: offset)
            #expect(packet.count <= 24)
            events.append(try receiver.receive(packet))
            offset = next
        }
        #expect(events.count > 8 && events.dropLast().allSatisfy { $0 == .fragment } && events.last == .message(message))
    }

    @Test func theWindowIsKept() throws {
        var framer = try ready()
        _ = framer.acknowledgement()
        #expect(framer.maySendData)
        _ = framer.packet(of: Data([1]), from: 0)
        // The last place is for an acknowledgement.
        #expect(!framer.maySendData && framer.maySendAcknowledgement)
        #expect(try framer.receive(hex("080101")) == .acknowledgement)
        #expect(framer.maySendData && framer.owesAcknowledgement)
        // An old number opens nothing again.
        _ = framer.acknowledgement()
        _ = framer.packet(of: Data([1]), from: 0)
        _ = try framer.receive(hex("080102"))
        #expect(!framer.maySendData)
    }

    @Test func theNumbersStartAgain() throws {
        var framer = try ready()
        for number in 0..<600 {
            #expect(framer.acknowledgement()[2] == UInt8(number % 256))
            _ = try framer.receive(Data([0x08, UInt8(number % 256), UInt8((number + 1) % 256)]))
            #expect(framer.maySendData)
        }
    }

    @Test func nonsenseIsRefused() throws {
        for packet in ["", "08", "0100", "0600ff", "05000500ff"] {
            var framer = try ready()
            #expect(throws: GuardSetupError.unexpected("packet")) { try framer.receive(hex(packet)) }
        }
        var framer = PacketFramer(largestWrite: 100)
        #expect(throws: GuardSetupError.self) { try framer.receive(hex("6e6c00800003")) }  // no common version
    }

    @Test func theLogShowsNothingOfTheContents() {
        #expect(PacketFramer.describe(hex("05070200") + Data("SECRET".utf8)) == "flags=0x05 seq=7 len=10")
        #expect(PacketFramer.describe(hex("0a0307") + Data("SECRET".utf8)) == "flags=0x0a ack=3 seq=7 len=9")
    }
}
