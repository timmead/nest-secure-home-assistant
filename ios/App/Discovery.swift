import Foundation
import HAClient
import Network
import Observation

/// Home Assistants that announce themselves on the network.
@MainActor @Observable
final class Discovery {
    struct Instance: Identifiable, Equatable {
        var id: String
        var name: String
        var address: InstanceAddress
    }

    private(set) var instances: [Instance] = []
    /// The user has not allowed the app to use the local network.
    private(set) var isDenied = false

    /// Looks for as long as the task runs.
    func run() async {
        let browser = NWBrowser(for: .bonjourWithTXTRecord(type: "_home-assistant._tcp", domain: nil), using: .tcp)
        browser.browseResultsChangedHandler = { [weak self] results, _ in
            let found = results.compactMap(Self.instance).sorted { $0.name < $1.name }
            Task { @MainActor in self?.instances = found }
        }
        browser.stateUpdateHandler = { [weak self] state in
            var denied = false
            if case .waiting(.dns(let code)) = state { denied = Int(code) == kDNSServiceErr_PolicyDenied }
            Task { @MainActor [denied] in self?.isDenied = denied }
        }
        browser.start(queue: .main)
        while !Task.isCancelled { try? await Task.sleep(for: .seconds(60)) }
        browser.cancel()
    }

    nonisolated private static func instance(_ result: NWBrowser.Result) -> Instance? {
        guard case .bonjour(let record) = result.metadata, let id = record["uuid"] else { return nil }
        let addresses = [record["internal_url"], record["base_url"]].compactMap { $0 }
        guard let address = addresses.lazy.compactMap({ $0.isEmpty ? nil : InstanceAddress($0) }).first else { return nil }
        return Instance(id: id, name: record["location_name"] ?? address.origin, address: address)
    }
}
