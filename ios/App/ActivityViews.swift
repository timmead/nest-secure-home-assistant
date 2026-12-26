import AlarmCore
import CompanionAPI
import SwiftUI

/// The last few things that happened, on the alarm screen.
struct RecentActivity: View {
    let store: AlarmStore

    var body: some View {
        if let activity = store.activity, !activity.isEmpty {
            VStack(alignment: .leading, spacing: 0) {
                HStack {
                    Text("Recent activity").font(.headline).accessibilityAddTraits(.isHeader)
                    Spacer()
                    NavigationLink { ActivityScreen(store: store) } label: {
                        Text("Show all").font(.subheadline).frame(minWidth: 44, minHeight: 44).contentShape(.rect)
                    }
                    .accessibilityIdentifier("activity.all")
                }
                .padding(.horizontal, 4)
                VStack(spacing: 0) {
                    let latest = activity.prefix(3)
                    ForEach(latest) { entry in
                        ActivityRow(entry: entry, showsDay: true).padding(.horizontal, 12).padding(.vertical, 11)
                        if entry.id != latest.last?.id { Divider().padding(.leading, 12) }
                    }
                }
                .background(Color(.secondarySystemGroupedBackground), in: .rect(cornerRadius: 18))
            }
        }
    }
}

struct ActivityScreen: View {
    let store: AlarmStore

    private var days: [(day: Date, entries: [ActivityEntry])] {
        Dictionary(grouping: store.activity ?? []) { Calendar.current.startOfDay(for: $0.date) }
            .map { (day: $0.key, entries: $0.value) }
            .sorted { $0.day > $1.day }
    }

    var body: some View {
        List {
            ForEach(days, id: \.day) { day, entries in
                Section {
                    ForEach(entries) { ActivityRow(entry: $0, showsDay: false) }
                } header: {
                    Text(day, format: .dateTime.weekday(.wide).day().month(.wide))
                }
            }
        }
        .navigationTitle("Recent activity")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await store.loadActivity() }
    }
}

private struct ActivityRow: View {
    let entry: ActivityEntry
    /// Whether the time needs its day, which a list grouped by day does not.
    let showsDay: Bool

    @ScaledMetric(relativeTo: .title3) private var iconWidth = 28

    private var isAlarming: Bool { [.alarm, .panic, .tampered, .glassBreak, .moved].contains(entry.kind) }

    private var color: Color { isAlarming ? .red : entry.kind == .entryDelay ? .orange : .secondary }

    private var time: Text {
        if !showsDay || Calendar.current.isDateInToday(entry.date) {
            return Text(entry.date, format: .dateTime.hour().minute())
        }
        let isThisWeek = entry.date > Date.now.addingTimeInterval(-6 * 86_400)
        return Text(entry.date, format: isThisWeek ? .dateTime.weekday().hour().minute() : .dateTime.day().month())
    }

    /// Who and how, or what it was about.
    private var detail: String? {
        let how = entry.how.flatMap(Wording.how).map { String(localized: $0) }
        let parts = [entry.who, how == entry.who ? nil : how, entry.device, entry.cause].compactMap(\.self)
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: Wording.symbol(entry.kind))
                .font(.title3).frame(width: iconWidth).foregroundStyle(color).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(Wording.name(entry.kind))
                if let detail { Text(verbatim: detail).font(.footnote).foregroundStyle(.secondary) }
            }
            Spacer()
            time.font(.subheadline).monospacedDigit().foregroundStyle(.secondary)
        }
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("activity.\(entry.kind.rawValue)")
    }
}
