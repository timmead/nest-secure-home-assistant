import AlarmCore
import CompanionAPI
import SwiftUI

/// The state at a glance, readable from across a room.
struct Dial: View {
    let store: AlarmStore
    let guardian: Guard

    @ScaledMetric(relativeTo: .largeTitle) private var size = 232

    private var color: Color {
        guard store.isCurrent else { return .gray }
        return switch guardian.phase {
        case .alarm: .red
        case .entryDelay: .orange
        case .arming, .armed: guardian.mode == .home ? .teal : .indigo
        case .disarmed, .unknown, nil: .gray
        }
    }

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

    private var isFilled: Bool { store.isCurrent && [.alarm, .entryDelay, .armed].contains(guardian.phase) }

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { time in
            let seconds = store.secondsLeft(at: time.date)
            VStack(spacing: 8) {
                Image(systemName: symbol)
                    .font(.system(size: 44, weight: .semibold))
                    .symbolEffect(.pulse, isActive: store.isCurrent && guardian.phase == .alarm)
                Text(headline).font(.title.bold())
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
            .padding(28)
            .frame(width: min(size, 320), height: min(size, 320))
            .foregroundStyle(isFilled ? AnyShapeStyle(.white) : AnyShapeStyle(.primary))
            .background(isFilled ? AnyShapeStyle(color.gradient) : AnyShapeStyle(Color(.secondarySystemGroupedBackground)),
                        in: .circle)
            .overlay { Circle().strokeBorder(color.opacity(isFilled ? 0 : 0.5), lineWidth: 6) }
            .animation(.smooth, value: guardian.phase)
        }
        .padding(.top, 8)
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("dial")
        .accessibilityAddTraits(.updatesFrequently)
    }
}

struct ModeButtons: View {
    let store: AlarmStore
    let guardian: Guard
    @ScaledMetric(relativeTo: .title2) private var iconHeight = 28

    var body: some View {
        HStack(spacing: 10) {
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
            VStack(spacing: 6) {
                ZStack {
                    Image(systemName: Wording.symbol(mode)).opacity(isPending ? 0 : 1)
                    if isPending { ProgressView() }
                }
                .font(.title2)
                .frame(height: iconHeight)
                Text(Wording.name(mode)).font(.subheadline.weight(.semibold))
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 14)
            .foregroundStyle(isUrgent ? AnyShapeStyle(.white) : isSelected ? AnyShapeStyle(.tint) : AnyShapeStyle(.primary))
            .background(isUrgent ? AnyShapeStyle(.red) : AnyShapeStyle(Color(.secondarySystemGroupedBackground)),
                        in: .rect(cornerRadius: 18))
            .overlay { RoundedRectangle(cornerRadius: 18).strokeBorder(.tint, lineWidth: isSelected ? 2 : 0) }
            .opacity(isEnabled || isSelected || isPending ? 1 : 0.45)
        }
        .buttonStyle(TileStyle())
        .disabled(!isEnabled)
        .accessibilityLabel(mode == .disarmed ? Text("Disarm") : Text("Arm \(Text(Wording.name(mode)))"))
        .accessibilityAddTraits(isSelected ? .isSelected : [])
        .accessibilityValue(isPending ? Text("In progress") : Text(verbatim: ""))
        .accessibilityIdentifier("mode.\(mode.rawValue)")
    }
}

/// Unlike `.plain`, it does not dim a disabled button: the mode that is on cannot be tapped, and
/// must still stand out.
private struct TileStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .contentShape(.rect)
            .opacity(configuration.isPressed ? 0.6 : 1)
    }
}
