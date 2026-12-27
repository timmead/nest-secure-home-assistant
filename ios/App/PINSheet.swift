import AlarmCore
import SwiftUI

/// Asks for a PIN and hands it on. It is kept nowhere.
struct PINSheet: View {
    let store: AlarmStore
    let request: AlarmStore.PINRequest

    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase
    @State private var pin = ""
    @FocusState private var isFocused: Bool

    private var isBusy: Bool { store.pending != nil }

    private var title: LocalizedStringKey { request.command == .disarm ? "PIN to disarm" : "PIN to arm" }

    var body: some View {
        NavigationStack {
            VStack(spacing: 20) {
                SecureField("PIN", text: $pin)
                    .keyboardType(.numberPad)
                    .textContentType(.none)
                    .font(.largeTitle.monospacedDigit())
                    .multilineTextAlignment(.center)
                    .focused($isFocused)
                    .padding()
                    .background(Color(.secondarySystemGroupedBackground), in: .rect(cornerRadius: 16))
                    .accessibilityIdentifier("pin")
                if let problem = store.pinRequest?.problem {
                    Text(Wording.pinProblem(problem)).foregroundStyle(.red)
                }
                Button(action: enter) {
                    ZStack {
                        Text(request.command == .disarm ? "Disarm" : "Arm").opacity(isBusy ? 0 : 1)
                        if isBusy { ProgressView() }
                    }
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(isBusy || !(4...8).contains(pin.count))
                .accessibilityIdentifier("enter")
                Spacer(minLength: 0)
            }
            .padding()
            .background(Color(.systemGroupedBackground))
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } } }
        }
        .presentationDetents([.medium, .large])
        .onAppear { isFocused = true }
        .onChange(of: pin) { pin = String(pin.filter { $0.isASCII && $0.isNumber }.prefix(8)) }
        .onChange(of: scenePhase) { if scenePhase == .background { pin = "" } }
    }

    private func enter() {
        let entered = pin
        pin = ""
        Task { await store.enter(pin: entered) }
    }
}
