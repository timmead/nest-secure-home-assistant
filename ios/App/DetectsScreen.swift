import AlarmCore
import CompanionAPI
import SwiftUI

/// The paired Detects, and the way to a new one.
struct DetectsScreen: View {
    let alarm: AlarmStore
    let store: DetectsStore
    let rooms: RoomsStore

    /// Changes when the list should be read again.
    private struct Trigger: Equatable {
        var isLive: Bool
        var delivery: Delivery?
        var detects: [String]
    }

    @State private var isPairing = false

    private var trigger: Trigger {
        Trigger(isLive: alarm.connection == .live, delivery: alarm.delivery,
                detects: alarm.guardian?.detects.map { "\($0.id) \($0.name) \($0.online)" } ?? [])
    }

    var body: some View {
        List {
            if let detects = store.detects {
                if !detects.detects.isEmpty {
                    Section {
                        ForEach(detects.detects) { item in
                            NavigationLink { DetectScreen(alarm: alarm, store: store, rooms: rooms, id: item.id) } label: {
                                DetectRow(item: item)
                            }
                            .accessibilityIdentifier("detect.\(item.name)")
                        }
                    }
                }
                Section {
                    Button("Add a Detect", systemImage: "plus") { isPairing = true }
                } footer: {
                    if detects.detects.isEmpty { Text("No Detects yet.") }
                }
            }
        }
        .overlay {
            if store.detects == nil { ManagementPlaceholder(problem: store.problem, retry: store.load) }
        }
        .navigationTitle("Detects")
        .navigationBarTitleDisplayMode(.inline)
        .task(id: trigger) {
            async let areas: Void = rooms.load()
            await store.load()
            await areas
        }
        .refreshable { await store.load() }
        .sheet(isPresented: $isPairing) { PairScreen(store: store, rooms: rooms) }
    }
}

private struct DetectRow: View {
    let item: Detects.Item

    private var warning: LocalizedStringResource? {
        if !item.online { return "Offline" }
        if item.settings == .refused { return "Did not accept the last change" }
        return item.batteryIsLow ? "Battery low" : nil
    }

    var body: some View {
        Label {
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: item.name)
                Text(Wording.name(item.placement)).font(.subheadline).foregroundStyle(.secondary)
                if let warning { Text(warning).font(.subheadline).foregroundStyle(.orange) }
            }
        } icon: {
            Image(systemName: Wording.symbol(item.placement)).foregroundStyle(.secondary)
        }
        .accessibilityElement(children: .combine)
    }
}

/// The settings of one Detect. Each change is saved at once.
private struct DetectScreen: View {
    let alarm: AlarmStore
    let store: DetectsStore
    let rooms: RoomsStore
    let id: Detects.Item.ID

    @Environment(\.dismiss) private var dismiss
    @FocusState private var editsName: Bool
    @State private var name = ""
    @State private var problem: ManagementProblem?
    @State private var asksToRemove = false

