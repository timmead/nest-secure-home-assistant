#if DEBUG
import AlarmCore
import CoreNFC
import SwiftUI

/// Finds out whether iOS reads a Tag, before the rest is built on that. Only in debug builds, and nothing leaves the iPhone.
struct TagTestScreen: View {
    @State private var tags = TagSession()
    @State private var isReading = false
    @State private var lines: [(name: String, value: String)] = []

    var body: some View {
        Form {
            Section {
                Button("Read a Tag") { Task { await read() } }.disabled(isReading)
            } footer: {
                Text(verbatim: "Nothing is written to the Tag, and nothing is sent.")
            }
            Section {
                ForEach(lines, id: \.name) { line in
                    VStack(alignment: .leading) {
                        Text(verbatim: line.name).font(.caption).foregroundStyle(.secondary)
                        Text(verbatim: line.value).monospaced().textSelection(.enabled)
                    }
                }
            }
        }
        .navigationTitle(Text(verbatim: "Tag test"))
    }

    private func read() async {
        isReading = true
        defer { isReading = false }
        lines = []
        let start = ContinuousClock.now
        do {
            let tag = try await tags.read()
            lines = [("Result", "Read, and its signature is right"), ("Device ID", tag.id), ("Serial number", tag.serial),
                     ("Public key", "\(tag.publicKey.count) bytes, starts with \(tag.publicKey.prefix(4).map { String(format: "%02x", $0) }.joined())")]
        } catch TagSession.Failure.notAvailable {
            lines = [("Result", "NFC is not available: no NFC in this device, or the app was signed without the NFC entitlement")]
        } catch TagSession.Failure.system(let error) {
            lines = [("Result", "iOS: \(error.code.rawValue) \(error.localizedDescription)")]
        } catch {
            lines = [("Result", "\(error)")]
        }
        lines.append(("Time", "\(ContinuousClock.now - start)"))
    }
}
#endif
