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
            ("arming_requires_auth", "Ask for a PIN to arm"), ("bypass_feature_enabled", "Quiet Open"),
        ]),
        Group(id: "motion", title: "Motion", options: [
            ("motion_detection_enabled", "Guard senses motion"), ("home_motion_enabled", "Sets off the alarm, Home"),
            ("away_motion_enabled", "Sets off the alarm, Away"), ("pet_rejection_enabled", "Reduced motion sensitivity (pets)"),
        ]),
        Group(id: "glass", title: "Breaking glass", options: [
            ("microphone_enabled", "Guard microphone"), ("home_glass_break_enabled", "Sets off the alarm, Home"),
            ("away_glass_break_enabled", "Sets off the alarm, Away"),
        ], footer: "The Guard hears breaking glass only with its microphone on."),
        Group(id: "place", title: "Place", options: [("where_id", "The Guard's room")]),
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
                Toggle(title, isOn: Binding { value == .flag(true) } set: { choice.wrappedValue = .flag($0) })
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