    var body: some View {
        Form {
            if let item = store.item(id) {
                if item.settings == .refused {
                    ConcernSection(concern: .refused, text: "The Detect did not accept the last change.", retry: rooms.retryDelivery)
                }
                Section {
                    TextField("Name", text: $name)
                        .focused($editsName)
                        .submitLabel(.done)
                        .onChange(of: name) { name = String(name.prefix(40)) }
                        .onChange(of: editsName) { if !editsName { saveName(item) } }
                        .onChange(of: item.name, initial: true) { if !editsName { name = item.name } }
                        .accessibilityIdentifier("detectName")
                    room
                    picker("placement", "Mounted on", item)
                }
                Section("Sets off the alarm") {
                    toggle("alarm_home", "When armed Home", item)
                    toggle("alarm_away", "When armed Away", item)
                }
                Section("On the Detect") {
                    picker("chime", "Chime when opened", item)
                    toggle("quiet_open", "Quiet open", item, isOff: store.detects?.quietOpen == false)
                    toggle("motion", "Senses motion", item)
                    picker("pathlight", "Night light when you walk past", item)
                }
                Section("About") {
                    LabeledContent("State") { Text(item.online ? "Online" : "Offline") }
                    LabeledContent("Battery") { Text(item.battery == nil ? "Unknown" : item.batteryIsLow ? "Low" : "OK") }
                    if let serial = item.serial { LabeledContent("Serial number") { Text(verbatim: serial) } }
                    if let version = item.version { LabeledContent("Software version") { Text(verbatim: version) } }
                }
                Section {
                    Button("Remove this Detect", role: .destructive) { asksToRemove = true }
                        .confirmationDialog("Remove this Detect?", isPresented: $asksToRemove, titleVisibility: .visible) {
                            Button("Remove", role: .destructive) {
                                Task {
                                    problem = await store.remove(item)
                                    if problem == nil { dismiss() }
                                }
                            }
                        } message: { Text("It no longer sets off the alarm, and disappears from Home Assistant.") }
                } footer: { Text("To pair it again, reset it first.") }
                .disabled(store.isBusy)
            }
        }
        .overlay {
            if store.item(id) == nil { ContentUnavailableView("This Detect has been removed", systemImage: "sensor") }
        }
        .navigationTitle(Text(verbatim: store.item(id)?.name ?? ""))
        .navigationBarTitleDisplayMode(.inline)
        .alert(for: $problem)
    }

    private func saveName(_ item: Detects.Item) {
        let new = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !new.isEmpty else { name = item.name; return }
        save("name", .text(new), item)
    }

    private func save(_ setting: String, _ value: OptionValue, _ item: Detects.Item) {
        Task {
            problem = await store.set(setting, value, of: item)
            if problem != nil, setting == "name" { name = store.item(id)?.name ?? name }
        }
    }

    @ViewBuilder private var room: some View {
        if let device = rooms.rooms?.devices.first(where: { $0.id == id }) {
            RoomPicker(areas: rooms.rooms?.areas ?? [], choice: Binding { rooms.area(of: device)?.id } set: { new in
                Task { problem = await rooms.set(new, of: device) }
            })
            .disabled(rooms.isBusy)
        } else {
            LabeledContent("Room") { Text("Waiting for Home Assistant") }
        }
    }

    @ViewBuilder private func picker(_ setting: String, _ title: LocalizedStringKey, _ item: Detects.Item) -> some View {
        if store.applies(setting, to: item), let choices = store.detects?.fields[setting]?.choices {
            let value = store.value(setting, of: item) ?? .notChosen
            Picker(title, selection: Binding { value } set: { save(setting, $0, item) }) {
                if !choices.contains(value) { Text("Unknown").tag(value) }
                ForEach(choices, id: \.self) { Text(Wording.choice($0)).tag($0) }
            }
            .disabled(store.isBusy)
            .accessibilityIdentifier("setting.\(setting)")
        }
    }

    @ViewBuilder private func toggle(_ setting: String, _ title: LocalizedStringKey, _ item: Detects.Item, isOff: Bool = false) -> some View {
        if store.applies(setting, to: item) {
            Toggle(isOn: Binding { !isOff && store.value(setting, of: item) == .flag(true) } set: { save(setting, .flag($0), item) }) {
                Text(title)
                if isOff { Text("Turned off for every Detect under Alarm options") }
            }
            .disabled(store.isBusy || isOff)
            .accessibilityIdentifier("setting.\(setting)")
        }
    }
}

struct RoomPicker: View {
    let areas: [Rooms.Area]
    @Binding var choice: Rooms.Area.ID?

    var body: some View {
        Picker("Room", selection: $choice) {
            Text("No area").tag(String?.none)
            ForEach(areas) { Text(verbatim: $0.name).tag(Optional($0.id)) }
        }
        .accessibilityIdentifier("room")
    }
}
