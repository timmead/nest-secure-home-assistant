import AlarmCore
import SwiftUI

/// Held, not tapped: it sounds the siren.
struct PanicButton: View {
    let store: AlarmStore

    private static let holdTime = 2.0
    @GestureState private var isHeld = false
    @State private var asks = false

    var body: some View {
        HStack(spacing: 12) {
            if store.pending == .panic { ProgressView() } else { Image(systemName: "light.beacon.max.fill").font(.title3) }
            VStack(alignment: .leading, spacing: 2) {
                Text("Sound the alarm").font(.subheadline.weight(.semibold))
                Text(isHeld ? "Keep holding…" : "Hold for 2 seconds").font(.footnote).opacity(0.8)
            }
            Spacer()
        }
        .foregroundStyle(.red)
        .padding(14)
        .background {
            GeometryReader { box in
                Rectangle().fill(.red.opacity(0.12))
                Rectangle().fill(.red.opacity(0.25))
                    .frame(width: isHeld ? box.size.width : 0)
                    .animation(isHeld ? .linear(duration: Self.holdTime) : .easeOut(duration: 0.2), value: isHeld)
            }
        }
        .clipShape(.rect(cornerRadius: 18))
        .contentShape(.rect)
        .gesture(LongPressGesture(minimumDuration: Self.holdTime, maximumDistance: 40)
            .updating($isHeld) { pressing, state, _ in state = pressing }
            .onEnded { _ in sound() })
        .sensoryFeedback(.impact, trigger: isHeld)
        .disabled(!store.canPanic)
        .opacity(store.canPanic ? 1 : 0.45)
        // Holding is hard with VoiceOver or Switch Control, so they ask instead.
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Sound the alarm")
        .accessibilityAddTraits(.isButton)
        .accessibilityAction { asks = true }
        .confirmationDialog("Sound the alarm?", isPresented: $asks, titleVisibility: .visible) {
            Button("Sound the alarm", role: .destructive, action: sound)
        }
    }

    private func sound() { Task { await store.panic() } }
}
