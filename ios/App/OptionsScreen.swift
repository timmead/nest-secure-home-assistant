import AlarmCore
import CompanionAPI
import SwiftUI

/// The Guard's own settings. Which there are, and what they can be, comes from Home Assistant.
struct OptionsScreen: View {
    let alarm: AlarmStore
    let store: OptionsStore

    @State private var problem: ManagementProblem?

    private struct Group: Identifiable {
        var id: String
        var title: LocalizedStringKey
        var options: [(name: String, title: LocalizedStringKey)]
        var footer: LocalizedStringKey?
    }

    private static let groups = [
        Group(id: "delays", title: "Countdowns", options: [
            ("exit_allowance_sec", "To leave after arming"), ("prealarm_home_sec", "To disarm, Home"),
            ("prealarm_away_sec", "To disarm, Away"),
        ], footer: "How long you have before the Guard is armed, and before the alarm sounds after a door opens."),
        Group(id: "arming", title: "Arming", options: [
            ("arming_requires_auth", "Ask for a PIN to arm"), ("bypass_feature_enabled", "Quiet open"),
        ]),
        Group(id: "motion", title: "Motion detection", options: [
            ("motion_detection_enabled", "Guard senses motion"), ("home_motion_enabled", "Sets off the alarm, when Home"),
            ("away_motion_enabled", "Sets off the alarm, when Away"), ("pet_rejection_enabled", "Reduced motion sensitivity"),
        ]),
        Group(id: "glass", title: "Glass break detection", options: [
            ("microphone_enabled", "Guard listens for glass breaks"), ("home_glass_break_enabled", "Sets off the alarm, when Home"),
            ("away_glass_break_enabled", "Sets off the alarm, when Away"),
        ]),
    ]

    private static let details: [String: LocalizedStringKey] = [
        "bypass_feature_enabled": "Press the Detect's button before opening the door to prevent the alarm from sounding",
        "pet_rejection_enabled": "To prevent detection of small pets (<\u{00A0}40lbs/18kgs)",
    ]

    var body: some View {
        Form {
            if let concern = alarm.delivery?.optionsConcern {
                ConcernSection(concern: concern, text: Wording.options(concern), retry: store.retryDelivery)
            }
            if let options = store.options {
                ForEach(Self.groups) { group in
                    let offered = group.options.filter { options.fields[$0.name] != nil }
                    if !offered.isEmpty {
                        Section {
                            ForEach(offered, id: \.name) { row($0.name, $0.title, options.fields[$0.name]!) }
                        } header: { Text(group.title) } footer: { if let footer = group.footer { Text(footer) } }
                    }
                }
            }
        }
        .overlay {
            if store.options == nil { ManagementPlaceholder(problem: store.problem, retry: store.load) }
        }
        .navigationTitle("Alarm options")
        .navigationBarTitleDisplayMode(.inline)
        .task(id: alarm.connection == .live) { await store.load() }
        .refreshable { await store.load() }
        .alert(for: $problem)
    }

    @ViewBuilder private func row(_ name: String, _ title: LocalizedStringKey, _ field: Options.Field) -> some View {
        let value = store.value(name) ?? .notChosen
        let choice = Binding { value } set: { new in Task { problem = await store.set(name, new) } }
        SwiftUI.Group {
            if let choices = field.choices {
                Picker(title, selection: choice) {
                    if !choices.contains(value) { Text(value == .notChosen ? "Not chosen" : "Unknown").tag(value) }
                    ForEach(choices, id: \.self) { Text(verbatim: Self.label($0, field)).tag($0) }
                }
            } else {
                Toggle(isOn: Binding { value == .flag(true) } set: { choice.wrappedValue = .flag($0) }) {
                    Text(title)
                    if let detail = Self.details[name] { Text(detail) }
                }
            }
        }
        .disabled(store.isBusy || !store.isAvailable(name))
        .accessibilityIdentifier("option.\(name)")
    }

    private static func label(_ choice: OptionValue, _ field: Options.Field) -> String {
        guard case .number(let number) = choice else { return "" }
        if let label = field.labels?["\(number)"] { return label }
        if number == 0 { return String(localized: "None") }
        return Duration.seconds(number).formatted(.units(allowed: [.minutes, .seconds], width: .abbreviated))
    }
}
