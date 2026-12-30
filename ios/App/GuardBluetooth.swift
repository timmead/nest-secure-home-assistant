import CoreBluetooth
import GuardBLE
import OSLog

/// Finds Guards nearby and connects to one of them.
@MainActor final class GuardBluetooth: NSObject {
    struct Nearby: Identifiable, Sendable {
        let found: FoundGuard
        /// In dBm: the nearer to 0, the closer.
        let signal: Int
        var id: UInt64 { found.node }
    }

    private nonisolated static let logger = Logger(subsystem: "io.github.timmead.SecureAlarmCompanion", category: "guard")
    private static let service = CBUUID(string: FoundGuard.service)
    /// The phone writes to the first, the Guard to the second.
    private static let write = CBUUID(string: "18EE2EF5-263D-4559-959F-4F9C429F9D11")
    private static let read = CBUUID(string: "18EE2EF5-263D-4559-959F-4F9C429F9D12")

    /// Made when it is first needed, because iOS asks for permission then.
    private lazy var central = CBCentralManager(delegate: self, queue: .main, options: [CBCentralManagerOptionShowPowerAlertKey: false])
    private var nearby: [UInt64: Nearby] = [:]
    private var peripherals: [UInt64: CBPeripheral] = [:]
    private var searching: AsyncThrowingStream<[Nearby], any Error>.Continuation?

    private var peripheral: CBPeripheral?
    private var packets: AsyncThrowingStream<Data, any Error>.Continuation?
    /// Bluetooth answers one thing at a time, and never says that it has given up.
    private var waiting: (id: Int, continuation: CheckedContinuation<Void, any Error>)?
    private var calls = 0

    /// The lines hold no contents, names, keys or IDs.
    nonisolated static let log: GuardLog = { line in logger.info("\(line, privacy: .public)") }

    /// Every Guard found so far, whenever that changes. Searches until nobody listens any more.
    func search() -> AsyncThrowingStream<[Nearby], any Error> {
        let (stream, continuation) = AsyncThrowingStream<[Nearby], any Error>.makeStream()
        searching?.finish()
        searching = continuation
        nearby = [:]
        continuation.onTermination = { [weak self] reason in
            // Otherwise a newer search has taken over, or Bluetooth is off.
            guard case .cancelled = reason else { return }
            Task { @MainActor in self?.stopSearching() }
        }
        startSearching()
        return stream
    }

    private func stopSearching() {
        searching = nil
        if central.state == .poweredOn { central.stopScan() }
    }

    private func startSearching() {
        guard searching != nil else { return }
        do {
            // Not only for the service: the Guard names it in its data, and perhaps not in its list of services.
            if try isReady() { central.scanForPeripherals(withServices: nil, options: [CBCentralManagerScanOptionAllowDuplicatesKey: true]) }
        } catch {
            searching?.finish(throwing: error)
            searching = nil
        }
    }

    /// False: iOS has not said yet.
    private func isReady() throws(GuardSetupError) -> Bool {
        switch central.state {
        case .poweredOn: true
        case .poweredOff: throw .bluetooth(.off)
        case .unauthorized: throw .bluetooth(.notAllowed)
        case .unsupported: throw .bluetooth(.notSupported)
        default: false
        }
    }

    /// One connection at a time.
    func radio(for nearby: Nearby) -> any GuardRadio {
        peripheral = peripherals[nearby.id]
        return self
    }

    private func call(_ step: String, within limit: Duration, _ start: () -> Void) async throws {
        guard waiting == nil else { throw GuardSetupError.unexpected("two calls at once") }
        calls += 1
        let id = calls
        let timer = Task {
            try await Task.sleep(for: limit)
            end(.failure(GuardSetupError.timedOut(step: step)), id: id)
        }
        defer { timer.cancel() }
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation {
                waiting = (id, $0)
                start()
            }
        } onCancel: {
            Task { await end(.failure(CancellationError()), id: id) }
        }
    }

    private func end(_ result: Result<Void, any Error>, id: Int? = nil) {
        guard let waiting, id == nil || waiting.id == id else { return }
        self.waiting = nil
        waiting.continuation.resume(with: result)
    }

    /// What the last call was about has happened, or not.
    private func end(_ error: (any Error)?) {
        if let error { Self.logger.error("\(String(describing: error), privacy: .public)") }
        end(error == nil ? .success(()) : .failure(GuardSetupError.disconnected))
    }

    private func characteristic(_ id: CBUUID) throws -> (CBPeripheral, CBCharacteristic) {
        guard let peripheral, peripheral.state == .connected,
              let found = peripheral.services?.first(where: { $0.uuid == Self.service })?.characteristics?.first(where: { $0.uuid == id })
        else { throw GuardSetupError.disconnected }
        return (peripheral, found)
    }
}

