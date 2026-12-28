import AlarmCore
import CompanionAPI
import SwiftUI

/// Which room the Guard and each Detect are in: the areas of Home Assistant.
struct RoomsScreen: View {
    let alarm: AlarmStore
    let store: RoomsStore

    @State private var problem: ManagementProblem?

    var body: some View {
        Form {
            if let concern = alarm.delivery?.roomsConcern {
                ConcernSection(concern: concern, text: Wording.options(concern), retry: store.retryDelivery)
            }
            if let rooms = store.rooms, rooms.known {
                Section {
                    ForEach(rooms.devices) { row($0, rooms.areas) }
                } footer: {
                    Text("These are Home Assistant's areas. Add or rename them there. The Guard and the Detects can only say the names that Nest recorded, so they use a similar one if there is one.")
                }
            }
        }
        .overlay {
            if store.rooms == nil {
                ManagementPlaceholder(problem: store.problem, retry: store.load)
            } else if store.rooms?.known == false {
                ContentUnavailableView("No rooms yet", systemImage: "house",
                                       description: Text("Home Assistant has not sent its areas yet."))
            }
        }
        .navigationTitle("Rooms")
        .navigationBarTitleDisplayMode(.inline)
        .task(id: alarm.connection == .live) { await store.load() }
        .refreshable { await store.load() }
        .alert(for: $problem)
    }

    private func row(_ device: Rooms.Device, _ areas: [Rooms.Area]) -> some View {
        let area = store.area(of: device)
        let choice = Binding { area?.id } set: { new in Task { problem = await store.set(new, of: device) } }
        return Picker(selection: choice) {
            Text("No area").tag(String?.none)
            ForEach(areas) { Text(verbatim: $0.name).tag(Optional($0.id)) }
        } label: {
            Text(verbatim: device.name)
            if let spoken = Wording.spoken(area) { Text(spoken) }
        }
        .disabled(store.isBusy)
        .accessibilityIdentifier("room.\(device.name)")
    }
}
