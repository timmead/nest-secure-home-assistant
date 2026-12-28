import AlarmCore
import AVFoundation
import CompanionAPI
import SwiftUI
import VisionKit

/// Adds a Detect. The Guard does the work, so it goes on when this screen is closed.
struct PairScreen: View {
    let store: DetectsStore
    let rooms: RoomsStore

    @Environment(\.dismiss) private var dismiss
    @State private var key = ""
    @State private var placement = Placement.door
    @State private var name = ""
    @State private var area: Rooms.Area.ID?
    @State private var problem: ManagementProblem?
    @State private var isScanning = false
    @State private var cameraIsOff = false

    private var new: NewDetect? {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let key = EntryKey(key), !name.isEmpty else { return nil }
        return NewDetect(entryKey: key.text, placement: placement, name: name, area: area)
    }

    var body: some View {
        NavigationStack {
            Form {
                if let job = store.pairing { PairingProgress(job: job) }
                switch store.pairing?.state {
                case .running, .succeeded: EmptyView()
                default: form
                }
            }
            .navigationTitle("Add a Detect")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { toolbar }
            .alert(for: $problem)
            .alert("The camera is off for this app", isPresented: $cameraIsOff) {
                Button("OK") {}
            } message: { Text("Type the Entry Key, or allow the camera in the iPhone's settings.") }
            .fullScreenCover(isPresented: $isScanning) {
                KeyScanner { key = $0.text }
            }
        }
        .task(id: store.pairing?.id) { await store.followPairing() }
        .task { if rooms.rooms == nil { await rooms.load() } }
        .onDisappear { store.endPairing() }
        // The Detect may not be found at the first attempt, so the key stays until then.
        .onChange(of: store.pairing?.state) { if store.pairing?.state == .succeeded { key = "" } }
    }

    @ToolbarContentBuilder private var toolbar: some ToolbarContent {
        switch store.pairing?.state {
        case .succeeded: ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
        case .running: ToolbarItem(placement: .cancellationAction) { Button("Close") { dismiss() } }
        default:
            ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
            ToolbarItem(placement: .confirmationAction) {
                if store.isBusy {
                    ProgressView()
                } else {
                    Button("Pair") {
                        guard let new else { return }
                        Task { problem = await store.pair(new) }
                    }
                    .disabled(new == nil)
                }
            }
        }
    }

    @ViewBuilder private var form: some View {
        Section("Get the Detect ready") {
            Text("New: pull out its battery tab. Used before: hold its button for about 15 seconds, until its light is yellow, then let go.")
            Text("Wait until its light pulses blue.")
            Text("Keep it close to the Guard until it is paired.")
        }
        .font(.subheadline)
        Section {
            HStack {
                TextField("Entry Key", text: $key)
                    .monospaced()
                    .textInputAutocapitalization(.characters)
                    .autocorrectionDisabled()
                    .textContentType(.none)
                    .onChange(of: key) {
                        key = String(key.uppercased().filter { $0.isASCII && ($0.isLetter || $0.isNumber) }.prefix(EntryKey.length))
                    }
                    .accessibilityIdentifier("entryKey")
                if DataScannerViewController.isSupported {
                    Button("Scan", systemImage: "qrcode.viewfinder") { Task { await scan() } }.buttonStyle(.borderless)
                }
            }
        } footer: {
            Text("6 characters, on the back of the Detect. It is used once and never stored.")
        }
        Section {
            Picker("Mounted on", selection: $placement) {
                ForEach([Placement.door, .window, .wall], id: \.self) { Text(Wording.name($0)).tag($0) }
            }
            .accessibilityIdentifier("newPlacement")
            TextField("Name, such as Front door", text: $name)
                .onChange(of: name) { name = String(name.prefix(40)) }
                .accessibilityIdentifier("newName")
            RoomPicker(areas: rooms.rooms?.areas ?? [], choice: $area)
        }
    }

    private func scan() async {
        if await AVCaptureDevice.requestAccess(for: .video) { isScanning = true } else { cameraIsOff = true }
    }
}

private struct PairingProgress: View {
    let job: Job

    private var title: LocalizedStringResource {
        switch job.state {
        case .running: "Pairing…"
        case .succeeded: "The Detect is paired"
        default: "The Detect was not paired"
        }
    }

    var body: some View {
        Section {
            ForEach(job.steps) { step in
                LabeledContent {
                    switch step.state {
                    case .running: ProgressView()
                    case .done, .skipped, .partial: Image(systemName: "checkmark").foregroundStyle(.tint).accessibilityLabel("Done")
                    case .failed: Image(systemName: "xmark").foregroundStyle(.red).accessibilityLabel("Failed")
                    case .pending, .unknown: EmptyView()
                    }
                } label: {
                    Text(Wording.pairingStep(step.name)).foregroundStyle(step.state == .pending ? .secondary : .primary)
                }
                .accessibilityElement(children: .combine)
            }
        } header: {
            Text(title).accessibilityIdentifier("pairingTitle")
        } footer: {
            if job.state == .failed {
                Text(Wording.pairingFailed(job.error?.code)).foregroundStyle(.red)
            } else if job.attached == true {
                Text("Another Detect was being paired already, so what you entered was not used.")
            } else if job.state == .running {
                Text("This can take a few minutes. Keep the Detect close to the Guard.")
            }
        }
    }
}

/// Reads the Entry Key with the camera: from a code that holds one, or from the print when it is tapped.
private struct KeyScanner: View {
    let found: (EntryKey) -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Scanner { found($0); dismiss() }
                .ignoresSafeArea()
                .safeAreaInset(edge: .bottom) {
                    Text("Point at the back of the Detect. If nothing happens, tap the 6 characters of the Entry Key.")
                        .font(.subheadline).multilineTextAlignment(.center).padding()
                        .frame(maxWidth: .infinity).background(.regularMaterial)
                }
                .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } } }
        }
    }
}

private struct Scanner: UIViewControllerRepresentable {
    let found: (EntryKey) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(found: found) }

    func makeUIViewController(context: Context) -> DataScannerViewController {
        let scanner = DataScannerViewController(recognizedDataTypes: [.barcode(symbologies: [.qr, .dataMatrix]), .text()],
                                                qualityLevel: .accurate, isHighlightingEnabled: true)
        scanner.delegate = context.coordinator
        try? scanner.startScanning()
        return scanner
    }

    func updateUIViewController(_ scanner: DataScannerViewController, context: Context) {}

    static func dismantleUIViewController(_ scanner: DataScannerViewController, coordinator: Coordinator) {
        scanner.stopScanning()
    }

    @MainActor final class Coordinator: NSObject, DataScannerViewControllerDelegate {
        private var found: ((EntryKey) -> Void)?

        init(found: @escaping (EntryKey) -> Void) { self.found = found }

        func dataScanner(_ scanner: DataScannerViewController, didAdd added: [RecognizedItem], allItems: [RecognizedItem]) {
            for case .barcode(let code) in added {
                if let key = code.payloadStringValue.flatMap(EntryKey.init(scanned:)) { return take(key) }
            }
        }

        func dataScanner(_ scanner: DataScannerViewController, didTapOn item: RecognizedItem) {
            if case .text(let text) = item, let key = EntryKey(text.transcript) { take(key) }
        }

        private func take(_ key: EntryKey) {
            found?(key)
            found = nil
        }
    }
}
