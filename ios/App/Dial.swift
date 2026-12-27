import AlarmCore
import CompanionAPI
import SwiftUI

/// The state at a glance, readable from across a room.
struct Dial: View {
    let store: AlarmStore
    let guardian: Guard

    @ScaledMetric(relativeTo: .largeTitle) private var size = 232

    /// What the countdown began with, as far as this app has seen: the Guard only says when it ends.
    @State private var whole = 1

    /// Nil while the Guard's own ring would be dark, and when the state is not from now.
    private var light: Color? {
        guard store.isCurrent else { return nil }
        return switch guardian.phase {
        case .alarm: Theme.alarm
        case .entryDelay: Theme.entry
        case .arming: Theme.arming
        case .armed: Theme.armed
        case .disarmed, .unknown, nil: nil
        }
    }

    private var isAlarm: Bool { store.isCurrent && guardian.phase == .alarm }

    private var symbol: String {
        switch guardian.phase {
        case .alarm: "light.beacon.max.fill"
        case .entryDelay, .arming: "timer"
        case .armed, .disarmed: Wording.symbol(guardian.mode)
        case .unknown, nil: "questionmark"
        }
    }

    private var headline: LocalizedStringResource {
        switch guardian.phase {
        case .alarm: "Alarm"
        case .entryDelay: "Disarm now"
        case .arming: "Arming"
        case .armed: Wording.name(guardian.mode)
        case .disarmed: "Off"
        case .unknown, nil: "Unknown"
        }
    }

    private func detail(_ seconds: Int?) -> LocalizedStringResource? {
        switch guardian.phase {
        case .alarm: "The siren is sounding"
        case .entryDelay: seconds.map { "Alarm in \($0) s" } ?? "The alarm is about to sound"
        case .arming:
            if guardian.mode == .home { seconds.map { "Home in \($0) s" } ?? "Home" }
            else { seconds.map { "Leave within \($0) s" } ?? "Leave now" }
        case .armed: "Armed"
        case .disarmed: store.openDetects.isEmpty ? "Everything is closed" : "\(store.openDetects.count) open"
        case .unknown, nil: "The Guard did not say"
        }
    }

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { time in
            let seconds = store.secondsLeft(at: time.date)
            let width = min(size, 320)
            VStack(spacing: 8) {
                Image(systemName: symbol)
                    .font(.system(size: 44, weight: .regular))
                    .foregroundStyle(isAlarm ? AnyShapeStyle(.red) : guardian.phase == .armed && store.isCurrent ? AnyShapeStyle(.tint) : AnyShapeStyle(.primary))
                Text(headline).font(.title.weight(.semibold)).foregroundStyle(isAlarm ? Color.red : .primary)
                if let detail = detail(seconds) {
                    Text(detail)
                        .font(.subheadline)
                        .monospacedDigit()
                        .contentTransition(.numericText(countsDown: true))
                        .opacity(0.85)
                }
            }
            .multilineTextAlignment(.center)
            .minimumScaleFactor(0.6)
            .padding(32)
            .frame(width: width, height: width)
            .background(Theme.surface(radius: width / 2), in: .circle)
            .overlay { LightRing(color: light, left: seconds.map { min(1, Double($0) / Double(whole)) } ?? 1, pulses: isAlarm) }
            .compositingGroup()  // or the text would glow too
            .shadow(color: light?.opacity(0.45) ?? .black.opacity(0.12), radius: 14, y: light == nil ? 6 : 0)
            .animation(.smooth, value: guardian.phase)
        }
        .onChange(of: guardian.countdownEnds, initial: true) { whole = max(1, store.secondsLeft(at: .now) ?? 1) }
        .padding(.vertical, 8)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("dial")
        .accessibilityAddTraits(.updatesFrequently)
    }
}

struct ModeButtons: View {
    let store: AlarmStore
    let guardian: Guard
    @ScaledMetric(relativeTo: .title2) private var size = 72

    var body: some View {
        HStack(alignment: .top, spacing: 0) {
            button(.disarmed, isPending: store.pending == .disarm, isEnabled: store.canDisarm) { await store.disarm() }
            ForEach([Mode.home, .away], id: \.self) { mode in
                button(mode, isPending: store.pending == .arm(mode), isEnabled: store.canArm(mode)) { await store.arm(mode) }
            }
        }
    }

    private func button(_ mode: Mode, isPending: Bool, isEnabled: Bool,
                        action: @escaping () async -> Void) -> some View {
        let isSelected = guardian.mode == mode && store.isCurrent
        // While it counts down or sounds, turning it off is the one thing that matters.
        let isUrgent = mode == .disarmed && isEnabled && [.entryDelay, .alarm].contains(guardian.phase)
        return Button { Task { await action() } } label: {
            VStack(spacing: 8) {
                ZStack {
                    Image(systemName: Wording.symbol(mode)).opacity(isPending ? 0 : 1)
                    if isPending { ProgressView() }
                }
                .font(.title2)
                .foregroundStyle(isUrgent ? AnyShapeStyle(.white) : isSelected ? AnyShapeStyle(.tint) : AnyShapeStyle(.primary))
                .frame(width: min(size, 96), height: min(size, 96))
                .background(isUrgent ? AnyShapeStyle(Theme.urgent) : AnyShapeStyle(Theme.surface(radius: min(size, 96) / 2)), in: .circle)
                .shadow(color: .black.opacity(0.18), radius: 2.5, y: 2)
                .overlay { Circle().strokeBorder(Theme.armed, lineWidth: isSelected ? 2.5 : 0) }
                Text(Wording.name(mode)).font(.subheadline.weight(.semibold))
                    .foregroundStyle(isUrgent ? AnyShapeStyle(.red) : isSelected ? AnyShapeStyle(.tint) : AnyShapeStyle(.primary))
            }
            .frame(maxWidth: .infinity)
            .opacity(isEnabled || isSelected || isPending ? 1 : 0.45)
        }
        .buttonStyle(PressedStyle())
        .disabled(!isEnabled)
        .accessibilityLabel(mode == .disarmed ? Text("Disarm") : Text("Arm \(Text(Wording.name(mode)))"))
        .accessibilityAddTraits(isSelected ? .isSelected : [])
        .accessibilityValue(isPending ? Text("In progress") : Text(verbatim: ""))
        .accessibilityIdentifier("mode.\(mode.rawValue)")
    }
}

/// Unlike `.plain`, it does not dim a disabled button: the mode that is on cannot be tapped, and
/// must still stand out.
struct PressedStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .contentShape(.rect)
            .opacity(configuration.isPressed ? 0.6 : 1)
    }
}