extension GuardBluetooth: GuardRadio {
    func open() async throws -> GuardConnection {
        guard let peripheral, try isReady() else { throw GuardSetupError.disconnected }
        let (stream, continuation) = AsyncThrowingStream<Data, any Error>.makeStream()
        packets = continuation
        peripheral.delegate = self
        try await call("connect", within: .seconds(20)) { central.connect(peripheral) }
        try await call("services", within: .seconds(15)) { peripheral.discoverServices([Self.service]) }
        guard let service = peripheral.services?.first(where: { $0.uuid == Self.service }) else { throw GuardSetupError.unexpected("services") }
        try await call("characteristics", within: .seconds(15)) { peripheral.discoverCharacteristics([Self.write, Self.read], for: service) }
        // Without an answer, although each write gets one: a longer write would be sent in several parts.
        return GuardConnection(largestWrite: peripheral.maximumWriteValueLength(for: .withoutResponse), packets: stream)
    }

    func write(_ packet: Data) async throws {
        let (peripheral, characteristic) = try characteristic(Self.write)
        try await call("write", within: .seconds(10)) { peripheral.writeValue(packet, for: characteristic, type: .withResponse) }
    }

    func subscribe() async throws {
        let (peripheral, characteristic) = try characteristic(Self.read)
        try await call("subscribe", within: .seconds(10)) { peripheral.setNotifyValue(true, for: characteristic) }
    }

    func close() async {
        packets?.finish()
        packets = nil
        end(.failure(GuardSetupError.disconnected))
        if let peripheral { central.cancelPeripheralConnection(peripheral) }
    }
}

// The manager was given the main queue.
extension GuardBluetooth: @preconcurrency CBCentralManagerDelegate {
    func centralManagerDidUpdateState(_ central: CBCentralManager) {
        startSearching()
        if central.state != .poweredOn { lost() }
    }

    func centralManager(_ central: CBCentralManager, didDiscover peripheral: CBPeripheral, advertisementData: [String: Any], rssi: NSNumber) {
        guard let data = (advertisementData[CBAdvertisementDataServiceDataKey] as? [CBUUID: Data])?[Self.service],
              let found = FoundGuard(serviceData: data) else { return }
        // 127: not known. Small changes would only make a list restless.
        let signal = rssi.intValue == 127 ? -100 : rssi.intValue
        if let known = nearby[found.node], known.found == found, abs(known.signal - signal) < 10 { return }
        nearby[found.node] = Nearby(found: found, signal: signal)
        peripherals[found.node] = peripheral
        searching?.yield(nearby.values.sorted { $0.signal > $1.signal })
    }

    func centralManager(_ central: CBCentralManager, didConnect peripheral: CBPeripheral) { end(nil) }
    func centralManager(_ central: CBCentralManager, didFailToConnect peripheral: CBPeripheral, error: (any Error)?) {
        end(error ?? GuardSetupError.disconnected)
    }

    func centralManager(_ central: CBCentralManager, didDisconnectPeripheral peripheral: CBPeripheral, error: (any Error)?) {
        Self.logger.info("disconnected: \(error.map { String(describing: $0) } ?? "as asked", privacy: .public)")
        lost()
    }

    private func lost() {
        packets?.finish()
        packets = nil
        end(.failure(GuardSetupError.disconnected))
    }
}

extension GuardBluetooth: @preconcurrency CBPeripheralDelegate {
    func peripheral(_ peripheral: CBPeripheral, didDiscoverServices error: (any Error)?) { end(error) }
    func peripheral(_ peripheral: CBPeripheral, didDiscoverCharacteristicsFor service: CBService, error: (any Error)?) { end(error) }
    func peripheral(_ peripheral: CBPeripheral, didWriteValueFor characteristic: CBCharacteristic, error: (any Error)?) { end(error) }
    func peripheral(_ peripheral: CBPeripheral, didUpdateNotificationStateFor characteristic: CBCharacteristic, error: (any Error)?) { end(error) }

    func peripheral(_ peripheral: CBPeripheral, didUpdateValueFor characteristic: CBCharacteristic, error: (any Error)?) {
        if characteristic.uuid == Self.read, let value = characteristic.value { packets?.yield(value) }
    }
}
