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
    @ScaledMetric(relativeTo: .title) private var keySize = 68

    private var isBusy: Bool { store.pending != nil }

    private var title: LocalizedStringKey { request.command == .disarm ? "PIN to disarm" : "PIN to arm" }

    var body: some View {
        ScrollView {
            VStack(spacing: 18) {
                Text(title).font(.headline).padding(.top, 28)
                ZStack {
                    Text(verbatim: pin.isEmpty ? "–" : String(repeating: "●", count: pin.count))
                        .font(.title2).kerning(8).foregroundStyle(pin.isEmpty ? .secondary : .primary)
                        .opacity(isBusy ? 0 : 1)
                    if isBusy { ProgressView() }
                }
                .frame(minHeight: 34)
                .accessibilityElement()
                .accessibilityLabel("PIN")
                .accessibilityValue(isBusy ? Text("In progress") : Text("\(pin.count) digits"))
                .accessibilityIdentifier("pin")
                if let problem = store.pinRequest?.problem {
                    Text(Wording.pinProblem(problem)).foregroundStyle(.red)
                }
                keypad
            }
            .padding(.horizontal)
            .padding(.bottom, 24)
            .frame(maxWidth: .infinity)
        }
        .scrollBounceBehavior(.basedOnSize)
        .background(Color(.systemGroupedBackground))
        .presentationDetents([.height(530), .large])
        .presentationDragIndicator(.visible)
        // For a keyboard that is connected.
        .focusable()
        .focusEffectDisabled()
        .focused($isFocused)
        .onAppear { isFocused = true }
        .onKeyPress(characters: .decimalDigits) { press in
            press.characters.forEach(add)
            return .handled
        }
        .onKeyPress(.delete) { pin = String(pin.dropLast()); return .handled }
        .onKeyPress(.return) { enter(); return .handled }
        .onChange(of: scenePhase) { if scenePhase == .background { pin = "" } }
    }

    /// Laid out as on the Guard.
    private var keypad: some View {
        Grid(horizontalSpacing: 24, verticalSpacing: 14) {
            ForEach(["123", "456", "789"], id: \.self) { row in
                GridRow { ForEach(Array(row), id: \.self, content: digit) }
            }
            GridRow {
                key(Image(systemName: "xmark").foregroundStyle(Theme.mark)) { if pin.isEmpty { dismiss() } else { pin = "" } }
                    .accessibilityLabel(pin.isEmpty ? Text("Cancel") : Text("Clear"))
                digit("0")
                key(Image(systemName: "checkmark").foregroundStyle(Theme.mark), action: enter)
                    .accessibilityLabel(request.command == .disarm ? Text("Disarm") : Text("Arm"))
                    .accessibilityIdentifier("enter")
                    .disabled(!isComplete)
                    .opacity(isComplete ? 1 : 0.5)
            }
        }
        .disabled(isBusy)
        .sensoryFeedback(.selection, trigger: pin.count)
    }

    private func digit(_ digit: Character) -> some View {
        key(Text(verbatim: String(digit)).foregroundStyle(Theme.digit)) { add(digit) }
    }

    private func key(_ label: some View, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            label.font(.title.weight(.medium))
                .frame(width: min(keySize, 88), height: min(keySize, 88))
                .background(Theme.key, in: .circle)
                .shadow(color: .black.opacity(0.25), radius: 2, y: 2)
                .contentShape(.circle)
        }
        .buttonStyle(PressedStyle())
    }

    private var isComplete: Bool { !isBusy && (4...8).contains(pin.count) }

    private func add(_ digit: Character) {
        if !isBusy, digit.isASCII, digit.isNumber, pin.count < 8 { pin.append(digit) }
    }

    private func enter() {
        guard isComplete else { return }
        let entered = pin
        pin = ""
        Task { await store.enter(pin: entered) }
    }
}
