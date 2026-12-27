import AlarmCore
import CompanionAPI
import SwiftUI

/// The state of the alarm, and what can be done with it.
struct AlarmView: View {
    let store: AlarmStore
    let guardian: Guard

    var body: some View {
        ScrollView {
            VStack(spacing: 20) {
                OldStateBanner(store: store, guardian: guardian)
                Dial(store: store, guardian: guardian)
                ModeButtons(store: store, guardian: guardian)
                if let notice = store.notice {
                    NoticeRow(text: Wording.notice(notice), dismiss: store.dismissNotice)
                }
                // Above what can grow, so that it is never off the screen.
                if store.mayControl { PanicButton(store: store) }
                Problems(guardian: guardian)
                Sensors(detects: guardian.detects, isCurrent: store.isCurrent)
                RecentActivity(store: store)
            }
            .padding(.horizontal)
            .padding(.bottom, 24)
        }
        .task(id: store.activityTrigger) {
            // An alarm reaches the history a moment after the state.
            if store.activity != nil { try? await Task.sleep(for: .seconds(1)) }
            if !Task.isCancelled { await store.loadActivity() }
        }
        .navigationTitle(Text(verbatim: guardian.name))
        .navigationBarTitleDisplayMode(.inline)
        .sensoryFeedback(trigger: guardian.phase) { _, new in
            switch new {
            case .alarm, .entryDelay: .warning
            case .armed, .disarmed: .success
            default: nil
            }
        }
    }
}

/// Says that the state below is not from now, and why.
private struct OldStateBanner: View {
    let store: AlarmStore
    let guardian: Guard

    private var reason: LocalizedStringResource? {
        if store.isCurrent { return nil }
        switch store.connection {
        case .interrupted(let reason): return Wording.problem(reason)
        case .connecting: return "Connecting to Home Assistant…"
        case .live:
            return guardian.stale ? "Home Assistant has lost the Secure Alarm Companion app." : "The Guard is offline."
        }
    }

    var body: some View {
        if let reason {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Image(systemName: "wifi.exclamationmark").foregroundStyle(.orange).accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text(reason).font(.subheadline.weight(.semibold))
                    if let heard = store.lastHeard {
                        Text("Last known state, from \(heard, format: .dateTime.weekday().hour().minute())")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                }
                Spacer(minLength: 0)
            }
            .padding(14)
            .background(.orange.opacity(0.14), in: .rect(cornerRadius: 16))
            .accessibilityElement(children: .combine)
        }
    }
}

private struct NoticeRow: View {
    let text: LocalizedStringResource
    let dismiss: () -> Void

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(text).font(.subheadline).frame(maxWidth: .infinity, alignment: .leading)
            Button("Dismiss", systemImage: "xmark", action: dismiss).labelStyle(.iconOnly)
        }
        .padding(14)
        .background(Color(.secondarySystemGroupedBackground), in: .rect(cornerRadius: 16))
    }
}

/// Only what needs attention. Nothing is shown when all is well.
private struct Problems: View {
    let guardian: Guard

    private var texts: [Text] {
        var all: [Text] = []
        if guardian.tampered { all.append(Text("The Guard has been tampered with")) }
        if !guardian.power.mains { all.append(Text("The Guard is running on its battery")) }
        // The Guard's own words, in English. It also lists the missing mains power.
        all += guardian.problems.compactMap(\.label).filter { guardian.power.mains || !$0.localizedCaseInsensitiveContains("mains") }
            .map { Text(verbatim: $0) }
        return all
    }

    var body: some View {
        if !texts.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(Array(texts.enumerated()), id: \.offset) { _, text in
                    Label { text } icon: { Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange) }
                }
            }
            .font(.subheadline)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(14)
            .background(Color(.secondarySystemGroupedBackground), in: .rect(cornerRadius: 16))
        }
    }
}
