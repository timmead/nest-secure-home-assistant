import CompanionAPI
import SwiftUI

/// Every sensor, with those that are open or need attention first.
struct Sensors: View {
    let detects: [Detect]
    let isCurrent: Bool
    @ScaledMetric(relativeTo: .title3) private var iconWidth = 28

    private var sorted: [Detect] {
        detects.sorted { a, b in
            (rank(a), a.name.localizedLowercase, a.id) < (rank(b), b.name.localizedLowercase, b.id)
        }
    }

    private func rank(_ detect: Detect) -> Int {
        if detect.tampered || !detect.online { return 0 }
        return detect.open == true ? 1 : detect.batteryIsLow ? 2 : 3
    }

    var body: some View {
        if !detects.isEmpty {
            VStack(spacing: 0) {
                ForEach(sorted) { detect in
                    SensorRow(detect: detect)
                    if detect.id != sorted.last?.id { Divider().padding(.leading, iconWidth + 24) }
                }
            }
            .background(Color(.secondarySystemGroupedBackground), in: .rect(cornerRadius: 18))
            .opacity(isCurrent ? 1 : 0.55)
        }
    }
}

private struct SensorRow: View {
    let detect: Detect
    @ScaledMetric(relativeTo: .title3) private var iconWidth = 28

    private var state: (text: LocalizedStringResource, color: Color)? {
        if detect.tampered { return ("Tampered with", .red) }
        if !detect.online { return ("Offline", .orange) }
        return switch detect.open {
        case true: ("Open", .orange)
        case false: ("Closed", .secondary)
        default: nil
        }
    }

    private var symbol: String {
        switch detect.placement {
        case .door: detect.open == true ? "door.left.hand.open" : "door.left.hand.closed"
        case .window: detect.open == true ? "window.casement" : "window.casement.closed"
        case .wall: "figure.walk.motion"
        case .object, .unknown, nil: "sensor"
        }
    }

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: symbol).font(.title3).frame(width: iconWidth).foregroundStyle(.secondary).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: detect.name)
                if let room = detect.room, room != detect.name {
                    Text(verbatim: room).font(.footnote).foregroundStyle(.secondary)
                }
            }
            Spacer()
            if detect.batteryIsLow {
                Image(systemName: "battery.25percent").foregroundStyle(.orange).accessibilityLabel("Battery low")
            }
            if let state { Text(state.text).font(.subheadline.weight(.medium)).foregroundStyle(state.color) }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 11)
        .accessibilityElement(children: .combine)
    }
}

extension Detect {
    /// The battery's words come from the Guard. Only "ok" means that there is nothing to do.
    var batteryIsLow: Bool { battery.map { !["ok", "good", "normal", "unknown"].contains($0) } ?? false }
}
