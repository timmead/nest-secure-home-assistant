#if DEBUG
import GuardBLE
import SwiftUI

/// Finds out whether the Bluetooth part works with a real Guard, before the setup screens are built on it.
/// Only in debug builds. It only reads, so it can be used on a Guard that is in use.
struct GuardTestScreen: View {
    @State private var bluetooth = GuardBluetooth()
    @State private var nearby: [GuardBluetooth.Nearby] = []
    @State private var key = ""
    @State private var isBusy = false
    @State private var result: String?
    @State private var lines: [String] = []

    var body: some View {
        Form {
            Section {
                if nearby.isEmpty { Text(verbatim: "Searching…").foregroundStyle(.secondary) }
                ForEach(nearby) { item in
                    Button {
                        Task { await look(at: item) }
                    } label: {
                        VStack(alignment: .leading) {
                            Text(verbatim: "Guard \(String(item.id, radix: 16))")
                            Text(verbatim: "\(state(item.found.isSetUp)), \(item.signal) dBm").font(.caption).foregroundStyle(.secondary)
                        }
                    }
                    .disabled(isBusy || key.count != 6)
                }
            } header: {
                Text(verbatim: "Nearby")
            } footer: {
                Text(verbatim: "Type the Entry Key, then tap the Guard. Nothing on the Guard is changed.")
            }
            Section {
                SecureField(text: $key) { Text(verbatim: "Entry Key of the Guard") }
                    .textInputAutocapitalization(.characters).autocorrectionDisabled()
            }
            if isBusy || result != nil {
                Section {
                    if let result { Text(verbatim: result).textSelection(.enabled) } else { ProgressView() }
                }
            }
            if !lines.isEmpty {
                Section {
                    Text(verbatim: lines.joined(separator: "\n")).font(.caption2).monospaced().textSelection(.enabled)
                } header: {
                    Text(verbatim: "Packets")
                } footer: {
                    Text(verbatim: "Without contents, names, keys and IDs.")
                }
            }
        }
        .navigationTitle(Text(verbatim: "Guard test"))
        .task {
            do {
                for try await found in bluetooth.search() { nearby = found }
            } catch { result = "\(error)" }
        }
    }

    private func state(_ isSetUp: Bool?) -> String {
        switch isSetUp {
        case true?: "says it is set up"
        case false?: "says it is new"
        case nil: "does not say whether it is set up"
        }
    }

    private func look(at item: GuardBluetooth.Nearby) async {
        (isBusy, result, lines) = (true, nil, [])
        let start = ContinuousClock.now
        let (stream, continuation) = AsyncStream<String>.makeStream()
        let reading = Task { for await line in stream { lines.append(line) } }
        do {
            let session = try await GuardSession.open(bluetooth.radio(for: item), node: item.id, entryKey: key) { line in
                GuardBluetooth.log(line)
                continuation.yield(line)
            }
            let opened = ContinuousClock.now - start
            do {
                let found = try await session.look()
                result = "Key accepted after \(opened). \(found.isSetUp ? "Set up" : "New"), \(found.wifiNetworks) Wi-Fi networks."
            } catch { result = "Key accepted, then: \(error)" }
            await session.close()
        } catch { result = "\(error)" }
        continuation.finish()
        await reading.value
        isBusy = false
    }
}
#endif
